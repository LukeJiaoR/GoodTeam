"""[INPUT]: 已授权的队列任务、项目任务、Git 基线与运行配置。
[OUTPUT]: 隔离 Worker 的执行输入、可重放的批次结果与会话证据。
[POS]: Manager 下发、人工确认和续跑共用批次准入与隔离派工。
[PROTOCOL]: Update this header on change, then check AGENTS.md

Task Assistant batch adapter over the existing isolated dispatch pool.

The queue owns confirmation, LocalTaskStore owns project tasks, and dispatch
owns Worker identity, retained workspaces and result receipts. This module
does not implement another scheduler or turn Worker completion into delivery.
"""
from __future__ import annotations

from contextlib import nullcontext
from datetime import UTC, datetime
from hashlib import sha256
import json
from pathlib import Path
import threading

from goodteam_os.assistant_requests import conversation_lock
from goodteam_os.dispatch import dispatch_tracks
from goodteam_os.dispatch_workspace import dispatch_artifact_root, prepare_dispatch_workspace
from goodteam_os.project_iteration import _internal, _validate_parallel_group, rank_project_backlog
from goodteam_os.repository_snapshot import inspect_repository_git
from goodteam_os.task_assistant_session import TaskAssistantSessionStore
from goodteam_os.tasks import LocalTaskStore, project_task_intent, task_evidence_digest
from goodteam_os.tasks import TASK_INTENT_FIELDS as TASK_INTENT_FIELDS
from goodteam_os.project_batch_lock import project_batch_guard, ProjectBatchBusyError


_BACKGROUND_THREADS = {}
_BACKGROUND_LOCK = threading.Lock()


def active_project_batches(workspace, project_key):
    """Derive occupied execution from the original batches; unknown is occupied."""
    batches = TaskAssistantSessionStore(workspace, project_key).read().get("project_task_batches", {})
    result = []
    for batch in batches.values():
        if batch.get("status") in {"claimed", "running"}:
            result.append(batch)
        elif batch.get("status") in {"blocked", "review"}:
            from goodteam_os.project_iteration_recovery import project_batch_recovery_evidence
            try:
                evidence = project_batch_recovery_evidence(workspace=workspace, project_key=project_key,
                    root=Path(batch["project_root"]), run_id=batch["run_id"])
                if evidence["unknown_task_ids"]:
                    result.append(batch)
            except (OSError, ValueError, KeyError, TypeError):
                result.append(batch)
    return result


class ProjectBatchResourceBusy(ValueError):
    """Valid separate batches temporarily overlap an occupied write domain."""


class ProjectGitBaselineRequired(ValueError):
    """The queued task has no Git commit from which to create Worker workspaces."""


class BatchReportPending(ValueError):
    """The recorded batch has no published terminal report."""


def _require_execution_slot(workspace, project_key, run_id, *, task_ids=None):
    others = [b for b in active_project_batches(workspace, project_key) if b["run_id"] != run_id]
    if not others:
        return
    task_ids = task_ids or []
    # Other batches reserve their immutable task identities even before jobs
    # start. Shared capacity determines when a Worker actually receives a slot.
    root = Path(others[0]["project_root"])
    ledger = LocalTaskStore(root, project_key)
    all_tasks = {t["id"]: t for t in ledger.list_tasks()}
    occupied = []
    occupied_groups = []
    for batch in others:
        if Path(batch["project_root"]).resolve() != root.resolve():
            raise ValueError("Concurrent batch sources differ.")
        if (not batch.get("confirmed") or not batch.get("task_ids")
                or {b.get("task_id") for b in batch.get("task_bindings", [])} != set(batch["task_ids"])):
            raise ValueError("Occupied batch task attribution is incomplete.")
        for binding in batch.get("task_bindings", []):
            task = all_tasks.get(binding["task_id"])
            if task is None or project_task_intent(task) != binding["task_intent"]:
                raise ValueError("An occupied task's original intent changed.")
            occupied.append(task["id"])
        occupied_groups.append(list(batch["task_ids"]))
        if set(occupied) & set(task_ids):
            raise ValueError("A task is already reserved by another batch.")
    snapshot = rank_project_backlog(list(all_tasks.values()), project_key, limit=None)
    candidates = {t["task_id"]: t for t in snapshot["candidates"]}
    ids = set(occupied) | set(task_ids)
    if not ids.issubset(candidates):
        raise ValueError("Concurrent task scope is unavailable.")
    # Invalid or internally conflicting batches are not a temporary resource
    # wait. Only collision between two individually valid scopes may defer.
    for group in [*occupied_groups, task_ids]:
        if len(group) > 1:
            _validate_parallel_group([candidates[i] for i in group])
    try:
        _validate_parallel_group([candidates[i] for i in ids])
    except ValueError as exc:
        raise ProjectBatchResourceBusy(str(exc)) from exc


def _require_authority(workspace, project_key, root, project_config, expected):
    if expected is None:
        return
    from goodteam_os.goal_continuation import same_continuation_project

    if not same_continuation_project(expected, Path(project_config), root):
        raise ValueError("The original automatic execution project source changed.")


