from app.modules.sorting.nodes import detect_sensitivity
from app.services.cost_guard import estimate_cost_usd


def test_privacy_gate_catches_sensitive_docs() -> None:
    assert detect_sensitivity("/docs/passport_scan.pdf", "passport_scan.pdf", "", False)
    assert detect_sensitivity(
        "/personal/notes.txt", "notes.txt", "IBAN: PK36SCBL0000001123456702", False
    )
    assert detect_sensitivity("/any/file.md", "file.md", "hello", True)
    assert not detect_sensitivity(
        "/work/app/readme.md", "readme.md", "FastAPI architecture notes", False
    )


def test_cost_estimation() -> None:
    ds_cost = estimate_cost_usd("deepseek", 100_000, 10_000, "deepseek-flash")
    cl_cost = estimate_cost_usd("claude", 100_000, 10_000, "a-model-without-a-price")
    assert ds_cost < cl_cost
    assert ds_cost > 0
