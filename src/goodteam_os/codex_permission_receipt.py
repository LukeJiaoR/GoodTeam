"""Read a bounded projection of Codex's native per-Worker session logs."""
import json
from pathlib import Path


def _records(path):
    try:
        if path.is_symlink() or path.stat().st_size > 32 * 1024 * 1024:
            return
        with path.open(encoding="utf-8") as handle:
            for line in handle:
                record = _object(line)
                if record:
                    yield record
    except (OSError, UnicodeError):
        return


def _object(value):
    try:
        result = json.loads(value)
    except (TypeError, ValueError):
        return {}
    return result if isinstance(result, dict) else {}


def native_permission_observation(job_root: Path, stdout: str, cwd: Path):
    thread_ids = {item.get("thread_id") for line in stdout.splitlines()
                  if (item := _object(line)).get("type") == "thread.started"
                  and isinstance(item.get("thread_id"), str)}
    if len(thread_ids) != 1:
        return {}
    thread_id = next(iter(thread_ids))
    settings = {}
    sandbox = None
    decisions = []
    reviewer_session_seen = False
    root = job_root / ".codex-home" / "sessions"
    if root.is_symlink():
        return {}
    for path in sorted(root.glob("*/*/*/rollout-*.jsonl"))[-32:]:
        events = _records(path)
        first = next(events, {})
        meta = first.get("payload")
        if first.get("type") != "session_meta" or not isinstance(meta, dict):
            continue
        if meta.get("id") == thread_id and meta.get("source") == "exec" and meta.get("cwd") == str(cwd):
            for event in events:
                payload = event.get("payload")
                if not isinstance(payload, dict):
                    continue
                if event.get("type") == "turn_context" and payload.get("cwd") == str(cwd):
                    policy = payload.get("sandbox_policy")
                    if isinstance(policy, dict) and policy.get("type") in ("workspace-write", "read-only", "danger-full-access"):
                        sandbox = policy["type"]
                if (event.get("type") == "event_msg" and payload.get("type") == "thread_settings_applied"
                        and payload.get("thread_id") == thread_id):
                    value = payload.get("thread_settings")
                    if isinstance(value, dict):
                        settings = value
        elif meta.get("thread_source") == "guardian_review" and meta.get("parent_thread_id") == thread_id:
            reviewer_session_seen = True
            for event in events:
                payload = event.get("payload")
                if isinstance(payload, dict) and payload.get("type") == "task_complete" and event.get("type") == "event_msg":
                    outcome = _object(payload.get("last_agent_message")).get("outcome")
                    if outcome in ("allow", "deny"):
                        decisions.append((str(event.get("timestamp", "")), outcome))
    if not settings and sandbox is None:
        return {}
    observed = {}
    if reviewer_session_seen:
        observed["approval_decisions"] = [decision for _, decision in sorted(decisions, key=lambda item: item[0])]
    if sandbox is not None:
        observed["sandbox"] = sandbox
    if settings.get("approval_policy") in ("on-request", "never", "untrusted", "on-failure"):
        observed["approval_policy"] = settings["approval_policy"]
    if settings.get("approvals_reviewer") in ("auto_review", "user"):
        observed["approvals_reviewer"] = settings["approvals_reviewer"]
    return observed
