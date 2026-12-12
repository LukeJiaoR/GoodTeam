"""[INPUT]: 项目任务账、任务摘要与会话。
[OUTPUT]: 绑定原任务卡的队列提案、校验、待确认条目及旧搜索授权撤销记录。
[POS]: Manager 与人工请求共用的队列。
[PROTOCOL]: Update this header on change, then check AGENTS.md
"""

from datetime import UTC, datetime
from hashlib import sha256
import json
from uuid import uuid4

from goodteam_os.assistant_requests import conversation_lock, response
from goodteam_os.task_assistant_session import TaskAssistantSessionStore
from goodteam_os.tasks import LocalTaskStore, task_evidence_digest


QUEUE_ACTIONS = {"queue_task", "edit_queued_task", "discard_queued_task", "select_queued_task", "configure_queued_search"}


def handle_queue_action(service, *, project_key, root, request):
    store = TaskAssistantSessionStore(service.workspace, project_key)
    action = request.get("action")
    if action not in QUEUE_ACTIONS:
        raise ValueError("Unknown task queue action")
    with conversation_lock(store):
        if action == "configure_queued_search":
            configure_queued_search(store, root, project_key, request)
            return response(service, project_key, root)
        if action == "select_queued_task":
            queued = next(
                (item for item in store.read().get("queued_task_proposals", [])
                 if item.get("id") == request.get("proposal_id")), None
            )
            if queued is not None and queued.get("status") == "queued":
                require_queued_project_task(root, project_key, queued)
        store._mutate(lambda session: _apply(session, request))
        return response(service, project_key, root)


def _apply(session, request):
    action = request["action"]
    queue = session.setdefault("queued_task_proposals", [])
    timeline = session["timeline"]
    timestamp = datetime.now(UTC).isoformat()
    if action in {"queue_task", "edit_queued_task"}:
        text, message_id = request.get("text"), request.get("message_id")
        if not isinstance(text, str) or not text.strip() or not isinstance(message_id, str) or not message_id.strip():
            raise ValueError("Nonempty task text and a message ID are required.")
        identity = {key: request.get(key) for key in ("action", "proposal_id", "expected_revision")}
        previous = next((item for item in timeline if item.get("message_id") == message_id), None)
        if previous:
            if previous.get("content") == text and previous.get("details", {}).get("queue_action") == identity:
                return session
            raise ValueError("message_id is already used with different content or context")
    if action == "queue_task":
        proposal = {"id": uuid4().hex, "exact_request": text, "revision": 1,
                    "source_message_ids": [message_id], "status": "queued", "confirmed": False,
                    "run_id": "", "created_at": timestamp}
        queue.append(proposal)
    else:
        proposal = next((item for item in queue if item["id"] == request.get("proposal_id")), None)
        if proposal is None or type(request.get("expected_revision")) is not int or proposal["revision"] != request["expected_revision"]:
            raise ValueError("Queued task changed. Reload the latest revision.")
        if action == "select_queued_task" and proposal["status"] == "selected":
            if (session.get("proposed_task") or {}).get("id") == proposal["id"]:
                return session
        if action == "discard_queued_task" and proposal["status"] == "cancelled":
            return session
        if proposal["status"] != "queued":
            raise ValueError("Queued task is no longer available.")
        if action == "edit_queued_task":
            proposal.update(exact_request=text, revision=proposal["revision"] + 1,
                            source_message_ids=[*proposal["source_message_ids"], message_id])
            # Editing the Manager's exact task removes its source binding.
            # The result is ordinary human-authored work, not a prior decision.
            for field in ("project_task_id", "project_task_digest", "source_event_id", "web_search"):
                proposal.pop(field, None)
            proposal["source"] = "human_edited"
        elif action == "discard_queued_task":
            proposal["status"] = "cancelled"
        else:
            current = session.get("proposed_task") or {}
            if current and current.get("status") != "cancelled":
                raise ValueError("Resolve the current draft before selecting another task.")
            session["proposed_task"] = {**proposal, "status": "draft"}
            session["status"] = "waiting_for_human"
            proposal["status"] = "selected"
    if action in {"queue_task", "edit_queued_task"}:
        timeline.append({"message_id": message_id, "actor": "user", "content": text, "created_at": timestamp,
                         "event": "queued_task_request", "details": {"queue_action": identity, "proposal_id": proposal["id"]}})
    timeline.append({"message_id": f"queue:{proposal['id']}:{proposal['revision']}:{action}", "actor": "system",
                     "event": {"queue_task": "task_queued", "edit_queued_task": "queued_task_edited",
                               "discard_queued_task": "queued_task_discarded", "select_queued_task": "queued_task_selected"}[action],
                     "created_at": timestamp, "content": "", "details": {"proposal_id": proposal["id"]}})
    return session


