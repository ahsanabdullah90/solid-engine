from app.services.project_rag import decide_rag_provider


def test_sensitive_scope_always_forces_local_gpu() -> None:
    assert (
        decide_rag_provider(
            requested_provider="claude",
            is_sensitive=True,
            cloud_budget_ok=True,
            has_deepseek=True,
            has_claude=True,
        )
        == "local"
    )


def test_non_sensitive_auto_prefers_deepseek_then_claude() -> None:
    assert (
        decide_rag_provider(
            requested_provider="auto",
            is_sensitive=False,
            cloud_budget_ok=True,
            has_deepseek=True,
            has_claude=True,
        )
        == "deepseek"
    )
    assert (
        decide_rag_provider(
            requested_provider="claude",
            is_sensitive=False,
            cloud_budget_ok=True,
            has_deepseek=True,
            has_claude=True,
        )
        == "claude"
    )
