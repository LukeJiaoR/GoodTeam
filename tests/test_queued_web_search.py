"""Historical Web Search input preserves task and Worker identity during retirement."""

import json
from types import SimpleNamespace

import pytest

from goodteam_os.assistant_queue import _apply, configure_queued_search, project_task_proposal, require_queued_project_task
from goodteam_os.assistant_drafts import start_selected_project_task
from goodteam_os.assistant_requests import conversation_lock
from goodteam_os.dispatch import dispatch_tracks
from goodteam_os.dispatch_capacity import _identity, _location, _save, available_dispatch_slots
from goodteam_os.dispatch_workspace import WEB_SEARCH_RETIRED, DispatchWorkspaceError, dispatch_artifact_root, dispatch_job_terminal
from goodteam_os.parallel_capacity import DEFAULT_MAX_CONCURRENT_WORKERS
from goodteam_os import project_iteration_execution as execution
from goodteam_os.project_iteration_continuation import _intent, _scope_tasks
from goodteam_os.project_iteration_recovery import project_batch_recovery_evidence, recover_project_batch
from goodteam_os.project_registry import ProjectRegistry
from goodteam_os.task_assistant_session import TaskAssistantSessionStore
from goodteam_os.tasks import LocalTaskStore, project_task_intent
from goodteam_os.team_control_plane import ensure_team_state
from goodteam_os.workers import WorkerJobStore
from test_dispatch_isolation import repository


POLICY = {"provider": {"id": "retired-test-provider", "revision": 1}, "model": "fixture",
          "max_requests": 2, "timeout_seconds": 30}


@pytest.fixture
def original_task(tmp_path, monkeypatch):
    monkeypatch.setattr("goodteam_os.team_control_plane.worker_backend_doctor",
                        lambda adapter: {"ready": adapter == "pi"})
    root = repository(tmp_path / "source")
    config = tmp_path / "projects/demo.local.yaml"
    config.parent.mkdir()
    config.write_text(f"key: DEMO\nsource_type: existing_project\nrepos:\n  root: {root}\nworker_backend:\n  mode: pi\n")
    ProjectRegistry().register_project(config, root=root, key="DEMO")
    ensure_team_state(tmp_path, "DEMO", config)
    tasks = LocalTaskStore(root, "DEMO")
    task = tasks.create_task(title="Record API behavior", description="Document the observed behavior.",
                             role="implementation", write_domains=["docs"],
                             acceptance_criteria=["Record the observed result."])
    ledger = tasks._read()
    # Seed an existing card the old code wrote. New tasks cannot add this field.
    task = ledger["tasks"][0] = {**task, "web_search": POLICY}
    tasks._write(ledger)
    proposal = project_task_proposal(task, proposal_id="original", text=task["description"],
                                     source="manager_conversation", source_message_ids=[])
    store = TaskAssistantSessionStore(tmp_path, "DEMO")
    store._mutate(lambda session: {**session, "queued_task_proposals": [proposal]})
    scope = {"workspace": tmp_path, "project_key": "DEMO", "root": root}
    confirmation = {**scope, "project_config": config, "proposal_ids": [proposal["id"]],
                    "expected_revisions": {proposal["id"]: 1}, "confirmed": True}
    return scope, confirmation, tasks, task, store


