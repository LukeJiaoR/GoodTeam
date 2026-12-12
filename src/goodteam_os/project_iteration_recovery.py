"""[INPUT]: 原批次、终止凭据和 Manager 或用户的恢复决定。
[OUTPUT]: 共用已确认批次身份读取、恢复校验、重试派工报告和放弃记录。
[POS]: 复用原派工批次，仅为已终止的失败任务启动新尝试。
[PROTOCOL]: Update this header on change, then check AGENTS.md
"""
from contextlib import nullcontext
from datetime import UTC, datetime
from hashlib import sha256
import json
from pathlib import Path
import re

from goodteam_os.dispatch_workspace import (
    WEB_SEARCH_RETIRED, dispatch_artifact_root, dispatch_job_terminal, read_dispatch_recovery, verify_dispatch_result,
)
from goodteam_os.goal_continuation import goal_guard
from goodteam_os.skills.pi_methods import ORDINARY_METHODS
from goodteam_os.memory_storage import read_bytes
from goodteam_os.task_assistant_session import TaskAssistantSessionStore
from goodteam_os.tasks import LocalTaskStore, project_task_intent
from goodteam_os.project_batch_lock import project_batch_guard
from goodteam_os.provider_protocols import AGENT_PROTOCOLS, canonical_agent


def _digest(value):
    return "sha256:" + sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def read_confirmed_project_batch(workspace, project_key, root, run_id, *, identity_error=ValueError):
    if not isinstance(run_id, str) or re.fullmatch(r"task-batch-[a-f0-9]{64}", run_id) is None:
        raise identity_error("An existing project batch identity is required.")
    store = TaskAssistantSessionStore(workspace, project_key)
    batch = store.read().get("project_task_batches", {}).get(run_id)
    if not batch or not batch.get("confirmed") or batch.get("project_root") != str(Path(root).resolve()):
        raise identity_error("The original confirmed project batch is unavailable.")
    return store, batch


def effective_dispatch_id(batch):
    return batch.get("current_dispatch_run_id") or batch["dispatch_run_id"]


def _quality_quiescent(root, batch):
    """Inspect protected started/terminal receipts; session labels are not proof."""
    from goodteam_os.execution.candidate_validation import CandidateValidationService, _read
    from goodteam_os.execution.task_snapshot import canonical_bytes, digest, execution_key
    from goodteam_os.execution.task_snapshot_store import store_for_project
    from goodteam_os.project_iteration_quality import _requirement

    store = store_for_project(Path(root), existing_only=True)
    required = _requirement(store, batch["run_id"])
    if required is None:
        return not batch.get("quality", {}).get("required")
    snapshot = store.load(required["snapshot"]["execution_id"])
    if snapshot is None or snapshot.reference != required["snapshot"]:
        return False
    quality_root = store.root / execution_key(snapshot.execution_id)
    validation = CandidateValidationService(root)
    for started in quality_root.glob("validation-started-*.json"):
        key = started.name[len("validation-started-"):-len(".json")]
        plan = _read(quality_root / ("validation-plan-" + key + ".json"))
        result = _read(started.with_name(started.name.replace("validation-started-", "validation-result-")))
        if plan is None or plan.get("request", {}).get("snapshot") != snapshot.reference or result is None:
            return False
        expected = {"operation_key": key, "plan_digest": digest(canonical_bytes(plan))}
        checked = validation._verify_result(plan, expected, _read(started), result)
        if checked["observation"]["status"] == "unknown":
            return False
    from goodteam_os.execution.automatic_review import AutomaticCandidateReviewService
    from goodteam_os.execution.correction_store import CorrectionAttemptStore
    from goodteam_os.skills.worker_requests import registered_reviewer_jobs
    from goodteam_os.skills.review_results import ReviewResultStore

    service = AutomaticCandidateReviewService(root)
    if service.configuration(snapshot.execution_id) is not None:
        _start, context = service._load(snapshot)
        for job_id, _snapshot, _reference in registered_reviewer_jobs(service.workers, context):
            detail = ReviewResultStore(service.workers, job_id).detail(expected_task_context=context)
            # A prepared Reviewer may already own an acquired route/container.
            # Only a matching protected terminal outcome proves retirement.
            if detail["status"] not in {"received", "failed", "invalid", "cancelled", "interrupted"}:
                return False
    from goodteam_os.execution.correction_loop import CorrectionLoopService

    loop = CorrectionLoopService(root)
    state = loop._load(snapshot)
    for row in (state or {}).get("rounds", []):
        if row.get("worker_job_id"):
            authority = CorrectionAttemptStore(root, row["worker_job_id"])
            value = authority.load()
            started, outcome = authority.outcome(value)
            if started is not None and outcome is None:
                return False
    return True


