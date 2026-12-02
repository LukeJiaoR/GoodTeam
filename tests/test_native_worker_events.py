"""Real offline subprocess evidence, not paid Codex/model acceptance."""
from concurrent.futures import ThreadPoolExecutor
import json
import subprocess
import sys
import time

import pytest

from goodteam_os.session_runtimes import PiRuntimeConfig, PiSessionMismatch, PiSessionRuntime
from goodteam_os.workers import WorkerJobStore


def test_native_role_context_streams_before_completion_and_stop_owns_exact_job(tmp_path, monkeypatch):
    monkeypatch.setattr("goodteam_os.workers.default_embedder", lambda: None)
    monkeypatch.setenv("GOODTEAM_WORKER_MAX_ATTEMPTS", "3")
    root = tmp_path / "disposable-project"
    root.mkdir()
    workers = WorkerJobStore(root)
    release = tmp_path / "release"
    script = '''import json,pathlib,sys,time
prompt=sys.stdin.read()
assert 'Role: implementation' in prompt
assert 'Current bounded task' in prompt and 'Captured context for this task' in prompt
print(json.dumps({'type':'thread.started','thread_id':'offline-native-thread'}),flush=True)
print(json.dumps({'type':'item.completed','item':{'id':'progress-1','type':'agent_message','text':'Inspecting the requested change'}}),flush=True)
print(json.dumps({'type':'item.completed','item':{'id':'reasoning-1','type':'reasoning','text':'Not a public report'}}),flush=True)
while not pathlib.Path(sys.argv[1]).exists(): time.sleep(0.02)
pathlib.Path(sys.argv[2]).write_text('Offline native result, pending review.')
print(json.dumps({'type':'turn.completed','usage':{'input_tokens':10,'cached_input_tokens':0,'output_tokens':5}}),flush=True)
'''

    def native_fixture(self, job_root, job, _spec):
        return self._run_cli_worker(job_root, job,
            command=[sys.executable, "-c", script, str(release), str(job_root / "result.md"), "--json"],
            model="offline-fixture", preflight={}, label="Offline native CLI", capture="output_file",
            summarize=lambda code, stderr: "Offline native CLI complete", timeout_seconds=8)

    monkeypatch.setattr(WorkerJobStore, "_run_cli_backend", native_fixture)

    def create():
        return workers.create_job(run_id="original-dispatch", role="implementation", adapter="codex",
            task="Current bounded task", context="Captured context for this task", project_key="DEMO",
            project_task_id="DEMO-1", track_id="DEMO-1", provider_connection=None)

    def wait_report(job_id):
        end = time.monotonic() + 5
        while time.monotonic() < end:
            progress = workers.native_events(job_id)
            if any(row["event"] == "worker_report" for row in progress["events"]):
                return progress
            time.sleep(0.02)
        pytest.fail("Native progress did not arrive while the subprocess was working.")

    with ThreadPoolExecutor(max_workers=1) as executor:
        job = create()
        running = executor.submit(workers.run_job, job["id"])
        try:
            progress = wait_report(job["id"])
            assert not running.done()
            assert progress["capabilities"] == dict(event_stream=True, abort=True, steer=False,
                                                     follow_up=False, process_owned=True)
            report = next(row for row in progress["events"] if row["event"] == "worker_report")
            assert report["job_id"] == job["id"] and report["run_id"] == "original-dispatch"
            assert report["project_task_id"] == "DEMO-1"
            assert "Inspecting" in (workers.root / job["id"] / "stdout.txt").read_text()
            assert "Not a public report" not in json.dumps(progress)
            release.touch()
            result = running.result(timeout=5)
            assert result["status"] == "completed" and result["token_usage"]["total_tokens"] == 15
            later = workers.native_events(job["id"], after=progress["cursor"])
            assert [row["event"] for row in later["events"]] == ["turn_completed"]
            assert not later["capabilities"]["abort"]
        finally:
            release.touch()
            workers.abort_native_job(job["id"])

        release.unlink()
        monkeypatch.setattr("goodteam_os.native_worker_events._cross_process", True)
        other = create()
        stopped = executor.submit(workers.run_job, other["id"])
        try:
            wait_report(other["id"])
            # A terminal job cannot be used as an alias to signal the next Worker.
            assert workers.abort_native_job(job["id"])["accepted"] is False
            control_script = (
                "import json, sys; from pathlib import Path; from goodteam_os.workers import WorkerJobStore; "
                "store = WorkerJobStore(Path(sys.argv[1])); job = sys.argv[2]; "
                "assert store.native_events(job)['capabilities']['abort']; "
                "print(json.dumps(store.abort_native_job(job)))"
            )
            control = json.loads(subprocess.check_output(
                [sys.executable, "-c", control_script, str(root), other["id"]], timeout=8, text=True,
            ))
            assert control["accepted"] and control["control_state"] == "stopped"
            outcome = stopped.result(timeout=5)
            assert outcome["status"] == "aborted" and outcome["attempts"] == 1
            assert outcome["disposition"] == "stopped" and outcome["termination_confirmed"] is True
            assert not workers.native_events(other["id"])["capabilities"]["abort"]
        finally:
            release.touch()
            workers.abort_native_job(other["id"])