def _require_goal_source(workspace, project_key, source, run_id):
    if not source:
        return
    from goodteam_os.goals import GoalStore
    goal = GoalStore(workspace, project_key).get_goal(source["goal_id"])
    work = next((item for item in goal["work_units"] if item["id"] == source["work_id"]), None)
    if (goal["status"] != "active" or work is None
            or (work.get("execution") or {}).get("run_id") != run_id):
        raise ValueError("Goal continuation stopped or its task binding changed before dispatch.")


def _require_continuation(session, expected_id):
    if expected_id is None:
        return
    current = session.get("project_continuation") or {}
    if current.get("id") != expected_id or current.get("status") != "active":
        raise ValueError("Automatic project continuation was stopped or replaced before batch admission.")


def _require_manager_delegation(session, proposals, operation_id):
    if operation_id is None:
        return
    receipt = session.get("manager_app_server", {}).get("tool_receipts", {}).get(operation_id, {})
    if (receipt.get("tool") != "goodteam_delegate" or receipt.get("status") != "started"
            or len(proposals) != 1 or proposals[0].get("source_event_id") != "reply:native-tool:" + operation_id):
        raise ValueError("This batch does not match the original Manager delegation.")
    requests = session.get("assistant_requests", {})
    if any(requests.get(logical_id, {}).get("stop_requested") for logical_id in receipt["logical_ids"]):
        raise ValueError("This Manager request was stopped before batch admission.")


def _identity(proposal_ids, expected_revisions):
    if (not isinstance(proposal_ids, list) or not proposal_ids
            or any(not isinstance(item, str) or not item for item in proposal_ids)
            or len(set(proposal_ids)) != len(proposal_ids)
            or not isinstance(expected_revisions, dict)
            or set(expected_revisions) != set(proposal_ids)
            or any(type(value) is not int or value < 1 for value in expected_revisions.values())):
        raise ValueError("Confirm distinct queued tasks at their exact current revisions.")
    references = sorted((item, expected_revisions[item]) for item in proposal_ids)
    run_id = "task-batch-" + sha256(json.dumps(references).encode()).hexdigest()
    return run_id, "dispatch-" + sha256(run_id.encode()).hexdigest()


def dispatch_policy(task):
    """Translate a task's stored policy to the existing dispatch vocabulary."""
    policy = task.get("execution_policy", "workspace_write")
    if policy == "read_only":
        return "read_only"
    if policy == "workspace_write":
        return "standard"
    raise ValueError("Unrecognized project task execution policy.")


def _runtime_tracks(workspace, project_config, project_key, root, tasks, proposals, *, expected_authority=None):
    if any(task.get("web_search") is not None for task in tasks):
        raise ValueError("Remove retired Web Search from the affected queued tasks in Work before confirming execution.")
    from goodteam_os.project_runtime import resolve_project_runtime_root
    from goodteam_os.projects import load_project_target, model_profile_target
    from goodteam_os.models import _project_role_overrides, resolve_project_model_profile
    from goodteam_os.web import resolve_runtime_model_config
    from goodteam_os.worker_routing import _worker_job_fields
    from goodteam_os.team_control_plane import attached_team_state
    from goodteam_os.worker_permissions import permission_authority, resolve_permissions

    target = load_project_target(Path(project_config), workspace=workspace)
    configured = resolve_project_runtime_root(dict(target.get("repos", {})))
    if configured is None or Path(configured).resolve() != Path(root).resolve():
        raise ValueError("Batch source differs from the configured project repository.")
    from goodteam_os.task_delegation import render_project_task

    team = attached_team_state(target) or {}
    if not team:
        from goodteam_os.team_control_plane import TeamControlPlaneStore

        if TeamControlPlaneStore(workspace, project_key).state_file_exists():
            raise ValueError("The project configuration could not be matched to its Team.")
    bound_permission_scope = (expected_authority or {}).get("worker_permissions_sha256")
    permission_scope_changed = expected_authority is not None and bound_permission_scope != permission_authority(team)
    if permission_scope_changed and bound_permission_scope:
        raise ValueError("Confirm a continuation with the current Codex Worker permissions.")

    def runtime_fields(task, proposal):
        requested = proposal.get("runtime_request") or {}
        role_target = model_profile_target(target, str(task["role"]))
        _profile, role_models = resolve_project_model_profile(
            resolve_runtime_model_config(Path(requested.get("model_config") or "models.yaml")), role_target,
            explicit_profile=str(requested.get("model_profile") or target.get("model_profile") or "balanced"),
            role_overrides=requested.get("role_model_overrides") or [],
        )
        overrides = _project_role_overrides(role_target.get("role_model_overrides", {})) + (requested.get("role_model_overrides") or [])
        explicit = any(item.partition("=")[0].strip() == task["role"] for item in overrides)
        fields = _worker_job_fields(target, str(task["role"]), role_models, explicit_role_model=explicit,
                                    **({"worker_id": task["worker_id"]} if "worker_id" in task else {}))
        source_free_writer = dispatch_policy(task) == "standard" and task.get("write_domains") == []
        if permission_scope_changed and (task.get("runtime_permissions") or source_free_writer):
            raise ValueError("Confirm a continuation with the current Codex Worker permissions.")
        permissions = resolve_permissions({} if permission_scope_changed else team, task, fields["adapter"])
        if source_free_writer and permissions is None:
            raise ValueError("A source-free workspace-write task requires configured ordinary Codex Worker permissions.")
        return {**fields, **({"worker_permissions": permissions} if permissions is not None else {})}

    return [{
        "track_id": task["id"], "project_task_id": task["id"], "role": task["role"],
        **runtime_fields(task, proposal),
        "task": render_project_task(task), "task_source": "task_assistant_queue",
        "context": "GoodTeam has already recorded the approval required to execute this task. "
                   "Execute the assigned work now within the isolated repository. Treat references to "
                   "waiting for this same approval in the original request or delegation as history. "
                   "Do not merge, deploy or change shared project state. Return observed verification "
                   "and any limitations for candidate acceptance. "
                   + json.dumps(proposal.get("request_metadata", {}), ensure_ascii=False),
        "execution_policy": dispatch_policy(task),
        **({"write_domains": task["write_domains"]} if "write_domains" in task else {}),
        "constraints": (["Declared task paths: " + ", ".join(task["write_domains"])]
                        if task.get("write_domains") else []),
    } for task, proposal in zip(tasks, proposals)]


