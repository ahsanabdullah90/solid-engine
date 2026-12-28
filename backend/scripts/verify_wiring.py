from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

# Allow running directly as: python scripts/verify_wiring.py (from backend/)
BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

CORE_ROUTES = {
    "/api/health",
    "/api/roots",
    "/api/projects",
    "/api/categories",
    "/api/assets",
    "/api/duplicates",
    "/api/audit",
    "/api/proposals",
    "/api/search",
    "/api/gpu/status",
    "/api/usage/today",
    "/api/dashboard/summary",
    "/api/incidents",
}

OPTIONAL_MODULE_ROUTES = {
    "Project Health Monitor": "/api/health/projects",
    "WebSocket Live Feed": "/ws/events",
    "Smart Rules & Learning": "/api/rules",
    "File Preview & Diff": "/api/assets/{asset_id}/preview",
    "Scoped Project RAG Chat": "/api/chat/ask",
    "Automated Backup Runner": "/api/backup/status",
    "Storage & Quarantine Analytics": "/api/analytics/storage",
    "Expiry & Renewal Tracker": "/api/expiries",
    "Project Timeline & Digest": "/api/digest/weekly",
    "Encrypted Personal Vault": "/api/vault/status",
    "Cloud Reconciliation": "/api/cloud/status",
}

CORE_TABLES = {
    "watched_roots",
    "assets",
    "asset_chunks",
    "projects",
    "categories",
    "asset_links",
    "duplicate_groups",
    "duplicate_members",
    "action_proposals",
    "audit_logs",
    "api_usage_logs",
    "system_incidents",
}

CORE_GRAPH_NODES = {
    "load_context",
    "privacy_gate",
    "local_classify",
    "deepseek_classify",
    "claude_escalate",
    "apply_or_propose",
    "hitl_approval",
    "execute_approved",
}


def _collect_route_paths(app: Any) -> set[str]:
    paths: set[str] = set()
    for route in app.routes:
        if hasattr(route, "path"):
            paths.add(getattr(route, "path", ""))
        if hasattr(route, "effective_route_contexts") and callable(route.effective_route_contexts):
            for ctx in route.effective_route_contexts():
                if hasattr(ctx, "path"):
                    paths.add(ctx.path)
        if hasattr(route, "original_router"):
            prefix = getattr(getattr(route, "include_context", None), "prefix", "") or ""
            for sub in route.original_router.routes:
                if hasattr(sub, "path"):
                    paths.add(prefix + getattr(sub, "path", ""))
    return paths


def main() -> int:
    failures = 0
    print("=== Solid Engine v2 Wiring Verification ===\n")

    # 1. Import FastAPI app & check routes
    try:
        from app.main import app

        registered = _collect_route_paths(app)
        missing_core = sorted(CORE_ROUTES - registered)
        if missing_core:
            print(f"[FAIL] Missing core FastAPI routes: {missing_core}")
            failures += 1
        else:
            print(f"[PASS] All {len(CORE_ROUTES)} core FastAPI routes registered.")

        print("\nOptional Drop-In Modules:")
        for label, route_path in OPTIONAL_MODULE_ROUTES.items():
            status = "INSTALLED" if route_path in registered else "NOT WIRED"
            print(f"  - {label:32s} : {status}")
    except Exception as exc:
        print(f"[FAIL] Could not import app.main: {exc}")
        failures += 1

    # 2. Check SQLAlchemy models / tables
    try:
        from app.db.models import Base

        tables = set(Base.metadata.tables.keys())
        missing_tables = sorted(CORE_TABLES - tables)
        if missing_tables:
            print(f"\n[FAIL] Missing core DB tables: {missing_tables}")
            failures += 1
        else:
            print(
                f"\n[PASS] All {len(CORE_TABLES)} core SQLAlchemy tables registered ({len(tables)} total)."
            )
            if "smart_rules" in tables:
                print("       + SmartRule table detected.")
    except Exception as exc:
        print(f"\n[FAIL] Could not load SQLAlchemy metadata: {exc}")
        failures += 1

    # 3. Compile LangGraph StateGraph
    try:
        from app.modules.sorting.workflow import build_file_graph

        graph = build_file_graph(checkpointer=None)
        nodes = set(graph.get_graph().nodes.keys())
        missing_nodes = sorted(CORE_GRAPH_NODES - nodes)
        if missing_nodes:
            print(f"\n[FAIL] Missing LangGraph nodes: {missing_nodes}")
            failures += 1
        else:
            print(f"\n[PASS] LangGraph StateGraph compiled cleanly ({len(nodes)} nodes).")
            if "rule_fastpath" in nodes:
                print("       + SmartRule zero-LLM fast-path node wired.")
    except Exception as exc:
        print(f"\n[FAIL] Could not compile LangGraph workflow: {exc}")
        failures += 1

    # 4. Environment key sanity check (never prints secret values)
    from app.config import settings

    print("\nEnvironment Check:")
    print(f"  - DATABASE_URL       : {'SET' if settings.database_url else 'MISSING'}")
    print(f"  - REDIS_URL          : {'SET' if settings.redis_url else 'MISSING'}")
    print(
        f"  - DEEPSEEK_API_KEY   : {'SET' if settings.deepseek_api_key else 'UNSET (will use local/Claude)'}"
    )
    print(
        f"  - ANTHROPIC_API_KEY  : {'SET' if settings.anthropic_api_key else 'UNSET (will use local/DeepSeek)'}"
    )
    print(f"  - ENABLE_LOCAL_GPU   : {settings.enable_local_gpu}")
    print(f"  - BACKUP_TARGET_DIR  : {'SET' if settings.backup_target_dir else 'UNSET'}")

    print("\nResult:", "ALL CORE CHECKS PASSED" if failures == 0 else f"{failures} CHECK(S) FAILED")
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
