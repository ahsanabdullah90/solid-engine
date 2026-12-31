"""Core logic for the Solid Engine live multi-agent board."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import config, git_ops


class BoardError(RuntimeError):
    """Raised when a board command is refused due to lock/policy rules."""


def utc_now(now: datetime | None = None) -> datetime:
    """Return a timezone-aware UTC datetime."""
    if now is None:
        return datetime.now(UTC)
    if now.tzinfo is None:
        return now.replace(tzinfo=UTC)
    return now.astimezone(UTC)


def format_iso(dt: datetime) -> str:
    """Format a UTC datetime as ISO-8601 Z string."""
    return utc_now(dt).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(raw: str) -> datetime:
    """Parse an ISO-8601 timestamp into a timezone-aware UTC datetime."""
    dt = datetime.fromisoformat(raw)
    return utc_now(dt)


def normalize_area(path: str) -> str:
    """Normalize an area path prefix to POSIX format without leading/trailing slashes."""
    cleaned = path.strip().replace("\\", "/")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    cleaned = cleaned.strip("/")
    return cleaned or "."


def is_shared_file(path: str) -> bool:
    """Return True if path is a designated shared file that never conflicts."""
    return normalize_area(path) in config.SHARED_FILES


def areas_overlap(areas_a: list[str], areas_b: list[str]) -> list[tuple[str, str]]:
    """Return overlapping (area_a, area_b) pairs, ignoring shared files."""
    norm_a = [normalize_area(a) for a in areas_a if not is_shared_file(a)]
    norm_b = [normalize_area(b) for b in areas_b if not is_shared_file(b)]
    overlaps: list[tuple[str, str]] = []
    for a in norm_a:
        for b in norm_b:
            if a == "." or b == "." or a == b or a.startswith(f"{b}/") or b.startswith(f"{a}/"):
                overlaps.append((a, b))
    return overlaps


def _slugify(text: str, max_len: int = 28) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    if not slug:
        slug = "work"
    return slug[:max_len].strip("-") or "work"


def make_claim_id(
    agent: str,
    task: str,
    now: datetime,
    existing_ids: set[str],
) -> str:
    """Generate a unique claim ID matching YYYY-MM-DD-HHMM-<agent>-<slug>."""
    stamp = utc_now(now).strftime("%Y-%m-%d-%H%M")
    base = f"{stamp}-{agent.lower()}-{_slugify(task)}"
    candidate = base
    suffix = 2
    while candidate in existing_ids:
        candidate = f"{base}-{suffix}"
        suffix += 1
    return candidate


def validate_agent(agent: str) -> str:
    """Validate and canonicalize agent name against ALLOWED_AGENTS."""
    by_lower = {name.lower(): name for name in config.ALLOWED_AGENTS}
    canonical = by_lower.get(agent.strip().lower())
    if canonical is None:
        allowed = ", ".join(config.ALLOWED_AGENTS)
        raise BoardError(f"Unknown agent '{agent}'. Allowed agents: {allowed}.")
    return canonical


def compute_health(claim: dict[str, Any], now: datetime) -> str:
    """Return 'done', 'amber', or 'green' for a claim at the given time."""
    state = str(claim.get("state", "working"))
    if state == "done":
        return "done"
    heartbeat_raw = claim.get("heartbeatAt") or claim.get("startedAt")
    if not heartbeat_raw:
        return "amber"
    elapsed = (utc_now(now) - parse_iso(str(heartbeat_raw))).total_seconds()
    threshold = (
        config.WAITING_AMBER_AFTER_SECONDS if state == "waiting" else config.AMBER_AFTER_SECONDS
    )
    return "amber" if elapsed >= threshold else "green"


def prepend_log_line(log_md: str, line: str) -> str:
    """Prepend a log entry newest-first, preserving a leading markdown H1 header."""
    entry = line.rstrip("\n")
    lines = log_md.splitlines()
    if lines and lines[0].startswith("# "):
        header = lines[0]
        rest = [ln for ln in lines[1:] if ln.strip() or len(lines) > 2]
        while rest and not rest[0].strip():
            rest.pop(0)
        body = "\n".join([header, "", entry, *rest]).rstrip("\n") + "\n"
        return body
    rest = [ln for ln in lines if ln.strip()]
    return "\n".join([entry, *rest]).rstrip("\n") + "\n"


def _pending_path(cwd: Path) -> Path:
    return git_ops.git_common_dir(cwd) / "agent-board-pending.json"


def load_pending(cwd: Path) -> list[dict[str, Any]]:
    """Load queued offline beat/release operations from .git/agent-board-pending.json."""
    path = _pending_path(cwd)
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except (OSError, json.JSONDecodeError):
        return []


def save_pending(cwd: Path, items: list[dict[str, Any]]) -> None:
    """Persist or remove the offline pending queue file."""
    path = _pending_path(cwd)
    if not items:
        if path.exists():
            path.unlink()
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(items, indent=2) + "\n", encoding="utf-8")


def enqueue_pending(cwd: Path, item: dict[str, Any]) -> None:
    """Append an offline operation to the pending queue."""
    items = load_pending(cwd)
    items.append(item)
    save_pending(cwd, items)


def _find_claim_filename(
    claims: dict[str, dict[str, Any]],
    *,
    claim_id: str | None = None,
    branch: str | None = None,
) -> str | None:
    if claim_id:
        for fname, claim in claims.items():
            if claim.get("id") == claim_id or fname == f"{claim_id}.json":
                return fname
        return None
    if branch:
        for fname, claim in claims.items():
            if claim.get("branch") == branch:
                return fname
    return None


def _apply_pending_items(
    claims: dict[str, dict[str, Any]],
    log_md: str,
    pending: list[dict[str, Any]],
) -> tuple[dict[str, dict[str, Any]], str, int]:
    """Apply queued offline beat/release items to in-memory board state."""
    applied = 0
    for item in pending:
        op = item.get("op")
        fname = _find_claim_filename(
            claims,
            claim_id=item.get("claimId"),
            branch=item.get("branch"),
        )
        if not fname:
            continue
        claim = claims[fname]
        if op == "beat":
            claim["heartbeatAt"] = item["timestamp"]
            if item.get("state"):
                claim["state"] = item["state"]
            applied += 1
        elif op == "release":
            removed = claims.pop(fname)
            reason_suffix = f" ({item['reason']})" if item.get("reason") else ""
            log_md = prepend_log_line(
                log_md,
                f"- `{item['timestamp']}` **release** `{removed['id']}` "
                f"by {removed['agent']} on `{removed['branch']}`{reason_suffix}",
            )
            applied += 1
    return claims, log_md, applied


_KEEP_LOCK = object()


def _run_online_mutation(
    cwd: Path,
    remote: str,
    board_branch: str,
    mutator: Callable[
        [dict[str, dict[str, Any]], str],
        tuple[dict[str, dict[str, Any]], str, str, Any] | None,
    ],
) -> Any:
    """Fetch board, flush pending ops, apply mutator, and push with race retries."""

    def _claims_only(
        claims: dict[str, dict[str, Any]], log_md: str, _lock: dict[str, Any] | None
    ) -> tuple[dict[str, dict[str, Any]], str, Any, str, Any] | None:
        outcome = mutator(claims, log_md)
        if outcome is None:
            return None
        new_claims, new_log, commit_msg, result = outcome
        return new_claims, new_log, _KEEP_LOCK, commit_msg, result

    return _run_board_mutation(cwd, remote, board_branch, _claims_only)


def _run_board_mutation(
    cwd: Path,
    remote: str,
    board_branch: str,
    mutator: Callable[
        [dict[str, dict[str, Any]], str, dict[str, Any] | None],
        tuple[dict[str, dict[str, Any]], str, Any, str, Any] | None,
    ],
) -> Any:
    """Fetch board, flush pending ops, apply mutator, and push with race retries.

    The mutator sees claims, log and the merge lock (None when free) and returns
    (claims, log, lock, commit message, result), where lock is _KEEP_LOCK to leave
    locks/ untouched, None to free the merge lock, or the new lock dict.
    Every attempt re-reads the fetched board, so two racing writers cannot both win.
    """
    pending = load_pending(cwd)
    for attempt in range(config.MAX_PUSH_RETRIES + 1):
        ref = git_ops.fetch_board(cwd, remote, board_branch)
        claims, log_md, preserved = git_ops.read_board_state(cwd, ref)
        merge_lock = git_ops.read_merge_lock(cwd, ref)
        claims, log_md, flushed = _apply_pending_items(claims, log_md, pending)

        outcome = mutator(claims, log_md, merge_lock)
        if outcome is None:
            if flushed == 0:
                return None
            updated_claims = claims
            updated_log = log_md
            new_lock: Any = _KEEP_LOCK
            commit_msg = f"board: flush {flushed} pending update(s)"
            result: Any = {"flushed": flushed}
        else:
            updated_claims, updated_log, new_lock, commit_msg, result = outcome

        if new_lock is not _KEEP_LOCK:
            preserved = git_ops.with_merge_lock(cwd, preserved, new_lock)

        commit_sha = git_ops.write_board_commit(
            cwd, ref, updated_claims, updated_log, preserved, commit_msg
        )
        try:
            git_ops.push_board_commit(cwd, commit_sha, remote, board_branch)
        except git_ops.PushRejectedError as exc:
            if attempt >= config.MAX_PUSH_RETRIES:
                raise BoardError(
                    f"Board push failed after {config.MAX_PUSH_RETRIES} retries due to concurrent updates."
                ) from exc
            continue

        if pending:
            save_pending(cwd, [])
        return result

    raise BoardError("Unexpected retry exhaustion.")


def cmd_drop_board_workflow(
    cwd: Path,
    *,
    remote: str = config.REMOTE_NAME,
    board_branch: str = config.BOARD_BRANCH,
) -> bool:
    """Remove the board branch's own copy of the workflows; False when there is none.

    GitHub runs the workflow file of the branch that was pushed, so while the
    copy is there every claim and beat starts a run, whatever `main` says.
    """
    for attempt in range(config.MAX_PUSH_RETRIES + 1):
        ref = git_ops.fetch_board(cwd, remote, board_branch)
        claims, log_md, preserved = git_ops.read_board_state(cwd, ref)
        kept = [entry for entry in preserved if entry.partition("\t")[2] != ".github"]
        if len(kept) == len(preserved):
            return False
        commit_sha = git_ops.write_board_commit(
            cwd, ref, claims, log_md, kept, "board: drop the workflow copy"
        )
        try:
            git_ops.push_board_commit(cwd, commit_sha, remote, board_branch)
            return True
        except git_ops.PushRejectedError as exc:
            if attempt >= config.MAX_PUSH_RETRIES:
                raise BoardError("Board push failed due to concurrent updates.") from exc
    raise BoardError("Unexpected retry exhaustion.")


def cmd_claim(
    cwd: Path,
    *,
    agent: str,
    task: str,
    areas: list[str],
    branch: str | None = None,
    agent_name: str | None = None,
    worktree: str | None = None,
    link: str | None = None,
    now: datetime | None = None,
    remote: str = config.REMOTE_NAME,
    board_branch: str = config.BOARD_BRANCH,
) -> dict[str, Any]:
    """Acquire a lock claim on the board for a branch and list of areas."""
    canonical_agent = validate_agent(agent)
    now_dt = utc_now(now)
    target_branch = branch or git_ops.current_branch(cwd)
    if not target_branch:
        raise BoardError("Cannot claim detached HEAD without --branch.")
    if target_branch in (config.MAIN_BRANCH, board_branch):
        raise BoardError(f"Cannot claim protected branch '{target_branch}'.")

    cleaned_areas = [normalize_area(a) for a in areas if a.strip()]
    if not cleaned_areas:
        raise BoardError("At least one area path is required (--areas).")

    def _mutate(
        claims: dict[str, dict[str, Any]], log_md: str
    ) -> tuple[dict[str, dict[str, Any]], str, str, dict[str, Any]]:
        for existing in claims.values():
            if existing.get("branch") == target_branch:
                raise BoardError(
                    f"Branch '{target_branch}' is already claimed by "
                    f"{existing['id']} ({existing['agent']}: {existing['task']})."
                )
            overlap = areas_overlap(cleaned_areas, list(existing.get("areas", [])))
            if overlap:
                pairs = ", ".join(f"{a} <-> {b}" for a, b in overlap)
                raise BoardError(
                    f"Area overlap with {existing['id']} "
                    f"({existing['agent']} on '{existing['branch']}'): {pairs}."
                )

        existing_ids = {str(c.get("id", "")) for c in claims.values()}
        claim_id = make_claim_id(canonical_agent, task, now_dt, existing_ids)
        stamp = format_iso(now_dt)
        claim = {
            "id": claim_id,
            "agent": canonical_agent,
            "agentName": agent_name or "",
            "task": task,
            "branch": target_branch,
            "worktree": worktree or "",
            "areas": cleaned_areas,
            "state": "working",
            "startedAt": stamp,
            "heartbeatAt": stamp,
            "link": link or "",
            "takenOverFrom": None,
        }
        claims[f"{claim_id}.json"] = claim
        new_log = prepend_log_line(
            log_md,
            f"- `{stamp}` **claim** `{claim_id}` by {canonical_agent} "
            f"on `{target_branch}` ({', '.join(cleaned_areas)}): {task}",
        )
        return claims, new_log, f"claim: {claim_id}", claim

    try:
        return _run_online_mutation(cwd, remote, board_branch, _mutate)
    except git_ops.OfflineError as exc:
        raise BoardError(
            "Offline: cannot acquire a lock without reaching the remote board."
        ) from exc


def cmd_beat(
    cwd: Path,
    *,
    claim_id: str | None = None,
    branch: str | None = None,
    state: str | None = None,
    force: bool = False,
    from_hook: bool = False,
    now: datetime | None = None,
    remote: str = config.REMOTE_NAME,
    board_branch: str = config.BOARD_BRANCH,
) -> dict[str, Any]:
    """Refresh heartbeatAt (and optionally state) for an active claim."""
    if state is not None and state not in ("working", "waiting"):
        raise BoardError("State for beat must be 'working' or 'waiting'.")

    now_dt = utc_now(now)
    target_branch = branch or git_ops.current_branch(cwd)
    if from_hook and (not target_branch or target_branch in (config.MAIN_BRANCH, board_branch)):
        return {"status": "skipped", "reason": "protected-or-detached"}

    cached_ref = git_ops.resolve_board_ref(cwd, remote, board_branch)
    if cached_ref and not force:
        cached_claims, _, _ = git_ops.read_board_state(cwd, cached_ref)
        fname = _find_claim_filename(cached_claims, claim_id=claim_id, branch=target_branch)
        if fname:
            cached = cached_claims[fname]
            same_state = state is None or cached.get("state") == state
            last_beat = parse_iso(str(cached["heartbeatAt"]))
            if same_state and (now_dt - last_beat).total_seconds() < config.BEAT_PUSH_EVERY_SECONDS:
                return {"status": "throttled", "id": cached["id"]}

    def _mutate(
        claims: dict[str, dict[str, Any]], log_md: str
    ) -> tuple[dict[str, dict[str, Any]], str, str, dict[str, Any]] | None:
        fname = _find_claim_filename(claims, claim_id=claim_id, branch=target_branch)
        if not fname:
            if from_hook:
                return None
            target_desc = claim_id or target_branch or "current branch"
            raise BoardError(f"No active claim found for {target_desc}.")

        claim = claims[fname]
        same_state = state is None or claim.get("state") == state
        last_beat = parse_iso(str(claim["heartbeatAt"]))
        if (
            not force
            and same_state
            and (now_dt - last_beat).total_seconds() < config.BEAT_PUSH_EVERY_SECONDS
        ):
            return None

        stamp = format_iso(now_dt)
        claim["heartbeatAt"] = stamp
        if state is not None:
            claim["state"] = state
        return (
            claims,
            log_md,
            f"beat: {claim['id']} ({claim['state']})",
            {"status": "updated", "claim": claim},
        )

    try:
        res = _run_online_mutation(cwd, remote, board_branch, _mutate)
        if res is None:
            return {"status": "throttled"}
        return res
    except git_ops.OfflineError:
        enqueue_pending(
            cwd,
            {
                "op": "beat",
                "claimId": claim_id,
                "branch": target_branch,
                "state": state,
                "timestamp": format_iso(now_dt),
            },
        )
        return {"status": "queued", "op": "beat"}


def cmd_release(
    cwd: Path,
    *,
    claim_id: str | None = None,
    branch: str | None = None,
    reason: str | None = None,
    now: datetime | None = None,
    remote: str = config.REMOTE_NAME,
    board_branch: str = config.BOARD_BRANCH,
) -> dict[str, Any]:
    """Release an active claim and log it."""
    now_dt = utc_now(now)
    target_branch = branch or git_ops.current_branch(cwd)

    def _mutate(
        claims: dict[str, dict[str, Any]], log_md: str
    ) -> tuple[dict[str, dict[str, Any]], str, str, dict[str, Any]]:
        fname = _find_claim_filename(claims, claim_id=claim_id, branch=target_branch)
        if not fname:
            target_desc = claim_id or target_branch or "current branch"
            raise BoardError(f"No active claim found for {target_desc}.")
        removed = claims.pop(fname)
        stamp = format_iso(now_dt)
        reason_suffix = f" ({reason})" if reason else ""
        new_log = prepend_log_line(
            log_md,
            f"- `{stamp}` **release** `{removed['id']}` "
            f"by {removed['agent']} on `{removed['branch']}`{reason_suffix}",
        )
        return (
            claims,
            new_log,
            f"release: {removed['id']}",
            {"status": "released", "claim": removed},
        )

    try:
        return _run_online_mutation(cwd, remote, board_branch, _mutate)
    except git_ops.OfflineError:
        enqueue_pending(
            cwd,
            {
                "op": "release",
                "claimId": claim_id,
                "branch": target_branch,
                "reason": reason,
                "timestamp": format_iso(now_dt),
            },
        )
        return {"status": "queued", "op": "release"}


def cmd_takeover(
    cwd: Path,
    *,
    claim_id: str,
    reason: str,
    agent: str,
    task: str | None = None,
    areas: list[str] | None = None,
    agent_name: str | None = None,
    worktree: str | None = None,
    link: str | None = None,
    now: datetime | None = None,
    remote: str = config.REMOTE_NAME,
    board_branch: str = config.BOARD_BRANCH,
) -> dict[str, Any]:
    """Take over an amber claim whose branch has no recent commits."""
    canonical_agent = validate_agent(agent)
    now_dt = utc_now(now)
    now_epoch = int(now_dt.timestamp())

    if not reason.strip():
        raise BoardError("A --reason is required for takeover.")

    # Best-effort fetch of code branches so commit recency check is current.
    git_ops.fetch_remote_branches(cwd, remote)

    def _mutate(
        claims: dict[str, dict[str, Any]], log_md: str
    ) -> tuple[dict[str, dict[str, Any]], str, str, dict[str, Any]]:
        fname = _find_claim_filename(claims, claim_id=claim_id)
        if not fname:
            raise BoardError(f"Claim '{claim_id}' not found.")

        old_claim = claims[fname]
        health = compute_health(old_claim, now_dt)
        if health != "amber":
            raise BoardError(f"Cannot take over '{claim_id}': claim is {health}, not amber.")

        target_branch = str(old_claim["branch"])
        latest_commit = git_ops.latest_branch_commit_time(cwd, target_branch, remote)
        if latest_commit is not None and (now_epoch - latest_commit) < config.AMBER_AFTER_SECONDS:
            mins_ago = max(0, (now_epoch - latest_commit) // 60)
            raise BoardError(
                f"Cannot take over '{claim_id}': branch '{target_branch}' had a commit "
                f"{mins_ago} min ago (within 2 h)."
            )

        claims.pop(fname)
        existing_ids = {str(c.get("id", "")) for c in claims.values()} | {str(old_claim["id"])}
        new_task = task or str(old_claim["task"])
        new_areas = (
            [normalize_area(a) for a in areas if a.strip()]
            if areas
            else list(old_claim.get("areas", []))
        )
        new_id = make_claim_id(canonical_agent, new_task, now_dt, existing_ids)
        stamp = format_iso(now_dt)
        new_claim = {
            "id": new_id,
            "agent": canonical_agent,
            "agentName": agent_name or "",
            "task": new_task,
            "branch": target_branch,
            "worktree": worktree if worktree is not None else old_claim.get("worktree", ""),
            "areas": new_areas,
            "state": "working",
            "startedAt": stamp,
            "heartbeatAt": stamp,
            "link": link or "",
            "takenOverFrom": old_claim["id"],
        }
        claims[f"{new_id}.json"] = new_claim
        new_log = prepend_log_line(
            log_md,
            f"- `{stamp}` **takeover** `{new_id}` by {canonical_agent} "
            f"from `{old_claim['id']}` ({old_claim['agent']}) on `{target_branch}`: {reason}",
        )
        return claims, new_log, f"takeover: {new_id} <- {old_claim['id']}", new_claim

    try:
        return _run_online_mutation(cwd, remote, board_branch, _mutate)
    except git_ops.OfflineError as exc:
        raise BoardError(
            "Offline: cannot take over a claim without reaching the remote board."
        ) from exc


def cmd_sweep(
    cwd: Path,
    *,
    dry_run: bool = False,
    offline: bool = False,
    now: datetime | None = None,
    remote: str = config.REMOTE_NAME,
    board_branch: str = config.BOARD_BRANCH,
) -> dict[str, Any]:
    """Release claims merged into main and report recent unclaimed branches."""
    now_dt = utc_now(now)
    now_epoch = int(now_dt.timestamp())

    if not offline:
        git_ops.fetch_remote_branches(cwd, remote)

    released_claims: list[dict[str, Any]] = []

    if not dry_run and not offline:

        def _mutate(
            claims: dict[str, dict[str, Any]], log_md: str
        ) -> tuple[dict[str, dict[str, Any]], str, str, dict[str, Any]] | None:
            to_release: list[str] = []
            for fname, claim in claims.items():
                if git_ops.is_branch_merged(
                    cwd,
                    str(claim["branch"]),
                    str(claim["startedAt"]),
                    config.MAIN_BRANCH,
                    remote,
                ):
                    to_release.append(fname)

            if not to_release:
                return None

            stamp = format_iso(now_dt)
            released_now: list[dict[str, Any]] = []
            for fname in sorted(to_release):
                removed = claims.pop(fname)
                released_now.append(removed)
                log_md = prepend_log_line(
                    log_md,
                    f"- `{stamp}` **release** `{removed['id']}` "
                    f"by {removed['agent']} on `{removed['branch']}` (sweep: merged into {config.MAIN_BRANCH})",
                )
            released_claims.clear()
            released_claims.extend(released_now)
            return (
                claims,
                log_md,
                f"sweep: released {len(released_now)} merged claim(s)",
                {"released": released_now},
            )

        try:
            _run_online_mutation(cwd, remote, board_branch, _mutate)
            ref = git_ops.resolve_board_ref(cwd, remote, board_branch)
            claims_after, _, _ = git_ops.read_board_state(cwd, ref) if ref else ({}, "", [])
        except git_ops.OfflineError:
            offline = True
            ref = git_ops.resolve_board_ref(cwd, remote, board_branch)
            claims_after, _, _ = git_ops.read_board_state(cwd, ref) if ref else ({}, "", [])
    else:
        ref = git_ops.resolve_board_ref(cwd, remote, board_branch)
        claims_after, _, _ = git_ops.read_board_state(cwd, ref) if ref else ({}, "", [])
        for claim in claims_after.values():
            if git_ops.is_branch_merged(
                cwd,
                str(claim["branch"]),
                str(claim["startedAt"]),
                config.MAIN_BRANCH,
                remote,
            ):
                released_claims.append(claim)

    active_branches = {str(c["branch"]) for c in claims_after.values()}
    unclaimed = git_ops.find_unclaimed_branches(
        cwd,
        active_branches=active_branches,
        now_epoch=now_epoch,
        main_branch=config.MAIN_BRANCH,
        board_branch=board_branch,
        remote=remote,
        lookback_seconds=config.UNCLAIMED_LOOKBACK_SECONDS,
    )
    return {
        "released": released_claims,
        "unclaimed": unclaimed,
        "offline": offline,
    }


def _recent_done_from_log(log_md: str, limit: int = 10) -> list[str]:
    done: list[str] = []
    for line in log_md.splitlines():
        if "**release**" in line or "**takeover**" in line:
            done.append(line)
            if len(done) >= limit:
                break
    return done


def cmd_list(
    cwd: Path,
    *,
    offline: bool = False,
    now: datetime | None = None,
    remote: str = config.REMOTE_NAME,
    board_branch: str = config.BOARD_BRANCH,
) -> dict[str, Any]:
    """Return green, amber, done, unclaimed, and pending items (works offline)."""
    now_dt = utc_now(now)
    now_epoch = int(now_dt.timestamp())
    used_offline = offline

    if not offline:
        try:
            ref = git_ops.fetch_board(cwd, remote, board_branch)
            git_ops.fetch_remote_branches(cwd, remote)
        except git_ops.OfflineError:
            used_offline = True
            ref = git_ops.resolve_board_ref(cwd, remote, board_branch)
    else:
        ref = git_ops.resolve_board_ref(cwd, remote, board_branch)

    if not ref:
        return {
            "mergeLock": {"lock": None, "health": "free", "text": "free"},
            "green": [],
            "amber": [],
            "done": [],
            "unclaimed": [],
            "pending": load_pending(cwd),
            "offline": used_offline,
        }

    claims, log_md, _ = git_ops.read_board_state(cwd, ref)
    merge_lock = git_ops.read_merge_lock(cwd, ref)
    green: list[dict[str, Any]] = []
    amber: list[dict[str, Any]] = []
    for claim in sorted(claims.values(), key=lambda c: str(c.get("startedAt", ""))):
        health = compute_health(claim, now_dt)
        if health == "amber":
            amber.append(claim)
        elif health == "green":
            green.append(claim)

    active_branches = {str(c["branch"]) for c in claims.values()}
    unclaimed = git_ops.find_unclaimed_branches(
        cwd,
        active_branches=active_branches,
        now_epoch=now_epoch,
        main_branch=config.MAIN_BRANCH,
        board_branch=board_branch,
        remote=remote,
        lookback_seconds=config.UNCLAIMED_LOOKBACK_SECONDS,
    )
    return {
        "mergeLock": {
            "lock": merge_lock,
            "health": compute_lock_health(merge_lock, now_dt),
            "text": describe_lock(merge_lock, now_dt) if merge_lock else "free",
        },
        "green": green,
        "amber": amber,
        "done": _recent_done_from_log(log_md),
        "unclaimed": unclaimed,
        "pending": load_pending(cwd),
        "offline": used_offline,
    }


def cmd_check_commit(
    cwd: Path,
    *,
    remote: str = config.REMOTE_NAME,
    board_branch: str = config.BOARD_BRANCH,
) -> tuple[bool, str]:
    """Verify the current branch has an active claim before allowing a commit."""
    branch = git_ops.current_branch(cwd)
    if not branch or branch in (config.MAIN_BRANCH, board_branch):
        return True, ""

    ref = git_ops.resolve_board_ref(cwd, remote, board_branch)
    if ref:
        claims, _, _ = git_ops.read_board_state(cwd, ref)
        if _find_claim_filename(claims, branch=branch):
            return True, ""

    try:
        ref = git_ops.fetch_board(cwd, remote, board_branch)
        claims, _, _ = git_ops.read_board_state(cwd, ref)
        if _find_claim_filename(claims, branch=branch):
            return True, ""
    except git_ops.GitError:
        pass

    msg = (
        f"agent-board: branch '{branch}' has no active claim.\n"
        f"Claim it before committing:\n"
        f'  python -m tools.agent_board claim --agent <YourAgent> --task "<task>" '
        f"--areas <paths> --branch {branch}"
    )
    return False, msg


def cmd_install_hooks(cwd: Path) -> Path:
    """Configure git core.hooksPath to .githooks in the repository."""
    root = git_ops.repo_root(cwd)
    git_ops.run_git(["config", "core.hooksPath", ".githooks"], root)
    return root / ".githooks"


# ---------------------------------------------------------------------------
# Merge lock: one merge at a time, stored at locks/merge.json on the board.
# ---------------------------------------------------------------------------


def compute_lock_health(lock: dict[str, Any] | None, now: datetime) -> str:
    """Return 'free', 'green', or 'amber' (silent for longer than the lock's minutes)."""
    if lock is None:
        return "free"
    heartbeat_raw = lock.get("heartbeatAt") or lock.get("takenAt")
    if not heartbeat_raw:
        return "amber"
    elapsed = (utc_now(now) - parse_iso(str(heartbeat_raw))).total_seconds()
    return "amber" if elapsed > _lock_minutes(lock) * 60 else "green"


def _lock_minutes(lock: dict[str, Any]) -> int:
    """How long this lock may be silent. A lock without a usable value gets the default."""
    minutes = lock.get("minutes")
    if type(minutes) is int and 0 < minutes <= config.MERGE_LOCK_MAX_MINUTES:
        return minutes
    return config.MERGE_LOCK_MINUTES


def _lock_age_text(lock: dict[str, Any], now: datetime) -> str:
    heartbeat_raw = lock.get("heartbeatAt") or lock.get("takenAt")
    if not heartbeat_raw:
        return "no heartbeat"
    minutes = int((utc_now(now) - parse_iso(str(heartbeat_raw))).total_seconds() // 60)
    return f"last heartbeat {max(0, minutes)} min ago"


def describe_lock(lock: dict[str, Any], now: datetime) -> str:
    """One line naming the holder, PR, branch and heartbeat age."""
    name = f" ({lock['agentName']})" if lock.get("agentName") else ""
    return (
        f"{lock.get('holder', '?')}{name} for PR #{lock.get('pr', '?')} "
        f"on '{lock.get('branch', '?')}', {_lock_age_text(lock, now)} "
        f"(can be taken over after {_lock_minutes(lock)} min of silence)"
    )


def _validate_pr(pr: int | str) -> int:
    try:
        number = int(str(pr).lstrip("#"))
    except ValueError as exc:
        raise BoardError(f"--pr must be a pull request number, not '{pr}'.") from exc
    if number <= 0:
        raise BoardError(f"--pr must be a positive number, not '{pr}'.")
    return number


def _is_lock_holder(lock: dict[str, Any], *, branch: str | None, pr: int | None) -> bool:
    if pr is not None:
        return int(lock.get("pr", 0)) == pr
    return bool(branch) and lock.get("branch") == branch


def _check_minutes(minutes: int) -> None:
    if not 0 < minutes <= config.MERGE_LOCK_MAX_MINUTES:
        raise BoardError(
            f"--minutes must be from 1 to {config.MERGE_LOCK_MAX_MINUTES}, not {minutes}."
        )


def cmd_merge_lock_take(
    cwd: Path,
    *,
    agent: str,
    pr: int | str,
    branch: str | None = None,
    agent_name: str | None = None,
    minutes: int = config.MERGE_LOCK_MINUTES,
    now: datetime | None = None,
    remote: str = config.REMOTE_NAME,
    board_branch: str = config.BOARD_BRANCH,
) -> dict[str, Any]:
    """Take the merge lock for a PR. Refused if anyone holds it. Online only."""
    _check_minutes(minutes)
    canonical_agent = validate_agent(agent)
    pr_number = _validate_pr(pr)
    now_dt = utc_now(now)
    target_branch = branch or git_ops.current_branch(cwd)
    if not target_branch:
        raise BoardError("Cannot take the merge lock from a detached HEAD without --branch.")
    if target_branch in (config.MAIN_BRANCH, board_branch):
        raise BoardError(f"Cannot take the merge lock for protected branch '{target_branch}'.")

    def _mutate(
        claims: dict[str, dict[str, Any]], log_md: str, lock: dict[str, Any] | None
    ) -> tuple[dict[str, dict[str, Any]], str, Any, str, Any]:
        if lock is not None:
            raise BoardError(f"Merge lock is held by {describe_lock(lock, now_dt)}.")
        stamp = format_iso(now_dt)
        new_lock = {
            "holder": canonical_agent,
            "agentName": agent_name or "",
            "pr": pr_number,
            "branch": target_branch,
            "takenAt": stamp,
            "heartbeatAt": stamp,
            "minutes": minutes,
            "takenOverFrom": None,
        }
        new_log = prepend_log_line(
            log_md,
            f"- `{stamp}` **merge-lock take** by {canonical_agent}"
            f"{' (' + agent_name + ')' if agent_name else ''} "
            f"for PR #{pr_number} on `{target_branch}`",
        )
        return claims, new_log, new_lock, f"merge-lock: take PR #{pr_number}", new_lock

    try:
        return _run_board_mutation(cwd, remote, board_branch, _mutate)
    except git_ops.OfflineError as exc:
        raise BoardError(
            "Offline: cannot take the merge lock without reaching the remote board. "
            "You do not hold it."
        ) from exc


def cmd_merge_lock_beat(
    cwd: Path,
    *,
    branch: str | None = None,
    pr: int | str | None = None,
    minutes: int | None = None,
    now: datetime | None = None,
    remote: str = config.REMOTE_NAME,
    board_branch: str = config.BOARD_BRANCH,
) -> dict[str, Any]:
    """Refresh the merge lock heartbeat. Only the holder's branch (or --pr) may.

    ``minutes`` changes how long the lock may be silent; None keeps the stored value.
    """
    if minutes is not None:
        _check_minutes(minutes)
    now_dt = utc_now(now)
    pr_number = _validate_pr(pr) if pr is not None else None
    target_branch = branch or git_ops.current_branch(cwd)

    def _mutate(
        claims: dict[str, dict[str, Any]], log_md: str, lock: dict[str, Any] | None
    ) -> tuple[dict[str, dict[str, Any]], str, Any, str, Any]:
        if lock is None:
            raise BoardError("Merge lock is free: nothing to beat.")
        if not _is_lock_holder(lock, branch=target_branch, pr=pr_number):
            raise BoardError(
                f"Not the holder: merge lock is held by {describe_lock(lock, now_dt)}."
            )
        lock["heartbeatAt"] = format_iso(now_dt)
        if minutes is not None:
            lock["minutes"] = minutes
        return claims, log_md, lock, f"merge-lock: beat PR #{lock['pr']}", lock

    try:
        return _run_board_mutation(cwd, remote, board_branch, _mutate)
    except git_ops.OfflineError as exc:
        raise BoardError(
            "Offline: merge lock heartbeat not sent. Retry `merge-lock beat` when online."
        ) from exc


def cmd_merge_lock_release(
    cwd: Path,
    *,
    branch: str | None = None,
    pr: int | str | None = None,
    reason: str | None = None,
    now: datetime | None = None,
    remote: str = config.REMOTE_NAME,
    board_branch: str = config.BOARD_BRANCH,
) -> dict[str, Any]:
    """Release the merge lock. Only the holder's branch (or --pr). Online only, never queued."""
    now_dt = utc_now(now)
    pr_number = _validate_pr(pr) if pr is not None else None
    target_branch = branch or git_ops.current_branch(cwd)

    def _mutate(
        claims: dict[str, dict[str, Any]], log_md: str, lock: dict[str, Any] | None
    ) -> tuple[dict[str, dict[str, Any]], str, Any, str, Any]:
        if lock is None:
            raise BoardError("Merge lock is already free.")
        if not _is_lock_holder(lock, branch=target_branch, pr=pr_number):
            raise BoardError(
                f"Not the holder: merge lock is held by {describe_lock(lock, now_dt)}."
            )
        stamp = format_iso(now_dt)
        reason_suffix = f" ({reason})" if reason else ""
        new_log = prepend_log_line(
            log_md,
            f"- `{stamp}` **merge-lock release** by {lock['holder']} "
            f"for PR #{lock['pr']} on `{lock['branch']}`{reason_suffix}",
        )
        return (
            claims,
            new_log,
            None,
            f"merge-lock: release PR #{lock['pr']}",
            {"status": "released", "lock": lock},
        )

    try:
        return _run_board_mutation(cwd, remote, board_branch, _mutate)
    except git_ops.OfflineError as exc:
        raise BoardError(
            "Offline: merge lock still held. Retry `merge-lock release` when online."
        ) from exc
    except BoardError as exc:
        if str(exc).startswith("Board push failed"):
            raise BoardError(f"Merge lock still held: {exc} Retry `merge-lock release`.") from exc
        raise


def cmd_merge_lock_takeover(
    cwd: Path,
    *,
    agent: str,
    pr: int | str,
    reason: str,
    branch: str | None = None,
    agent_name: str | None = None,
    now: datetime | None = None,
    remote: str = config.REMOTE_NAME,
    board_branch: str = config.BOARD_BRANCH,
) -> dict[str, Any]:
    """Take over an amber merge lock (silent for longer than its minutes). Online only."""
    canonical_agent = validate_agent(agent)
    pr_number = _validate_pr(pr)
    now_dt = utc_now(now)
    if not reason.strip():
        raise BoardError("A --reason is required for takeover.")
    target_branch = branch or git_ops.current_branch(cwd)
    if not target_branch:
        raise BoardError("Cannot take the merge lock from a detached HEAD without --branch.")
    if target_branch in (config.MAIN_BRANCH, board_branch):
        raise BoardError(f"Cannot take the merge lock for protected branch '{target_branch}'.")

    def _mutate(
        claims: dict[str, dict[str, Any]], log_md: str, lock: dict[str, Any] | None
    ) -> tuple[dict[str, dict[str, Any]], str, Any, str, Any]:
        if lock is None:
            raise BoardError("Merge lock is free: use `merge-lock take` instead.")
        health = compute_lock_health(lock, now_dt)
        if health != "amber":
            raise BoardError(
                f"Cannot take over: merge lock is {health}, held by {describe_lock(lock, now_dt)}."
            )
        stamp = format_iso(now_dt)
        previous = f"{lock['holder']} PR #{lock['pr']} on {lock['branch']}"
        new_lock = {
            "holder": canonical_agent,
            "agentName": agent_name or "",
            "pr": pr_number,
            "branch": target_branch,
            "takenAt": stamp,
            "heartbeatAt": stamp,
            "minutes": config.MERGE_LOCK_MINUTES,
            "takenOverFrom": previous,
        }
        new_log = prepend_log_line(
            log_md,
            f"- `{stamp}` **merge-lock takeover** by {canonical_agent} "
            f"for PR #{pr_number} on `{target_branch}` from {previous}: {reason}",
        )
        return (
            claims,
            new_log,
            new_lock,
            f"merge-lock: takeover PR #{pr_number} <- PR #{lock['pr']}",
            new_lock,
        )

    try:
        return _run_board_mutation(cwd, remote, board_branch, _mutate)
    except git_ops.OfflineError as exc:
        raise BoardError(
            "Offline: cannot take over the merge lock without reaching the remote board."
        ) from exc


def cmd_merge_lock_status(
    cwd: Path,
    *,
    offline: bool = False,
    now: datetime | None = None,
    remote: str = config.REMOTE_NAME,
    board_branch: str = config.BOARD_BRANCH,
) -> dict[str, Any]:
    """Return the merge lock, its health (free/green/amber) and whether it was read offline."""
    now_dt = utc_now(now)
    used_offline = offline
    ref: str | None
    if not offline:
        try:
            ref = git_ops.fetch_board(cwd, remote, board_branch)
        except git_ops.OfflineError:
            used_offline = True
            ref = git_ops.resolve_board_ref(cwd, remote, board_branch)
    else:
        ref = git_ops.resolve_board_ref(cwd, remote, board_branch)
    lock = git_ops.read_merge_lock(cwd, ref) if ref else None
    return {
        "lock": lock,
        "health": compute_lock_health(lock, now_dt),
        "text": describe_lock(lock, now_dt) if lock else "free",
        "offline": used_offline,
    }
