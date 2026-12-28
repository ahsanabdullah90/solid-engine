from __future__ import annotations

from app.db.models import LinkSource
from app.db.session import AsyncSessionLocal
from app.modules.rules.feedback_learning import match_smart_rules
from app.modules.sorting.state import FileProcessingState
from app.services.module_state import is_on


async def rule_fastpath_node(state: FileProcessingState) -> FileProcessingState:
    """Evaluate deterministic SmartRules before invoking Privacy Gate or any LLM API."""
    if state.get("final_status") == "MISSING_ASSET":
        return {}

    async with AsyncSessionLocal() as db:
        if not await is_on(db, "rules"):
            return {}  # sorting runs without rules
        match = await match_smart_rules(
            db,
            full_path=state.get("full_path", ""),
            filename=state.get("filename", ""),
            ext=state.get("ext", ""),
            preview=state.get("preview", ""),
        )
    if match:
        return {
            "classification": match,
            "classification_source": LinkSource.RULE.value,
            "sort_method": "rule",
        }
    return {}


def route_after_rules(state: FileProcessingState) -> str:
    """Skip DeepSeek/Claude completely when a deterministic SmartRule matched."""
    if state.get("classification_source") == LinkSource.RULE.value:
        return "apply_or_propose"
    return "privacy_gate"