def require_queued_project_task(root, project_key, proposal):
    """Revalidate an original Manager-selected task before batch execution.

    Ordinary human-typed drafts have no project_task_id and remain unchanged.
    A model recommendation is never an independent execution authorization.
    """
    task_id = proposal.get("project_task_id")
    if not task_id:
        return None
    from goodteam_os.project_iteration import _internal

    store = LocalTaskStore(root, project_key)
    tasks = store.list_tasks()
    matched = [task for task in tasks if task.get("id") == task_id]
    if len(matched) != 1:
        raise ValueError("The Manager-selected project task is no longer unique or available.")
    task = matched[0]
    if (_internal(task) or task.get("status") != "todo"
            or task.get("run_id")
            or task_evidence_digest(task) != proposal.get("project_task_digest")):
        raise ValueError("The Manager-selected task changed; obtain a new project recommendation.")
    known = {item.get("id"): item for item in tasks}
    if any(known.get(dep, {}).get("status") != "done" for dep in task.get("dependencies", [])):
        raise ValueError("The Manager-selected task has unfinished dependencies.")
    return task


def project_task_proposal(task, *, proposal_id, text, source, source_message_ids):
    return {
        "id": proposal_id, "exact_request": text, "revision": 1,
        "source": source, "source_message_ids": source_message_ids,
        "status": "queued", "confirmed": False, "run_id": "", "created_at": datetime.now(UTC).isoformat(),
        "project_task_id": task["id"], "project_task_digest": task_evidence_digest(task),
        **({"web_search": task["web_search"]} if task.get("web_search") is not None else {}),
    }


def _project_task_request(task):
    """Carry exact existing backlog work into the normal human-reviewable draft."""
    parts = [f"Project task {task['id']}: {task['title']}"]
    if task.get("description"):
        parts.append(str(task["description"]))
    criteria = task.get("acceptance_criteria") or []
    if criteria:
        parts.append("Acceptance criteria:\n" + "\n".join(f"- {item}" for item in criteria))
    domains = task.get("write_domains") or []
    if domains:
        parts.append("Declared write scope (must be independently enforced): " + ", ".join(domains))
    return "\n\n".join(parts)


def iteration_proposal_id(project_key, backlog_version, task_id):
    return sha256(f"{project_key}:{backlog_version}:{task_id}".encode("utf-8")).hexdigest()[:32]


def queue_manager_iteration_choice(*, workspace, project_key, root, expected_backlog_version,
                                   expected_choice_event_id=None, expected_task_ids=None):
    """One adapter: saved Manager picks become ordinary Task Assistant queue items.

    It writes the original task card and an unconfirmed queue entry. Queued
    work is not approved. Existing select -> confirm -> start handles authority.
    """
    from goodteam_os.project_iteration import (
        latest_iteration_choice, rank_project_backlog, validate_iteration_choice,
    )

    if (not isinstance(expected_backlog_version, str)
            or not expected_backlog_version.startswith("sha256:")
            or len(expected_backlog_version) != 71):
        raise ValueError("The current Manager backlog revision is required.")
    store = TaskAssistantSessionStore(workspace, project_key)
    tasks = LocalTaskStore(root, project_key)
    with conversation_lock(store):
        # Intake records future work; an active Goal does not own the queue.
        # Follow the existing Assistant->Task lock order, pinning task facts
        # until the atomic queue write completes. Other tasks may be queued
        # meanwhile; per-task digests later survive unrelated ledger updates.
        with tasks._lock():
            items = tasks._read()["tasks"]
            snapshot = rank_project_backlog(items, project_key, limit=None)
            if snapshot["version"] != expected_backlog_version:
                raise ValueError("The project backlog changed; refresh the Manager recommendation.")
            session = store.read()
            choice = latest_iteration_choice(session, snapshot)
            if choice is None or choice.get("status") != "recommended":
                raise ValueError("No current persisted Manager recommendation exists.")
            validated = validate_iteration_choice(snapshot, choice)
            if not validated["selected_task_ids"]:
                raise ValueError("A non-dispatch judgment cannot be queued.")
            known = {item["id"]: item for item in items}
            selected = [known[task_id] for task_id in validated["selected_task_ids"]]
            # Batch dispatch preserves read-only policy. The ordinary writing
            # Batch admission still rejects it at selection or confirmation.
            event_id = choice.get("source_event_id") or f"iteration-choice:{snapshot['version']}"
            if (expected_choice_event_id is not None and event_id != expected_choice_event_id
                    or expected_task_ids is not None and validated["selected_task_ids"] != expected_task_ids):
                raise ValueError("The Manager recommendation changed before its queue handoff.")
            if not any(
                item.get("message_id") == event_id and item.get("event") == "project_iteration_choice_recorded"
                for item in session.get("timeline", []) if isinstance(item, dict)
            ):
                raise ValueError("The Manager recommendation does not have its original session event.")
            prepared = []
            for task in selected:
                proposal_id = iteration_proposal_id(project_key, snapshot["version"], task["id"])
                # A recommendation is bound to its Manager event. Only human-authored text has source message IDs.
                proposal = project_task_proposal(task, proposal_id=proposal_id, text=_project_task_request(task),
                                                 source="manager_project_iteration", source_message_ids=[])
                proposal["source_event_id"] = event_id
                prepared.append(proposal)

            def append(session):
                queue = session.setdefault("queued_task_proposals", [])
                existing = {proposal.get("id"): proposal for proposal in queue}
                for proposal in prepared:
                    old = existing.get(proposal["id"])
                    if old is None:
                        queue.append(proposal)
                    elif (old.get("project_task_id") != proposal["project_task_id"]
                          or old.get("project_task_digest") != proposal["project_task_digest"]):
                        raise ValueError("An existing queued task has conflicting Manager evidence.")
                event_key = f"iteration-queued:{snapshot['version']}"
                if not any(item.get("message_id") == event_key for item in session["timeline"]):
                    session["timeline"].append({
                        "message_id": event_key,
                        "actor": "system",
                        "event": "project_iteration_queued",
                        "content": "",
                        "created_at": datetime.now(UTC).isoformat(),
                        "details": {
                            "backlog_version": snapshot["version"],
                            "task_ids": validated["selected_task_ids"],
                            "proposal_ids": [item["id"] for item in prepared],
                            "execution_started": False,
                        },
                    })
                return session

            updated = store._mutate(append)
    return {
        "status": "queued_for_project_batch",
        "queued_task_ids": validated["selected_task_ids"],
        "queued_proposal_ids": [proposal["id"] for proposal in prepared],
        "task_assistant_session": updated,
    }


