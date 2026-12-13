"""Projected daily C411 gain for a client's pending queue and Plan."""

from urllib.parse import urlsplit

from torrentlinker.download_queue import entries
from torrentlinker.zen import ZenTorrent, estimate


def projected_gain(settings, store, seeding, plan):
    pending = {}
    seeded = (
        {r.torrent.hash.lower() for r in seeding.rows if r.zen is not None} if seeding else set()
    )
    has_queue = False
    for entry in entries(store):
        c = entry.candidate
        key = (c.infohash or entry.key).lower()
        if (
            entry.status != "queued"
            or urlsplit(entry.indexer_url).hostname != "c411.org"
            or c.tracker not in ("", "c411")
            or key in seeded
        ):
            continue
        has_queue = True
        pending[key] = ZenTorrent(
            c.size, c.seeders + 1, category=c.categories[-1] if c.categories else None
        )
    has_plan = bool(plan and plan.items)
    if not has_queue:
        return {"kind": "plan", "gain": plan.zen_added} if has_plan else None
    if has_plan:
        for item in plan.items:
            key = item.candidate.infohash.lower()
            if key not in seeded:
                pending[key] = item.candidate.as_zen()
    base = seeding.active if seeding else []
    gain = (
        estimate(settings.zen, [*base, *pending.values()]).total
        - estimate(settings.zen, base).total
    )
    return {"kind": "both" if has_plan else "queue", "gain": gain}