def _continuation_pending_for_recovery(current, batch, report_digest):
    """Recover only the original released pointer, never a fresh authorization."""
    from goodteam_os.project_batch_feedback import valid_receipt
    from goodteam_os.project_iteration_execution import _identity
    from goodteam_os.project_outcome_discovery import authorization_digest

    if (current.get("status") != "blocked" or batch.get("expected_continuation_id") != current.get("id")):
        return None
    pending = current.get("pending_batch")
    if pending:
        return pending if pending.get("run_id") == batch["run_id"] else None
    # A frozen or unpublished decision still owns its reservation. Do not erase
    # it merely because recovery was requested on a historical batch.
    if (current.get("discovery_pending") or current.get("planning_backlog_version")
            or current.get("batch_feedback_pending") or current.get("investigation_pending")):
        return None
    key = batch["run_id"] + ":" + effective_dispatch_id(batch)
    receipt = (current.get("batch_observations") or {}).get(key)
    if (not valid_receipt(current, receipt) or receipt.get("observation_key") != key
            or receipt.get("batch_run_id") != batch["run_id"]
            or receipt.get("dispatch_run_id") != effective_dispatch_id(batch)
            or receipt.get("dispatch_report_digest") != report_digest
            or current.get("authority") != batch.get("expected_authority")):
        return None
    try:
        if current["authorization_digest"] != authorization_digest(current):
            return None
        ids = batch["task_ids"]
        observed = receipt["tasks"]
        if (len(observed) != len(ids) or {item["task_id"] for item in observed} != set(ids)
                or not set(ids).issubset(current["task_ids"])
                or any(item["task_intent_digest"] != current["task_intents"].get(item["task_id"]) for item in observed)
                or _identity(batch["proposal_ids"], batch["expected_revisions"])[0] != batch["run_id"]):
            return None
        return {"run_id": batch["run_id"], "task_ids": list(ids), "proposal_ids": list(batch["proposal_ids"]),
                "expected_revisions": dict(batch["expected_revisions"])}
    except (KeyError, TypeError, ValueError):
        return None


def _stopped_batch_proofs(workspace, project_key, root, batch, continuation):
    from goodteam_os.project_iteration_execution import _BACKGROUND_THREADS, _identity
    from goodteam_os.workers import WorkerJobStore

    if (continuation.get("status") != "stopped" or not continuation.get("id")
            or batch.get("expected_continuation_id") != continuation["id"]
            or batch.get("expected_authority") != continuation.get("authority")
            or batch.get("current_recovery_attempt") or batch.get("status") not in {"claimed", "running", "blocked"}):
        return {}
    run_id, dispatch_id = _identity(batch["proposal_ids"], batch["expected_revisions"])
    if run_id != batch["run_id"] or dispatch_id != batch["dispatch_run_id"]:
        return {}
    # A local batch thread may still publish the ordinary aggregate. The
    # stopped authorization prevents any replacement thread from launching.
    owner = _BACKGROUND_THREADS.get((str(Path(workspace).resolve()), project_key, run_id))
    if owner is not None and owner.is_alive():
        return {}
    tracks = batch["tracks"]
    task_ids = batch["task_ids"]
    if (not task_ids or len(tracks) != len(task_ids) or len(set(task_ids)) != len(task_ids)
            or [track.get("project_task_id") for track in tracks] != task_ids):
        return {}
    jobs = [job for job in WorkerJobStore(Path(root)).list_jobs() if job.get("run_id") == dispatch_id]
    if len(jobs) != len(tracks):
        return {}
    by_command = {job.get("idempotency_key"): job for job in jobs}
    proofs = {}
    for index, track in enumerate(tracks):
        task_id = track["project_task_id"]
        job = by_command.get(f"direct-job:{project_key}:{run_id}:{index}", {})
        if (job.get("project_key") != project_key or job.get("project_task_id") != task_id
                or job.get("track_id") != track.get("track_id") or job.get("role") != track.get("role")
                or job.get("adapter") != "codex" or track.get("adapter") != "codex"
                or job.get("status") != "aborted"):
            return {}
        status, proof = dispatch_job_terminal(root, {**job, "job_id": job["id"], "dispatch_run_id": dispatch_id})
        if status["status"] != "aborted" or status.get("idempotency_key") != job["idempotency_key"]:
            return {}
        proofs[task_id] = proof
    return proofs