def _claim_tasks(root, project_key, batch):
    store = LocalTaskStore(root, project_key)
    with store._lock():
        ledger = store._read()
        known = {task["id"]: task for task in ledger["tasks"]}
        changes = {}
        for binding in batch["task_bindings"]:
            task = known.get(binding["task_id"])
            if task is None or _internal(task):
                raise ValueError("A selected project task is unavailable.")
            if task.get("run_id") == batch["run_id"]:
                if (task.get("batch_source_digest") != binding["digest"]
                        or project_task_intent(task) != binding["task_intent"]):
                    raise ValueError("The task belongs to a different batch confirmation.")
                continue
            if task.get("run_id") or task.get("status") != "todo" or task_evidence_digest(task) != binding["digest"]:
                raise ValueError("A selected task changed or was already claimed.")
            if any(known.get(dep, {}).get("status") != "done" for dep in task.get("dependencies", [])):
                raise ValueError("A selected task has unfinished dependencies.")
            changes[task["id"]] = {**task, "status": "in_progress", "run_id": batch["run_id"],
                "batch_run_id": batch["run_id"], "dispatch_run_id": batch["dispatch_run_id"],
                "batch_source_digest": binding["digest"], "execution_origin": "task_assistant_batch",
                "delivery_verified": False, "updated_at": datetime.now(UTC).isoformat()}
        if changes:
            ledger["tasks"] = [changes.get(task["id"], task) for task in ledger["tasks"]]
            store._write(ledger)


