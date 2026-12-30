from __future__ import annotations

import asyncio
import uuid
from contextlib import asynccontextmanager
from typing import Any

import psycopg
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command

from app.config import settings
from app.db.models_incidents import IncidentSeverity
from app.event_loop import loop_supports_psycopg
from app.modules.sorting.local_classifier import local_vlm_classify_node
from app.modules.sorting.nodes import (
    apply_or_propose_node,
    claude_escalate_node,
    decide_route_after_deepseek,
    deepseek_classify_node,
    execute_approved_node,
    hitl_approval_node,
    load_context_node,
    privacy_gate_node,
    route_after_apply,
    route_after_claude,
    route_after_privacy,
)
from app.modules.sorting.rule_fastpath import route_after_rules, rule_fastpath_node
from app.modules.sorting.send_gate import unless_now_private
from app.modules.sorting.state import FileProcessingState
from app.services.forget import forget_if_archived
from app.services.incidents import record_incident


def _psycopg_dsn() -> str:
    return settings.database_url.replace("postgresql+asyncpg://", "postgresql://", 1)


def build_file_graph(checkpointer: Any = None):
    builder = StateGraph(FileProcessingState)

    builder.add_node("load_context", load_context_node)
    builder.add_node("rule_fastpath", rule_fastpath_node)
    builder.add_node("privacy_gate", privacy_gate_node)
    builder.add_node("local_classify", local_vlm_classify_node)
    builder.add_node(
        "deepseek_classify", unless_now_private(deepseek_classify_node, "deepseek_tried")
    )
    builder.add_node("claude_escalate", unless_now_private(claude_escalate_node, "claude_tried"))
    builder.add_node("apply_or_propose", apply_or_propose_node)
    builder.add_node("hitl_approval", hitl_approval_node)
    builder.add_node("execute_approved", execute_approved_node)

    builder.add_edge(START, "load_context")
    builder.add_edge("load_context", "rule_fastpath")
    builder.add_conditional_edges(
        "rule_fastpath",
        route_after_rules,
        {
            "apply_or_propose": "apply_or_propose",
            "privacy_gate": "privacy_gate",
        },
    )
    builder.add_conditional_edges(
        "privacy_gate",
        route_after_privacy,
        {
            "done": END,
            "apply_or_propose": "apply_or_propose",
            "local_classify": "local_classify",
            "deepseek_classify": "deepseek_classify",
            "claude_escalate": "claude_escalate",
        },
    )
    builder.add_edge("local_classify", "apply_or_propose")
    builder.add_conditional_edges(
        "deepseek_classify",
        decide_route_after_deepseek,
        {
            "claude_escalate": "claude_escalate",
            "local_classify": "local_classify",
            "apply_or_propose": "apply_or_propose",
        },
    )
    builder.add_conditional_edges(
        "claude_escalate",
        route_after_claude,
        {
            "apply_or_propose": "apply_or_propose",
            "deepseek_classify": "deepseek_classify",
            "local_classify": "local_classify",
            "done": END,
        },
    )
    builder.add_conditional_edges(
        "apply_or_propose",
        route_after_apply,
        {
            "hitl_approval": "hitl_approval",
            "done": END,
        },
    )
    builder.add_edge("hitl_approval", "execute_approved")
    builder.add_edge("execute_approved", END)

    return builder.compile(checkpointer=checkpointer)


_CHECKPOINT_SETUP_LOCK = 741_205_001  # arbitrary advisory-lock key
CHECKPOINT_SETUP_TIMEOUT_SECONDS = 30.0  # at startup; after that the first use tries again
_checkpoint_ready: set[str] = set()


async def _setup_checkpointer(checkpointer: AsyncPostgresSaver, dsn: str) -> None:
    """Create the checkpoint tables once; concurrent first runs would otherwise collide."""
    if dsn in _checkpoint_ready:
        return
    async with await psycopg.AsyncConnection.connect(dsn, autocommit=True) as conn:
        # Poll instead of blocking: setup() builds indexes CONCURRENTLY, which would deadlock
        # against another session still waiting inside a blocking lock call.
        query = "SELECT pg_try_advisory_lock(%s)"
        while not (await (await conn.execute(query, (_CHECKPOINT_SETUP_LOCK,))).fetchone())[0]:
            await asyncio.sleep(0.2)
        # A setup that was stopped half way leaves an unusable index that setup() would keep.
        unfinished = await conn.execute(
            "SELECT i.indexrelid::regclass::text FROM pg_index i"
            " JOIN pg_class t ON t.oid = i.indrelid"
            " WHERE NOT i.indisvalid AND t.relname LIKE 'checkpoint%'"
        )
        for (index,) in await unfinished.fetchall():
            await conn.execute(f"REINDEX INDEX {index}")
        await checkpointer.setup()  # closing the connection releases the lock
    _checkpoint_ready.add(dsn)


async def prepare_workflow_tables(service: str) -> None:
    """Create the workflow tables when the API or worker starts, before any request or job.

    Their indexes are built CONCURRENTLY, which waits for every open transaction: done later,
    a caller that holds one itself would wait for ever. If this fails or takes too long the app
    starts anyway and the first use tries again.
    """
    if not loop_supports_psycopg():
        return  # reported at startup on its own
    dsn = _psycopg_dsn()
    try:
        async with asyncio.timeout(CHECKPOINT_SETUP_TIMEOUT_SECONDS):
            async with AsyncPostgresSaver.from_conn_string(dsn) as checkpointer:
                await _setup_checkpointer(checkpointer, dsn)
    except Exception as exc:
        await record_incident(
            service=service,
            severity=IncidentSeverity.WARNING,
            error_code="WORKFLOW_TABLES_NOT_READY",
            message="The tables for sorting files were not set up at start. The first use of"
            " them tries again.",
            exc=exc,
        )


@asynccontextmanager
async def compiled_graph_session():
    dsn = _psycopg_dsn()
    async with AsyncPostgresSaver.from_conn_string(dsn) as checkpointer:
        await _setup_checkpointer(checkpointer, dsn)
        yield build_file_graph(checkpointer=checkpointer)


def make_workflow_thread_id(asset_id: str) -> str:
    """Generate a unique LangGraph checkpoint thread_id per run to prevent state collisions."""
    return f"asset-{asset_id}-{uuid.uuid4().hex[:8]}"


async def run_file_workflow(asset_id: str) -> dict[str, Any]:
    thread_id = make_workflow_thread_id(asset_id)
    config = {"configurable": {"thread_id": thread_id}, "recursion_limit": 20}
    try:
        async with compiled_graph_session() as graph:
            return await graph.ainvoke(
                {"asset_id": asset_id, "thread_id": thread_id}, config=config
            )
    finally:
        # The run saves its steps as it goes, also after a file is sealed under it.
        await forget_if_archived(uuid.UUID(asset_id))


async def resume_file_workflow(thread_id: str, decision: dict[str, Any]) -> dict[str, Any]:
    """Carry out the owner's answer in the paused thread.

    The answer given now is the one used. A plain resume would repeat an earlier answer that was
    cut off half way, so a "no" after that could still move the file.
    """
    config = {"configurable": {"thread_id": thread_id}, "recursion_limit": 20}
    async with compiled_graph_session() as graph:
        waiting = {task.name for task in (await graph.aget_state(config)).tasks}
        if waiting & {"hitl_approval", "execute_approved"}:
            await graph.aupdate_state(config, {"human_decision": decision}, as_node="hitl_approval")
            return await graph.ainvoke(None, config=config)
        return await graph.ainvoke(Command(resume=decision), config=config)
