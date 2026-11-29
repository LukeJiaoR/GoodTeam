"""Observe settled investigation output without accepting it as delivery.

The existing continuation owns scheduling and its existing discovery outbox owns
billable decisions. These receipts only bind read-only Worker observations to
that grant; neither task/review state nor Git delivery is changed here.
"""
from hashlib import sha256
import json
from pathlib import Path
import re

from goodteam_os.project_feedback_evidence import feedback_digest as _digest
from goodteam_os.project_feedback_evidence import matches_observation, read_worker_report, retain_observation


_SCHEMA = "project_investigation_observation.v1"


def _valid_receipt(value, receipt):
    return matches_observation(value, receipt, _SCHEMA)


def _authorized_read_only_role(value, role):
    if (value.get("discovery") or {}).get("allow_team_roles") is True:
        from goodteam_os.team_control_plane import MANAGER_ROLE, ROLE_KEYS

        return isinstance(role, str) and role in ROLE_KEYS and role != MANAGER_ROLE
    flag = {"research": "allow_investigation", "planner": "allow_planning"}.get(role)
    return bool(flag and (value.get("discovery") or {}).get(flag) is True)


def is_observed_investigation(value, task):
    """Scheduling settlement only; never satisfies a done-task dependency."""
    from goodteam_os.project_batch_feedback import is_observed_discovered_readonly

    if is_observed_discovered_readonly(value, task):
        return True
    receipt = (value.get("investigation_observations") or {}).get(task["id"])
    return (_authorized_read_only_role(value, task.get("role"))
            and _valid_receipt(value, receipt)
            and task["id"] in value.get("discovered_task_ids", [])
            and receipt.get("task_id") == task["id"]
            and receipt.get("task_intent_digest") == value["task_intents"].get(task["id"])
            and receipt.get("batch_run_id") == task.get("run_id")
            and task.get("execution_policy") == "read_only"
            and task.get("write_domains") == []
            and receipt.get("task_status", "review") in {"review", "blocked"}
            and task.get("status") == receipt.get("task_status", "review")
            and task.get("delivery_verified") is not True)


