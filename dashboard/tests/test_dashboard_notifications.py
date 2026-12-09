from __future__ import annotations

from typing import Any

from transducer_dashboard.notifications import (
    CardChanged,
    ChangeBroker,
    ChangeEvent,
    LayoutChanged,
    SceneDeleted,
    merge_events,
)


class FakeDocument:
    def __init__(self) -> None:
        self.callbacks: list[Any] = []
        self.destroyed: list[Any] = []

    def add_next_tick_callback(self, callback: Any) -> None:
        self.callbacks.append(callback)

    def on_session_destroyed(self, callback: Any) -> None:
        self.destroyed.append(callback)


class Sink:
    def __init__(self) -> None:
        self.batches: list[list[ChangeEvent]] = []

    def on_remote_changes(self, events: Any) -> None:
        self.batches.append(list(events))


def test_merge_events_coalesces_cards_and_drops_deleted_scenes() -> None:
    merged = merge_events(
        [
            CardChanged("scene", "figure", "figure-1", frozenset({"content"})),
            CardChanged(
                "scene", "figure", "figure-1", frozenset({"title"})
            ),
            LayoutChanged(
                "scene",
                (("figure-1", {"x": 3, "y": 0, "w": 3, "h": 2}),),
            ),
            LayoutChanged(
                "scene",
                (("figure-1", {"x": 6, "y": 0, "w": 3, "h": 2}),),
            ),
            CardChanged("gone", "legend", "legend-1", frozenset({"deleted"})),
            SceneDeleted("gone"),
        ]
    )

    cards = [event for event in merged if isinstance(event, CardChanged)]
    layouts = [event for event in merged if isinstance(event, LayoutChanged)]
    deleted = [event for event in merged if isinstance(event, SceneDeleted)]

    assert deleted == [SceneDeleted("gone")]
    assert len(cards) == 1
    assert cards[0].fields == {"content", "title"}
    assert len(layouts) == 1
    assert layouts[0].layouts == (
        ("figure-1", {"x": 6, "y": 0, "w": 3, "h": 2}),
    )


def test_broker_skips_the_origin_and_coalesces_until_the_next_tick() -> None:
    broker = ChangeBroker()
    origin = Sink()
    target = Sink()
    origin_doc = FakeDocument()
    target_doc = FakeDocument()
    broker.register(origin, origin_doc)
    broker.register(target, target_doc)

    broker.publish(
        CardChanged("scene", "figure", "figure-1", frozenset({"content"})),
        origin=origin,
    )
    broker.publish(
        CardChanged("scene", "figure", "figure-1", frozenset({"title"})),
        origin=origin,
    )

    assert origin_doc.callbacks == []
    assert len(target_doc.callbacks) == 1
    assert target.batches == []

    target_doc.callbacks[0]()

    assert len(target.batches) == 1
    assert len(target.batches[0]) == 1
    event = target.batches[0][0]
    assert isinstance(event, CardChanged)
    assert event.fields == {"content", "title"}

    broker.publish(
        CardChanged("scene", "figure", "figure-1", frozenset({"content"})),
        origin=origin,
    )
    assert len(target_doc.callbacks) == 2


def test_broker_delivers_synchronously_without_a_document() -> None:
    broker = ChangeBroker()
    origin = Sink()
    target = Sink()
    broker.register(origin, None)
    broker.register(target, None)

    broker.publish(
        CardChanged("scene", "legend", "legend-1", frozenset({"title"})),
        origin=origin,
    )

    assert origin.batches == []
    assert len(target.batches) == 1
    assert target.batches[0] == [
        CardChanged("scene", "legend", "legend-1", frozenset({"title"}))
    ]


def test_broker_unregisters_a_destroyed_session() -> None:
    broker = ChangeBroker()
    origin = Sink()
    target = Sink()
    origin_doc = FakeDocument()
    target_doc = FakeDocument()
    broker.register(origin, origin_doc)
    broker.register(target, target_doc)

    target_doc.destroyed[0](None)
    broker.publish(
        CardChanged("scene", "figure", "figure-1", frozenset({"content"})),
        origin=origin,
    )

    assert target_doc.callbacks == []
    assert target.batches == []


def test_broker_tolerates_a_document_that_cannot_schedule() -> None:
    class BrokenDocument(FakeDocument):
        def add_next_tick_callback(self, callback: Any) -> None:
            raise RuntimeError("document already destroyed")

    broker = ChangeBroker()
    target = Sink()
    target_doc = BrokenDocument()
    broker.register(target, target_doc)

    broker.publish(
        CardChanged("scene", "figure", "figure-1", frozenset({"content"}))
    )

    assert target.batches == []
    assert target_doc.callbacks == []

    # A later publish retries scheduling rather than staying wedged.
    target_doc.add_next_tick_callback = lambda callback: (
        target_doc.callbacks.append(callback)
    )
    broker.publish(
        CardChanged("scene", "figure", "figure-1", frozenset({"content"}))
    )

    assert len(target_doc.callbacks) == 1


def test_broker_drops_events_for_a_garbage_collected_sink() -> None:
    import gc

    broker = ChangeBroker()
    target = Sink()
    target_doc = FakeDocument()
    broker.register(target, target_doc)
    del target
    gc.collect()

    broker.publish(
        CardChanged("scene", "figure", "figure-1", frozenset({"content"}))
    )

    assert target_doc.callbacks == []
    assert broker._subscribers == {}
