"""Unit tests for worker classification paths that do not need PostgreSQL."""

from __future__ import annotations

from contextlib import nullcontext
from types import SimpleNamespace

from transducer_ingest.service import jobs
from transducer_ingest.service.worker import Worker


class _Connection:
    def __init__(self) -> None:
        self.committed = False

    def commit(self) -> None:
        self.committed = True


class _Database:
    def __init__(self) -> None:
        self.connection = _Connection()

    def connect(self):  # type: ignore[no-untyped-def]
        return nullcontext(self.connection)


class _Spool:
    def find_path(self, state: str, sha256: str) -> None:
        return None


def test_missing_file_without_a_spool_copy_fails_terminally(monkeypatch) -> None:
    database = _Database()
    calls: list[dict[str, object]] = []

    def fake_fail_job(conn, job_id, *, error, retry):  # type: ignore[no-untyped-def]
        calls.append({"job_id": job_id, "error": error, "retry": retry})

    monkeypatch.setattr(jobs, "fail_job", fake_fail_job)

    worker = object.__new__(Worker)
    worker.settings = SimpleNamespace(database=database)
    worker.spool = _Spool()
    worker.worker_id = "test-worker"

    worker._handle_missing_file(42, "a" * 64)

    assert calls == [
        {
            "job_id": 42,
            "error": "file missing from queued spool",
            "retry": False,
        }
    ]
    assert database.connection.committed is True
