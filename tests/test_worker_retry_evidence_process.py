"""Actual offline CLI boundaries: retry evidence, host timeout, and artifact copy."""
import json
from dataclasses import replace
import os
from pathlib import Path
import signal
import sys
import threading

import pytest

from goodteam_os.workers import (
    CLI_BACKENDS, WorkerJobStore, _command_with_execution_policy, _runtime_policy_evidence, classify_worker_failure,
)


@pytest.mark.parametrize("adapter", ["claude", "agy"])
def test_read_only_cli_allows_web_reads_with_its_restricted_tools(tmp_path, adapter):
    spec = CLI_BACKENDS[adapter]
    base = spec.build_command(spec.which_name, spec.model_default, tmp_path, tmp_path / "result.md")
    command = _command_with_execution_policy(base, adapter=adapter, execution_policy="read_only")
    evidence = _runtime_policy_evidence(command)
    assert not evidence["runtime_unsafe_mode"] and not evidence["runtime_policy_warning"]
    if adapter == "claude":
        assert command[command.index("--tools") + 1] == command[command.index("--allowedTools") + 1] == "WebFetch"
        assert evidence["runtime_sandbox_mode"] == "web-fetch-only"
    else:
        assert "--sandbox" in command and evidence["runtime_sandbox_mode"] == "plan"
        assert json.loads(command[command.index("--settings") + 1])["permissions"]["allow"] == ["read_url(*)"]


def test_inflight_heartbeat_cannot_replace_terminal_status(tmp_path, monkeypatch):
    monkeypatch.setattr("goodteam_os.workers.default_embedder", lambda: None)
    monkeypatch.setattr("goodteam_os.workers.WORKER_HEARTBEAT_INTERVAL_SECONDS", 0.01)
    workers = WorkerJobStore(tmp_path)
    job = workers.create_job(run_id="heartbeat", role="research", adapter="claude",
                             task="Return a local report", context="Isolated fixture")
    job_root = workers.root / job["id"]
    owner = threading.current_thread()
    tick_started, tick_done, terminal_written = threading.Event(), threading.Event(), threading.Event()
    write_status = workers._write_status

    def slow_status(root, record, status, summary, extra=None):
        tick = status == "running" and threading.current_thread() is not owner
        if tick:
            tick_started.set()
            terminal_written.wait(timeout=0.5)
        saved = write_status(root, record, status, summary, extra=extra)
        if tick:
            tick_done.set()
        elif status == "completed":
            terminal_written.set()
        return saved

    def complete_pty(*_args, **_kwargs):
        assert tick_started.wait(timeout=5)
        return 0, "Report complete.", ""

    monkeypatch.setattr(workers, "_write_status", slow_status)
    monkeypatch.setattr("goodteam_os.workers._run_command_in_pty", complete_pty)
    result = workers._run_cli_worker(job_root, job, command=["fixture"], model="fixture", preflight={},
        label="Offline worker", capture="stdout", summarize=lambda *_: "Completed", use_pty=True)
    assert tick_done.wait(timeout=5)
    assert json.loads((job_root / "status.json").read_text())["status"] == result["status"] == "completed"


