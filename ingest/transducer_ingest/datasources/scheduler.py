from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from .config_store import DbConfigStore
from .credential_store import DatasourceCredentialStore
from .dataset_demand_store import DbDatasetDemandStore
from .cache_store import DbCacheStore
from .demand_planner import PlannedPull, make_bucket_identity, plan_reduced_source_pulls
from .runner import load_source as run_load_source
from .secrets import SecretResolver


def _json(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), sort_keys=True, default=str)


@dataclass
class SchedulerResult:
    planned: list[dict[str, Any]]
    executed: list[dict[str, Any]]
    skipped: list[dict[str, Any]]

    def to_dict(self) -> dict[str, Any]:
        return {"planned": self.planned, "executed": self.executed, "skipped": self.skipped}


def _record_run(
    conn,
    *,
    config_id: str,
    status: str,
    trigger_source: str,
    started_at: datetime,
    finished_at: datetime,
    result: dict[str, Any] | None,
    error: str | None,
    summary: dict[str, Any],
) -> None:
    duration_ms = int((finished_at - started_at).total_seconds() * 1000)
    fetch = (result or {}).get("fetch") or {}
    transform = (result or {}).get("transform") or {}
    load = (result or {}).get("load") or {}
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO ingest.datasource_run (
                config_id, status, trigger_source, started_at, finished_at, duration_ms,
                payload_sha256, rows_fetched, records_loaded, warnings_count, cursor_state, summary, error
            ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s::jsonb,%s)
            """,
            (
                config_id,
                status,
                trigger_source,
                started_at,
                finished_at,
                duration_ms,
                fetch.get("sha256"),
                transform.get("record_count"),
                load.get("created_results"),
                transform.get("warning_count"),
                _json(summary.get("cursor_state") or {}),
                _json(summary),
                error,
            ),
        )
        cur.execute(
            """
            INSERT INTO ingest.datasource_state (
                config_id, last_run_at, last_success_at, last_error_at, last_error,
                last_payload_sha256, last_rows_fetched, last_records_loaded, last_duration_ms, updated_at
            ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            ON CONFLICT (config_id) DO UPDATE SET
                last_run_at=EXCLUDED.last_run_at,
                last_success_at=COALESCE(EXCLUDED.last_success_at, ingest.datasource_state.last_success_at),
                last_error_at=EXCLUDED.last_error_at,
                last_error=EXCLUDED.last_error,
                last_payload_sha256=EXCLUDED.last_payload_sha256,
                last_rows_fetched=EXCLUDED.last_rows_fetched,
                last_records_loaded=EXCLUDED.last_records_loaded,
                last_duration_ms=EXCLUDED.last_duration_ms,
                updated_at=EXCLUDED.updated_at
            """,
            (
                config_id,
                finished_at,
                finished_at if status == "success" else None,
                finished_at if status != "success" else None,
                error,
                fetch.get("sha256"),
                transform.get("record_count"),
                load.get("created_results"),
                duration_ms,
                finished_at,
            ),
        )


def _existing_success_for_job(conn, *, config_id: str, job_key: str) -> bool:
    # Idempotency guard: if an identical planned job key already succeeded, skip re-pull.
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT 1
              FROM ingest.datasource_run
             WHERE config_id=%s AND status='success' AND (summary->>'job_key')=%s
             LIMIT 1
            """,
            (config_id, job_key),
        )
        return cur.fetchone() is not None


