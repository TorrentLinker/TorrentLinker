"""Deterministic selection of a refreshed Torrent Client snapshot."""

from __future__ import annotations

import math
import time
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from torrentlinker.reseed import VERIFYING
from torrentlinker.torrent_management import tracker_group


class SelectionCriteria(BaseModel):
    model_config = ConfigDict(extra="forbid")
    category: str = Field(default="Ebook", max_length=200)
    tracker: str = Field(default="", max_length=253)
    status: Literal["seeding", "paused", "downloading", "any"] = "seeding"
    ranking: Literal[
        "lowest_note_largest_size",
        "highest_note",
        "largest_size",
        "smallest_size",
        "lowest_zen_per_gib",
        "highest_zen_per_gib",
        "longest_seeding",
        "most_uploaded",
        "least_uploaded",
        "longest_inactive",
    ] = "lowest_note_largest_size"
    count: int = Field(default=1000, ge=1, le=10_000)
    query: str = Field(default="", max_length=500)
    min_size_bytes: int = Field(default=0, ge=0)
    max_size_bytes: int | None = Field(default=None, ge=0)

    min_seed_days: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    max_seed_days: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    min_uploaded_bytes: int | None = Field(default=None, ge=0)
    inactive_days: float | None = Field(default=None, ge=0, allow_inf_nan=False)

    @model_validator(mode="after")
    def valid_size_range(self):
        if self.max_size_bytes is not None and self.min_size_bytes > self.max_size_bytes:
            raise ValueError("Minimum size must not exceed maximum size.")
        if (
            self.min_seed_days is not None
            and self.max_seed_days is not None
            and self.min_seed_days > self.max_seed_days
        ):
            raise ValueError("Minimum seed days must not exceed maximum seed days.")
        # Client-counter queries span the client unless the caller narrows their scope.
        if (
            self.min_seed_days is not None
            or self.max_seed_days is not None
            or self.min_uploaded_bytes is not None
            or self.inactive_days is not None
            or self.ranking in CLIENT_RANKINGS
        ):
            if "category" not in self.model_fields_set:
                self.category = ""
            if "ranking" not in self.model_fields_set:
                self.ranking = "largest_size"
        return self

    @field_validator("tracker")
    @classmethod
    def tracker_host(cls, value: str) -> str:
        value = value.strip().lower().rstrip(".")
        if value and (any(c in value for c in "/:@?# ") or "." not in value):
            raise ValueError("Use a tracker hostname, not a private announce URL.")
        return tracker_group(value)


CLIENT_RANKINGS = {
    "longest_seeding": ("seed_days", -1),
    "most_uploaded": ("uploaded", -1),
    "least_uploaded": ("uploaded", 1),
    "longest_inactive": ("last_activity_at", 1),
}

RANKINGS = {
    "longest_seeding": "Client seeding time descending, hash ascending",
    "most_uploaded": "Client uploaded bytes descending, hash ascending",
    "least_uploaded": "Client uploaded bytes ascending, hash ascending",
    "longest_inactive": "Client last activity ascending, hash ascending",
    "lowest_note_largest_size": "Note ascending, size descending, hash ascending",
    "largest_size": "Size descending, hash ascending",
    "smallest_size": "Size ascending, hash ascending",
    "highest_note": "Note descending, size descending, hash ascending",
    "lowest_zen_per_gib": "Estimated Zen/day per GiB ascending, size descending, hash ascending",
    "highest_zen_per_gib": "Estimated Zen/day per GiB descending, size descending, hash ascending",
}


