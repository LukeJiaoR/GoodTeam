"""[INPUT]: 已确认的轨道、项目快照和 WorkerJobStore。
[OUTPUT]: Git 或只读目录快照的隔离派工、并发限制和结果报告。
[POS]: 批次执行与独立审查共享的 Worker 池。
[PROTOCOL]: Update this header on change, then check AGENTS.md
"""
from __future__ import annotations

import os
import hashlib
import json
import subprocess
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, TYPE_CHECKING
from uuid import uuid4

from goodteam_os.skills.pi_methods import ORDINARY_METHODS, ORDINARY_PI_METHODS

from goodteam_os.database import provider_environment
from goodteam_os.models import _parse_simple_yaml
from goodteam_os.parallel_capacity import DEFAULT_MAX_CONCURRENT_WORKERS, dispatch_pool_size
from goodteam_os.workers import WorkerJobStore

if TYPE_CHECKING:
    from goodteam_os.skills.codex_runtime import CodexReviewAdmission


def ensure_dispatch_project_root_is_safe(
    project_root: Path,
    *,
    configured_repo_paths: list[Path] | None = None,
    projects_dir: Path = Path("projects"),
    allow_unsafe: bool = False,
) -> dict[str, object]:
    if allow_unsafe:
        return {"safe": True, "reason": ""}
    resolved_root = project_root.resolve()
    for repo_path in configured_repo_paths if configured_repo_paths is not None else configured_project_repo_paths(projects_dir):
        resolved_repo = repo_path.resolve()
        if resolved_root == resolved_repo or resolved_repo in resolved_root.parents:
            return {
                "safe": False,
                "reason": f"project_root {resolved_root} is inside configured project repo {resolved_repo}",
            }
    return {"safe": True, "reason": ""}


def configured_project_repo_paths(projects_dir: Path = Path("projects")) -> list[Path]:
    paths: list[Path] = []
    if not projects_dir.is_dir():
        return paths
    for config_path in sorted(projects_dir.glob("*.local.yaml")):
        try:
            target = _parse_simple_yaml(config_path)
        except Exception:
            continue
        repos = target.get("repos", {})
        if not isinstance(repos, dict):
            continue
        for value in repos.values():
            raw = str(value).strip()
            if raw:
                paths.append(Path(raw).expanduser())
    return paths


def run_track_verify(command: str, *, cwd: Path) -> dict[str, object]:
    try:
        shell = os.getenv("SHELL") or "/bin/sh"
        completed = subprocess.run(
            [shell, "-lc", command],
            cwd=cwd,
            env=provider_environment(),
            capture_output=True,
            text=True,
            check=False,
        )
        stdout = completed.stdout or ""
        stderr = completed.stderr or ""
        exit_code = int(completed.returncode)
    except Exception as exc:
        stdout = ""
        stderr = str(exc)
        exit_code = 1
    return {
        "command": command,
        "cwd": str(cwd),
        "exit_code": exit_code,
        "stdout": stdout,
        "stderr": stderr,
        "passed": exit_code == 0,
        "output_tail": _output_tail(f"{stdout}\n{stderr}"),
    }


