"""Catalogue fields for the approver's release comparison."""

from urllib.parse import urlencode

from torrentlinker.zen import ZenTorrent, note, torrent_zen


def catalogue_card(card, client):
    result = {
        k: card.get(k)
        for k in ("id", "title", "year", "genre", "description", "duration", "age_rating")
    }
    result["artwork_url"] = (
        f"/api/requests/artwork/{card['id']}?{urlencode({'client_id': client})}"
        if card.get("artwork_url")
        else ""
    )
    return result


def compare_release(release, profile):
    result = {
        key: release.get(key) for key in ("hash", "name", "size", "seeders", "score", "category")
    }
    for key in ("color", "kind", "covers", "covered_request_ids", "published_at"):
        if key in release:
            result[key] = release[key]
    result.update(
        tracker=release.get("tracker") or "c411",
        torrent_note=None,
        estimated_zen_per_day=None,
        zen_assumptions=None,
    )
    if result["tracker"] != "c411":
        return result
    result["zen_assumptions"] = {
        "class": profile.zen_class.value,
        "seed_hours": profile.seed_hours,
        "seed_days": 0,
        "additional_seeders": 1,
        "tree_bonus": profile.tree_bonus,
        "badge_bonus": profile.badge_bonus,
        "standalone": True,
    }
    if (result["size"] or 0) > 0 and result["seeders"] is not None and result["seeders"] >= 0:
        prospective = ZenTorrent(result["size"], result["seeders"] + 1, 0, result["category"])
        result["torrent_note"] = note(profile.zen_class, prospective)
        if profile.zen_class.paid_on_seeding:
            result["estimated_zen_per_day"] = torrent_zen(profile, prospective)
    return result


def reservations(rows):
    reserved = {}
    for row in rows:
        if row["state"] != "pending":
            continue
        selected = row.get("infohash") or row.get("preselected")
        release = next((r for r in row["releases"] if r["hash"] == selected), None)
        if release:
            reservation = reserved.setdefault(
                selected,
                {
                    "hash": selected,
                    "size": release["size"],
                    "tracker": release["tracker"],
                    "request_ids": [],
                },
            )
            reservation["request_ids"].append(row["id"])
    return list(reserved.values())