def configure_queued_search(store, root, project_key, request):
    """Remove a retired capability from an unconfirmed original task.

    Caller owns the conversation lock. An interrupted write can finish only
    when restoring the old allowance reproduces the earlier task digest.
    """
    if request.get("confirmed") is not True or request.get("web_search", False) is not None:
        raise ValueError("Web Search has been retired. Confirm removal of the original allowance.")
    tasks = LocalTaskStore(root, project_key)
    with tasks._lock():
        session = store.read()
        proposal = next((item for item in session.get("queued_task_proposals", [])
                         if item["id"] == request.get("proposal_id")), None)
        if (proposal is None or proposal.get("status") not in {"queued", "selected"} or proposal.get("confirmed")
                or proposal.get("run_id") or proposal.get("batch_run_id")
                or type(request.get("expected_revision")) is not int
                or proposal["revision"] != request["expected_revision"] or not proposal.get("project_task_id")
                or any(proposal["id"] in batch.get("proposal_ids", [])
                       or proposal["project_task_id"] in batch.get("task_ids", [])
                       for batch in session.get("project_task_batches", {}).values())):
            raise ValueError("Reload the unconfirmed queued project task before removing retired Web Search.")
        draft = (session.get("proposed_task") or {}) if proposal["status"] == "selected" else None
        if draft is not None and (
                draft.get("status") not in {"draft", "confirmed"} or draft.get("run_id") or draft.get("batch_run_id")
                or draft.get("pending_change")
                or any(draft.get(key) != proposal.get(key) for key in (
                    "id", "revision", "project_task_id", "project_task_digest", "exact_request"))):
            raise ValueError("The selected draft no longer matches the unconfirmed queue revision.")
        allowance = proposal.get("web_search")
        if allowance is None:
            raise ValueError("The original task has no retired Web Search allowance to remove.")
        task = tasks.get_task(proposal["project_task_id"])
        ledger_already_updated = "web_search" not in task
        prior_task = {**task, "web_search": allowance} if ledger_already_updated else task
        if prior_task.get("web_search") != allowance or task_evidence_digest(prior_task) != proposal["project_task_digest"]:
            raise ValueError("The project task changed; obtain a new recommendation to remove retired Web Search.")
        updated = require_queued_project_task(root, project_key, {
            **proposal, "project_task_digest": task_evidence_digest(task),
        })
        updated.pop("web_search", None)
        original = None
        if not ledger_already_updated:
            original = tasks._read()
            ledger = {**original, "tasks": [updated if item["id"] == task["id"] else item for item in original["tasks"]]}
            tasks._write(ledger)
        try:
            text = proposal["exact_request"]
            if proposal.get("source") != "manager_conversation":
                text = text.removesuffix("\n\nExplicit Web Search allowance (not an amount budget): "
                                         + json.dumps(allowance, sort_keys=True))

            def apply(current):
                item = next(item for item in current["queued_task_proposals"] if item["id"] == proposal["id"])
                fields = {"project_task_digest": task_evidence_digest(updated), "exact_request": text,
                          "revision": proposal["revision"] + 1}
                item.update(fields)
                item.pop("web_search", None)
                details = {"proposal_id": item["id"], "execution_started": False}
                if draft is not None:
                    current["proposed_task"].update(fields)
                    current["proposed_task"].pop("web_search", None)
                    if draft.get("confirmed"):
                        details["revoked_draft_confirmation"] = {"revision": draft["revision"],
                            "selected_team_revision": draft.get("selected_team_revision")}
                        current["proposed_task"].update(confirmed=False, status="draft")
                        current["proposed_task"].pop("selected_team_revision", None)
                        current["status"] = "waiting_for_human"
                current["timeline"].append({"message_id": f"search-removed:{item['id']}:{item['revision']}",
                    "actor": "user", "event": "queued_search_removed", "content": text,
                    "created_at": datetime.now(UTC).isoformat(), "details": details})
                return current
            store._mutate(apply)
        except Exception:
            if original is not None:
                tasks._write(original)
            raise