def dispatch_tracks(
    *,
    project_root: Path,
    tracks: list[dict[str, object]],
    verify_commands: dict[str, str] | None = None,
    constraints_file: Path | None = None,
    research_report_file: Path | None = None,
    projects_dir: Path | None = None,
    allow_unsafe: bool = False,
    logical_task_id: str = "",
    codex_review_admission: CodexReviewAdmission | None = None,
    require_isolation: bool = False,
    recovery_source: dict | None = None,
    candidate_source: dict | None = None,
    worker_setup: dict | None = None,
    capacity_check_start=None,
) -> dict[str, object]:
    # Exact-source reviews own a separate immutable source protocol. Ordinary
    # writing tracks must retain one baseline and workspace across replay.
    arguments = dict(project_root=project_root, tracks=tracks, verify_commands=verify_commands,
                     constraints_file=constraints_file, research_report_file=research_report_file,
                     projects_dir=projects_dir, allow_unsafe=allow_unsafe,
                     logical_task_id=logical_task_id or str(uuid4()),
                     codex_review_admission=codex_review_admission, require_isolation=require_isolation,
                     recovery_source=recovery_source, candidate_source=candidate_source,
                     worker_setup=worker_setup,
                     capacity_check_start=capacity_check_start)
    if any(track.get("review_target") is not None for track in tracks):
        return _dispatch_tracks(**arguments)
    from goodteam_os.skills.task_start import registered_project_scope

    registered_scope = registered_project_scope(project_root)
    from goodteam_os.dispatch_workspace import dispatch_artifact_root, dispatch_workspace_lock
    from goodteam_os.memory_storage import atomic_write, read_bytes
    from goodteam_os.skills.models import canonical_json, content_digest

    logical_id = str(arguments["logical_task_id"])
    run_id = "dispatch-" + content_digest(logical_id.encode("utf-8"))[7:]
    artifact_root = dispatch_artifact_root(project_root, run_id)
    request = {"project_root": str(project_root.absolute()), "tracks": tracks,
               "verify_commands": verify_commands or {}, "constraints": _constraints_from_file(constraints_file),
               "constraints_source": str(constraints_file) if constraints_file else "",
               "research_report_source": str(research_report_file) if research_report_file else "",
               "research_digest": hashlib.sha256(research_report_file.read_bytes()).hexdigest()
               if research_report_file else "",
               **({"require_isolation": True} if require_isolation else {})}
    if recovery_source is not None:
        request["recovery_source"] = recovery_source
    if candidate_source is not None:
        request["candidate_source"] = candidate_source
    if worker_setup:
        request["worker_setup"] = worker_setup
    def dispatch_locked():
        saved = read_bytes(artifact_root / "request.json")
        from goodteam_os.skills.role_packages import ROLE_METHODS_VERSION as DEFAULT_ROLE_METHODS, ROLE_PACKAGES
        capture_defaults = False
        from goodteam_os.dispatch_methods import new_plan, ordinary
        track_methods = (json.loads(saved).get("track_methods") if saved is not None else
                         new_plan(registered_scope, project_root, logical_id, tracks)
                         if not (artifact_root / "baseline.json").exists() else None)
        if track_methods is not None:
            request["track_methods"] = track_methods
        arguments["track_methods"] = track_methods
        if saved is not None:
            capture_defaults = json.loads(saved).get("default_role_methods") == DEFAULT_ROLE_METHODS
        elif (registered_scope is not None and not (artifact_root / "baseline.json").exists()
                and all(ordinary(track) and track.get("role") in ROLE_PACKAGES for track in tracks)):
            # Existing pre-marker jobs are historical, not new default-method starts.
            history = WorkerJobStore(project_root)
            capture_defaults = not any(history.find_job_by_idempotency_key(
                f"direct-job:{registered_scope[1]}:{logical_id}:{index}") for index in range(len(tracks)))
        if saved is None and capture_defaults:
            from goodteam_os.service import task_input_state_dir
            from goodteam_os.skills.task_locks import TaskSkillIdentity
            from goodteam_os.skills.task_service import ProjectTaskSkillService
            if (Path(task_input_state_dir()) / "skills/task-locks").exists():
                prior = ProjectTaskSkillService(registered_scope[0], registered_scope[1],
                    worker_roots=(project_root,)).locks.find_task(
                    task=TaskSkillIdentity("direct_task", registered_scope[1], logical_id),
                    command_key=f"direct-start:{registered_scope[1]}:{logical_id}")
                if prior is not None:
                    capture_defaults = (prior["lock"]["start_input"]["request"]["confirmed_input"]
                                        .get("default_role_methods") == DEFAULT_ROLE_METHODS)
        if capture_defaults:
            request["default_role_methods"] = DEFAULT_ROLE_METHODS
        arguments["default_role_methods"] = capture_defaults
        encoded = canonical_json(request).encode("utf-8")
        if saved is not None and saved != encoded:
            if registered_scope is not None:
                from goodteam_os.skills.models import SkillConflict

                raise SkillConflict("operation_conflict", "dispatch_request_changed: use the original inputs or a new task ID.")
            raise ValueError("dispatch_request_changed: use the original inputs or a new task ID.")
        if saved is None:
            atomic_write(artifact_root / "request.json", encoded)
        report = read_bytes(artifact_root / "report.json")
        if report is not None:
            from goodteam_os.dispatch_workspace import prepare_dispatch_workspace

            prepare_dispatch_workspace(project_root, run_id, None)
            return json.loads(report)
        try:
            result = _dispatch_tracks(**arguments)
        except SkillError:
            # Existing protected tasks predate this ordinary-dispatch guard.
            # A rejected first request must not replace their original identity.
            if saved is None and track_methods is None and not (artifact_root / "baseline.json").exists():
                (artifact_root / "request.json").unlink(missing_ok=True)
            raise
        # Skill tasks retain their own protected result/revocation checks and
        # do not own an ordinary dispatch Git baseline.
        if "baseline" in result:
            atomic_write(artifact_root / "report.json", canonical_json(result).encode("utf-8"))
        return result

    from goodteam_os.skills.models import SkillError

    # The storage lock translates its own Skill filesystem errors. Preserve
    # task-protocol errors by raising them after the lock has been released.
    failure = None
    with dispatch_workspace_lock(project_root, run_id):
        try:
            return dispatch_locked()
        except SkillError as exc:
            failure = exc
    raise failure


