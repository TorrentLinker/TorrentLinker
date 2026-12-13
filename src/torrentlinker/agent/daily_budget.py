"""Daily torrent and Usenet reservations share one byte and count limit per grant."""

from __future__ import annotations

from torrentlinker.agent.access import Access, Grant


def insert_reservation(
    access: Access, insert: str, actor: str, day: str, grant: Grant, size: int, count: int, **fields
) -> int:
    """Check both ledgers in the INSERT that obtains the SQLite writer lock."""
    cursor = access.db.execute(
        insert + " WHERE (SELECT COALESCE(SUM(bytes),0) FROM reservations WHERE grant_id=:actor"
        " AND day=:day) + (SELECT COALESCE(SUM(bytes),0) FROM usenet_sends WHERE"
        " grant_id=:actor AND day=:day) + :size <= :bytes"
        " AND (SELECT COALESCE(SUM(torrents),0) FROM reservations WHERE grant_id=:actor"
        " AND day=:day) + (SELECT COUNT(*) FROM usenet_sends WHERE grant_id=:actor"
        " AND day=:day) + :count <= :limit",
        {
            **fields,
            "actor": actor,
            "day": day,
            "size": size,
            "count": count,
            "bytes": grant.daily_bytes,
            "limit": grant.daily_torrents,
        },
    )
    if not cursor.rowcount:
        raise ValueError("This operation exceeds the connection's daily download budget.")
    assert cursor.lastrowid is not None
    return cursor.lastrowid