def _claim_batch(*, workspace, project_key, root, project_config, proposal_ids, expected_revisions, confirmed,
                 expected_authority=None, expected_continuation_id=None, selected_proposal_id=None, expected_team_revision=None,
                 manager_operation_id=None):
    if confirmed is not True:
        raise ValueError("Confirm starting these queued tasks; configured Workers may use model credits.")
    run_id, dispatch_id = _identity(proposal_ids, expected_revisions)
    session_store = TaskAssistantSessionStore(workspace, project_key)
    from goodteam_os.team_control_plane import TeamControlPlaneStore
    from goodteam_os.skills.models import SkillConflict, SkillError

    if expected_team_revision is not None and (type(expected_team_revision) is not int or expected_team_revision < 0):
        raise SkillError("invalid_revision", "Task confirmation requires a valid Team revision.")
    team_store = TeamControlPlaneStore(workspace, project_key)
    with project_batch_guard(workspace, project_key), conversation_lock(session_store), (team_store._locked() if expected_team_revision is not None else nullcontext()):
        session = session_store.read()
        batch = session.get("project_task_batches", {}).get(run_id)
        if batch:
            if manager_operation_id is not None and batch.get("manager_operation_id") != manager_operation_id:
                raise ValueError("The batch belongs to a different dispatch decision.")
            if expected_team_revision is not None and batch.get("expected_team_revision") != expected_team_revision:
                raise SkillConflict("team_revision_changed", "The batch was confirmed under a different Team revision.")
            if selected_proposal_id is not None and batch.get("selected_proposal_id") != selected_proposal_id:
                raise ValueError("The batch belongs to a different selected task.")
            if batch["project_root"] != str(Path(root).resolve()) or batch["project_config"] != str(Path(project_config).resolve()):
                raise ValueError("A batch cannot be replayed against another project source.")
            if expected_authority is not None and batch.get("expected_authority") != expected_authority:
                raise ValueError("The batch was confirmed under different automatic execution authority.")
            if expected_continuation_id is not None and batch.get("expected_continuation_id") != expected_continuation_id:
                raise ValueError("The batch belongs to a different automatic continuation.")
            from goodteam_os.project_iteration_recovery import effective_dispatch_id, reconcile_recovery_tasks

            from goodteam_os.project_batch_process import BATCH_PROCESS_EXIT_ERROR, BATCH_PROCESS_START_ERROR, batch_process_active

            if (batch_process_active(root, batch) or batch.get("error") == BATCH_PROCESS_EXIT_ERROR
                    or expected_authority is not None and batch.get("error") == BATCH_PROCESS_START_ERROR):
                return batch
            report_path = dispatch_artifact_root(root, effective_dispatch_id(batch)) / "report.json"
            if batch.get("status") not in {"delivered", "abandoned", "review"} and not report_path.exists():
                # A blocked attempt may have released its slot before a report
                # existed. Resuming is execution, so re-admit against current
                # Goal/batch authority, then reserve the same slot.
                _require_goal_source(workspace, project_key, batch.get("goal_source"), run_id)
                _require_execution_slot(workspace, project_key, run_id, task_ids=batch.get("task_ids"))
                _require_authority(workspace, project_key, root, project_config, batch.get("expected_authority"))
                if batch.get("current_recovery_attempt"):
                    command = batch["recovery_commands"][batch["current_recovery_attempt"]]
                    if not command["started"]:
                        reconcile_recovery_tasks(root, project_key, batch, command)
                batch = {**batch, "status": "claimed"}
                def reclaim(current):
                    _require_continuation(current, batch.get("expected_continuation_id"))
                    return {**current, "project_task_batches": {
                        **current.get("project_task_batches", {}), run_id: batch}}
                session_store._mutate(reclaim)
            return batch
        if expected_team_revision is not None:
            team = team_store.read()
            if team is None:
                raise SkillError("team_unavailable", "The confirmed project Team is unavailable.")
            if team["revision"] != expected_team_revision:
                raise SkillConflict("team_revision_changed", "Team changed after confirmation; review before starting.")
        _require_authority(workspace, project_key, root, project_config, expected_authority)
        _require_continuation(session, expected_continuation_id)
        proposal = session.get("proposed_task")
        selected_draft = None
        if selected_proposal_id is not None:
            if (proposal_ids != [selected_proposal_id] or not isinstance(proposal, dict)
                    or proposal.get("id") != selected_proposal_id
                    or proposal.get("revision") != expected_revisions[selected_proposal_id]
                    or proposal.get("status") not in {"draft", "confirmed"}
                    or proposal.get("pending_change") or proposal.get("run_id")
                    or not proposal.get("project_task_id")):
                raise ValueError("The selected project task draft changed before confirmation.")
            selected_draft = proposal
        queue = {item["id"]: item for item in session.get("queued_task_proposals", [])}
        proposals = [queue.get(identifier) for identifier in proposal_ids]
        if any(item is None or item.get("status") != ("selected" if selected_draft else "queued") or item.get("confirmed")
               or item.get("revision") != expected_revisions[item["id"]]
               or not item.get("project_task_id") for item in proposals):
            raise ValueError("Queued project tasks changed; refresh before confirming the batch.")
        _require_manager_delegation(session, proposals, manager_operation_id)
        if selected_draft and any(selected_draft.get(key) != proposals[0].get(key)
                                  for key in ("project_task_id", "project_task_digest", "exact_request")):
            raise ValueError("The selected draft differs from its queued project task.")
        sources = [item.get("goal_source") for item in proposals if item.get("goal_source")]
        goal_source = sources[0] if sources else None
        if sources and (len(sources) != len(proposals) or any(item != goal_source for item in sources)):
            raise ValueError("A Goal batch must preserve its original work binding.")
        _require_goal_source(workspace, project_key, goal_source, run_id)
        ledger = LocalTaskStore(root, project_key)
        tasks = [ledger.get_task(item["project_task_id"]) for item in proposals]
        if len({task["id"] for task in tasks}) != len(tasks):
            raise ValueError("The batch contains duplicate original project tasks.")
        snapshot = rank_project_backlog(ledger.list_tasks(), project_key, limit=None)
        candidates = {item["task_id"]: item for item in snapshot["candidates"]}
        if any(task["id"] not in candidates or not candidates[task["id"]]["eligible_to_plan"]
               or task_evidence_digest(task) != item.get("project_task_digest")
               for task, item in zip(tasks, proposals)):
            raise ValueError("Selected project task evidence changed before batch confirmation.")
        _require_execution_slot(workspace, project_key, run_id, task_ids=[task["id"] for task in tasks])
        if len(tasks) > 1:
            _validate_parallel_group([candidates[task["id"]] for task in tasks])
        from goodteam_os.project_candidate_handoff import candidate_for_tasks
        from goodteam_os.worker_setup import load_worker_setup

        worker_setup = load_worker_setup(project_config)
        needs_git = worker_setup or any(dispatch_policy(task) != "read_only" for task in tasks)
        if needs_git and inspect_repository_git(root)["state"] != "valid_head":
            raise ProjectGitBaselineRequired("Writing tasks or configured setup require an initial Git commit. Open Git "
                                             "baseline and recovery in Work before starting the queued task.")
        candidate_source = candidate_for_tasks(workspace=workspace, project_key=project_key, root=root,
            session=session, tasks=tasks, continuation_id=expected_continuation_id)
        tracks = _runtime_tracks(workspace, project_config, project_key, root, tasks, proposals,
                                 expected_authority=expected_authority)
        _require_authority(workspace, project_key, root, project_config, expected_authority)
        batch = {"run_id": run_id, "dispatch_run_id": dispatch_id, "proposal_ids": list(proposal_ids),
            "task_ids": [task["id"] for task in tasks], "expected_revisions": expected_revisions,
            "task_bindings": [{"task_id": task["id"], "digest": item["project_task_digest"],
                               "task_intent": project_task_intent(task)}
                              for task, item in zip(tasks, proposals)],
            "project_root": str(Path(root).resolve()), "project_config": str(Path(project_config).resolve()),
            "expected_authority": expected_authority,
            "goal_source": goal_source,
            "expected_continuation_id": expected_continuation_id,
            "selected_proposal_id": selected_proposal_id, "expected_team_revision": expected_team_revision,
            **({"manager_operation_id": manager_operation_id} if manager_operation_id is not None else {}),
            **({"candidate_source": candidate_source} if candidate_source is not None else {}),
            **({"worker_setup": worker_setup} if worker_setup else {}),
            "tracks": tracks, "status": "claimed", "confirmed": True,
            "created_at": datetime.now(UTC).isoformat()}

        def persist(current):
            # Stop and admission share this short session mutation lock. A
            # stopped authorization cannot launch work after a slow preview.
            _require_continuation(current, expected_continuation_id)
            _require_goal_source(workspace, project_key, goal_source, run_id)
            if selected_draft is not None:
                if current.get("proposed_task") != selected_draft:
                    raise ValueError("Selected draft changed during execution admission.")
                current["proposed_task"] = None
            current.setdefault("project_task_batches", {})[run_id] = batch
            for item in current["queued_task_proposals"]:
                if item["id"] in proposal_ids:
                    item.update(confirmed=True, status="running", run_id=run_id, batch_run_id=run_id)
            current["timeline"].append({"message_id": "batch-confirmed:" + run_id,
                "actor": "system", "event": "queued_task_batch_confirmed", "created_at": batch["created_at"],
                "content": "Confirmed queued project tasks for isolated execution.",
                "details": {"run_id": run_id, "proposal_ids": proposal_ids, "task_ids": batch["task_ids"]}})
            return current

        # Save the immutable confirmation BEFORE claiming tasks or creating
        # Workers. A crash retries this exact request, never a fresh runtime.
        session_store._mutate(persist)
        return batch


