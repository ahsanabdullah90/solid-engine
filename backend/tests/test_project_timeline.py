from app.modules.timeline.timeline import sort_timeline_events


def test_sort_timeline_events_newest_first() -> None:
    events = [
        {"timestamp": "2026-12-01T10:00:00+00:00", "title": "older"},
        {"timestamp": "2026-12-10T10:00:00+00:00", "title": "newest"},
        {"timestamp": "2026-12-05T10:00:00+00:00", "title": "middle"},
    ]
    ordered = sort_timeline_events(events, limit=2)
    assert len(ordered) == 2
    assert ordered[0]["title"] == "newest"
    assert ordered[1]["title"] == "middle"
