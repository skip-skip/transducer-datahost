from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from .cache_store import DbCacheStore


def _json(v: Any) -> str:
    return json.dumps(v, separators=(",", ":"), sort_keys=True, default=str)


def run_cache_gc_once(conn, *, now: datetime | None = None, dry_run: bool = False, limit: int = 100) -> dict[str, Any]:
    """Retire stale/unreferenced materialization windows.

    Safety: only deletes cache metadata/link rows (`cache.*`). Never deletes observation result rows.
    """
    now = now or datetime.now(UTC)
    store = DbCacheStore(conn)
    # mark stale for windows with no active dataset refs (all datasets currently active set unknown here -> caller should pass; handled in scheduler)
    candidates = store.list_retirement_candidates(now=now, limit=limit)
    retired = 0
    links_deleted = 0
    bytes_reclaimed = 0
    details = []
    for c in candidates:
        if not c.get("replayable", True):
            details.append({**c, "action": "skipped_non_replayable"})
            continue
        if dry_run:
            details.append({**c, "action": "would_retire"})
            continue
        deleted = store.retire_window_metadata(dataset_window_id=c["dataset_window_id"], now=now)
        retired += 1
        links_deleted += deleted
        bytes_reclaimed += int(c.get("bytes_materialized") or 0)
        details.append({**c, "action": "retired", "links_deleted": deleted})

    # audit row (best-effort)
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO cache.gc_run (started_at, finished_at, status, dry_run, stale_marked, windows_retired, links_deleted, bytes_reclaimed, summary)
                VALUES (%s,%s,'success',%s,%s,%s,%s,%s,%s::jsonb)
                """,
                (now, datetime.now(UTC), dry_run, 0, retired, links_deleted, bytes_reclaimed, _json({"candidates": len(candidates), "details": details[:50]})),
            )
        conn.commit()
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass

    return {
        "dry_run": dry_run,
        "candidates": len(candidates),
        "windows_retired": retired,
        "links_deleted": links_deleted,
        "bytes_reclaimed": bytes_reclaimed,
        "details": details,
    }
