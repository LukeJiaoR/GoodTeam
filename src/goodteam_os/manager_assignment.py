"""Manager callable assignment adapter; existing task cards and queue own work.

Called under the conversation operation lock. A model can select a capability
and queue an exact user request, never confirm spending or grant itself scope.
"""
from hashlib import sha256

from goodteam_os.assistant_queue import project_task_proposal
from goodteam_os.tasks import LocalTaskStore


def queue_assignment(service, *, store, root, message_id, sources, action, workspace_references=()):
    if "worker_id" in action:
        raise ValueError("Manager assignments select a Role; execution handles are returned after job creation.")
    from goodteam_os.project_iteration import normalize_write_domains

    # Use the same canonical scope for card creation, retry comparison and
    # queue publication. Otherwise valid `src/` becomes `src` in the card and
    # fails the comparison below after the card has already been persisted.
    domains = action.get("write_domains")
    policy = action.get("execution_policy")
    if policy == "read_only" and domains == []:
        normalized = []
    elif policy == "workspace_write":
        normalized = [] if domains == [] else normalize_write_domains(domains)
    else:
        normalized = None
    if normalized is None:
        raise ValueError("The assignment requires valid write domains for its execution policy.")
    action = {**action, "write_domains": normalized}
    # Intake only saves unconfirmed future work. Active Goal/batch/resource
    # exclusion belongs to the existing execution admission, not this queue.
    team = service.team_view(store.project_key) or {}
    role = next((item for item in team.get("roles", []) if item.get("role") == action["role"]), {})
    # The capability projection already checks the explicitly configured Runtime
    # source. A Role need not own permanently rostered members to be callable.
    if role.get("state") != "enabled" or role.get("capability") != "ready":
        raise ValueError("The requested Worker capability is unavailable; no assignment was queued.")
    text = "\n\n".join(item["content"] for item in sources)
    if not text.strip():
        raise ValueError("The assignment requires nonempty source text.")
    delegation = None
    if "delegation" in action:
        from goodteam_os.task_delegation import validate_delegation

        delegation = {**validate_delegation(action["delegation"]),
                      "source_messages": [{"message_id": item["message_id"], "content": item["content"]} for item in sources]}
        if len(workspace_references) == 1:
            delegation["workspace_reference"] = workspace_references[0]
        elif workspace_references:
            delegation["workspace_references"] = workspace_references
    identity = sha256(f"{store.project_key}:{message_id}".encode()).hexdigest()
    proposal_id = identity[:32]
    reference = "manager-message:" + identity
    tasks = LocalTaskStore(root, store.project_key)
    # A crash between card and queue publication reuses the original card.
    matches = [item for item in tasks.list_tasks() if reference in item.get("external_refs", [])]
    if len(matches) > 1:
        raise ValueError("Assignment source is ambiguous.")
    dependencies = action.get("dependencies", [])
    known = {task["id"]: task for task in tasks.list_tasks()}
    if (not isinstance(dependencies, list) or any(not isinstance(item, str) or item not in known for item in dependencies)
            or len(set(dependencies)) != len(dependencies)):
        raise ValueError("Assignment dependencies must name existing project tasks.")
    if matches:
        # Preserve persisted dependencies on an interrupted historical assignment.
        # Older intake versions added an environment card with this source ref;
        # do not recreate that policy or mutate the original card on retry.
        dependencies = [*dependencies, *(
            item for item in matches[0].get("dependencies", [])
            if item not in dependencies and item in known
            and reference + ":environment" in known[item].get("external_refs", [])
        )]
    task = matches[0] if matches else tasks.create_task(
        title=text.splitlines()[0][:180], description=text, role=action["role"],
        acceptance_criteria=action["acceptance_criteria"], external_refs=[reference],
        execution_policy=action["execution_policy"], write_domains=action["write_domains"],
        runtime_permissions=action.get("runtime_permissions"),
        delegation=delegation, dependencies=dependencies,
    )
    if (task["description"] != text or task["role"] != action["role"]
            or task.get("execution_policy", "workspace_write") != action["execution_policy"]
            or task.get("write_domains", []) != action["write_domains"]
            or task.get("runtime_permissions", {}) != action.get("runtime_permissions", {})
            or task.get("delegation") != delegation
            or task.get("dependencies", []) != dependencies
            or task.get("worker_id") is not None
            or task["acceptance_criteria"] != action["acceptance_criteria"]):
        raise ValueError("Assignment retry differs from its original task input.")
    action = {**action, "dependencies": dependencies}
    proposal = project_task_proposal(task, proposal_id=proposal_id, text=text, source="manager_conversation",
                                     source_message_ids=[item["message_id"] for item in sources])
    proposal.update(source_event_id="reply:" + message_id, web_search=task.get("web_search"),
                    assignment={key: action[key] for key in ("role", "execution_policy", "write_domains",
                                "acceptance_criteria", "delegation", "dependencies", "runtime_permissions") if key in action})

    def append(session):
        queue = session.setdefault("queued_task_proposals", [])
        previous = next((item for item in queue if item["id"] == proposal_id), None)
        if previous is None:
            queue.append(proposal)
        elif previous["project_task_id"] != task["id"] or previous["exact_request"] != text:
            raise ValueError("Assignment queue identity conflicts with its original input.")
        return session
    store._mutate(append)
    return proposal