@pytest.mark.parametrize("use_pty", [False, True], ids=["pipe", "pty"])
def test_cli_timeout_stops_owned_tool_process_before_recording_failure(tmp_path, monkeypatch, use_pty):
    monkeypatch.setattr("goodteam_os.workers.default_embedder", lambda: None)
    monkeypatch.setenv("GOODTEAM_WORKER_MAX_ATTEMPTS", "1")
    identities = tmp_path / "owned-processes.json"
    child_script = "import time; time.sleep(30)"
    script = '''import json,os,pathlib,subprocess,sys,time
sys.stdin.read()
child = subprocess.Popen([sys.executable, '-c', sys.argv[1]])
pathlib.Path(sys.argv[2]).write_text(json.dumps([os.getpid(), child.pid]))
print('tool started', flush=True)
time.sleep(30)
'''

    def run_offline(self, job_root, job, _spec):
        return self._run_cli_worker(
            job_root, job, command=[sys.executable, "-c", script, child_script, str(identities)],
            model="synthetic", preflight={}, label="Synthetic CLI", capture="stdout",
            summarize=lambda code, stderr: "Synthetic complete", timeout_seconds=0.5, use_pty=use_pty,
        )

    monkeypatch.setattr(WorkerJobStore, "_run_cli_backend", run_offline)
    workers = WorkerJobStore(tmp_path)
    job = workers.create_job(run_id="timeout-tools", role="implementation", adapter="claude",
                             task="Offline timeout probe", context="Disposable workspace only")
    try:
        result = workers.run_job(job["id"])
        assert result["status"] == "failed" and result["failure_class"] == "timeout"
        assert result["attempts"] == 1 and result["disposition"] == "human_handoff"
        assert "tool started" in Path(result["stdout_path"]).read_text()
        owned = json.loads(identities.read_text())
        for pid in owned:
            with pytest.raises(ProcessLookupError):
                os.kill(pid, 0)
    finally:
        # Only fixture-owned processes; also clean up when the old implementation fails.
        if identities.exists():
            for pid in json.loads(identities.read_text()):
                try:
                    os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass


def test_configured_cli_deadline_is_captured_before_process_execution(tmp_path, monkeypatch):
    monkeypatch.setattr("goodteam_os.workers.default_embedder", lambda: None)
    monkeypatch.setenv("GOODTEAM_WORKER_MAX_ATTEMPTS", "1")
    monkeypatch.delenv("GOODTEAM_CLI_WORKER_TIMEOUT_SECONDS", raising=False)
    script = "import sys,time; sys.stdin.read(); time.sleep(1.25); print('Synthetic bounded delivery')"
    monkeypatch.setitem(CLI_BACKENDS, "claude", replace(
        CLI_BACKENDS["claude"], build_command=lambda *_args: [sys.executable, "-c", script],
    ))
    monkeypatch.setattr("goodteam_os.workers.which", lambda _name: sys.executable)
    workers = WorkerJobStore(tmp_path)

    def create():
        return workers.create_job(run_id="bounded", role="implementation", adapter="claude",
                                  task="Offline bounded delivery", context="Synthetic process only")

    legacy = create()
    assert legacy["cli_timeout_seconds"] == 1800
    legacy_path = workers.root / legacy["id"] / "job.json"
    legacy.pop("cli_timeout_seconds")
    legacy_path.write_text(json.dumps(legacy))
    monkeypatch.setenv("GOODTEAM_CLI_WORKER_TIMEOUT_SECONDS", "1")
    short = create()
    monkeypatch.setenv("GOODTEAM_CLI_WORKER_TIMEOUT_SECONDS", "3")
    longer = create()

    failed = workers.run_job(short["id"])
    assert failed["status"] == "failed" and failed["failure_class"] == "timeout"
    assert failed["timeout_seconds"] == 1 and failed["attempts"] == 1
    failed_bytes = (workers.root / short["id"] / "status.json").read_bytes()
    completed = workers.run_job(longer["id"])
    assert completed["status"] == "completed" and completed["timeout_seconds"] == 3
    assert (workers.root / short["id"] / "status.json").read_bytes() == failed_bytes
    assert workers.run_job(legacy["id"])["timeout_seconds"] == 1800

    before = set(workers.root.iterdir())
    monkeypatch.setenv("GOODTEAM_CLI_WORKER_TIMEOUT_SECONDS", "3601")
    with pytest.raises(ValueError, match="timeout"):
        create()
    assert set(workers.root.iterdir()) == before