def _read_observation(*, workspace, project_key, root, value, task_id, run_id):
    from goodteam_os.dispatch_workspace import (
        dispatch_artifact_root, prepare_dispatch_workspace, verify_dispatch_result,
    )
    from goodteam_os.memory_storage import read_bytes
    from goodteam_os.project_iteration_continuation import _intent, _require_clean_checkout
    from goodteam_os.tasks import project_task_intent
    from goodteam_os.project_iteration_recovery import effective_dispatch_id, project_batch_recovery_evidence
    from goodteam_os.task_assistant_session import TaskAssistantSessionStore
    from goodteam_os.tasks import LocalTaskStore

    if (task_id not in value.get("discovered_task_ids", [])
            or re.fullmatch(r"task-batch-[a-f0-9]{64}", str(run_id)) is None):
        raise ValueError("Investigation feedback requires this grant's discovered read-only task.")
    root = Path(root).resolve()
    batch = TaskAssistantSessionStore(workspace, project_key).read().get("project_task_batches", {}).get(run_id, {})
    tasks = {task["id"]: task for task in LocalTaskStore(root, project_key).list_tasks()}
    task = tasks.get(task_id, {})
    bindings = batch.get("task_bindings") or []
    tracks = batch.get("tracks") or []
    task_status = task.get("status")
    failed = task_status == "blocked"
    if (batch.get("confirmed") is not True or task_status not in {"review", "blocked"}
            or batch.get("status") != task_status
            or batch.get("project_root") != str(root) or batch.get("expected_continuation_id") != value["id"]
            or batch.get("expected_authority") != value["authority"] or batch.get("task_ids") != [task_id]
            or not _authorized_read_only_role(value, task.get("role"))
            or task.get("execution_policy") != "read_only" or task.get("write_domains") != []
            or task.get("delivery_verified") is True or task.get("run_id") != run_id
            or task.get("execution_origin") != "task_assistant_batch"
            or _intent(task) != value["task_intents"].get(task_id)
            or len(bindings) != 1 or bindings[0].get("task_id") != task_id
            or bindings[0].get("task_intent") != project_task_intent(task)
            or len(tracks) != 1 or tracks[0].get("project_task_id") != task_id
            or tracks[0].get("role") != task.get("role") or tracks[0].get("execution_policy") != "read_only"
            or "worker_id" in task and tracks[0].get("worker_id") != task["worker_id"]):
        raise ValueError("Investigation feedback does not match its original confirmed task.")
    evidence = project_batch_recovery_evidence(workspace=workspace, project_key=project_key, root=root, run_id=run_id)
    # Recovery proves the original process ended; a blocked label or a timeout
    # alone cannot release its slot. Failed output also needs the unchanged,
    # attributable workspace receipt checked below. No retry is executed here.
    settled = evidence.get("retryable_task_ids" if failed else "preserved_task_ids")
    if (evidence["unknown_task_ids"] or settled != [task_id]
            or evidence.get("can_abandon") is not True):
        raise ValueError("Investigation termination or retained result is unverified; preserve its execution slot.")
    dispatch_id = effective_dispatch_id(batch)
    report_raw = read_bytes(dispatch_artifact_root(root, dispatch_id) / "report.json", maximum=2 * 1024 * 1024)
    report = json.loads(report_raw) if report_raw is not None else {}
    if not isinstance(report, dict):
        raise ValueError("The investigation dispatch report is invalid.")
    jobs = report.get("jobs") or []
    if (report.get("run_id") != dispatch_id or report.get("project_root") != str(root)
            or report.get("all_ok") is not (not failed) or not isinstance(jobs, list) or len(jobs) != 1
            or not isinstance(jobs[0], dict)):
        raise ValueError("Investigation requires one attributable terminal dispatch report.")
    job = jobs[0]
    job_id = job.get("job_id")
    if (not isinstance(job_id, str) or re.fullmatch(r"[A-Za-z0-9_-]+", job_id) is None
            or job.get("project_task_id") != task_id or job.get("role") != task.get("role")
            or job.get("dispatch_run_id", dispatch_id) != dispatch_id
            or job.get("outcome") != ("needs_human" if failed else "ok")
            or failed and job.get("status") != "failed"
            or job.get("attribution_status") != "captured"
            or task.get("dispatch_job_id") != job_id or task.get("dispatch_run_id") != dispatch_id
            or "worker_id" in task and job.get("worker_id") != task["worker_id"]):
        raise ValueError("Investigation output belongs to another task or attempt.")
    captured = verify_dispatch_result(root, {**job, "dispatch_run_id": dispatch_id})
    if captured.get("changed_files") != []:
        raise ValueError("A read-only investigation changed project files; feedback cannot release the batch.")
    retained = prepare_dispatch_workspace(root, dispatch_id, None)
    # A report describes its captured source revision, not today's checkout.
    # Keep this immutable so later independent commits cannot rewrite its
    # provenance or invalidate an already retained observation.
    head = retained.source_head()
    if not isinstance(head, str) or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", head):
        raise ValueError("The investigation source revision is missing or invalid.")
    _require_clean_checkout(root, "investigation source")
    content, report_digest, report_status = read_worker_report(root, job_id, failed=failed)
    receipt = {"schema_version": _SCHEMA, "continuation_id": value["id"],
               "authorization_digest": value["authorization_digest"], "project_key": project_key,
               "project_root": str(root), "project_head": head, "task_id": task_id,
               "task_intent_digest": _intent(task), "batch_run_id": run_id,
               "dispatch_run_id": dispatch_id, "job_id": job_id, "recovery_version": evidence["version"],
               **({"worker_id": task["worker_id"]} if "worker_id" in task else {}),
               "dispatch_report_digest": "sha256:" + sha256(report_raw).hexdigest(),
               "report_digest": report_digest, "report": content,
               "task_acceptance": "not_assessed", "review_status": "not_attested_by_observation",
               "delivery_verified": False}
    # Keep successful, nonempty L2 observations byte-compatible: a pending
    # reserved decision must not be invalidated merely by upgrading the host.
    if failed or report_status != "present":
        receipt.update(task_status=task_status, worker_status="failed" if failed else "completed",
                       worker_outcome=job["outcome"], report_status=report_status,
                       execution_summary=str(job.get("summary") or "")[:2000])
    if task.get("role") != "research":
        receipt["role"] = task["role"]
    receipt["receipt_id"] = _digest(receipt)
    return receipt


def observe_pending_investigation(*, workspace, project_key, root, project_config, value):
    """Atomically retain a report and the responsibility to judge it next.

    Called under the original continuation guard, not by GET/polling. Return
    None for other task types. Review/task state and all counters stay untouched.
    """
    from goodteam_os.task_assistant_session import TaskAssistantSessionStore
    from goodteam_os.tasks import LocalTaskStore

    pending = value.get("pending_batch") or {}
    ids = pending.get("task_ids") or []
    if not pending.get("run_id") or len(ids) != 1:
        return None
    task = next((row for row in LocalTaskStore(root, project_key).list_tasks() if row["id"] == ids[0]), {})
    if (not _authorized_read_only_role(value, task.get("role")) or task.get("execution_policy") != "read_only"
            or ids[0] not in value.get("discovered_task_ids", [])):
        return None
    receipt = _read_observation(workspace=workspace, project_key=project_key, root=root,
                                value=value, task_id=ids[0], run_id=pending["run_id"])
    return retain_observation(TaskAssistantSessionStore(workspace, project_key), value=value, pending=pending,
        receipt=receipt, key=ids[0], project_config=project_config, root=root,
        history_field="investigation_observations", pending_field="investigation_pending", reason="investigation_feedback_pending",
        scope_error="Investigation continuation changed before its report could be recorded.",
        receipt_error="The retained investigation report changed; inspect the original observation.")


def pending_investigation_feedback(*, workspace, project_key, root, value):
    """Revalidate exact report bytes before/after a decision; no acceptance."""
    task_id = value.get("investigation_pending")
    if not task_id:
        return None
    receipt = (value.get("investigation_observations") or {}).get(task_id)
    if not _valid_receipt(value, receipt):
        raise ValueError("The pending investigation observation is missing or changed.")
    observed = _read_observation(workspace=workspace, project_key=project_key, root=root,
                                 value=value, task_id=task_id, run_id=receipt["batch_run_id"])
    if observed != receipt:
        raise ValueError("The investigation evidence changed after capture; preserve the original decision input.")
    return receipt
