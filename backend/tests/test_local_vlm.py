from pathlib import Path

from app.services.local_vlm_client import _safe_parse_json, build_ollama_payload


def test_build_ollama_payload_includes_base64_image(tmp_path: Path) -> None:
    img = tmp_path / "cnic_front.png"
    img.write_bytes(b"\x89PNG\r\n\x1a\nfake-bytes")

    payload = build_ollama_payload(
        filename="cnic_front.png",
        full_path=str(img),
        preview="",
        candidates=[{"target_type": "CATEGORY", "target_id": "1", "name": "Identity"}],
        image_path=str(img),
    )
    assert payload["format"] == "json"
    assert payload["keep_alive"] == "90s"
    assert "images" in payload["messages"][1]
    assert len(payload["messages"][1]["images"]) == 1


def test_safe_parse_json_handles_fenced_output() -> None:
    raw = '```json\n{"target_type": "CATEGORY", "target_id": "abc", "confidence": 0.92}\n```'
    parsed = _safe_parse_json(raw)
    assert parsed["target_type"] == "CATEGORY"
    assert parsed["confidence"] == 0.92