def test_retained_manager_pi_session_cannot_restart(tmp_path, monkeypatch):
    job_root = tmp_path / "job-historical"
    job_root.mkdir()
    original = '{"status":"running","session_id":"historical"}'
    (job_root / "pi_session.json").write_text(original)
    monkeypatch.setattr("goodteam_os.pi_rpc.PiRpcProcess.start",
                        lambda _: pytest.fail("Retired Manager Pi process must not start"))
    runtime = PiSessionRuntime(project_root=tmp_path, job_root=job_root,
        job={"id": job_root.name, "role": "orchestrator", "adapter": "pi"}, runtime_cwd=tmp_path,
        config=PiRuntimeConfig(sys.executable, "", "", "", tmp_path / "sessions"),
        stderr_path=tmp_path / "stderr")
    with pytest.raises(PiSessionMismatch, match="moved to Codex app-server"):
        runtime.start_or_resume()
    assert (job_root / "pi_session.json").read_text() == original


@pytest.mark.skipif(sys.platform == "win32", reason="The detached batch lease uses POSIX flock.")
def test_original_batch_slot_outlives_the_spawning_controller(tmp_path, monkeypatch):
    from goodteam_os.project_batch_process import _execution_slot, batch_process_active

    monkeypatch.setenv("GOODTEAM_STATE_DIR", str(tmp_path / "state"))
    root = tmp_path / "project"
    root.mkdir()
    batch = {"dispatch_run_id": "original-dispatch"}
    release = tmp_path / "release"
    owner_program = (
        "import os, sys, time; from pathlib import Path\n"
        "assert os.fstat(int(sys.argv[1])).st_ino\n"
        "while not Path(sys.argv[2]).exists(): time.sleep(0.02)\n"
    )
    with _execution_slot(root, batch["dispatch_run_id"], create=True) as slot:
        owner = subprocess.Popen(
            [sys.executable, "-c", owner_program, str(slot), str(release)],
            pass_fds=(slot,), start_new_session=True,
        )
    try:
        assert batch_process_active(root, batch)
        with ThreadPoolExecutor(max_workers=2) as contenders:
            def claim():
                with _execution_slot(root, batch["dispatch_run_id"], create=True) as contender:
                    return contender

            assert list(contenders.map(lambda _: claim(), range(2))) == [False, False]
    finally:
        release.touch()
        try:
            owner.wait(timeout=5)
        except subprocess.TimeoutExpired:
            owner.kill()
            owner.wait()
    assert owner.returncode == 0
    assert not batch_process_active(root, batch)


