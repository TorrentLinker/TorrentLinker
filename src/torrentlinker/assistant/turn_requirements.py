"""Honour explicit instructions for this turn and verify claims against its tool receipts."""

import json
import re
from urllib.parse import urlsplit


def writing_only(request: str) -> bool:
    # Instructions precede the supplied source material. Text quoted inside a dossier
    # or a code block does not select the mode for the conversation.
    instruction = re.split(
        r"(?:^|\n)(?:dossier|source|excerpt)\s*:|\x60\x60\x60", request, maxsplit=1, flags=re.I
    )[0]
    return bool(
        re.search(
            r"\b(?:no tools?\b|(?:do not|don't|never) (?:call|use) (?:any )?tools?\b|"
            r"sans (?:aucun )?(?:appel d['’])?outils?\b|"
            r"aucun(?:e action ni)? (?:appel d['’])?outils?\b)",
            instruction,
            re.I,
        )
    )


def direct_client_action(request: str):
    """Recognise a refresh followed by an explicit, single-torrent client instruction."""
    match = re.fullmatch(
        r"(?:actualise[rz]?|refresh)\s+([\w-]+)\s*,?\s+(?:puis|then|and then)\s+"
        r"(mets en pause|mettez en pause|pause|reprends|relance|resume)\s+"
        r"([a-f0-9]{40}|[a-f0-9]{64})"
        r"[.!]?(?:\s+(?:vérifie[rz]?|verify|check)\b[^.!?]*[.!?]?)?",
        request.strip(),
        re.I,
    )
    if match:
        client, verb, hash_value = match.groups()
        return client, "pause" if "pause" in verb.lower() else "resume", hash_value.lower()
    return None


def ranked_torrent_limits(request: str) -> dict:
    """An explicit numeric size ranking in the owner's request, before any tool output."""
    matches = {
        (
            int(m[1]),
            "smallest_size" if m[2] in {"smallest", "petits", "petites"} else "largest_size",
        )
        for m in re.finditer(
            r"\b(\d{1,5})\s+(?:(?:torrents?\s+)?(?:les?\s+)?plus\s+)?"
            r"(largest|biggest|smallest|gros|grands|grandes|petits|petites)\b",
            request.casefold(),
        )
    }
    if len(matches) != 1:
        return {}
    count, ranking = matches.pop()
    limits = {"count": count, "ranking": ranking}
    if re.search(r"\b(?:per.client|par client|on each client)\b", request, re.I):
        limits["count_scope"] = "per_client"
    elif re.search(
        r"\b(?:in total|au total|count_scope=global|across (?:both|all) clients)\b", request, re.I
    ):
        limits["count_scope"] = "global"
    return limits


def validate_bulk_selection(tool, args, limits, events):
    """Check the actual selection receipt before a model can operate on its members."""
    if tool == "select_torrents" and (limits or len(args.get("client_ids") or []) > 1):
        criteria = args.get("criteria")
        if isinstance(criteria, str):
            criteria = json.loads(criteria)
            args["criteria"] = criteria
        if not isinstance(criteria, dict) or not {"count", "ranking"} <= criteria.keys():
            raise ValueError(
                "Supply criteria.count and criteria.ranking explicitly in select_torrents."
                + (f" This request requires {limits}." if limits else "")
            )
        actual = {**criteria, "count_scope": args.get("count_scope", "global")}
        if any(actual.get(k) != v for k, v in limits.items()):
            raise ValueError(f"The requested selection requires {limits}.")
    if not limits:
        return
    if tool == "propose_action" and operation_of(args).get("kind") == "manage":
        raise ValueError("Use manage_selection with the verified ranked selection.")
    if tool != "manage_selection":
        return
    valid = set()
    for event in events:
        job = (event.get("result") or {}).get("job") or {}
        if job.get("status") != "completed":
            continue
        result = job.get("result") or {}
        actual = {**(result.get("criteria") or {}), "count_scope": result.get("count_scope")}
        if any(actual.get(k) != v for k, v in limits.items()):
            continue
        if event["tool"] == "select_torrents" and result.get("ranking_complete", True):
            valid.add(job["id"])
        elif event["tool"] == "refine_selection" and result.get("parent_selection_id") in valid:
            valid.discard(result["parent_selection_id"])
            valid.add(job["id"])
    if args.get("selection_id") not in valid:
        raise ValueError("Use the completed ranked selection or its verified refinement.")


def operation_of(arguments):
    operation = arguments.get("operation")
    if isinstance(operation, str):
        try:
            operation = json.loads(operation)
        except ValueError:
            return {}
    return operation if isinstance(operation, dict) else {}


