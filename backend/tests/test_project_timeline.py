from app.services.project_timeline import render_weekly_digest_markdown, sort_timeline_events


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


def test_render_weekly_digest_markdown() -> None:
    md = render_weekly_digest_markdown(
        {
            "days": 7,
            "new_assets": 12,
            "new_links": 10,
            "quarantined_count": 3,
            "missing_count": 0,
            "active_projects": [{"id": "1", "name": "Solid Engine", "recent_files": 8}],
        }
    )
    assert "Solid Engine" in md
    assert "12" in md