def test_terminal_provider_error_preserves_auth_and_status_semantics():
    noise = "Source excerpt: authentication; 401 Unauthorized; 403 Forbidden\n"
    for error, expected in (
        ('{"error":{"code":"invalid_api_key","message":"Incorrect API key provided"}}', "auth"),
        ("exceeded retry limit, last status: 429 Too Many Requests", "rate_limit"),
        ("unexpected status 503 Service Unavailable, request id: ce824bd81efe2535116403728f3ca436d", "network"),
    ):
        assert classify_worker_failure("Codex CLI exited with code 1.", 1, noise + "ERROR: " + error) == expected


@pytest.mark.parametrize("host_timeout", [False, True])
def test_offline_cli_attempt_evidence(tmp_path, monkeypatch, host_timeout):
    monkeypatch.setenv("GOODTEAM_STATE_DIR", str(tmp_path / "operator"))
    monkeypatch.setenv("GOODTEAM_WORKER_MAX_ATTEMPTS", "2")
    monkeypatch.setattr("goodteam_os.workers.default_embedder", lambda: None)
    monkeypatch.setattr("goodteam_os.workers._sleep", lambda _seconds: None)
    project = tmp_path / "project"
    project.mkdir()
    counter = tmp_path / "invocations"
    script = '''import pathlib,sys,time
counter=pathlib.Path(sys.argv[1])
attempt=int(counter.read_text())+1 if counter.exists() else 1
counter.write_text(str(attempt))
sys.stdin.read()
if sys.argv[2]=='host':
    print('partial synthetic output',flush=True)
    time.sleep(5)
if attempt==1:
    print('first synthetic output',flush=True)
    sys.stderr.write('Source excerpt: authentication; 401 Unauthorized; 403 Forbidden\\n'
                     'artifact_sha256=ce824bd81efe2535116403728f3ca436dc6b9413de8f7a959c18\\n'
                     'ERROR: unexpected status 503 Service Unavailable')
    sys.exit(1)
print('# Synthetic report')
print('Changed src/example.py.')
print('Authorization: Bearer SYNTHETIC_PROCESS_CREDENTIAL')
print('Verification: isolated checks passed.')
'''

    def run_offline(self, job_root, job, _spec):
        return self._run_cli_worker(
            job_root, job,
            command=[sys.executable, "-c", script, str(counter), "host" if host_timeout else "provider"],
            model="synthetic", preflight={"claude_available": True}, label="Synthetic CLI", capture="stdout",
            summarize=lambda code, stderr: "Synthetic complete" if code == 0 else stderr,
            timeout_seconds=0.3 if host_timeout else 10,
        )

    monkeypatch.setattr(WorkerJobStore, "_run_cli_backend", run_offline)
    workers = WorkerJobStore(project)
    job = workers.create_job(run_id="run-synthetic", project_key="SYNTHETIC", role="implementation",
                             adapter="claude", task="Validate synthetic evidence", context="Offline fixtures only")

    status = workers.run_job(job["id"])

    assert int(counter.read_text()) == status["attempts"] == (1 if host_timeout else 2)
    assert status["status"] == ("failed" if host_timeout else "completed")
    assert status["disposition"] == ("human_handoff" if host_timeout else "recovered")
    archives = [json.loads(Path(item["status_path"]).read_text()) for item in status["attempt_history"]]
    assert archives[0]["attempts"] == 1
    assert archives[0]["failure_class"] == ("timeout" if host_timeout else "network")
    assert archives[0]["disposition"] == ("human_handoff" if host_timeout else "retrying")
    for archive, entry in zip(archives, status["attempt_history"]):
        for field in ("stdout_path", "stderr_path", "result_path"):
            assert archive["invocation_evidence"][field] == archive[field]
            assert Path(archive[field]).parent == Path(entry["status_path"]).parent
    if host_timeout:
        return
    assert Path(archives[0]["stdout_path"]).read_text().strip() == "first synthetic output"
    assert Path(archives[0]["stderr_path"]).read_text().endswith("ERROR: unexpected status 503 Service Unavailable")
    assert archives[1]["disposition"] == "completed"
    assert "failure_class" not in archives[1]