def completed_control(arguments, events):
    """Reuse the last completed client control when the model repeats it in one turn."""
    operation = operation_of(arguments)
    if operation.get("kind") != "manage" or operation.get("action") not in {"pause", "resume"}:
        return None
    for event in reversed(events):
        if event.get("tool") != "propose_action" or event.get("status") != "finished":
            continue
        previous = operation_of(event["arguments"])
        if (
            previous.get("client_id") != operation.get("client_id")
            or previous.get("kind") == "refresh"
        ):
            continue
        result = event.get("result") or {}
        if previous == operation and (result.get("job") or {}).get("status") == "completed":
            return result
        break
    return None


def validate_direct_action(target, arguments, events):
    client, action, hash_value = target
    operation = operation_of(arguments)
    if operation.get("client_id") != client:
        raise ValueError(f"The requested client is {client}.")
    if operation.get("kind") == "refresh":
        return
    if not any(
        e["tool"] == "propose_action"
        and operation_of(e["arguments"]).get("kind") == "refresh"
        and e.get("result", {}).get("job", {}).get("status") == "completed"
        for e in events
    ):
        raise ValueError(f"Refresh {client} before submitting the requested {action}.")
    if (operation.get("kind"), operation.get("action"), operation.get("hashes")) != (
        "manage",
        action,
        [hash_value],
    ):
        raise ValueError(f"The requested operation is manage/{action} on {hash_value} only.")


def requested_receipt(request: str) -> str:
    """Only direct requests. Never turn discussion, negation or quoted examples into actions."""
    action = request.strip().casefold()
    if re.match(
        r"^(?:(?:sur|on) [\w-]+,? )?(?:recherche[rz]?|search)\s+[^!?\n]+?"
        r"\s+(?:puis|then|and then)\s+(?:construis|construisez|crée[rz]?|build|create)"
        r"\s+(?:(?:un|le|a|the) )?plan\b",
        action,
    ):
        return "search_then_plan"
    if direct_client_action(request):
        return "manage_after_refresh"
    if (
        re.match(r"(?:mets|mettez|pause|set|put|règle|réglez)\b", action)
        and re.search(r"\b(?:lecteur|player)\b", action)
        and re.search(r"\b(?:pause|volume)\b", action)
    ):
        return "control_media_player"
    if re.match(r"(?:actualise[rz]?|rafraîchi[rs]|refresh)\b", action) and re.search(
        r"\btorrents?\b", action
    ):
        return "refresh"
    first_clause = re.split(r"[.;!?\n]|,|\b(?:sans|without|ne|do not|don't)\b", action, maxsplit=1)[
        0
    ]
    if re.match(r"(?:mets|mettez|ajoute[rz]?|enqueue|queue|add|put)\b", first_clause):
        if re.search(r"\b(?:liste?|list)\b", first_clause) and re.search(
            r"\b(?:en file|à la file|(?:to|in|into) (?:my |the )?queue|enqueue|queue)\b",
            first_clause,
        ):
            return "enqueue_selection"
    return ""


def has_receipt(required, events):
    if required == "search_then_plan":
        jobs = [e.get("result", {}).get("job", {}) for e in events]
        return {"search", "plan"} <= {
            j.get("kind") for j in jobs if j.get("status") in {"completed", "failed", "cancelled"}
        }
    for event in events:
        result = event.get("result") or {}
        if required == "manage_after_refresh":
            if (
                event["tool"] != "propose_action"
                or operation_of(event["arguments"]).get("kind") != "manage"
            ):
                continue
            if result.get("job_id") or result.get("requires_owner_approval"):
                return True
            continue
        if required == "refresh":
            if event["tool"] != "propose_action":
                continue
            operation = event["arguments"].get("operation")
            if isinstance(operation, str):
                try:
                    operation = json.loads(operation)
                except ValueError:
                    continue
            if not isinstance(operation, dict) or operation.get("kind") != "refresh":
                continue
        elif event["tool"] != required:
            continue
        if required == "control_media_player" and result.get("queued"):
            return True
        if result.get("job_id") or result.get("requires_owner_approval") or result.get("error"):
            return True
    return False


def cite_read_sections(text, events):
    urls = []
    for event in events:
        if event["tool"] != "read_documentation":
            continue
        result = event.get("result") or {}
        url = result.get("reference_url") or ""
        link = urlsplit(url)
        if (
            re.fullmatch(r"/documentation/guide/[a-z]{2}/[\w./-]+\.md", link.path)
            and not (link.scheme or link.netloc or link.query or ".." in link.path.split("/"))
            and re.fullmatch(r"[\w-]*", link.fragment)
            and url not in urls
            and url not in text
        ):
            urls.append(url)
    return text + "".join(f"\n\n[{url.split('/')[-1].split('.md')[0]}]({url})" for url in urls)