def project_batch_recovery_evidence(*, workspace, project_key, root, run_id):
    """Read-only eligibility and exact version, including live/unpublished runs."""
    store, batch = read_confirmed_project_batch(workspace, project_key, root, run_id)
    dispatch_id = effective_dispatch_id(batch)
    command = batch.get("recovery_commands", {}).get(batch.get("current_recovery_attempt"), {})
    attempt_id = command.get("attempt_id", "")
    value = {"status": batch["status"], "reason": "", "retryable_task_ids": [], "preserved_task_ids": [],
             "unknown_task_ids": [], "can_abandon": False, "can_resume_continuation": False,
             "continuation_id": "", "current_dispatch_run_id": dispatch_id, "attempt_id": attempt_id}
    proofs, raw, invalid_results = {}, None, []
    legacy_search_tasks = {track.get("project_task_id") for track in batch.get("tracks", [])
                           if track.get("web_search") is not None}
    current = store.read().get("project_continuation") or {}
    try:
        from goodteam_os.project_batch_process import batch_process_active

        if batch_process_active(root, batch):
            raise ValueError("The original batch process still owns its execution and result publication.")
        raw = read_bytes(dispatch_artifact_root(root, dispatch_id) / "report.json")
        if raw is None:
            proofs = _stopped_batch_proofs(workspace, project_key, root, batch, current)
            if not proofs:
                raise ValueError("The batch has no terminal report; its Workers may still be running.")
            entries = []
            value["reason"] = "The original Workers were stopped. Review their records or explicitly abandon this batch."
        else:
            report = json.loads(raw)
            entries = report["jobs"]
            if (report.get("run_id") != dispatch_id or report.get("project_root") != str(Path(root).resolve())
                    or len(entries) != len(batch["task_ids"])
                    or {job.get("project_task_id") for job in entries} != set(batch["task_ids"])):
                raise ValueError("The terminal report does not match the original tasks.")
        for entry in entries:
            job = {"dispatch_run_id": dispatch_id, **entry}
            task_id = job["project_task_id"]
            try:
                status, proof = dispatch_job_terminal(root, job)
                if status.get("failure_class") == WEB_SEARCH_RETIRED and task_id not in legacy_search_tasks:
                    raise ValueError("The retired Web Search refusal is outside the original batch scope.")
                proofs[task_id] = proof
            except (OSError, ValueError, KeyError, TypeError) as exc:
                value["unknown_task_ids"].append(task_id)
                value["reason"] = str(exc)
                continue
            # Bad output never proves a process is live. It may prevent safe
            # reuse/delivery while still allowing cancellation of ended work.
            if (status["status"] == "failed" and job.get("outcome") != "ok"
                    and task_id not in legacy_search_tasks):
                value["retryable_task_ids"].append(task_id)
            elif status["status"] == "completed" and job.get("outcome") == "ok":
                try:
                    if job.get("attribution_status") != "captured":
                        raise ValueError("The retained Worker output is not attributable.")
                    verify_dispatch_result(Path(root), job)
                    value["preserved_task_ids"].append(task_id)
                except (OSError, ValueError, KeyError, TypeError) as exc:
                    invalid_results.append(task_id)
                    value["reason"] = str(exc)
        if legacy_search_tasks and not value["reason"]:
            value["reason"] = "Web Search has been retired. Affected Workers cannot be retried under the old allowance."
        if not _quality_quiescent(root, batch):
            raise ValueError("A quality check, Reviewer or correction has an unknown outcome; preserve its execution slot.")
        value["can_abandon"] = not value["unknown_task_ids"]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        value.update(unknown_task_ids=list(batch["task_ids"]), reason=str(exc))
    if value["unknown_task_ids"] or invalid_results or batch["status"] != "blocked":
        value["retryable_task_ids"] = []
    if batch["status"] in {"delivered", "abandoned"}:
        value.update(retryable_task_ids=[], can_abandon=False, unknown_task_ids=[], reason=batch["status"])
    elif not value["reason"]:
        value["reason"] = ("Only the listed failed tasks will run again; successful results are retained."
                           if value["retryable_task_ids"] else "Retained results can be inspected or the undelivered batch explicitly abandoned.")
    if _continuation_pending_for_recovery(current, batch, "sha256:" + sha256(raw).hexdigest() if raw else None):
        value.update(can_resume_continuation=bool(value["retryable_task_ids"]), continuation_id=current["id"])
    value["version"] = _digest({"run_id": run_id, "dispatch_id": dispatch_id, "report": sha256(raw).hexdigest() if raw else None,
                              "proofs": proofs, "state": value})
    return value


