"""[INPUT]: 项目会话消息与草稿事件。
[OUTPUT]: 提取当前草稿的原始用户请求。
[POS]: 限制 Manager 任务输入引用的消息范围。
[PROTOCOL]: Update this header on change, then check AGENTS.md
"""

from goodteam_os.manager_execution import ManagerExecutionError


_INTAKE_BOUNDARIES = {
    "task_proposed", "task_revised", "task_draft_edited", "task_withdrawn",
    "task_confirmed", "queued_task_batch_confirmed",
    "queued_task_selected",
}
MAX_INTAKE_MESSAGES = 24
MAX_INTAKE_CHARS = 32_000


def intake_source_messages(session, *, current_message_id=""):
    """Expose complete, bounded source messages, never earlier task contracts."""
    messages = []
    size = 0
    for item in reversed(session.get("timeline", [])):
        if item.get("event") in _INTAKE_BOUNDARIES:
            break
        if item.get("actor") != "user" or item.get("run_id") or item.get("event"):
            continue
        content = item.get("content", "")
        if len(messages) >= MAX_INTAKE_MESSAGES or size + len(content) > MAX_INTAKE_CHARS:
            break
        messages.append({"message_id": item["message_id"], "content": content})
        size += len(content)
    messages.reverse()
    if current_message_id and not any(item["message_id"] == current_message_id for item in messages):
        current = next((item for item in session.get("timeline", []) if item.get("message_id") == current_message_id
                        and item.get("actor") == "user" and not item.get("run_id") and not item.get("event")), None)
        if current and len(current.get("content", "")) <= MAX_INTAKE_CHARS:
            messages.append({"message_id": current_message_id, "content": current["content"]})
    return messages


def native_intake_sources(session, logical_ids):
    """Read the intake window as of the last accepted input in this native turn."""
    timeline = session.get("timeline", [])
    current = set(logical_ids)
    for index in range(len(timeline) - 1, -1, -1):
        item = timeline[index]
        if item.get("actor") == "user" and item.get("message_id") in current:
            sources = intake_source_messages({**session, "timeline": timeline[:index + 1]},
                                            current_message_id=item["message_id"])
            return [row for row in sources if row["message_id"] not in session.get("external_inputs", {})]
    return []


def selected_workspace_references(session, sources):
    """Resolve distinct accepted handoffs in project conversation order."""
    selected = {item["message_id"]: item["content"] for item in sources}
    requests = session.get("assistant_requests", {})
    references = {}
    messages = size = 0
    for item in session.get("timeline", []):
        identifier = item["message_id"]
        if identifier in selected:
            request = requests.get(identifier, {})
            reference = request.get("workspace_reference")
            if request.get("text") == selected[identifier] and reference:
                key = (reference["workspace_session_id"], reference["operation_id"])
                if key in references:
                    if reference != references[key]:
                        raise ValueError("The selected workspace handoff has conflicting original messages.")
                    continue
                messages += len(reference["messages"])
                size += sum(len(source["content"]) for source in reference["messages"])
                if messages > MAX_INTAKE_MESSAGES or size > MAX_INTAKE_CHARS:
                    raise ValueError("Selected workspace handoffs exceed 24 messages or 32,000 characters. "
                                     "Select fewer handoffs for this assignment.")
                references[key] = reference
    return list(references.values())


def resolve_intake_sources(session, message_id, intake):
    """Resolve model-selected IDs to exact human text before any draft mutation."""
    if not intake:
        # Completed legacy model jobs and builtin runtimes have no intake data.
        return None
    selected = intake.get("source_message_ids", [])
    available = intake_source_messages(session, current_message_id=message_id)
    known = {item["message_id"] for item in available}
    if (not isinstance(selected, list) or not all(isinstance(item, str) for item in selected)
            or message_id not in selected or len(set(selected)) != len(selected)
            or not set(selected).issubset(known)):
        raise ManagerExecutionError("The task draft must reference current, visible user messages.")
    return [item for item in available if item["message_id"] in selected]


def mark_draft_needs_clarification(store, intake):
    if not intake or intake.get("ready") is not False:
        return

    def mutate(session):
        proposal = dict(session.get("proposed_task") or {})
        if not proposal or proposal.get("confirmed") or proposal.get("status") == "cancelled":
            return session
        if not proposal.get("needs_clarification"):
            proposal.update(needs_clarification=True, revision=proposal["revision"] + 1)
            session["proposed_task"] = proposal
        return session

    store._mutate(mutate)
