"""In-process change notifications between live dashboard sessions.

The dashboard runs as a single uvicorn worker hosting one Panel/Bokeh document
per browser session. A mutation performed by one session therefore has a direct
path to every other live session: schedule a callback on that session's
document. This module owns the fan-out and coalescing; it deliberately avoids
an external broker, SSE, and polling.
"""

from __future__ import annotations

import threading
import weakref
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal, Protocol, TypeAlias

CardKind: TypeAlias = Literal["figure", "legend"]


@dataclass(frozen=True)
class CardChanged:
    """A figure or legend card was created, deleted, or edited."""

    scene_id: str
    kind: CardKind
    item_id: str
    fields: frozenset[str] = frozenset()


@dataclass(frozen=True)
class LayoutChanged:
    """The complete card layout of one scene changed."""

    scene_id: str
    layouts: tuple[tuple[str, dict[str, int]], ...]


@dataclass(frozen=True)
class SceneDeleted:
    """A scene and every card in it disappeared."""

    scene_id: str


ChangeEvent: TypeAlias = CardChanged | LayoutChanged | SceneDeleted


class ChangeSink(Protocol):
    """The part of a dashboard shell the broker needs.

    Shells may also implement ``authorize_live_update() -> bool``; when present,
    the broker calls it (fail-closed) before queuing or flushing live updates so
    revoked sessions are unsubscribed and stop receiving changes.
    """

    def on_remote_changes(self, events: Sequence[ChangeEvent]) -> None: ...


class _Subscriber:
    def __init__(self, key: int, sink: ChangeSink, document: Any | None) -> None:
        self.key = key
        self.sink_ref: weakref.ReferenceType[ChangeSink] = weakref.ref(sink)
        self.document = document
        self.pending: list[ChangeEvent] = []
        self.scheduled = False


def merge_events(events: Sequence[ChangeEvent]) -> list[ChangeEvent]:
    """Coalesce a batch so one flush performs at most one update per item."""

    deleted_scenes: set[str] = set()
    cards: dict[tuple[str, CardKind, str], set[str]] = {}
    layouts: dict[str, dict[str, dict[str, int]]] = {}

    for event in events:
        if isinstance(event, SceneDeleted):
            deleted_scenes.add(event.scene_id)
        elif isinstance(event, CardChanged):
            key = (event.scene_id, event.kind, event.item_id)
            cards.setdefault(key, set()).update(event.fields)
        else:
            scene_layouts = layouts.setdefault(event.scene_id, {})
            for item_id, layout in event.layouts:
                scene_layouts[item_id] = dict(layout)

    merged: list[ChangeEvent] = [
        SceneDeleted(scene_id) for scene_id in sorted(deleted_scenes)
    ]
    for (scene_id, kind, item_id), fields in cards.items():
        if scene_id in deleted_scenes:
            continue
        merged.append(CardChanged(scene_id, kind, item_id, frozenset(fields)))
    for scene_id, scene_layouts in layouts.items():
        if scene_id in deleted_scenes:
            continue
        merged.append(
            LayoutChanged(
                scene_id,
                tuple(
                    (item_id, dict(layout))
                    for item_id, layout in scene_layouts.items()
                ),
            )
        )
    return merged


class ChangeBroker:
    """Fan out card changes to every live dashboard document."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._subscribers: dict[int, _Subscriber] = {}

    def register(self, sink: ChangeSink, document: Any | None) -> None:
        """Register a shell, replacing any previous registration for it."""

        key = id(sink)
        with self._lock:
            subscriber = _Subscriber(key, sink, document)
            self._subscribers[key] = subscriber
        if document is not None:
            sink_ref = subscriber.sink_ref

            def on_destroyed(_session_context: Any) -> None:
                self._remove(key, sink_ref)

            document.on_session_destroyed(on_destroyed)

    def unregister(self, sink: ChangeSink) -> None:
        self._remove(id(sink), weakref.ref(sink))

    def publish(self, event: ChangeEvent, *, origin: ChangeSink | None = None) -> None:
        """Queue ``event`` for every live shell except ``origin``."""

        synchronous: list[tuple[ChangeSink, list[ChangeEvent]]] = []
        scheduled: list[_Subscriber] = []

        with self._lock:
            for key, subscriber in list(self._subscribers.items()):
                sink = subscriber.sink_ref()
                if sink is None:
                    self._subscribers.pop(key, None)
                    continue
                if sink is origin:
                    continue
                if not self._authorizes(sink):
                    # Revoked or unreadable live session: stop delivering updates.
                    self._subscribers.pop(key, None)
                    continue
                subscriber.pending.append(event)
                if subscriber.document is None:
                    batch = subscriber.pending
                    subscriber.pending = []
                    synchronous.append((sink, batch))
                elif not subscriber.scheduled:
                    subscriber.scheduled = True
                    scheduled.append(subscriber)

        for sink, batch in synchronous:
            sink.on_remote_changes(merge_events(batch))

        for subscriber in scheduled:
            self._schedule(subscriber)

    def _schedule(self, subscriber: _Subscriber) -> None:
        document = subscriber.document
        if document is None:
            return

        def flush() -> None:
            with self._lock:
                subscriber.scheduled = False
                pending = subscriber.pending
                subscriber.pending = []
                sink = subscriber.sink_ref()
                if sink is not None and not self._authorizes(sink):
                    self._subscribers.pop(subscriber.key, None)
                    sink = None
            if sink is None or not pending:
                return
            sink.on_remote_changes(merge_events(pending))

        try:
            document.add_next_tick_callback(flush)
        except Exception:
            # A document can disappear between registration and delivery. Drop
            # the scheduled flag so a later publish can try again if it returns.
            with self._lock:
                subscriber.scheduled = False

    @staticmethod
    def _authorizes(sink: ChangeSink) -> bool:
        """Check a shell's live-session authorization; fail closed on error."""

        check = getattr(sink, "authorize_live_update", None)
        if check is None:
            return True
        try:
            return bool(check())
        except Exception:
            return False

    def _remove(
        self, key: int, sink_ref: weakref.ReferenceType[ChangeSink]
    ) -> None:
        with self._lock:
            subscriber = self._subscribers.get(key)
            if subscriber is None:
                return
            current = subscriber.sink_ref()
            if current is None or current is sink_ref():
                self._subscribers.pop(key, None)


__all__ = [
    "CardChanged",
    "ChangeBroker",
    "ChangeEvent",
    "ChangeSink",
    "LayoutChanged",
    "SceneDeleted",
    "merge_events",
]
