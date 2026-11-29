"""[INPUT]: 项目会话消息、派发回执与原批次的恢复证据。
[OUTPUT]: 为 Work 排列派发回复及其批次结果，展示受阻任务的下一步。
[POS]: Task Assistant 的只读投影。
[PROTOCOL]: Update this header on change, then check AGENTS.md
"""

from collections.abc import Mapping, Sequence
import re
from typing import Any

def assistant_timeline(session: Mapping[str, object]) -> list[dict[str, Any]]:
    items = [
        {
            **dict(item),
            "id": _text(item.get("message_id")) or _text(item.get("id")),
            "timestamp": _text(item.get("created_at")) or _text(item.get("timestamp")),
            "kind": _text(item.get("kind")) or "conversation",
            "details": dict(item.get("details", {}) or {}),
            "refs": list(item.get("refs", []) or []),
        }
        for item in session.get("timeline", [])
        if isinstance(item, Mapping)
        and (item.get("event") != "manager_task_delegated" or _text(item.get("content")))
    ]
    batches = session.get("project_task_batches", {})
    shown = set()
    for item in reversed(items):
        if not item["id"].startswith("batch-result:"):
            continue
        run_id = item["details"].get("run_id")
        batch = batches.get(run_id)
        if run_id in shown or not batch or batch.get("status") != "blocked":
            continue
        attempt = batch.get("current_recovery_attempt", "initial")
        result_id = f"batch-result:{run_id}:{attempt}"
        if item["id"] in {result_id, result_id + ":worker-results"}:
            text = _text(item.get("content"))
            message = batch_blocker_message(batch, chinese=uses_chinese(text))
            item["content"] = f"{message}\n\n{text}" if text else message
            shown.add(run_id)
    return _order_delegated_results(dedupe_timeline(items), session, batches)


def _order_delegated_results(items, session, batches):
    """Keep fast batch results visible, then place them below their own Manager reply."""
    receipts = (session.get("manager_app_server") or {}).get("tool_receipts") or {}
    if not receipts:
        return items
    replies = {item["id"]: index for index, item in enumerate(items)
               if item["id"].startswith("reply:") and item.get("event") == "conversation_replied"
               and item["details"].get("native_manager") is True}
    after_reply = {}
    chronological = []
    for index, item in enumerate(items):
        chronological.append(item)
        if not item["id"].startswith("batch-result:") or item.get("event") != "conversation_replied":
            continue
        run_id = item["details"].get("run_id")
        batch = batches.get(run_id) or {}
        receipt = receipts.get(batch.get("manager_operation_id")) or {}
        result = receipt.get("result") or {}
        if (not item["id"].startswith(f"batch-result:{run_id}:") or receipt.get("tool") != "goodteam_delegate"
                or result.get("run_id", run_id) != run_id):
            continue
        reply_id = next((f"reply:{logical_id}" for logical_id in reversed(receipt.get("logical_ids", []))
                         if replies.get(f"reply:{logical_id}", -1) > index), None)
        if reply_id:
            after_reply.setdefault(reply_id, []).append(item)
            chronological.pop()

    ordered = []
    for item in chronological:
        following = after_reply.get(item["id"], [])
        if following:
            text = _text(item.get("content"))
            note = ("这条回复记录了当时的派发信息。任务的实际执行状态见下方批次结果。" if uses_chinese(text) else
                    "This reply records the dispatch. See the batch result below for the actual execution status.")
            item = {**item, "content": f"{note}\n\n{text}"}
        ordered.append(item)
        ordered.extend(following)
    return ordered


def uses_chinese(text: str) -> bool:
    return re.search(r"[\u3400-\u9fff]", text) is not None


def git_baseline_notice(task_ids: Sequence[str], *, chinese: bool, before_start: bool = False) -> str:
    tasks = ", ".join(task_ids)
    if chinese:
        state = "Worker 未启动。" if before_start else "派发时 Git 未找到项目仓库。"
        return (f"{tasks} 受阻，{state}本次任务需要有效的 Git 初始提交。"
                "请在工作页打开「Git 基线与恢复」，检查并确认初始提交。原任务已保留。")
    state = "Its Worker did not start." if before_start else "Git could not find the project repository during dispatch."
    return (f"Dispatch blocked for {tasks}. {state} This task requires an initial Git commit. "
            "Open Git baseline and recovery in Work to check and establish it. The original task is retained.")


def batch_blocker_message(batch: Mapping[str, Any], *, chinese: bool = False) -> str:
    # Recognize the host's recorded Git preparation error without exposing raw logs.
    if _text(batch.get("error")).startswith("Dispatch Git rev-parse failed: fatal: not a git repository"):
        tracks = batch.get("tracks") or []
        if tracks and not batch.get("worker_setup") and all(track.get("execution_policy") == "read_only" for track in tracks):
            tasks = ", ".join(batch["task_ids"])
            return (f"{tasks} 曾在准备 Git 工作区时受阻。只读任务现在可以使用目录快照；核对原 Worker 的启动记录后可继续原批次。"
                    if chinese else f"Git preparation blocked {tasks}. Read-only tasks can now use a directory snapshot. "
                    "Check the original Worker start records before resuming the same batch.")
        return git_baseline_notice(batch["task_ids"], chinese=chinese)
    recovery = batch.get("recovery") or {}
    if not recovery or recovery.get("unknown_task_ids"):
        return ("批次已受阻，目前无法确认 Worker 是否已结束。请在原批次核对实际执行状态，再决定如何恢复。" if chinese else
                "The batch is blocked and its Worker outcome is unconfirmed. Inspect the original batch's Worker status before recovery.")
    if recovery.get("retryable_task_ids"):
        tasks = ", ".join(recovery["retryable_task_ids"])
        return (f"{tasks} 执行失败。请查看原批次的 Worker 报告并处理失败原因。「处理批次阻塞」会显示可用的恢复操作。" if chinese else
                f"{tasks} failed. Inspect the original Worker reports and address the failure. Resolve batch failure shows the available recovery actions.")
    if (batch.get("integration") or {}).get("reason") == "file_collisions":
        return ("多个 Worker 修改了相同文件，候选结果无法集成。请查看原批次中冲突的文件并处理重叠改动。" if chinese else
                "Workers changed the same files, so their results could not be combined. Inspect and resolve the file collisions in the original batch.")
    return ("批次已受阻。请查看原批次的 Worker 结果和可用恢复操作。" if chinese else
            "The batch is blocked. Open the original batch to inspect its Worker results and available recovery actions.")


def dedupe_timeline(items: Sequence[Mapping[str, object]]) -> list[dict[str, Any]]:
    seen: set[str] = set()
    result: list[dict[str, Any]] = []
    for raw in items:
        item = dict(raw)
        identifier = _text(item.get("id"))
        if not identifier or identifier in seen:
            continue
        seen.add(identifier)
        result.append(item)
    # Stable source order breaks ties for legacy records with equal or missing
    # timestamps; sorting by id could place the final outcome before the request.
    return sorted(result, key=lambda item: _text(item.get("timestamp")))


def _text(value):
    return str(value or "").strip()