def iteration_batch_report(*, workspace, project_key, root, run_id):
    from goodteam_os.project_iteration_recovery import effective_dispatch_id

    batch = TaskAssistantSessionStore(workspace, project_key).read().get("project_task_batches", {}).get(run_id)
    if not batch or batch.get("project_root") != str(Path(root).resolve()):
        raise ValueError("The project batch is unavailable.")
    from goodteam_os.memory_storage import read_bytes

    dispatch_id = effective_dispatch_id(batch)
    raw = read_bytes(dispatch_artifact_root(root, dispatch_id) / "report.json")
    if raw is None:
        raise BatchReportPending("The existing dispatch has not published a terminal result.")
    report = json.loads(raw)
    if report.get("run_id") != dispatch_id or report.get("project_root") != str(Path(root).resolve()):
        raise ValueError("Dispatch report belongs to another batch.")
    prepare_dispatch_workspace(root, dispatch_id, None)
    return report


def _update_result(record, **fields):
    if all(record.get(key) == value for key, value in fields.items()):
        return False
    record.update(fields, updated_at=datetime.now(UTC).isoformat())
    return True


def _settle_batch(workspace, project_key, root, batch, report=None, error=""):
    from goodteam_os.dispatch_workspace import WEB_SEARCH_RETIRED
    from goodteam_os.project_iteration_recovery import effective_dispatch_id

    dispatch_id = effective_dispatch_id(batch)
    tasks = LocalTaskStore(root, project_key)
    jobs = {item.get("project_task_id"): item for item in (report or {}).get("jobs", [])}
    bindings = {binding["task_id"]: binding for binding in batch["task_bindings"]}
    task_statuses = {}
    with tasks._lock():
        changed = False
        ledger = tasks._read()
        for task in ledger["tasks"]:
            if task.get("run_id") != batch["run_id"] or task.get("execution_origin") != "task_assistant_batch":
                continue
            if task["status"] == "done" and task.get("delivery_verified"):
                task_statuses[task["id"]] = "done"
                continue
            job = jobs.get(task["id"], {})
            if not job and batch.get("current_recovery_attempt"):
                selected = batch["recovery_commands"][batch["current_recovery_attempt"]]["request"]["retry_task_ids"]
                if task["id"] not in selected:
                    task_statuses[task["id"]] = task["status"]
                    continue
            # Successful isolated task output can be reviewed even when a
            # sibling failed. The batch's blocked fan-in still prevents delivery.
            intent_matches = project_task_intent(task) == bindings[task["id"]]["task_intent"]
            reviewable = intent_matches and job.get("outcome") == "ok" and job.get("attribution_status") == "captured"
            if _update_result(task, status="review" if reviewable else "blocked", dispatch_job_id=job.get("job_id", ""),
                              dispatch_run_id=job.get("dispatch_run_id", dispatch_id), delivery_verified=False,
                              execution_error=error if intent_matches else "Project task intent changed during execution."):
                changed = True
            task_statuses[task["id"]] = task["status"]
        if changed:
            tasks._write(ledger)
    status = "review" if (report or {}).get("all_ok") and all(
        task_statuses.get(identifier) in {"review", "done"} for identifier in batch["task_ids"]) else "blocked"
    refused_before_launch = bool(jobs) and all(job.get("failure_class") == WEB_SEARCH_RETIRED for job in jobs.values())

    def persist(session):
        saved = session["project_task_batches"][batch["run_id"]]
        if saved.get("status") in {"delivered", "abandoned"}:
            return session
        _update_result(saved, status=status, error=error, report_path=str(dispatch_artifact_root(root, dispatch_id) / "report.json"),
                       integration=(report or {}).get("integration", {}),
                       **({"execution_started": False} if refused_before_launch else {}))
        for item in session["queued_task_proposals"]:
            if item.get("run_id") == batch["run_id"]:
                item["status"] = task_statuses.get(item.get("project_task_id"), "blocked")
        return session

    TaskAssistantSessionStore(workspace, project_key)._mutate(persist)
    _publish_batch_result(workspace, project_key, root, batch, report, status)
    return {"run_id": batch["run_id"], "dispatch_run_id": dispatch_id, "status": status,
            "execution_started": not refused_before_launch, "report": report,
            "task_assistant_session": TaskAssistantSessionStore(workspace, project_key).read()}