def _dispatch_tracks(
    *, project_root: Path, tracks: list[dict[str, object]],
    verify_commands: dict[str, str] | None = None, constraints_file: Path | None = None,
    research_report_file: Path | None = None, projects_dir: Path | None = None,
    allow_unsafe: bool = False, logical_task_id: str = "",
    codex_review_admission: CodexReviewAdmission | None = None,
    require_isolation: bool = False,
    recovery_source: dict | None = None, candidate_source: dict | None = None,
    worker_setup: dict | None = None,
    default_role_methods: bool = False, track_methods: dict | None = None,
    capacity_check_start=None,
) -> dict[str, object]:
    safety_kwargs: dict[str, object] = {"allow_unsafe": allow_unsafe}
    if projects_dir is not None:
        safety_kwargs["projects_dir"] = projects_dir
    safety = ensure_dispatch_project_root_is_safe(project_root, **safety_kwargs)
    # Project batches may read their configured source only when ordinary
    # dispatch is required to provision a retained isolated Git copy for EACH
    # Worker. The source never becomes a worker cwd or an integration target.
    if not safety["safe"] and not require_isolation:
        raise ValueError(str(safety["reason"]))
    roles = [str(track.get("role", "")) for track in tracks]
    track_ids = [str(track.get("track_id") or track.get("role", "")) for track in tracks]
    if not roles or any(not role for role in roles) or any(not key for key in track_ids) or len(set(track_ids)) != len(track_ids):
        raise ValueError("Dispatch requires at least one track and distinct track identities (or roles).")
    if any(track.get("review_target") is not None for track in tracks) and (
        len(tracks) != 1 or tracks[0].get("role") != "code_review"
    ):
        raise ValueError("Exact-source review requires one code_review track.")
    # Validate trusted composition before recording a task. Neither track JSON
    # nor a Skill may supply admission, and each execution thread retains it.
    store = WorkerJobStore(project_root, **_review_runtime_kwargs(codex_review_admission))
    from goodteam_os.skills.codex_local import LocalCodexReviewAdmission
    from goodteam_os.skills.codex_trusted import TrustedCodexReviewAdmission

    local_review = isinstance(codex_review_admission, (LocalCodexReviewAdmission, TrustedCodexReviewAdmission))
    if local_review and (len(tracks) != 1 or tracks[0].get("role") != "code_review"
                         or tracks[0].get("adapter") != "codex" or not tracks[0].get("review_target")):
        raise ValueError("Local exposure authorization requires one exact-source Codex Reviewer track.")
    if any(track.get("review_target") is not None for track in tracks) and verify_commands:
        raise ValueError("Exact-source review cannot run post-review shell verification commands.")
    if codex_review_admission is not None and any(
        track.get("role") == "code_review" and track.get("adapter") == "codex" and not track.get("model")
        for track in tracks
    ):
        raise ValueError("An admitted Codex Reviewer requires an explicit model before task creation.")
    constraints = _constraints_from_file(constraints_file)
    from goodteam_os.skills.models import content_digest
    from goodteam_os.skills.task_locks import TaskSkillIdentity
    from goodteam_os.skills.task_start import capture_task_start, registered_project_scope
    from goodteam_os.skills.worker_requests import subject_for_role

    logical_id = logical_task_id or str(uuid4())
    run_id = "dispatch-" + content_digest(logical_id.encode("utf-8"))[7:]
    scope = registered_project_scope(project_root)
    context = {}
    key = ""
    ordinary_method_mode = ""
    parent_report = None
    retained = []
    if recovery_source is not None:
        from goodteam_os.dispatch_workspace import read_dispatch_recovery

        if not require_isolation or set(track_ids) != set(recovery_source["retry_task_ids"]):
            raise ValueError("Recovery must execute only its explicitly confirmed failed task subset.")
        parent_report = read_dispatch_recovery(project_root, recovery_source)
        retained = [job for job in parent_report["jobs"] if job["project_task_id"] not in track_ids]
    per_track_methods = None
    if scope is not None and track_methods is not None:
        from goodteam_os.dispatch_methods import capture_plan
        key = scope[1]
        per_track_methods = capture_plan(track_methods, scope=scope, root=project_root,
            logical_id=logical_id, tracks=tracks, parent_report=parent_report, confirmed_input={
                "tracks": tracks, "constraints": constraints, "verify_commands": verify_commands or {},
                "constraints_source": str(constraints_file) if constraints_file else "",
                "research_report_source": str(research_report_file) if research_report_file else ""})
        if require_isolation and any(c and not m for c, m in per_track_methods):
            raise ValueError("Project batches require ordinary isolated Workers; protected Skill work uses its original execution contract.")
    elif scope is not None:
        workspace, key = scope
        task_identity = TaskSkillIdentity("direct_task", key, logical_id)
        command_key = f"direct-start:{key}:{logical_id}"
        subjects = tuple(sorted({subject_for_role(str(track["role"])) for track in tracks}))
        # A historical capture keeps its exact inventory; only new tasks scope
        # methods to the Roles they actually dispatch. capture_task_start still
        # validates the original confirmation before replaying that receipt.
        from goodteam_os.service import task_input_state_dir
        from goodteam_os.skills.task_service import ProjectTaskSkillService

        previous = None
        if (Path(task_input_state_dir()).expanduser().resolve() / "skills" / "task-locks").exists():
            previous = ProjectTaskSkillService(workspace, key, worker_roots=(project_root,)).locks.find_task(
                task=task_identity, command_key=command_key)
            if previous is not None:
                start = previous["lock"].get("start_input")
                if not isinstance(start, dict) or start.get("schema_version") != "task_skill_start_input.v1":
                    from goodteam_os.skills.models import SkillError

                    raise SkillError("task_start_input_missing", "The original task confirmation is unavailable.")
                subjects = tuple(start["request"]["subjects"])
        # The producer chooses only for NEW confirmed ordinary Pi tasks. A
        # historical task without this marker retains its original strict path,
        # even when no Worker was published before interruption.
        eligible = all(track.get("adapter") in {"pi", "pi-rpc"}
                       and track.get("execution_policy", "standard") == "standard"
                       and track.get("role") != "code_review" and not track.get("review_target")
                       for track in tracks)
        if previous is None:
            ordinary_method_mode = "ordinary_pi_methods.v1" if eligible else ""
        else:
            ordinary_method_mode = str(start["request"]["confirmed_input"].get("method_loading_mode") or "")
            if ordinary_method_mode and (ordinary_method_mode != "ordinary_pi_methods.v1" or not eligible):
                raise ValueError("Original task method mode is incompatible with these tracks.")
        from goodteam_os.skills.role_packages import ROLE_METHODS_VERSION as DEFAULT_ROLE_METHODS
        context = capture_task_start(
            default_role_methods=default_role_methods or isinstance(codex_review_admission, TrustedCodexReviewAdmission),
            workspace=workspace, project_key=key, worker_root=project_root,
            task=task_identity, command_key=command_key, subjects=subjects,
            confirmed_input={"tracks": tracks, "constraints": constraints, "verify_commands": verify_commands or {},
                             "constraints_source": str(constraints_file) if constraints_file else "",
                             "research_report_source": str(research_report_file) if research_report_file else "",
                             **({"method_loading_mode": ordinary_method_mode} if ordinary_method_mode else {}),
                             **({"default_role_methods": DEFAULT_ROLE_METHODS} if default_role_methods else {})},
            **({"protocol_only_review": True} if local_review else {}),
        )
    if local_review and not context:
        raise ValueError("Local execution requires a registered project and its captured task protocol.")
    if require_isolation and (context and not ordinary_method_mode or any(track.get("review_target") is not None for track in tracks)):
        raise ValueError("Project batches require ordinary isolated Workers; protected Skill work uses its original execution contract.")
    if candidate_source is not None and (not require_isolation or recovery_source is not None):
        raise ValueError("A continuation candidate requires a new isolated project batch.")
    if require_isolation or worker_setup:
        from goodteam_os.project_environment import environment_for_task, worker_environment_instructions

        tracks = [{**track, "context": str(track.get("context", "")) + "\n" +
                   worker_environment_instructions(environment_for_task(project_root, worker_setup))} for track in tracks]
    jobs_by_role = [
        _create_track_job(
            store,
            run_id=run_id,
            track=track,
            constraints=constraints,
            constraints_source=str(constraints_file) if constraints_file else "",
            research_report_source=str(research_report_file) if research_report_file else "",
            method_context=per_track_methods[index][0] if per_track_methods is not None else context,
            project_key=key, method_loading_mode=per_track_methods[index][1] if per_track_methods is not None else ordinary_method_mode,
            command_key=f"direct-job:{key}:{logical_id}:{index}",
        )
        for index, track in enumerate(tracks)
    ]
    from goodteam_os.dispatch_workspace import DirectoryDispatchWorkspace, prepare_dispatch_workspace

    isolated = None
    if all(not job.get("skill_execution_snapshot_ref")
           or job.get("method_loading_mode") in ORDINARY_METHODS for job in jobs_by_role):
        directory_allowed = (require_isolation and not verify_commands and not worker_setup
                             and all(track.get("execution_policy") == "read_only" for track in tracks))
        isolated = prepare_dispatch_workspace(project_root, run_id, [str(job["id"]) for job in jobs_by_role],
            **({"baseline_from": recovery_source["run_id"]} if recovery_source is not None else {}),
            **({"candidate_source": candidate_source} if candidate_source is not None else {}),
            **({"worker_setup": worker_setup} if worker_setup else {}),
            **({"allow_directory_snapshot": True} if directory_allowed else {}))
    directory_snapshot = isinstance(isolated, DirectoryDispatchWorkspace)
    if isolated:
        from goodteam_os.project_environment import environment_for_task, bind_environment

        for job in jobs_by_role:
            environment = environment_for_task(project_root, worker_setup)
            if directory_snapshot:
                environment.update(shared_paths=[], source_git_state=isolated.metadata["source_git_state"])
            elif job['adapter'] == 'codebuddy':
                # 文件工具只访问隔离目录。共享依赖链接会指向目录外。
                environment['shared_paths'] = []
            else:
                bind_environment(isolated.workspace(str(job["id"])), environment)
            # The shared paths are runtime inputs; the source cwd stays isolated.
            job["project_environment"] = environment
    if require_isolation and isolated is None:
        raise ValueError("Project batch isolation was not established; no Worker was started.")
    results_by_id: dict[str, dict[str, object]] = {}
    # Extra jobs wait in ThreadPoolExecutor's queue; planned work is not
    # discarded just because it exceeds the simultaneous Worker capacity.
    max_workers = dispatch_pool_size(len(jobs_by_role))
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        futures = {
            executor.submit(_run_dispatched_job, project_root, job, dict(verify_commands or {}),
                            **({"dispatch_context": {"available": True, "mode": "dispatch_isolated",
                                "workspace_path": str(isolated.workspace(str(job["id"]))),
                                "execution_id": run_id, "sandbox_id": str(job["id"]),
                                "project_environment": {key: value for key, value in job["project_environment"].items() if key != "setup"},
                                **({"worker_setup": worker_setup} if worker_setup else {})}} if isolated else {}),
                            **_review_runtime_kwargs(codex_review_admission), capacity_check_start=capacity_check_start): job
            for job in jobs_by_role
        }
        for future in as_completed(futures):
            job = futures[future]
            try:
                results_by_id[str(job["id"])] = future.result()
            except Exception as exc:
                results_by_id[str(job["id"])] = {**_exception_report(role=str(job["role"]), error=exc),
                                                "job_id": str(job["id"]),
                                                **{key: job[key] for key in ("worker_id", "worker_name") if job.get(key)}}

    jobs = [results_by_id.get(str(job["id"]), _exception_report(role=str(job["role"]), error=RuntimeError("missing result"))) for job in jobs_by_role]
    for result, track_id, track in zip(jobs, track_ids, tracks):
        result["track_id"] = track_id
        if track.get("project_task_id"):
            result["project_task_id"] = str(track["project_task_id"])
        result["dispatch_run_id"] = run_id
    if isolated:
        for job in jobs:
            try:
                captured = isolated.collect(str(job["job_id"]))
                key = isolated.result_identity_field
                if job.get(key) != captured[key]:
                    raise ValueError("dispatch_result_changed: Worker files changed after verification.")
                job.update(captured, attribution_status="captured")
            except Exception as exc:
                job.update(changed_files=None, attribution_status="unknown", attribution_error=str(exc),
                           outcome="needs_human")
        for job, track in zip(jobs, tracks):
            domains = track.get("write_domains")
            if domains is None and track.get("execution_policy") != "read_only":
                continue
            from goodteam_os.project_iteration import normalize_write_domains

            allowed = [] if domains == [] else normalize_write_domains(domains)
            changed = job.get("changed_files")
            valid = isinstance(changed, list) and (
                not changed if track.get("execution_policy") == "read_only" else
                allowed is not None and all(any(path == domain or path.startswith(domain + "/")
                                               for domain in allowed) for path in changed))
            job["write_scope_verified"] = bool(valid)
            if not valid:
                job.update(outcome="needs_human", scope_error="Worker changed files outside its approved write scope.")
    fresh_jobs = list(jobs)
    if parent_report is not None:
        by_task = {job["project_task_id"]: job for job in [*retained, *jobs]}
        jobs = [by_task[job["project_task_id"]] for job in parent_report["jobs"]]
    ok = [job for job in jobs if job.get("outcome") == "ok"]
    reviews = [job for job in jobs if job.get("outcome") == "review_received"]
    needs_human = [job for job in jobs if job.get("outcome") == "needs_human"]
    file_to_roles: dict[str, set[str]] = defaultdict(set)
    for job in jobs:
        role = str(job.get("track_id", job.get("role", "")))
        for path in job.get("changed_files") or []:
            if role and isinstance(path, str):
                file_to_roles[path].add(role)
    file_collisions = [
        {"path": path, "roles": sorted(roles)}
        for path, roles in sorted(file_to_roles.items())
        if len(roles) > 1
    ]
    integration = {"status": "not_applicable"}
    if isolated:
        integration = ({"status": "blocked", "reason": "worker_or_evidence_failed"} if needs_human
                       else {"status": "blocked", "reason": "file_collisions"} if file_collisions
                       else {"status": "not_applicable", "reason": "read_only_directory_snapshot"} if directory_snapshot
                       else isolated.integrate([str(job["job_id"]) for job in fresh_jobs],
                            expected_results={str(job["job_id"]): str(job["result_commit"]) for job in fresh_jobs},
                            retained_results=retained))
    execution_ok = not needs_human
    return {
        "all_ok": execution_ok and integration["status"] in {"succeeded", "not_applicable"},
        "execution_ok": execution_ok,
        "has_collisions": bool(file_collisions),
        "file_collisions": file_collisions,
        "jobs": jobs,
        "ok": ok,
        "reviews": reviews,
        "needs_human": needs_human,
        "run_id": run_id,
        "project_root": str(project_root),
        "integration": integration,
        **({"recovery_source": recovery_source} if recovery_source is not None else {}),
        **({"candidate_source": candidate_source} if candidate_source is not None else {}),
        "worker_capacity": {
            "configured_max_concurrent_workers": DEFAULT_MAX_CONCURRENT_WORKERS,
            "pool_size": max_workers,
            "scheduled_jobs": len(jobs_by_role),
            "jobs_beyond_initial_capacity": max(0, len(jobs_by_role) - max_workers),
        },
        **({"baseline": {name: value for name, value in isolated.metadata.items() if name != "files"}}
           if isolated else {}),
    }