def _response(workspace, project_key, root, batch, command):
    recovery = project_batch_recovery_evidence(workspace=workspace, project_key=project_key, root=root, run_id=batch["run_id"])
    return {"run_id": batch["run_id"], "attempt_id": command.get("attempt_id", ""),
            "dispatch_run_id": command.get("dispatch_run_id", effective_dispatch_id(batch)), "status": batch["status"],
            "recovery": recovery, "task_assistant_session": TaskAssistantSessionStore(workspace, project_key).read()}


def retire_project_batch_worker(*, workspace, project_key, root, run_id, job_id,
                               expected_recovery_version, confirmed_processes_stopped=False):
    """Trusted local Operator attestation; never infer retirement from HTTP/PID alone.

    The Operator must inspect descendants as well as the original process. Keep
    original running bytes and unknown exit code; only enable normal failed-task
    retry, which still requires its own confirmation and execution authority.
    """
    import os
    import socket

    from goodteam_os.assistant_requests import conversation_lock
    from goodteam_os.dispatch_workspace import _identifier, dispatch_workspace_lock, prepare_dispatch_workspace
    from goodteam_os.memory_storage import atomic_write

    if confirmed_processes_stopped is not True:
        raise ValueError("Confirm the original Worker and all related processes have stopped after local inspection.")
    _identifier(job_id)
    store, _saved = read_confirmed_project_batch(workspace, project_key, root, run_id)
    with goal_guard(workspace, project_key), project_batch_guard(workspace, project_key), conversation_lock(store):
        _store, batch = read_confirmed_project_batch(workspace, project_key, root, run_id)
        dispatch_id = effective_dispatch_id(batch)
        with dispatch_workspace_lock(Path(root), dispatch_id):
            report = json.loads(read_bytes(dispatch_artifact_root(root, dispatch_id) / "report.json"))
            entries = [entry for entry in report["jobs"] if entry.get("job_id") == job_id]
            if (batch["status"] != "blocked" or report.get("run_id") != dispatch_id
                    or report.get("project_root") != str(Path(root).resolve()) or len(entries) != 1
                    or entries[0].get("project_task_id") not in batch["task_ids"] or entries[0].get("outcome") == "ok"):
                raise ValueError("Only an interrupted Worker of the original blocked batch can be retired.")
            entry = {**entries[0], "dispatch_run_id": dispatch_id}
            receipt_path = dispatch_artifact_root(root, dispatch_id) / ("retired-worker-" + job_id + ".json")
            if read_bytes(receipt_path) is not None:
                dispatch_job_terminal(Path(root), entry)  # Replay verifies the original bytes.
                return project_batch_recovery_evidence(workspace=workspace, project_key=project_key, root=root, run_id=run_id)
            evidence = project_batch_recovery_evidence(workspace=workspace, project_key=project_key, root=root, run_id=run_id)
            if evidence["version"] != expected_recovery_version or not _quality_quiescent(root, batch):
                raise ValueError("Recovery evidence changed or quality execution is unresolved; inspect before confirming.")
            job_root = Path(root) / ".goodteam/workers/jobs" / job_id
            job_raw, raw = read_bytes(job_root / "job.json"), read_bytes(job_root / "status.json")
            job, status = json.loads(job_raw), json.loads(raw)
            context = job.get("sandbox_context") or {}
            if (job.get("id") != job_id or job.get("run_id") != dispatch_id
                    or status.get("job_id") != job_id or status.get("run_id") != dispatch_id
                    or job.get("status") != "running" or status.get("status") != "running"
                    or job.get("adapter") != "codex" or job.get("role") != "implementation"
                    or any(status.get(key) != job.get(key) or job.get(key) != entry.get(key) for key in ("role", "adapter"))
                    or context.get("mode") != "dispatch_isolated" or context.get("execution_id") != dispatch_id
                    or context.get("sandbox_id") != job_id or job.get("execution_id")
                    or status.get("exit_code") is not None or type(status.get("pid")) is not int or status["pid"] <= 0):
                raise ValueError("Original ordinary local Codex Worker identity is unavailable.")
            isolated = prepare_dispatch_workspace(Path(root), dispatch_id, None)
            if str(isolated.workspace(job_id)) != context.get("workspace_path"):
                raise ValueError("Original Worker workspace identity changed.")
            try:
                os.kill(status["pid"], 0)
            except ProcessLookupError:
                pass
            else:
                raise ValueError("Original Worker PID is still present; retirement is refused.")
            receipt = {"project_root": str(Path(root).resolve()), "dispatch_run_id": dispatch_id,
                       "job_id": job_id, "source_digest": sha256(raw + b"\0" + job_raw).hexdigest(),
                       "pid": status["pid"], "host": socket.gethostname(), "producer": "local_operator",
                       "processes_stopped": True, "recorded_at": datetime.now(UTC).isoformat()}
            atomic_write(receipt_path, json.dumps(receipt, sort_keys=True).encode())
            return project_batch_recovery_evidence(workspace=workspace, project_key=project_key, root=root, run_id=run_id)