def batch_worker_results(root, report):
    """从派工报告绑定的作业 ID 读取 Worker 结果。"""
    from goodteam_os.memory_storage import read_bytes
    import re

    results = []
    for job in (report or {}).get("jobs", []):
        job_id = str(job.get("job_id", ""))
        if not re.fullmatch(r"[A-Za-z0-9_-]+", job_id):
            continue
        raw = read_bytes(Path(root) / ".goodteam" / "workers" / "jobs" / job_id / "result.md",
                         maximum=2 * 1024 * 1024)
        results.append({"job_id": job_id, "role": str(job.get("role", "Worker")),
                        "status": str(job.get("status", "unknown")),
                        "summary": raw.decode("utf-8", errors="replace").strip() if raw else "",
                        **{key: job[key] for key in ("project_task_id", "dispatch_run_id") if job.get(key)}})
    return results


def _batch_result_event_id(batch):
    return "batch-result:" + batch["run_id"] + ":" + str(batch.get("current_recovery_attempt", "initial"))


def _publish_batch_result(workspace, project_key, root, batch, report, status):
    """Publish retained Worker output to chat as review evidence."""
    import re

    store = TaskAssistantSessionStore(workspace, project_key)
    event_id = _batch_result_event_id(batch)
    session = store.read()
    previous = next((item for item in session.get("timeline", []) if item.get("message_id") == event_id), None)
    if previous is not None:
        if previous.get("event") != "conversation_replied" or previous.get("details", {}).get("run_id") != batch["run_id"]:
            raise ValueError("The batch result event belongs to another publication.")
        old_evidence = previous.get("details", {}).get("source_evidence", {})
        old_results = old_evidence.get("worker_results")
        if old_results == [] and (report or {}).get("jobs"):
            # The same confirmation can resume after an error before dispatch.
            # Preserve that notice and publish the later Worker receipts once.
            event_id += ":worker-results"
        elif ("schema_version" not in old_evidence and isinstance(old_results, list)
              and all(isinstance(item, dict) and "job_id" not in item for item in old_results)):
            # Only the pre-handle format retains its original bytes across this
            # upgrade. New publications still require an exact replay below.
            return
    proposals = [item for item in session.get("queued_task_proposals", [])
                 if item.get("run_id") == batch["run_id"]]
    chinese = any(re.search(r"[\u3400-\u9fff]", item["exact_request"]) for item in proposals)
    if status == "review" and (report or {}).get("integration", {}).get("reason") == "read_only_directory_snapshot":
        heading = "只读 Worker 结果已返回，供审阅。" if chinese else "Read-only Worker results returned for review."
    elif status == "review":
        heading = ("Worker 结果已返回，等待候选验收与交付。" if chinese else
                   "Worker results returned. Candidate acceptance and delivery are pending.")
        legacy_heading = ("Worker 结果已返回，尚未完成独立审查与交付确认。" if chinese else
                          "Worker results returned; independent review and delivery remain outstanding.")
        # 回放保留旧标题，结果正文和证据仍由原事件校验。
        if previous and previous["content"].partition("\n\n")[0] == legacy_heading:
            heading = legacy_heading
    else:
        heading = ("任务未完成，执行已阻塞。保留的结果如下；没有自动增加重试或模型预算。" if chinese else
                   "Work remains incomplete and execution is blocked. Retained results follow; no retry or model budget was added.")
    content = [heading]
    evidence = batch_worker_results(root, report)
    for item in evidence:
        result = item["summary"]
        label = f"{item['role']} · {item['job_id']}"
        content.append(f"\n{label}\n\n" + (result[:16000] if result else (
            "未保留可读报告，不能确认成果。" if chinese else "No readable report was retained; results cannot be confirmed.")))
        if len(result) > 16000:
            content.append("报告较长，此处为节选。" if chinese else "The report above is an excerpt.")
    if not (report or {}).get("jobs"):
        content.append("尚无可核实的 Worker 报告。" if chinese else "No verifiable Worker report is available yet.")
    store.append_event(event_id,
                       "conversation_replied", content="\n\n".join(content),
                       details={"run_id": batch["run_id"], "actions_applied": False,
                                "source_evidence": {"schema_version": "worker_invocation_results.v1",
                                                    "worker_results": evidence}})


