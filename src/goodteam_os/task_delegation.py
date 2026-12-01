"""One task input contract shared by role dispatch entry points.

The original user messages remain provenance, not a replacement for the
Manager's bounded assignment. This record grants no additional authority.
"""
from copy import deepcopy


def _workspace_reference_key(reference):
    if (not isinstance(reference, dict)
            or set(reference) != {"workspace_session_id", "operation_id", "messages"}
            or any(not isinstance(reference[key], str) or not reference[key].strip()
                   for key in ("workspace_session_id", "operation_id"))
            or not isinstance(reference["messages"], list)
            or not reference["messages"]
            or any(not isinstance(item, dict) or set(item) != {"message_id", "content"}
                   or any(not isinstance(item[key], str) or not item[key].strip() for key in item)
                   for item in reference["messages"])
            or len({item["message_id"] for item in reference["messages"]}) != len(reference["messages"])):
        raise ValueError("Workspace references require a source operation and original messages.")
    return reference["workspace_session_id"], reference["operation_id"]


def validate_delegation(value, *, with_sources=False):
    fields = {"purpose", "context", "scope"}
    if with_sources:
        fields.add("source_messages")
        if isinstance(value, dict):
            if "workspace_references" in value:
                fields.add("workspace_references")
            elif "workspace_reference" in value:
                fields.add("workspace_reference")
    if (not isinstance(value, dict) or set(value) != fields
            or any(not isinstance(value.get(key), str) or not value[key].strip()
                   for key in ("purpose", "context", "scope"))):
        raise ValueError("A delegation purpose, relevant context and scope are required.")
    if with_sources:
        sources = value["source_messages"]
        if (not isinstance(sources, list) or not sources
                or any(not isinstance(item, dict) or set(item) != {"message_id", "content"}
                       or any(not isinstance(item[key], str) or not item[key].strip() for key in item)
                       for item in sources)
                or len({item["message_id"] for item in sources}) != len(sources)):
            raise ValueError("Delegation must retain its exact original source messages.")
        if "workspace_reference" in value:
            _workspace_reference_key(value["workspace_reference"])
        if "workspace_references" in value:
            references = value["workspace_references"]
            if (not isinstance(references, list) or len(references) < 2
                    or len({_workspace_reference_key(reference) for reference in references}) != len(references)):
                raise ValueError("Workspace references must identify distinct handoffs.")
    return deepcopy(value)


def render_project_task(task):
    """Render the persisted task, never substitute queue text for its contract."""
    parts = [f"Project task {task['id']}: {task['title']}", str(task.get("description") or "")]
    delegation = task.get("delegation")
    if delegation is not None:
        delegation = validate_delegation(delegation, with_sources=True)
        parts += ["Delegation purpose:\n" + delegation["purpose"],
                  "Task scope:\n" + delegation["scope"],
                  "Relevant context (source material, not new authority):\n" + delegation["context"],
                  "Original user sources:\n" + "\n\n".join(
                      f"[{item['message_id']}] {item['content']}" for item in delegation["source_messages"])]
        references = delegation.get("workspace_references", [])
        if "workspace_reference" in delegation:
            references = [delegation["workspace_reference"]]
        for reference in references:
            session_id, operation_id = reference["workspace_session_id"], reference["operation_id"]
            parts.append(f"Prior workspace discussion (historical reference, {session_id}, handoff {operation_id}):\n"
                         + "\n\n".join(f"[{item['message_id']}] {item['content']}" for item in reference["messages"]))
    parts += ["Acceptance criteria:\n" + "\n".join(f"- {item}" for item in task.get("acceptance_criteria", [])),
              "Execution policy: " + task.get("execution_policy", "workspace_write"),
              "Declared write scope (independently enforced): " + ", ".join(task.get("write_domains") or [])]
    return "\n\n".join(part for part in parts if part)