def eligible_totals(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Summarise all eligible torrent instances, before applying the selection cap."""
    categories: dict[str, dict[str, int]] = {}
    bands = {
        name: {"count": 0, "bytes": 0}
        for name in ("under_7", "7_to_30", "30_to_90", "over_90", "unknown")
    }
    uploaded = unknown = 0
    for row in rows:
        # Multiple labels can share a parent. Count each instance once per category.
        paths = {
            " / ".join(path[:n]) for path in row["categories"] for n in range(1, len(path) + 1)
        }
        for path in paths or {"uncategorized"}:
            group = categories.setdefault(path, {"count": 0, "bytes": 0})
            group["count"] += 1
            group["bytes"] += row["size"]
        days = row.get("seed_days")
        band = (
            "unknown"
            if days is None
            else "under_7"
            if days < 7
            else "7_to_30"
            if days < 30
            else "30_to_90"
            if days <= 90
            else "over_90"
        )
        bands[band]["count"] += 1
        bands[band]["bytes"] += row["size"]
        if row.get("uploaded") is None:
            unknown += 1
        else:
            uploaded += row["uploaded"]
    return {
        "by_category": categories,
        "by_seed_age": bands,
        "uploaded_bytes": uploaded,
        "unknown_uploaded_count": unknown,
    }


def merge_eligible_totals(parts: list[dict[str, Any]]) -> dict[str, Any]:
    result = eligible_totals([])
    for part in parts:
        for key in ("by_category", "by_seed_age"):
            for name, values in part[key].items():
                group = result[key].setdefault(name, {"count": 0, "bytes": 0})
                group["count"] += values["count"]
                group["bytes"] += values["bytes"]
        result["uploaded_bytes"] += part["uploaded_bytes"]
        result["unknown_uploaded_count"] += part["unknown_uploaded_count"]
    return result


def select_rows(rows: list[dict[str, Any]], criteria: SelectionCriteria) -> dict[str, Any]:
    """Select over all rows, never a display page; unknown metrics never become zero."""
    category = criteria.category.strip().casefold()
    now = time.time()
    eligible = []
    client_metric = CLIENT_RANKINGS.get(criteria.ranking)
    cutoff = now - criteria.inactive_days * 86_400 if criteria.inactive_days is not None else None
    excluded = {"filters": 0, "verifying": 0, "unknown_metric": 0, "provisional": 0}
    seen = set()
    for row in rows:
        identity = (row.get("client_id", "default"), row["hash"])
        if identity in seen:
            continue
        seen.add(identity)
        paths = [" / ".join(path).casefold() for path in row["categories"]]
        if (
            (criteria.status != "any" and row["status"] != criteria.status)
            or (criteria.query.strip().casefold() not in row.get("name", "").casefold())
            or (
                criteria.min_seed_days is not None
                and (row.get("seed_days") is None or row["seed_days"] < criteria.min_seed_days)
            )
            or (
                criteria.max_seed_days is not None
                and (row.get("seed_days") is None or row["seed_days"] > criteria.max_seed_days)
            )
            or (
                criteria.min_uploaded_bytes is not None
                and (row.get("uploaded") is None or row["uploaded"] < criteria.min_uploaded_bytes)
            )
            or (
                cutoff is not None
                and (row.get("last_activity_at") is None or row["last_activity_at"] > cutoff)
            )
            or row["size"] < criteria.min_size_bytes
            or (criteria.max_size_bytes is not None and row["size"] > criteria.max_size_bytes)
            or (
                category and not any(p == category or p.startswith(category + " / ") for p in paths)
            )
            or (
                criteria.tracker
                and criteria.tracker not in {tracker_group(h) for h in row["trackers"]}
            )
        ):
            excluded["filters"] += 1
            continue
        if VERIFYING in row["tags"] or row["status"] == "checking":
            excluded["verifying"] += 1
            continue
        if criteria.ranking == "smallest_size" and row["size"] <= 0:
            excluded["unknown_metric"] += 1
            continue
        metric = (
            "note" if criteria.ranking in {"lowest_note_largest_size", "highest_note"} else "zen"
        )
        if client_metric and row.get(client_metric[0]) is None:
            excluded["unknown_metric"] += 1
            continue
        if not client_metric and criteria.ranking not in {"largest_size", "smallest_size"}:
            value = row[metric]
            if (
                value is None
                or not math.isfinite(value)
                or row["size"] <= 0
                or not row["ranking_metrics_known"]
            ):
                excluded["unknown_metric"] += 1
                continue
            if row["provisional"]:
                excluded["provisional"] += 1
                continue
        eligible.append(row)

    def order(row):
        if client_metric:
            field, direction = client_metric
            return direction * row[field], row["hash"], row.get("client_id", "")
        if criteria.ranking == "lowest_note_largest_size":
            return row["note"], -row["size"], row["hash"], row.get("client_id", "")
        if criteria.ranking == "highest_note":
            return -row["note"], -row["size"], row["hash"], row.get("client_id", "")
        if criteria.ranking in {"lowest_zen_per_gib", "highest_zen_per_gib"}:
            direction = -1 if criteria.ranking == "highest_zen_per_gib" else 1
            return (
                direction * row["zen"] / (row["size"] / 1024**3),
                -row["size"],
                row["hash"],
                row.get("client_id", ""),
            )
        if criteria.ranking == "smallest_size":
            return row["size"], row["hash"], row.get("client_id", "")
        return -row["size"], row["hash"], row.get("client_id", "")

    chosen = sorted(eligible, key=order)[: criteria.count]
    known_zen = [row["zen"] for row in chosen if row["zen"] is not None]
    return {
        "criteria": criteria.model_dump(),
        "ranking": RANKINGS[criteria.ranking],
        "snapshot_at": now,
        "eligible_totals": eligible_totals(eligible),
        "requested_count": criteria.count,
        "scanned_count": len(seen),
        "eligible_count": len(eligible),
        "selected_count": len(chosen),
        "shortfall": max(0, criteria.count - len(chosen)),
        "excluded": excluded,
        "total_size_bytes": sum(row["size"] for row in chosen),
        "estimated_zen_per_day": sum(known_zen),
        "unknown_zen_count": len(chosen) - len(known_zen),
        "estimates_are_provisional": True,
        "space_note": (
            "Pausing keeps files and frees no disk space. Sizes may include shared files."
        ),
        "rows": chosen,
    }