def test_remove_retired_search_from_exact_unconfirmed_draft(original_task, monkeypatch):
    scope, confirmation, tasks, task, store = original_task
    root, key = scope["root"], scope["project_key"]
    assert project_task_intent(task)["web_search"] == POLICY
    old_scope = {"task_ids": [task["id"]], "task_intents": {task["id"]: _intent(task)}}
    with pytest.raises(ValueError, match="retired Web Search"):
        execution._claim_batch(**confirmation)
    store._mutate(lambda session: _apply(session, {"action": "select_queued_task", "proposal_id": "original",
                                                    "expected_revision": 1}))
    service = SimpleNamespace(workspace=scope["workspace"], project_config=confirmation["project_config"])
    with pytest.raises(ValueError, match="retired Web Search"):
        start_selected_project_task(service, project_key=key, root=root, request={
            "action": "confirm_task", "proposal_id": "original", "expected_revision": 1,
        })
    assert not store.read()["proposed_task"]["confirmed"]
    # An old approval could be saved on the draft before the batch existed.
    # Explicit removal retires that draft confirmation and leaves a fresh revision.
    store.confirm_task("original", expected_revision=1, selected_team_revision=7)
    request = {"proposal_id": "original", "expected_revision": 1, "confirmed": True, "web_search": None}

    class Interrupted(BaseException):
        pass

    def interrupt_write(_apply):
        raise Interrupted

    with conversation_lock(store):
        with pytest.raises(ValueError, match="Confirm removal"):
            configure_queued_search(store, root, key, {**request, "web_search": POLICY})
        with pytest.raises(ValueError, match="unconfirmed"):
            configure_queued_search(store, root, key, {**request, "expected_revision": 9})
        with monkeypatch.context() as patch:
            patch.setattr(store, "_mutate", interrupt_write)
            with pytest.raises(Interrupted):
                configure_queued_search(store, root, key, request)
        reduced = tasks.get_task(task["id"])
        assert reduced == {field: value for field, value in task.items() if field != "web_search"}
        persisted_proposal = store.read()["queued_task_proposals"][0]
        with pytest.raises(ValueError, match="task changed"):
            require_queued_project_task(root, key, persisted_proposal)
        configure_queued_search(store, root, key, request)
        with pytest.raises(ValueError, match="unconfirmed"):
            configure_queued_search(store, root, key, request)

    session = store.read()
    proposal, draft = session["queued_task_proposals"][0], session["proposed_task"]
    assert proposal["revision"] == draft["revision"] == 2
    assert proposal["project_task_digest"] == draft["project_task_digest"]
    assert not proposal["confirmed"] and not draft["confirmed"]
    assert proposal["exact_request"] == draft["exact_request"] == task["description"]
    assert "web_search" not in proposal and "web_search" not in draft
    current = require_queued_project_task(root, key, proposal)
    assert current["id"] == task["id"] and "web_search" not in project_task_intent(current)
    assert session["timeline"][-1]["event"] == "queued_search_removed"
    assert session["timeline"][-1]["details"]["revoked_draft_confirmation"] == {
        "revision": 1, "selected_team_revision": 7,
    }
    assert session["status"] == "waiting_for_human" and "selected_team_revision" not in draft
    with pytest.raises(ValueError, match="authorized task's scope"):
        _scope_tasks(old_scope, [current])
    with pytest.raises(ValueError, match="draft changed"):
        execution._claim_batch(**confirmation, selected_proposal_id="original")
    assert "web_search" not in execution._runtime_tracks(confirmation["workspace"], confirmation["project_config"],
                                                          key, root, [current], [proposal])[0]