def _recovery_task_claims(ledger, batch, *, retry):
    known = {task["id"]: task for task in ledger["tasks"]}
    for binding in batch["task_bindings"]:
        task = known.get(binding["task_id"], {})
        if (task.get("run_id") != batch["run_id"] or task.get("delivery_verified")
                or retry and task.get("status") == "canceled"
                or project_task_intent(task) != binding["task_intent"]):
            raise ValueError("The original project task claim or scope changed.")
    return known


def reconcile_recovery_tasks(root, project_key, batch, command):
    """Finish the admitted session command's LocalTaskStore projection once."""

    retry = command["request"]["action"] == "retry_project_batch"
    selected = command["request"].get("retry_task_ids", []) if retry else batch["task_ids"]
    tasks = LocalTaskStore(root, project_key)
    with tasks._lock():
        ledger = tasks._read()
        known = _recovery_task_claims(ledger, batch, retry=retry)
        changed = False
        target = "in_progress" if retry else "canceled"
        for identifier in selected:
            task = known[identifier]
            if task.get("status") != target:
                task.update(status=target, updated_at=tasks._now())
                changed = True
        if changed:
            tasks._write(ledger)


def _resume_command(workspace, project_key, root, batch, command_id):
    """Resume only this admitted command; never reapply continuation consent."""
    from goodteam_os.project_iteration_execution import run_queued_iteration_batch
    from goodteam_os.project_batch_lock import ProjectBatchBusyError

    command = batch["recovery_commands"][command_id]
    retry = command["request"]["action"] == "retry_project_batch"
    if retry:
        if batch.get("current_recovery_attempt") != command_id or batch["status"] in {"delivered", "abandoned"}:
            return
        # The existing batch registry observes a live attempt without acquiring
        # its long-running guard. A lost caller resumes that exact same identity.
        try:
            run_queued_iteration_batch(workspace=workspace, project_key=project_key, root=root,
                project_config=batch["project_config"], proposal_ids=batch["proposal_ids"],
                expected_revisions=batch["expected_revisions"], confirmed=True, background=True)
        except ProjectBatchBusyError:
            pass
    elif batch["status"] == "abandoned":
        with goal_guard(workspace, project_key), project_batch_guard(workspace, project_key):
            reconcile_recovery_tasks(root, project_key, batch, command)


