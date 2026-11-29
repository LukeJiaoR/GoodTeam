"""[INPUT]: 已绑定作业的本地报告、观察凭据和续跑值。
[OUTPUT]: 兼容旧格式的摘要、报告字段与原子观察保存。
[POS]: 两种观察共用保留逻辑，保留前重查原授权与归属，不调度或验收任务。
[PROTOCOL]: Update this header on change, then check AGENTS.md
"""
from hashlib import sha256
import json


def feedback_digest(value):
    return "sha256:" + sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def matches_observation(value, receipt, schema):
    return (isinstance(receipt, dict) and receipt.get("schema_version") == schema
            and receipt.get("continuation_id") == value.get("id")
            and receipt.get("authorization_digest") == value.get("authorization_digest")
            and receipt.get("receipt_id") == feedback_digest({k: v for k, v in receipt.items() if k != "receipt_id"}))


def read_worker_report(root, job_id, *, failed):
    from goodteam_os.memory_storage import read_bytes

    # Callers bind job_id before reading; neither a supplied path nor a symlink is trusted.
    raw = read_bytes(root / ".goodteam" / "workers" / "jobs" / job_id / "result.md", maximum=64 * 1024)
    if raw is None:
        return "", None, "missing"
    text = raw.decode("utf-8")
    return text, "sha256:" + sha256(raw).hexdigest(), ("partial" if failed else "present") if text.strip() else "empty"


def retain_observation(store, *, value, pending, receipt, key, project_config, root,
                       history_field, pending_field, reason, scope_error, receipt_error):
    from pathlib import Path
    from goodteam_os.goal_continuation import same_continuation_project
    from goodteam_os.project_outcome_discovery import _current

    def retain(session):
        current = _current(session, value)
        if (current.get("pending_batch") != pending or current.get("discovery_pending")
                or not same_continuation_project(current["authority"], Path(project_config), Path(root))):
            raise ValueError(scope_error)
        history = dict(current.get(history_field) or {})
        previous = history.get(key)
        if previous is not None and previous != receipt:
            raise ValueError(receipt_error)
        history[key] = receipt
        current.update({history_field: history, pending_field: key, "pending_batch": None, "reason": reason})
        return session

    return store._mutate(retain)["project_continuation"]