@pytest.mark.skipif(sys.platform == "win32", reason="The detached batch lease uses POSIX flock.")
def test_detached_batch_exit_and_review_replay_use_the_original_confirmation(tmp_path, monkeypatch):
    from pathlib import Path

    from goodteam_os import project_batch_process as batches
    from goodteam_os import project_iteration_execution as execution
    from goodteam_os.assistant_queue import project_task_proposal
    from goodteam_os.dispatch_workspace import dispatch_artifact_root
    from goodteam_os.project_registry import ProjectRegistry
    from goodteam_os.task_assistant_session import TaskAssistantSessionStore
    from goodteam_os.tasks import LocalTaskStore
    from test_dispatch_isolation import repository

    monkeypatch.setenv("GOODTEAM_STATE_DIR", str(tmp_path / "state"))
    root = repository(tmp_path / "source")
    config = tmp_path / "projects" / "demo.local.yaml"
    config.parent.mkdir()
    config.write_text(f"key: DEMO\nrepos:\n  root: {root}\nworker_backend:\n  mode: codex\n")
    ProjectRegistry().register_project(config, root=root, key="DEMO")
    store = TaskAssistantSessionStore(tmp_path, "DEMO")
    task = LocalTaskStore(root, "DEMO").create_task(
        title="Report fixture", description="Read the fixture.", role="implementation",
        write_domains=["README.md"], acceptance_criteria=["Return a report."],
    )
    proposal = project_task_proposal(task, proposal_id="fixture-native", text=task["description"],
                                     source="manual", source_message_ids=[])
    store._mutate(lambda session: {**session, "queued_task_proposals": [proposal]})
    args = dict(workspace=tmp_path, project_key="DEMO", root=root, project_config=config,
                proposal_ids=[proposal["id"]], expected_revisions={proposal["id"]: 1}, confirmed=True)
    launches = []
    monkeypatch.chdir(root)
    monkeypatch.setenv("GOODTEAM_STATE_DIR", "../state")

    real_popen = subprocess.Popen

    def fail_launch(command, **options):
        if command[:2] != [sys.executable, "-I"]:
            return real_popen(command, **options)
        launches.append(command)
        assert "cwd" not in options
        assert Path(command[4]).is_absolute()
        if len(launches) == 1:
            raise OSError("fixture early failure")
        return real_popen([sys.executable, "-I", "-c", "raise SystemExit(2)"],
                          **options)

    monkeypatch.setattr(batches.subprocess, "Popen", fail_launch)
    monkeypatch.setattr(execution, "_dispatch_initial_batch", lambda **_: pytest.fail("A Worker must not be recreated."))
    with batches.preserve_web_batches(tmp_path):
        confirmed = execution.run_queued_iteration_batch(**args, background=True)
        run_id = confirmed["run_id"]
        saved = store.read()["project_task_batches"][run_id]
        assert saved["status"] == "blocked" and "could not be started" in saved["error"]
        assert execution.run_queued_iteration_batch(**args, background=True)["run_id"] == run_id
        deadline = time.monotonic() + 5
        while store.read()["project_task_batches"][run_id].get("error") != batches.BATCH_PROCESS_EXIT_ERROR:
            assert time.monotonic() < deadline
            time.sleep(0.02)
        assert not execution.run_queued_iteration_batch(**args, background=True)["execution_started"]
        assert not execution.run_queued_iteration_batch(**args)["execution_started"]
        assert len(launches) == 2

        # Simulate the original executor durably recording the review before
        # a controller exits between settlement and Work publication.
        report = dispatch_artifact_root(root, saved["dispatch_run_id"]) / "report.json"
        report.write_text("{}")

        def pending_review(session):
            session["project_task_batches"][run_id].update(status="review", error="")
            return session

        store._mutate(pending_review)
        replayed = []
        monkeypatch.setattr(batches, "start_batch_process", lambda *_: replayed.append(run_id))
        assert execution.run_queued_iteration_batch(**args, background=True)["run_id"] == run_id
        assert replayed == [run_id]
        store.append_event(execution._batch_result_event_id(saved) + ":worker-results", "conversation_replied",
                           content="Worker results for review.",
                           details={"run_id": run_id, "source_evidence": {"worker_results": [{"job_id": "worker-fixture"}]}})
        assert execution.run_queued_iteration_batch(**args, background=True)["status"] == "review"
        assert replayed == [run_id]