def retry_project_batch_from_manager(*, workspace, project_key, root, pending):
    """将已保存的 Manager 决定交给原恢复服务。调用方持有项目续跑锁。"""
    packet, selection = pending["packet"], pending["selection"]
    feedback = packet["batch_feedback"]
    request = {"action": "retry_project_batch", "run_id": feedback["batch_run_id"],
               "expected_recovery_version": feedback["recovery_version"],
               "retry_task_ids": selection["retry_task_ids"], "idempotency_key": "manager:" + packet["packet_digest"]}
    from goodteam_os.project_batch_lock import ProjectBatchBusyError

    try:
        result = _recover_project_batch(workspace=workspace, project_key=project_key, root=root,
                                        request=request, manager_pending=pending)
    except ProjectBatchBusyError:
        return TaskAssistantSessionStore(workspace, project_key).read()["project_continuation"]
    except OSError:
        saved = TaskAssistantSessionStore(workspace, project_key).read()
        command_id = sha256(request["idempotency_key"].encode()).hexdigest()
        command = saved.get("project_task_batches", {}).get(request["run_id"], {}).get("recovery_commands", {}).get(command_id)
        if not command or command["request"] != request:
            raise
        return saved["project_continuation"]
    return result["task_assistant_session"]["project_continuation"]


def recover_project_batch(*, workspace, project_key, root, request):
    """用当前证据恢复原批次，保留已完成的工作。"""
    return _recover_project_batch(workspace=workspace, project_key=project_key, root=root,
                                  request=request, manager_pending=None)


