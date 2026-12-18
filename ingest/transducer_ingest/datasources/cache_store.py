from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from .demand_planner import PlannedPull


def _json(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), sort_keys=True, default=str)


@dataclass
class CacheWindowRecord:
    dataset_window_id: int
    dataset_id: str
    job_key: str
    active_ref: bool
    stale: bool
    retired_at: str | None


class DbCacheStore:
    def __init__(self, conn):
        self.conn = conn

    def record_planned_window(self, plan: PlannedPull, *, now: datetime | None = None) -> None:
        now = now or datetime.now(UTC)
        # stale_after: one refresh interval after window end; retire_after is policy-driven later.
        stale_after = None
        frame = getattr(plan, "frame", None) or getattr(plan, "aggregation_window", None) or {}
        window_spec = getattr(plan, "window_spec", None) or {}
        try:
            end = datetime.fromisoformat(plan.window["end"].replace("Z", "+00:00"))
            # heuristic: stale after 2x frame/cadence-ish; scheduler/GC policy can override.
            hours = int((frame or {}).get("size", 1)) if (frame or {}).get("unit") == "hour" else 24
            stale_after = end + timedelta(hours=max(1, hours) * 2)
        except Exception:
            stale_after = now + timedelta(hours=24)
        with self.conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO cache.dataset_window (
                    dataset_id, source_id, capability_id, window_start, window_end,
                    aggregation_method, frame, window_spec, job_key, active_ref, stale,
                    last_planned_at, stale_after, metadata, created_at, updated_at
                ) VALUES (%s,%s,%s,%s::timestamptz,%s::timestamptz,%s,%s::jsonb,%s::jsonb,%s,true,false,%s,%s,%s::jsonb,%s,%s)
                ON CONFLICT (dataset_id, job_key) DO UPDATE SET
                    active_ref=true,
                    stale=false,
                    retired_at=NULL,
                    last_planned_at=EXCLUDED.last_planned_at,
                    aggregation_method=EXCLUDED.aggregation_method,
                    frame=EXCLUDED.frame,
                    window_spec=EXCLUDED.window_spec,
                    stale_after=COALESCE(cache.dataset_window.stale_after, EXCLUDED.stale_after),
                    updated_at=EXCLUDED.updated_at
                """,
                (
                    plan.dataset_id,
                    plan.source_id,
                    plan.capability_id,
                    plan.window["start"],
                    plan.window["end"],
                    plan.aggregation_method,
                    _json(frame),
                    _json(window_spec),
                    plan.job_key,
                    now,
                    stale_after,
                    _json({
                        "reason": plan.reason,
                        "window_spec": window_spec,
                        "frame": frame,
                        "contributing_dataset_ids": list(getattr(plan, "contributing_dataset_ids", None) or []),
                    }),
                    now,
                    now,
                ),
            )

    def mark_refreshed(self, *, dataset_id: str, job_key: str, payload_sha256: str | None, source_file_id: int | None, rows_materialized: int | None, bytes_materialized: int | None, now: datetime | None = None) -> None:
        now = now or datetime.now(UTC)
        with self.conn.cursor() as cur:
            cur.execute(
                """
                UPDATE cache.dataset_window
                   SET active_ref=true,
                       stale=false,
                       retired_at=NULL,
                       last_refreshed_at=%s,
                       last_payload_sha256=COALESCE(%s, last_payload_sha256),
                       last_source_file_id=COALESCE(%s, last_source_file_id),
                       rows_materialized=COALESCE(%s, rows_materialized),
                       bytes_materialized=COALESCE(%s, bytes_materialized),
                       updated_at=%s
                 WHERE dataset_id=%s AND job_key=%s
                """,
                (now, payload_sha256, source_file_id, rows_materialized, bytes_materialized, now, dataset_id, job_key),
            )

    def mark_unreferenced_stale(self, *, active_dataset_ids: list[str], now: datetime | None = None) -> int:
        now = now or datetime.now(UTC)
        with self.conn.cursor() as cur:
            if active_dataset_ids:
                cur.execute(
                    """
                    UPDATE cache.dataset_window
                       SET active_ref=false,
                           stale=true,
                           updated_at=%s,
                           retire_after=COALESCE(retire_after, %s)
                     WHERE dataset_id <> ALL(%s)
                       AND retired_at IS NULL
                       AND (active_ref = true OR stale = false)
                    """,
                    (now, now + timedelta(days=7), active_dataset_ids),
                )
            else:
                cur.execute(
                    """
                    UPDATE cache.dataset_window
                       SET active_ref=false,
                           stale=true,
                           updated_at=%s,
                           retire_after=COALESCE(retire_after, %s)
                     WHERE retired_at IS NULL
                       AND (active_ref = true OR stale = false)
                    """,
                    (now, now + timedelta(days=7)),
                )
            return cur.rowcount

    def list_retirement_candidates(self, *, now: datetime | None = None, limit: int = 100) -> list[dict[str, Any]]:
        now = now or datetime.now(UTC)
        with self.conn.cursor() as cur:
            cur.execute(
                """
                SELECT dataset_window_id, dataset_id, job_key, replayable, rows_materialized, bytes_materialized, retire_after
                  FROM cache.dataset_window
                 WHERE retired_at IS NULL
                   AND stale = true
                   AND active_ref = false
                   AND retire_after IS NOT NULL
                   AND retire_after <= %s
                 ORDER BY retire_after ASC
                 LIMIT %s
                """,
                (now, limit),
            )
            rows = cur.fetchall()
        return [
            {
                "dataset_window_id": int(r[0]),
                "dataset_id": r[1],
                "job_key": r[2],
                "replayable": bool(r[3]),
                "rows_materialized": int(r[4] or 0),
                "bytes_materialized": int(r[5] or 0),
                "retire_after": r[6].isoformat() if r[6] else None,
            }
            for r in rows
        ]

    def retire_window_metadata(self, *, dataset_window_id: int, now: datetime | None = None) -> int:
        """Retire cache metadata/link rows only (never deletes observation source/result rows)."""
        now = now or datetime.now(UTC)
        with self.conn.cursor() as cur:
            cur.execute("DELETE FROM cache.dataset_window_payload WHERE dataset_window_id=%s", (dataset_window_id,))
            links_deleted = cur.rowcount
            cur.execute(
                """
                UPDATE cache.dataset_window
                   SET retired_at=%s, active_ref=false, stale=true, updated_at=%s
                 WHERE dataset_window_id=%s AND retired_at IS NULL
                """,
                (now, now, dataset_window_id),
            )
        return links_deleted
