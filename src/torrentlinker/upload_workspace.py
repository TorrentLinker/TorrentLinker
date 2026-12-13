"""Owner-facing guided Upload workspace shared by desktop and Web UI."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

from torrentlinker.domain import ItemState
from torrentlinker.upload import PROFILES, category_name, default_category
from torrentlinker.web.uploads import UploadForm, Uploads


class UploadWorkspace:
    def __init__(self, uploads: Uploads):
        self.uploads = uploads
        self.setup = uploads.setup

    def orphans(self):
        """The Local Items no Indexer torrent covers and that look worth sharing, each with the
        reason shown in Sources."""
        store = self.setup.store
        records = store.reseed_records()
        for entry in self.uploads.library.entries:
            if entry.state != ItemState.ORPHAN:
                continue
            cached = store.remembered_candidates(entry.item.path)
            candidates = json.loads(cached) if cached is not None else None
            reason = "unchecked"
            if candidates == []:
                reason = "none"
            elif candidates:
                from torrentlinker.indexer import Candidate
                from torrentlinker.review import candidate_key

                rejected = store.rejections(entry.item.path)
                if all(candidate_key(Candidate(**c)) in rejected for c in candidates):
                    reason = "rejected"
            checked = records.get(str(entry.item.path), {}).get("candidates", [])
            if any(c.get("match") in {"full", "partial"} for c in checked):
                continue
            if checked and all(c.get("match") == "none" for c in checked):
                reason = "rejected"
            yield entry, reason

    def state(self):
        rows = []
        for entry, reason in self.orphans():
            rows.append(
                {
                    "path": str(entry.item.path),
                    "name": entry.item.path.name,
                    "size": entry.item.size,
                    "reason": reason,
                    "category": default_category(entry.folder.kind),
                }
            )
        return {
            "sources": rows,
            "drafts": self.drafts(),
            "categories": [{"id": k, "name": category_name(k)} for k in PROFILES],
        }

    def drafts(self) -> list[dict]:
        """The Local Drafts, each answering a c411 request carrying where its proposal stands."""
        now = time.time()
        rows = []
        for record in self.setup.store.local_drafts():
            if record["form"].get("c411_request") and record["status"] == "sent":
                from torrentlinker.c411_requests import days_left

                proposal = dict(record["result"].get("proposal") or {"state": "draft"})
                if proposal["state"] == "waiting":
                    proposal["days"] = days_left(float(proposal.get("deadline") or 0), now)
                record = {**record, "result": {**record["result"], "proposal": proposal}}
            rows.append(record)
        return rows

    def c411_requests(self, body: dict, stop) -> dict:
        from torrentlinker.c411_requests import source_of

        requests = self.uploads.requests()
        if not requests.session.paired:
            return {"companion": False}
        sources = [
            source_of(entry, default_category(entry.folder.kind)) for entry, _ in self.orphans()
        ]
        return requests.state(
            sources, self.setup.store.local_drafts(), bool(body.get("refresh")), stop.is_set
        )

    def request(self, action: str, body: dict, stop=None, report=lambda _: None):
        stop = stop or threading.Event()
        if action in {
            "model-inspect",
            "model-render",
            "model-geometry",
            "seed-upload",
            "archive-preview",
            "archive-extract",
        }:
            from torrentlinker.upload_preparation import prepare_tool

            return prepare_tool(self.uploads, action, body, stop, report)
        if action == "refresh-options":
            from torrentlinker.options import category_options

            form = UploadForm.model_validate(body["form"])
            if form.category not in PROFILES or form.subcategory not in {
                sub.id for sub in PROFILES[form.category].subcategories
            }:
                raise ValueError("Choose an Upload subcategory first.")
            category_options(
                self.setup.store,
                self.setup.indexer().category_options,
                form.subcategory,
                refresh=True,
            )
            return self.uploads.prepare(body["path"], form, stop, stored=True)[1]
        if action == "asset-read":
            from torrentlinker.upload_assets import Assets

            record = self.setup.store.local_draft(body["id"])
            return {
                "src": Assets(self.setup.store.torrent_dir.parent).inline(
                    body["asset"], record["path"]
                )
            }
        if action == "presentation-preview":
            from torrentlinker.bbcode import bbcode_to_html

            return {"html": bbcode_to_html(UploadForm.model_validate(body["form"]).description)}
        if action == "image-preview":
            import base64

            from torrentlinker.torrent_details import fetch_image
            from torrentlinker.upload_assets import image_mime

            data = fetch_image(body["url"])
            mime = image_mime(data)
            if mime not in {"image/png", "image/jpeg", "image/gif", "image/webp"}:
                raise ValueError("Unsupported image format.")
            return {"src": f"data:{mime};base64," + base64.b64encode(data).decode()}
        if action == "state":
            return self.state()
        if action == "c411-requests":
            return self.c411_requests(body, stop)
        if action == "c411-ignore":
            self.uploads.requests().ignore(None if body.get("undo") else body.get("id"))
            return {"ok": True}
        if action == "c411-track":
            return self.uploads.requests().track(self.setup.store.local_drafts())
        if action == "c411-propose":
            if body.get("confirmed") is not True:
                raise ValueError("Confirm the proposal first.")
            record = self.setup.store.local_draft(body["id"])
            return self.uploads.requests().propose(record, body.get("revision", 0))
        if action == "c411-poster":
            import base64

            from torrentlinker.poster_cache import shared_poster_cache

            image = shared_poster_cache(self.setup.path.parent / "posters").fetch(
                str(body.get("url", ""))
            )
            if image is None:
                return {"src": None}
            kind = (
                "png" if image[:4] == b"\x89PNG" else "webp" if image[8:12] == b"WEBP" else "jpeg"
            )
            return {"src": f"data:image/{kind};base64," + base64.b64encode(image).decode()}
        if action == "browse":
            result = self.setup.browse(body.get("path", ""))
            files = []
            if result["path"]:
                for child in Path(result["path"]).iterdir():
                    if child.is_file():
                        try:
                            files.append(
                                str(self.setup.path_under_root(str(child), directory=False))
                            )
                        except ValueError:
                            continue
            return {**result, "files": sorted(files)[:1000]}
        if action == "remote":
            return self.setup.indexer().drafts()
        if action == "send":
            if body.get("reviewed_revision") != body.get("revision"):
                raise ValueError("Review the saved revision before sending.")
            return self.uploads.send(body["id"], body["revision"], stop, lambda _: None)
        if action == "remove":
            self.setup.store.remove_local_draft(body["id"], body["revision"])
            return {"ok": True}
        if action == "reset":
            from torrentlinker.upload_queue import reset_local

            return reset_local(self.setup.store, body["id"], body["revision"])
        form = UploadForm.model_validate(body.get("form", {}))
        path = body.get("path", "")
        if action == "save":
            return self.uploads.queue(path, form, stop, body.get("id", ""), body.get("revision", 0))
        if action == "prepare":
            return self.uploads.prepare(path, form, stop, stored=bool(body.get("id")))[1]
        if action == "existing":
            from torrentlinker.scan import scan_item
            from torrentlinker.upload import find_existing

            self.uploads.library.check_tree(Path(path), stop)
            item = scan_item(Path(path))
            profile = PROFILES.get(form.category or 0)
            if profile is None:
                raise ValueError("Choose an Upload Category first.")
            profile.inspect(item, self.setup.settings.matching.ignore)
            query = profile.existing_query(item, self.setup.settings.matching.ignore)
            indexer = self.setup.indexer()
            found = find_existing(indexer.search, query, profile.category, indexer.by_tmdb)
            return [{"title": c.title, "size": c.size, "link": c.details_url} for c in found]
        raise ValueError("Unknown Upload workspace action.")
