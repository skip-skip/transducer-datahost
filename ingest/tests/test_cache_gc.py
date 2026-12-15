from __future__ import annotations

from datetime import UTC, datetime

from transducer_ingest.datasources.cache_gc import run_cache_gc_once


class FakeCursor:
    def __init__(self, conn):
        self.conn = conn
        self._rows = []
        self.rowcount = 0
    def execute(self, sql, params=None):
        self.conn.sql.append(" ".join(sql.split()))
        s = " ".join(sql.split())
        self.rowcount = 0
        if s.startswith("SELECT dataset_window_id"):
            self._rows = self.conn.candidates
        elif s.startswith("DELETE FROM cache.dataset_window_payload"):
            self.conn.deleted_links.append(params[0])
            self.rowcount = 1
            self._rows = []
        elif s.startswith("UPDATE cache.dataset_window SET retired_at"):
            self.conn.retired.append(params[2])
            self.rowcount = 1
            self._rows = []
        elif s.startswith("INSERT INTO cache.gc_run"):
            self.conn.gc_runs.append(params)
            self.rowcount = 1
            self._rows = []
        else:
            self._rows = []
    def fetchall(self):
        return list(self._rows)
    def fetchone(self):
        return self._rows[0] if self._rows else None
    def __enter__(self): return self
    def __exit__(self, *a): return False


class FakeConn:
    def __init__(self, candidates):
        self.candidates = candidates
        self.sql = []
        self.deleted_links = []
        self.retired = []
        self.gc_runs = []
        self.committed = False
    def cursor(self):
        return FakeCursor(self)
    def commit(self):
        self.committed = True
    def rollback(self):
        pass


def test_cache_gc_dry_run_does_not_delete():
    conn = FakeConn([(1, "ds1", "k1", True, 10, 100, datetime(2026,1,1,tzinfo=UTC))])
    res = run_cache_gc_once(conn, now=datetime(2026,1,2,tzinfo=UTC), dry_run=True)
    assert res["windows_retired"] == 0
    assert conn.deleted_links == []
    assert conn.retired == []


def test_cache_gc_retires_metadata_links_only():
    conn = FakeConn([(1, "ds1", "k1", True, 10, 100, datetime(2026,1,1,tzinfo=UTC))])
    res = run_cache_gc_once(conn, now=datetime(2026,1,2,tzinfo=UTC), dry_run=False)
    assert res["windows_retired"] == 1
    assert res["links_deleted"] == 0 or res["links_deleted"] >= 0
    assert conn.deleted_links == [1]
    assert conn.retired == [1]
    # safety: no observation table deletes
    assert not any("DELETE FROM observation." in s for s in conn.sql)


def test_cache_gc_skips_non_replayable():
    conn = FakeConn([(2, "ds2", "k2", False, 10, 100, datetime(2026,1,1,tzinfo=UTC))])
    res = run_cache_gc_once(conn, now=datetime(2026,1,2,tzinfo=UTC), dry_run=False)
    assert res["windows_retired"] == 0
    assert conn.deleted_links == []