def _last_success_for_bucket(conn, *, config_id: str, bucket_identity: str) -> str | None:
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT MAX(finished_at)
              FROM ingest.datasource_run
             WHERE config_id=%s
               AND status='success'
               AND COALESCE(summary->>'bucket_identity', summary->>'job_key')=%s
            """,
            (config_id, bucket_identity),
        )
        row = cur.fetchone()
    if not row or row[0] is None:
        return None
    val = row[0]
    try:
        return val.isoformat()
    except Exception:
        return str(val)


def run_demand_scheduler_once(
    conn,
    *,
    now: datetime | None = None,
    dry_run: bool = False,
    allow_side_effects: bool = False,
    limit: int | None = None,
) -> SchedulerResult:
    """Plan and optionally execute datasource pulls from active dataset demand.

    No active demand => no pull. Demands are reduced per source/capability/aggregation/window bucket
    before execution (min refresh interval wins). Filters are downstream-only.
    Side-effecting capabilities are skipped unless explicitly allowed.
    """
    now = now or datetime.now(UTC)
    demands = DbDatasetDemandStore(conn).list()
    cfg_store = DbConfigStore(conn)
    resolver = SecretResolver(credential_store=DatasourceCredentialStore(conn))
    cache_store = DbCacheStore(conn)

    active_dataset_ids: list[str] = [d.dataset_id for d in demands if d.enabled]
    source_configs = {d.target_source_id: cfg_store.get(d.target_source_id) for d in demands}
    source_states = {sid: (cfg_store.get_status(sid) if cfg is not None else None) for sid, cfg in source_configs.items()}

    # Initial reduction uses source-level state for cheap window/due estimation.
    reduced_plans, skipped_plans = plan_reduced_source_pulls(
        demands,
        source_configs=source_configs,
        source_states=source_states,
        now=now,
        allow_side_effects=allow_side_effects,
    )

    # Refine due per reduced bucket using bucket-specific last success (not whole-source last success).
    # This prevents one bucket from starving another bucket for the same source and also prevents a
    # recent success in a different bucket from suppressing a never-pulled bucket.
    refined: list[PlannedPull] = []
    for plan in reduced_plans:
        if not plan.job_key:
            refined.append(plan)
            continue
        bucket_identity = make_bucket_identity(
            source_id=plan.source_id,
            capability_id=plan.capability_id,
            aggregation_method=plan.aggregation_method,
            frame=plan.frame,
            window_spec=plan.window_spec,
        )
        last = _last_success_for_bucket(conn, config_id=plan.source_id, bucket_identity=bucket_identity)
        from .demand_planner import is_due, window_for_spec, make_bucket_job_key
        refresh_hours = max(1, int(plan.refresh_interval_hours or 1))
        window = window_for_spec(now=now, **(plan.window_spec or {}))
        due = is_due(now=now, refresh_interval_hours=refresh_hours, last_success_at=last)
        job_key = make_bucket_job_key(
            source_id=plan.source_id,
            capability_id=plan.capability_id,
            window=window,
            aggregation_method=plan.aggregation_method,
            frame=plan.frame,
            window_spec=plan.window_spec,
        )
        plan = PlannedPull(
            job_key=job_key,
            dataset_id=plan.dataset_id,
            source_id=plan.source_id,
            capability_id=plan.capability_id,
            window=window,
            aggregation_method=plan.aggregation_method,
            frame=plan.frame,
            window_spec=plan.window_spec,
            due=due,
            reason="due" if due else "not_due",
            refresh_interval_hours=refresh_hours,
            bucket_key=job_key,
            contributing_dataset_ids=plan.contributing_dataset_ids,
        )
        setattr(plan, "_bucket_identity", bucket_identity)
        refined.append(plan)
    reduced_plans = refined

    planned: list[dict[str, Any]] = [p.to_dict() for p in reduced_plans]
    executed: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = [p.to_dict() for p in skipped_plans]

    # Mark stale/unreferenced windows before planning/execution bookkeeping.
    try:
        stale_marked = cache_store.mark_unreferenced_stale(active_dataset_ids=sorted(set(active_dataset_ids)), now=now)
    except Exception:
        stale_marked = 0

    due_plans: list[tuple[PlannedPull, Any]] = []
    for plan in reduced_plans:
        if not plan.due or not plan.job_key:
            skipped.append(plan.to_dict())
            continue
        cfg = source_configs.get(plan.source_id)
        # Record planned window per contributing dataset (provenance linkage) while executing once per bucket.
        for ds_id in (plan.contributing_dataset_ids or [plan.dataset_id]):
            if not ds_id:
                continue
            per_ds_plan = PlannedPull(
                job_key=plan.job_key,
                dataset_id=ds_id,
                source_id=plan.source_id,
                capability_id=plan.capability_id,
                window=plan.window,
                aggregation_method=plan.aggregation_method,
                frame=plan.frame,
                window_spec=plan.window_spec,
                due=plan.due,
                reason=plan.reason,
                refresh_interval_hours=plan.refresh_interval_hours,
                bucket_key=plan.bucket_key,
                contributing_dataset_ids=plan.contributing_dataset_ids,
            )
            try:
                cache_store.record_planned_window(per_ds_plan, now=now)
            except Exception:
                pass
        due_plans.append((plan, cfg))

    # One job per source per tick (simple per-source rate limit). Distinct required buckets
    # that are deferred remain due and will be picked up on subsequent ticks (no starvation).
    seen_sources: set[str] = set()
    for plan, cfg in due_plans:
        if limit is not None and len(executed) >= limit:
            skipped.append({**plan.to_dict(), "reason": "limit_reached"})
            continue
        if plan.source_id in seen_sources:
            skipped.append({**plan.to_dict(), "reason": "source_rate_limited"})
            continue
        seen_sources.add(plan.source_id)

        if _existing_success_for_job(conn, config_id=plan.source_id, job_key=plan.job_key):
            skipped.append({**plan.to_dict(), "reason": "already_satisfied"})
            continue

        if dry_run:
            executed.append({**plan.to_dict(), "status": "planned"})
            continue

        started = datetime.now(UTC)
        summary: dict[str, Any] = {
            "mode": "demand_scheduler",
            "job_key": plan.job_key,
            "bucket_key": plan.bucket_key,
            "bucket_identity": getattr(plan, "_bucket_identity", plan.bucket_key),
            "dataset_id": plan.dataset_id,
            "dataset_ids": list(plan.contributing_dataset_ids or []),
            "contributing_dataset_count": len(plan.contributing_dataset_ids or []),
            "capability_id": plan.capability_id,
            "aggregation_method": plan.aggregation_method,
            "frame": plan.frame,
            "aggregation_window": plan.frame,  # compat
            "window_spec": plan.window_spec,
            "refresh_interval_hours": plan.refresh_interval_hours,
            "window": plan.window,
        }
        try:
            runtime = {
                "window": dict(plan.window),
                "cursor": {"last_observed_at": plan.window.get("start"), "start": plan.window.get("start"), "end": plan.window.get("end")},
                "demand": {
                    "dataset_ids": list(plan.contributing_dataset_ids or []),
                    "capability_id": plan.capability_id,
                    "aggregation_method": plan.aggregation_method,
                    "frame": plan.frame,
                    "aggregation_window": plan.frame,  # compat
                    "window_spec": plan.window_spec,
                },
            }
            result = run_load_source(
                cfg_store.resolve_source_dict(cfg),
                conn=conn,
                runtime=runtime,
                save_artifact=True,
                artifacts_dir=None,
                resolver=resolver,
            )
            finished = datetime.now(UTC)
            _record_run(
                conn,
                config_id=plan.source_id,
                status="success",
                trigger_source="scheduler",
                started_at=started,
                finished_at=finished,
                result=result,
                error=None,
                summary={**summary, "fetch": result.get("fetch"), "transform": result.get("transform"), "load": result.get("load")},
            )
            try:
                load = result.get("load") or {}
                for ds_id in (plan.contributing_dataset_ids or [plan.dataset_id]):
                    if not ds_id:
                        continue
                    cache_store.mark_refreshed(
                        dataset_id=ds_id,
                        job_key=plan.job_key,
                        payload_sha256=(result.get("fetch") or {}).get("sha256"),
                        source_file_id=load.get("source_file_id"),
                        rows_materialized=load.get("created_results"),
                        bytes_materialized=(result.get("fetch") or {}).get("byte_size"),
                        now=finished,
                    )
            except Exception:
                pass
            conn.commit()
            executed.append({**plan.to_dict(), "status": "success", "load": result.get("load"), "fetch": result.get("fetch")})
        except Exception as exc:
            finished = datetime.now(UTC)
            err = str(exc)
            try:
                conn.rollback()
            except Exception:
                pass
            try:
                _record_run(
                    conn,
                    config_id=plan.source_id,
                    status="failed",
                    trigger_source="scheduler",
                    started_at=started,
                    finished_at=finished,
                    result=None,
                    error=err[:4000],
                    summary=summary,
                )
                conn.commit()
            except Exception:
                try:
                    conn.rollback()
                except Exception:
                    pass
            executed.append({**plan.to_dict(), "status": "failed", "error": err[:500]})

    if stale_marked:
        skipped.append({"reason": "stale_marked", "count": stale_marked})
    return SchedulerResult(planned=planned, executed=executed, skipped=skipped)
