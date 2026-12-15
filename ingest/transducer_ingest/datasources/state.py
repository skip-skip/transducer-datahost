from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


@dataclass
class CursorState:
    source_id: str
    cursor: dict[str, Any]
    updated_at: str
    last_success_at: str | None = None
    last_run_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_id": self.source_id,
            "cursor": self.cursor,
            "updated_at": self.updated_at,
            "last_success_at": self.last_success_at,
            "last_run_id": self.last_run_id,
        }


def default_state_path(state_dir: str | Path, source_id: str) -> Path:
    return Path(state_dir) / f"{source_id}.state.json"


def load_state(path: str | Path) -> dict[str, Any] | None:
    p = Path(path)
    if not p.exists():
        return None
    return json.loads(p.read_text(encoding="utf-8"))


def save_state(
    path: str | Path,
    *,
    source_id: str,
    cursor: dict[str, Any],
    run_id: str | None = None,
) -> Path:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    now = datetime.now(UTC).isoformat()
    state = CursorState(
        source_id=source_id,
        cursor=cursor,
        updated_at=now,
        last_success_at=now,
        last_run_id=run_id,
    )
    p.write_text(json.dumps(state.to_dict(), indent=2, sort_keys=True), encoding="utf-8")
    return p
