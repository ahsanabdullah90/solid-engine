from app.services.event_bus import build_event_payload


def test_build_event_payload_structure() -> None:
    ev = build_event_payload(
        "DUPLICATE_FOUND",
        "Exact duplicate detected",
        "Matched invoice_oct.pdf",
        severity="warning",
        payload={"group_id": "123"},
    )
    assert ev["type"] == "DUPLICATE_FOUND"
    assert ev["severity"] == "warning"
    assert ev["payload"]["group_id"] == "123"
    assert "id" in ev and "timestamp" in ev