def _recover_project_batch(*, workspace, project_key, root, request, manager_pending):
    """Manager 调用已持有续跑锁。HTTP 调用在此获取续跑锁。"""
    from goodteam_os.assistant_requests import conversation_lock
    from goodteam_os.project_iteration_execution import (
        _require_execution_slot, _require_authority,
    )
    action, key = request.get("action"), request.get("idempotency_key")
    if (action not in {"retry_project_batch", "abandon_project_batch"}
            or manager_pending is None and request.get("confirmed") is not True
            or not isinstance(key, str) or not 1 <= len(key) <= 256):
        raise ValueError("Confirm recovery with a stable command identity.")
    retry = action == "retry_project_batch"
    if "resume_continuation" in request and type(request["resume_continuation"]) is not bool:
        raise ValueError("Explicitly choose whether to resume the same blocked continuation.")
    if retry and manager_pending is None and request.get("billing_acknowledged") is not True:
        raise ValueError("Confirm the additional failed-task Worker charges.")
    store, batch = read_confirmed_project_batch(workspace, project_key, root, request.get("run_id"))
    command_id = sha256(key.encode()).hexdigest()
    # Replaying repairs only this command's incomplete projection/launch. The
    # continuation consent is never applied again, including after owner Stop.
    previous = batch.get("recovery_commands", {}).get(command_id)
    if previous:
        if previous["request"] != request:
            raise ValueError("Recovery command identity was already used with different inputs.")
        if manager_pending is not None:
            return {"task_assistant_session": store.read()}
        _resume_command(workspace, project_key, root, batch, command_id)
        return _response(workspace, project_key, root, store.read()["project_task_batches"][batch["run_id"]], previous)
    guard = goal_guard(workspace, project_key) if manager_pending is None else nullcontext()
    with guard, project_batch_guard(workspace, project_key), conversation_lock(store):
        _store, batch = read_confirmed_project_batch(workspace, project_key, root, batch["run_id"])
        previous = batch.get("recovery_commands", {}).get(command_id)
        if previous:
            if previous["request"] != request:
                raise ValueError("Recovery command identity was already used with different inputs.")
            command = previous
        else:
            evidence = project_batch_recovery_evidence(workspace=workspace, project_key=project_key, root=root, run_id=batch["run_id"])
            if evidence["unknown_task_ids"]:
                raise ValueError(evidence["reason"])
            if request.get("expected_recovery_version") != evidence["version"]:
                raise ValueError("Recovery evidence changed; inspect the current batch before confirming.")
            if not evidence["can_abandon"]:
                raise ValueError("This batch is not available for recovery.")
            if retry:
                _require_execution_slot(workspace, project_key, batch["run_id"],
                                        task_ids=batch["task_ids"] if manager_pending is not None else None)
                _require_authority(workspace, project_key, root, batch["project_config"], batch.get("expected_authority"))
            selected = request.get("retry_task_ids")
            if retry and (not isinstance(selected, list) or not selected or any(not isinstance(item, str) for item in selected)
                          or len(set(selected)) != len(selected)
                          or not set(selected).issubset(evidence["retryable_task_ids"])):
                raise ValueError("Select only the observed terminal failures displayed for this batch.")
            tasks = LocalTaskStore(root, project_key)
            with tasks._lock():
                ledger = tasks._read()
                known = _recovery_task_claims(ledger, batch, retry=retry)
                command = {"request": request, "created_at": datetime.now(UTC).isoformat()}
                if retry:
                    raw = read_bytes(dispatch_artifact_root(root, effective_dispatch_id(batch)) / "report.json")
                    parent = json.loads(raw)
                    source = {"run_id": parent["run_id"], "report_digest": sha256(raw).hexdigest(), "retry_task_ids": selected}
                    read_dispatch_recovery(Path(root), source)
                    identity = batch["run_id"] + "-retry-" + command_id
                    dispatch_id = "dispatch-" + sha256(identity.encode()).hexdigest()
                    by_task = {job["project_task_id"]: job for job in parent["jobs"]}
                    tracks = []
                    for original in batch["tracks"]:
                        if original["project_task_id"] in selected:
                            old = by_task[original["project_task_id"]]
                            status, _proof = dispatch_job_terminal(Path(root), {"dispatch_run_id": parent["run_id"], **old})
                            previous_job = json.loads(read_bytes(Path(root) / ".goodteam/workers/jobs" / old["job_id"] / "job.json"))
                            tracks.append({**original, "original_failed_job_id": old["job_id"],
                                "retry_attempt": len(batch.get("recovery_commands", {})) + 1,
                                "retry_of_idempotency_key": previous_job.get("idempotency_key", ""),
                                **({"retry_method_mode": previous_job["method_loading_mode"]}
                                   if previous_job.get("method_loading_mode") in ORDINARY_METHODS else {}),
                                **({"provider_connection": previous_job.get("provider_connection")}
                                   if canonical_agent(previous_job.get("adapter")) in AGENT_PROTOCOLS
                                   and (not previous_job.get("task_skill_context")
                                        or previous_job.get("method_loading_mode") in ORDINARY_METHODS)
                                   else {}),
                                "context": original["context"] + "\nPrevious observed failed attempt " + old["job_id"]
                                    + ": " + status.get("summary", "")[:1800]
                                    + "\nUse the original task scope; the retained failure is feedback, not new authority."})
                    command.update(attempt_id=identity, dispatch_run_id=dispatch_id, source=source, tracks=tracks, started=False)
                def persist(session):
                    current = session.get("project_continuation") or {}
                    if manager_pending is not None:
                        _admit_manager_retry(current, batch, command, manager_pending, evidence)
                    elif request.get("resume_continuation") is True:
                        pending = _continuation_pending_for_recovery(current, batch,
                            "sha256:" + command["source"]["report_digest"] if retry else None)
                        if (not retry or not evidence["can_resume_continuation"] or pending is None
                                or current.get("id") != request.get("continuation_id")):
                            raise ValueError("Only the same blocked continuation can resume; stopped authorization is not revived.")
                        current.update(status="active", pending_batch=pending, reason="explicit_failed_task_recovery")
                    saved = session["project_task_batches"][batch["run_id"]]
                    saved.setdefault("recovery_commands", {})[command_id] = command
                    if retry:
                        saved.update(current_recovery_attempt=command_id, current_dispatch_run_id=dispatch_id, status="claimed")
                    else:
                        saved.update(status="abandoned")
                        if (current.get("pending_batch") or {}).get("run_id") == batch["run_id"]:
                            current.update(status="stopped", pending_batch=None, reason="batch_abandoned")
                    for proposal in session.get("queued_task_proposals", []):
                        if proposal.get("run_id") == batch["run_id"] and (not retry or proposal.get("project_task_id") in selected):
                            proposal["status"] = "running" if retry else "cancelled"
                    return session
                # Commit authority first. Replaying this command never creates a
                # replacement attempt if task projection or launch is interrupted.
                store._mutate(persist)
                for identifier in selected if retry else batch["task_ids"]:
                    known[identifier].update(status="in_progress" if retry else "canceled", updated_at=tasks._now())
                tasks._write(ledger)
    if manager_pending is not None:
        return {"task_assistant_session": store.read()}
    _resume_command(workspace, project_key, root, store.read()["project_task_batches"][batch["run_id"]], command_id)
    batch = store.read()["project_task_batches"][batch["run_id"]]
    return _response(workspace, project_key, root, batch, command)