def _review_runtime_kwargs(admission):
    # Keep default/legacy callers unchanged; this is only server-owned wiring,
    # not a provider factory or permission inferred from CLI/track configuration.
    return {} if admission is None else {"codex_review_admission": admission}


def _create_track_job(
    store: WorkerJobStore,
    *,
    run_id: str,
    track: dict[str, object],
    constraints: list[str],
    constraints_source: str = "",
    research_report_source: str = "",
    method_context: dict[str, Any] | None = None,
    project_key: str = "",
    command_key: str = "",
    method_loading_mode: str = "",
) -> dict[str, Any]:
    from goodteam_os.skills.worker_requests import WORKER_METADATA_LOADER, subject_for_role

    fields = {"idempotency_key": command_key, "project_key": project_key,
              "track_id": str(track.get("track_id") or track["role"]),
              "project_task_id": str(track.get("project_task_id") or "")}
    if method_context:
        if method_loading_mode not in ORDINARY_METHODS:
            fields.pop("track_id", None)
            fields.pop("project_task_id", None)
        fields = {**fields, "task_skill_context": method_context, "skill_subject": subject_for_role(str(track["role"])),
                  "skill_loader_version": WORKER_METADATA_LOADER, "project_key": project_key,
                  "idempotency_key": command_key}
        if method_loading_mode:
            fields.update(method_loading_mode=method_loading_mode, method_workspace_mode="dispatch_isolated")
    if track.get("required_skill_ids") is not None:
        required = track["required_skill_ids"]
        if not isinstance(required, list) or not all(isinstance(item, str) for item in required) or not method_context:
            raise ValueError("Task-required Skills must be selected from the captured Role binding.")
        fields["required_skill_ids"] = tuple(required)
    if track.get("web_search") is not None:
        from goodteam_os.session_runtimes import SESSION_BACKENDS

        if (method_context and method_loading_mode not in ORDINARY_PI_METHODS
                or track.get("adapter") not in SESSION_BACKENDS
                or track.get("execution_policy", "standard") != ("read_only" if method_loading_mode == "readonly_pi_methods.v1" else "standard")):
            raise ValueError("Historical Web Search input belongs to its original Pi Worker.")
        fields["web_search"] = track["web_search"]
    fields.update({key: track[key] for key in ("original_failed_job_id", "retry_attempt", "retry_of_idempotency_key", "provider_connection") if key in track})
    from goodteam_os.skills.review_protocol import review_execution_fields

    fields.update(review_execution_fields(store, method_context, role=str(track["role"])))
    if "worker_permissions" in track:
        fields["worker_permissions"] = track["worker_permissions"]
    if "review_target" in track:
        fields["review_target"] = track["review_target"]
    job, _created = store.create_or_reuse_job(
        **fields,
        run_id=run_id,
        role=str(track["role"]),
        adapter=str(track["adapter"]),
        model=str(track.get("model", "")),
        task=str(track["task"]),
        context=str(track.get("context", "")),
        task_source=str(track.get("task_source", "")),
        constraints_source=constraints_source,
        research_report_source=research_report_source,
        constraints=[*constraints, *[str(item) for item in track.get("constraints", [])]],
        expected_artifacts=[str(item) for item in track.get("expected_artifacts", [])],
        execution_policy=str(track.get("execution_policy", "standard")),
        **{key: track[key] for key in ("reasoning_depth", "additional_prompt", "pi_thinking_level", "pi_model",
                                      "worker_id", "worker_name") if key in track},
    )
    return job