@pytest.mark.parametrize("prior_result", [False, True], ids=["unstarted", "completed"])
def test_confirmed_legacy_search_keeps_original_attempt(original_task, prior_result, monkeypatch):
    scope, confirmation, _tasks, task, store = original_task
    root = scope["root"]
    original_runtime_tracks = execution._runtime_tracks

    def historical_tracks(workspace, config, key, source, tasks, proposals, **kwargs):
        clean = [{field: value for field, value in item.items() if field != "web_search"} for item in tasks]
        tracks = original_runtime_tracks(workspace, config, key, source, clean, proposals, **kwargs)
        return [{**track, "web_search": POLICY} for track in tracks]

    with monkeypatch.context() as patch:
        patch.setattr(execution, "_runtime_tracks", historical_tracks)
        batch = execution._claim_batch(**confirmation)
    with conversation_lock(store), pytest.raises(ValueError, match="unconfirmed"):
        configure_queued_search(store, root, scope["project_key"], {"proposal_id": "original",
            "expected_revision": 1, "confirmed": True, "web_search": None})
    assert batch["task_bindings"][0]["task_intent"]["web_search"] == POLICY
    frozen = batch["tracks"]

    def never_start(*_args, **_kwargs):
        pytest.fail("A retired Worker contacted or prepared a live Provider")

    monkeypatch.setattr("goodteam_os.providers.ProviderStore.capture", never_start)
    monkeypatch.setattr("goodteam_os.providers.ProviderStore.resolve_worker", never_start)
    monkeypatch.setattr(WorkerJobStore, "_run_session_backend", never_start)

    archive = dispatch_artifact_root(root, batch["dispatch_run_id"])
    workers = WorkerJobStore(root)
    # Simulate a controller exit before publication of the batch report, with
    # the original dispatch request and immutable Worker input already saved.
    class BeforeIsolation(Exception):
        pass

    def before_isolation(*_args, **_kwargs):
        raise BeforeIsolation

    with monkeypatch.context() as patch:
        patch.setattr("goodteam_os.dispatch_workspace.prepare_dispatch_workspace", before_isolation)
        with pytest.raises(BeforeIsolation):
            dispatch_tracks(project_root=root, logical_task_id=batch["run_id"], tracks=frozen,
                            require_isolation=True, projects_dir=scope["workspace"] / "projects")

    job = workers.list_jobs()[0]
    job_root = workers.root / job["id"]
    if prior_result:
        (job_root / "result.md").write_text("Archived public evidence: https://example.com/evidence")
        (job_root / "web_search.json").write_text('{"status":"searched"}')
        workers._write_status(job_root, job, "completed", "Historical search finished.", extra={"exit_code": 0})
        original_job = (job_root / "job.json").read_bytes()
        original_search = (job_root / "web_search.json").read_bytes()
    else:
        _save(_location(root), {"0": _identity(job)})
        assert available_dispatch_slots(root) == DEFAULT_MAX_CONCURRENT_WORKERS - 1

    result = execution._execute_batch(**scope, batch=batch)
    entry = result["report"]["jobs"][0]
    assert json.loads((archive / "request.json").read_text())["tracks"] == frozen
    assert store.read()["project_task_batches"][batch["run_id"]]["tracks"] == frozen
    assert workers.list_jobs()[0]["id"] == entry["job_id"] == job["id"]
    if prior_result:
        assert result["status"] == "review" and entry["outcome"] == "ok"
        assert (job_root / "job.json").read_bytes() == original_job
        assert (job_root / "web_search.json").read_bytes() == original_search
        assert "https://example.com/evidence" in str(execution.batch_worker_results(root, result["report"]))
    else:
        assert result["status"] == "blocked" and result["execution_started"] is False
        assert entry["failure_class"] == WEB_SEARCH_RETIRED
        assert entry["invocation_evidence"]["external_invocation"] is False
        assert json.loads((job_root / "job.json").read_text())["status"] == "queued"
        assert "exit_code" not in json.loads((job_root / "status.json").read_text())
        assert available_dispatch_slots(root) == DEFAULT_MAX_CONCURRENT_WORKERS
        with pytest.raises(DispatchWorkspaceError, match="unstarted original Worker"):
            dispatch_job_terminal(root, {**entry, "track_id": "different-track"})
        evidence = project_batch_recovery_evidence(**scope, run_id=batch["run_id"])
        assert evidence["can_abandon"] and not evidence["retryable_task_ids"] and not evidence["unknown_task_ids"]
        # Output inconsistent with a pre-launch refusal must retain the slot.
        (job_root / "pi_session.json").write_text("{}")
        unknown = project_batch_recovery_evidence(**scope, run_id=batch["run_id"])
        assert unknown["unknown_task_ids"] == [task["id"]] and not unknown["can_abandon"]
        assert available_dispatch_slots(root) == DEFAULT_MAX_CONCURRENT_WORKERS - 1
        (job_root / "pi_session.json").unlink()

    report = (archive / "report.json").read_bytes()
    assert execution._execute_batch(**scope, batch=batch)["report"] == result["report"]
    assert (archive / "report.json").read_bytes() == report
    if not prior_result:
        abandoned = recover_project_batch(**scope, request={"action": "abandon_project_batch",
            "run_id": batch["run_id"], "expected_recovery_version": evidence["version"],
            "idempotency_key": "abandon-original-search", "confirmed": True})
        assert abandoned["status"] == "abandoned"