def _admit_manager_retry(current, batch, command, pending, evidence):
    from goodteam_os.project_outcome_discovery import _input_receipts, authorization_digest

    packet = pending["packet"]
    feedback = packet["batch_feedback"]
    if (current.get("status") != "active" or current.get("discovery_pending") != pending
            or not (current.get("discovery") or {}).get("use_project_backlog")
            or current.get("id") != batch.get("expected_continuation_id")
            or current.get("authority") != batch.get("expected_authority")
            or current.get("authorization_digest") != packet.get("authorization_digest")
            or current["authorization_digest"] != authorization_digest(current)
            or current.get("batch_feedback_pending") != feedback["observation_key"]
            or current.get("batch_observations", {}).get(feedback["observation_key"]) != feedback
            or feedback["dispatch_run_id"] != evidence["current_dispatch_run_id"]
            or feedback["dispatch_report_digest"] != "sha256:" + command["source"]["report_digest"]
            or current["max_batches"] is not None and current["batches_started"] >= current["max_batches"]):
        raise ValueError("The original Manager recovery decision or project scope changed.")
    command["manager_continuation_id"] = current["id"]
    trigger = pending["trigger_ref"]
    if current.get("undelivered_feedback_anchor") == feedback["observation_key"]:
        current.pop("undelivered_feedback_anchor")
    current.update(
        pending_batch={key: batch[key] for key in ("run_id", "task_ids", "proposal_ids", "expected_revisions")},
        discovery_pending=None, batch_feedback_pending=None,
        discovery_consumed=list(dict.fromkeys([*current.get("discovery_consumed", []), *_input_receipts(packet), trigger])),
        batches_started=current["batches_started"] + 1, reason="manager_failed_task_recovery",
        discovery_last={"status": "retry_queued", "packet_digest": packet["packet_digest"], "trigger_ref": trigger,
                        "outcome_receipt_id": feedback["receipt_id"], "task_ids": command["source"]["retry_task_ids"],
                        "rationale": pending["selection"]["rationale"]},
    )


def dispatch_recovery(*, workspace, project_key, root, batch):
    """Dispatch the admitted retry whose report is still missing."""
    from goodteam_os.dispatch import dispatch_tracks
    from goodteam_os.project_iteration_execution import _require_authority, _require_goal_source, _require_continuation

    store = TaskAssistantSessionStore(workspace, project_key)
    command_id = batch["current_recovery_attempt"]
    command = batch["recovery_commands"][command_id]
    def check_start(*_):
        _require_goal_source(workspace, project_key, batch.get("goal_source"), batch["run_id"])
        _require_continuation(store.read(), command.get("manager_continuation_id"))

    _require_authority(workspace, project_key, root, batch["project_config"], batch.get("expected_authority"))
    read_dispatch_recovery(Path(root), command["source"])
    if command["started"]:
        # A reserved transport is not a new permission after restart. All
        # original attempt jobs need durable returns before report recovery.
        from goodteam_os.workers import WorkerJobStore
        found = [job for job in WorkerJobStore(root).list_jobs() if job.get("run_id") == command["dispatch_run_id"]]
        if len(found) != len(command["tracks"]):
            raise ValueError("Recovery dispatch outcome is unknown; no replacement attempt was started.")
        for job in found:
            dispatch_job_terminal(Path(root), {**job, "job_id": job["id"], "dispatch_run_id": command["dispatch_run_id"]})
    else:
        check_start()
        def started(session):
            _require_continuation(session, command.get("manager_continuation_id"))
            session["project_task_batches"][batch["run_id"]]["recovery_commands"][command_id]["started"] = True
            return session
        store._mutate(started)
    reconcile_recovery_tasks(root, project_key, batch, command)
    return dispatch_tracks(project_root=Path(root).resolve(), tracks=command["tracks"],
        projects_dir=Path(workspace) / "projects", logical_task_id=command["attempt_id"],
        require_isolation=True, recovery_source=command["source"],
        capacity_check_start=check_start,
        **({"worker_setup": batch["worker_setup"]} if batch.get("worker_setup") else {}))