def _run_dispatched_job(
    project_root: Path, job: dict[str, Any], verify_commands: dict[str, str], *,
    codex_review_admission: CodexReviewAdmission | None = None,
    dispatch_context: dict[str, object] | None = None,
    capacity_check_start=None,
) -> dict[str, object]:
    def execute():
        return _run_dispatched_job_unbounded(project_root, job, verify_commands,
            codex_review_admission=codex_review_admission, dispatch_context=dispatch_context)
    if job.get("web_search") is None and dispatch_context and dispatch_context.get("mode") == "dispatch_isolated":
        from goodteam_os.dispatch_capacity import run_with_project_capacity
        return run_with_project_capacity(project_root, job, execute,
            check_start=(lambda: capacity_check_start(job)) if capacity_check_start is not None else None)
    return execute()  # Protected review and legacy non-isolated paths retain their own admission.


def _run_dispatched_job_unbounded(
    project_root: Path, job: dict[str, Any], verify_commands: dict[str, str], *,
    codex_review_admission: CodexReviewAdmission | None = None,
    dispatch_context: dict[str, object] | None = None,
) -> dict[str, object]:
    from goodteam_os.dispatch_workspace import WEB_SEARCH_RETIRED

    store = WorkerJobStore(project_root, **_review_runtime_kwargs(codex_review_admission))
    try:
        saved_status = project_root / ".goodteam" / "workers" / "jobs" / str(job["id"]) / "status.json"
        if job.get("web_search") is not None:
            status = store.run_job(str(job["id"]), sandbox_context=dispatch_context)
        elif dispatch_context and saved_status.exists():
            status = store._read_json(saved_status)
            if status.get("status") == "running":
                raise ValueError("dispatch_worker_running: the original attempt must be stopped or reconciled first.")
            if status.get("status") == "queued":
                status = store.run_job(str(job["id"]), sandbox_context=dispatch_context)
        else:
            status = store.run_job(str(job["id"]), **({"sandbox_context": dispatch_context} if dispatch_context else {}))
    except Exception as exc:
        return _job_report(
            project_root=project_root,
            job=job,
            status={
                "status": "failed",
                "summary": f"{job['role']} worker failed with exception: {exc}",
                "error": exc.__class__.__name__,
            },
            verify={"passed": False, "skipped": True, "reason": "worker_failed"},
        )

    if status.get("status") == "review_received":
        from goodteam_os.skills.models import SkillError
        from goodteam_os.skills.review_results import ReviewResultStore

        try:
            if job.get("role") != "code_review" or not job.get("task_skill_context"):
                raise SkillError("review_identity_invalid", "A received review needs its original task identity.")
            detail = ReviewResultStore(store, str(job["id"])).detail(
                expected_task_context=job["task_skill_context"], include_report=True)
            if (detail["snapshot_ref"] != job.get("skill_execution_snapshot_ref")
                    or detail["status"] != "received" or not detail["report_available"]):
                raise SkillError("review_result_unavailable", "No matching received report exists.")
        except (SkillError, OSError) as exc:
            code = exc.code if isinstance(exc, SkillError) else "review_result_unavailable"
            return _job_report(project_root=project_root, job=job,
                status={**status, "status": "failed", "skill_error_code": code,
                        "summary": "The saved review could not be verified. No replacement report was used."},
                verify={"passed": False, "skipped": True, "reason": code})
        # Received is a successful *delivery*, not approval or a passed check.
        # Return the validated immutable report, not a nonexistent result.md or
        # unrelated dirty-worktree files. Never run a shell after this review.
        return _job_report(project_root=project_root, job=job, status=status,
            verify={"passed": None, "skipped": True, "reason": "advisory_review"}, review=detail)

    verify: dict[str, object] = {"passed": True, "skipped": True, "reason": "not_configured"}
    captured = {}
    if dispatch_context:
        from goodteam_os.dispatch_workspace import prepare_dispatch_workspace
        from goodteam_os.memory_storage import atomic_write, read_bytes
        from goodteam_os.skills.models import canonical_json

        isolated = prepare_dispatch_workspace(project_root, str(dispatch_context["execution_id"]), None)
        captured = isolated.collect(str(job["id"]))
        result_key = isolated.result_identity_field
        if status.get("failure_class") == WEB_SEARCH_RETIRED:
            return {**_job_report(project_root=project_root, job=job, status=status,
                                  verify={"passed": False, "skipped": True, "reason": WEB_SEARCH_RETIRED}), **captured}
        receipt = saved_status.with_name("dispatch-verify.json")
        saved = read_bytes(receipt)
        if saved is not None:
            record = json.loads(saved)
            if record.get("status") != "finished" or record.get(result_key) != captured[result_key]:
                status = {**status, "status": "failed", "summary": "Verification was interrupted or its Worker files changed; inspect retained output."}
                verify = {"passed": False, "skipped": True, "reason": "verification_evidence_changed"}
            else:
                verify = record["verify"]
            return {**_job_report(project_root=project_root, job=job, status=status, verify=verify), **captured}
        atomic_write(receipt, canonical_json({"status": "started", result_key: captured[result_key]}).encode("utf-8"))
    if str(status.get("status")) == "completed":
        command = verify_commands.get(str(job["role"]), "").strip()
        if command:
            runtime_root = Path(str(dispatch_context["workspace_path"])) if dispatch_context else project_root
            if dispatch_context:
                store._worker_runtime_cwd({**job, "sandbox_context": dispatch_context})
            verify = run_track_verify(command, cwd=runtime_root)
    else:
        verify = {"passed": False, "skipped": True, "reason": "worker_failed"}
    if dispatch_context:
        captured = isolated.collect(str(job["id"]))
        atomic_write(receipt, canonical_json({"status": "finished", "verify": verify,
                     result_key: captured[result_key]}).encode("utf-8"))
    return {**_job_report(project_root=project_root, job=job, status=status, verify=verify), **captured}