def _dispatch_initial_batch(*, workspace, project_key, root, batch):
    from goodteam_os.project_candidate_handoff import verify_candidate_for_batch

    scope = dict(workspace=workspace, project_key=project_key, root=root)
    store = TaskAssistantSessionStore(workspace, project_key)

    def require_authority():
        _require_authority(workspace, project_key, root, batch["project_config"], batch.get("expected_authority"))
        _require_continuation(store.read(), batch.get("expected_continuation_id"))
        _require_goal_source(workspace, project_key, batch.get("goal_source"), batch["run_id"])

    try:
        with project_batch_guard(workspace, project_key):
            _require_execution_slot(workspace, project_key, batch["run_id"], task_ids=batch.get("task_ids"))
            require_authority()
            _claim_tasks(root, project_key, batch)
    except (ProjectBatchBusyError, ProjectBatchResourceBusy):
        # Only the short, not-yet-executed admission was busy.
        return None

    def check_start(*_):
        require_authority()
        known = {t["id"]: t for t in LocalTaskStore(root, project_key).list_tasks()}
        if any(binding["task_id"] not in known
               or project_task_intent(known[binding["task_id"]]) != binding["task_intent"]
               for binding in batch["task_bindings"]):
            raise ValueError("The original task scope changed before Worker launch.")
        verify_candidate_for_batch(**scope, batch=batch)

    candidate_source = verify_candidate_for_batch(**scope, batch=batch)
    return dispatch_tracks(project_root=Path(root).resolve(), tracks=batch["tracks"],
        projects_dir=Path(workspace) / "projects", logical_task_id=batch["run_id"], require_isolation=True,
        capacity_check_start=check_start,
        **({"worker_setup": batch["worker_setup"]} if batch.get("worker_setup") else {}),
        **({"candidate_source": candidate_source} if candidate_source is not None else {}))


def _execute_batch(*, workspace, project_key, root, batch):
    from goodteam_os.dispatch_workspace import dispatch_workspace_lock
    from goodteam_os.project_batch_process import BATCH_PROCESS_EXIT_ERROR, BATCH_PROCESS_START_ERROR
    from goodteam_os.project_iteration_recovery import effective_dispatch_id

    locked_dispatch_id = effective_dispatch_id(batch)
    with dispatch_workspace_lock(Path(root), locked_dispatch_id):
        batch = TaskAssistantSessionStore(workspace, project_key).read()["project_task_batches"][batch["run_id"]]
        if effective_dispatch_id(batch) != locked_dispatch_id or batch.get("status") in {"delivered", "abandoned"}:
            return {"run_id": batch["run_id"], "status": batch["status"], "execution_started": False}
        scope = dict(workspace=workspace, project_key=project_key, root=root)
        try:
            if (dispatch_artifact_root(root, effective_dispatch_id(batch)) / "report.json").exists():
                report = iteration_batch_report(**scope, run_id=batch["run_id"])
            elif (batch.get("error") in {BATCH_PROCESS_EXIT_ERROR, BATCH_PROCESS_START_ERROR}
                  and batch["status"] == "blocked") or batch.get("status") == "review":
                return {"run_id": batch["run_id"], "status": batch["status"], "execution_started": False}
            elif batch.get("current_recovery_attempt"):
                from goodteam_os.project_iteration_recovery import dispatch_recovery

                report = dispatch_recovery(**scope, batch=batch)
            else:
                report = _dispatch_initial_batch(**scope, batch=batch)
                if report is None:
                    return {"run_id": batch["run_id"], "status": batch["status"], "execution_started": False}
        except Exception as exc:
            _settle_batch(workspace, project_key, root, batch, error=str(exc))
            raise
        return _settle_batch(workspace, project_key, root, batch, report=report)


def start_recommended_iteration(*, workspace, project_key, root, project_config, expected_choice_event_id,
                                confirmed=False):
    """确认一次原始建议，复用队列与批次记录。"""
    from goodteam_os.assistant_queue import iteration_proposal_id, queue_manager_iteration_choice

    if confirmed is not True:
        raise ValueError("Confirm starting the recommended tasks; configured Workers may use model credits.")
    if not isinstance(expected_choice_event_id, str) or not expected_choice_event_id:
        raise ValueError("The displayed Manager recommendation is required.")
    session = TaskAssistantSessionStore(workspace, project_key).read()
    choice = next((item.get("details", {}).get("choice") for item in reversed(session["timeline"])
                   if item.get("message_id") == expected_choice_event_id
                   and item.get("event") == "project_iteration_choice_recorded"), None)
    if not isinstance(choice, dict) or choice.get("status") != "recommended":
        raise ValueError("The displayed Manager recommendation is unavailable.")
    version, task_ids = choice["backlog_version"], choice["selected_task_ids"]
    proposals = [iteration_proposal_id(project_key, version, task_id) for task_id in task_ids]
    revisions = dict.fromkeys(proposals, 1)
    run_id, _ = _identity(proposals, revisions)
    if run_id not in session.get("project_task_batches", {}):
        queue_manager_iteration_choice(workspace=workspace, project_key=project_key, root=root,
            expected_backlog_version=version, expected_choice_event_id=expected_choice_event_id,
            expected_task_ids=task_ids)
    return run_queued_iteration_batch(workspace=workspace, project_key=project_key, root=root,
        project_config=project_config, proposal_ids=proposals, expected_revisions=revisions,
        confirmed=True, background=True)