def _job_report(
    *,
    project_root: Path,
    job: dict[str, Any],
    status: dict[str, Any],
    verify: dict[str, object],
    review: dict[str, Any] | None = None,
) -> dict[str, object]:
    locked_review = job.get("role") == "code_review" and bool(job.get("skill_execution_snapshot_ref"))
    worker_ok = str(status.get("status", "")) == "completed"
    verify_ok = bool(verify.get("passed", False))
    outcome = "review_received" if review is not None else "ok" if worker_ok and verify_ok else "needs_human"
    job_root = project_root / ".goodteam" / "workers" / "jobs" / str(job["id"])
    return {
        **{key: job[key] for key in ("task_skill_context", "skill_execution_snapshot_ref") if key in job},
        **{key: status[key] for key in ("skill_error_code", "skill_preflight_status", "skill_runtime_status", "invocation_evidence",
                                        "method_items", "method_input_status", "method_packages_status") if key in status},
        **({"project_environment_setup": {
            key: value for key, value in status["worker_setup"].items()
            if key in {"exit_code", "cwd", "stdout_path", "stderr_path", "seconds", "error"}
        }} if isinstance(status.get("worker_setup"), dict) else {}),
        "job_id": str(job["id"]),
        **{key: job[key] for key in ("project_task_id", "track_id") if job.get(key)},
        **{key: job[key] for key in ("worker_id", "worker_name") if job.get(key)},
        "role": str(job["role"]),
        "adapter": str(job["adapter"]),
        "status": str(status.get("status", "")),
        "summary": str(status.get("summary", "")),
        "failure_class": str(status.get("failure_class", "")),
        "attempts": int(status.get("attempts", 0) or 0),
        "disposition": str(status.get("disposition", "")),
        "result_path": "" if locked_review else str(job_root / "result.md"),
        "status_path": str(job_root / "status.json"),
        "changed_files": [] if locked_review else None,
        "attribution_status": "not_applicable" if locked_review else "unknown",
        **({"review": review, "approval_changed": False} if review is not None else {}),
        "memory_writeback": status.get("memory_writeback", {}),
        "verify": verify,
        "outcome": outcome,
    }


def _exception_report(*, role: str, error: Exception) -> dict[str, object]:
    return {
        "job_id": "",
        "role": role,
        "adapter": "",
        "status": "failed",
        "summary": str(error),
        "result_path": "",
        "status_path": "",
        "changed_files": None,
        "attribution_status": "unknown",
        "memory_writeback": {},
        "verify": {"passed": False, "skipped": True, "reason": "exception"},
        "outcome": "needs_human",
    }


def _constraints_from_file(path: Path | None) -> list[str]:
    if path is None or not path.is_file():
        return []
    items = []
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith(("- ", "* ")):
            stripped = stripped[2:].strip()
        if stripped:
            items.append(stripped)
    return items


def _output_tail(text: str, *, max_lines: int = 20) -> str:
    lines = text.splitlines()
    return "\n".join(lines[-max_lines:])