def run_queued_iteration_batch(*, workspace, project_key, root, project_config, proposal_ids,
                               expected_revisions, confirmed=False, background=False, expected_authority=None,
                               expected_continuation_id=None, selected_proposal_id=None, expected_team_revision=None,
                               manager_operation_id=None):
    """Confirm exact queued work once and reuse the existing real Worker pool.

    Manager delegation, manual requests and project continuation share this entry;
    background execution releases the caller after durable confirmation.
    """
    root, workspace = Path(root).resolve(), Path(workspace).resolve()
    if background:
        from goodteam_os.project_batch_process import (
            BATCH_PROCESS_EXIT_ERROR, BATCH_PROCESS_START_ERROR, start_batch_process, uses_batch_process,
        )

        identity = (str(workspace), project_key, _identity(proposal_ids, expected_revisions)[0])
        with _BACKGROUND_LOCK:
            active = _BACKGROUND_THREADS.get(identity)
            if active is not None and active.is_alive():
                # The same process still owns execution. Merely observe it;
                # do not contend with its project_batch_guard or create poll threads.
                batch = TaskAssistantSessionStore(workspace, project_key).read()["project_task_batches"][identity[2]]
                if (confirmed is not True or batch["project_root"] != str(root)
                        or batch["project_config"] != str(Path(project_config).resolve())
                        or expected_authority is not None and batch.get("expected_authority") != expected_authority
                        or expected_continuation_id is not None and batch.get("expected_continuation_id") != expected_continuation_id
                        or selected_proposal_id is not None and batch.get("selected_proposal_id") != selected_proposal_id
                        or manager_operation_id is not None and batch.get("manager_operation_id") != manager_operation_id
                        or expected_team_revision is not None and (type(expected_team_revision) is not int
                            or batch.get("expected_team_revision") != expected_team_revision)):
                    raise ValueError("The running batch belongs to different confirmed inputs or authority.")
            else:
                batch = _claim_batch(workspace=workspace, project_key=project_key, root=root, project_config=project_config,
                    proposal_ids=proposal_ids, expected_revisions=expected_revisions, confirmed=confirmed,
                    expected_authority=expected_authority, expected_continuation_id=expected_continuation_id,
                    selected_proposal_id=selected_proposal_id, expected_team_revision=expected_team_revision,
                    manager_operation_id=manager_operation_id)
                if batch["status"] == "blocked" and batch.get("error") in {BATCH_PROCESS_EXIT_ERROR, BATCH_PROCESS_START_ERROR}:
                    pass
                elif uses_batch_process(workspace, batch):
                    status = batch.get("status")
                    if status not in {"delivered", "abandoned"}:
                        if status == "review":
                            session = TaskAssistantSessionStore(workspace, project_key).read()
                            ids = {_batch_result_event_id(batch), _batch_result_event_id(batch) + ":worker-results"}
                            if not any(event["message_id"] in ids and event["event"] == "conversation_replied"
                                       and event.get("details", {}).get("source_evidence", {}).get("worker_results")
                                       for event in session["timeline"]):
                                start_batch_process(workspace, project_key, root, batch)
                        else:
                            start_batch_process(workspace, project_key, root, batch)
                else:
                    _start_batch_thread(identity, workspace, project_key, root, batch)
            session = TaskAssistantSessionStore(workspace, project_key).read()
            batch = session["project_task_batches"][identity[2]]
            status = batch["status"]
            unresolved = status == "blocked" and batch.get("error") in {BATCH_PROCESS_EXIT_ERROR, BATCH_PROCESS_START_ERROR}
            return {"run_id": batch["run_id"], "dispatch_run_id": batch.get("current_dispatch_run_id", batch["dispatch_run_id"]),
                    "status": status, "execution_started": status not in {"delivered", "abandoned"} and not unresolved
                    and batch.get("execution_started") is not False,
                    "task_assistant_session": session}
    batch = _claim_batch(workspace=workspace, project_key=project_key, root=root, project_config=project_config,
        proposal_ids=proposal_ids, expected_revisions=expected_revisions, confirmed=confirmed,
        expected_authority=expected_authority, expected_continuation_id=expected_continuation_id,
        selected_proposal_id=selected_proposal_id, expected_team_revision=expected_team_revision,
        manager_operation_id=manager_operation_id)
    return _execute_batch(workspace=workspace, project_key=project_key, root=root, batch=batch)


def _start_batch_thread(identity, workspace, project_key, root, batch):
    def run():
        try:
            _execute_batch(workspace=workspace, project_key=project_key, root=root, batch=batch)
        except Exception:
            # Existing queue/card projections retain failure; no hidden retry.
            pass
        finally:
            with _BACKGROUND_LOCK:
                if _BACKGROUND_THREADS.get(identity) is threading.current_thread():
                    _BACKGROUND_THREADS.pop(identity, None)

    thread = threading.Thread(target=run, daemon=True)
    _BACKGROUND_THREADS[identity] = thread
    thread.start()
