"""Keep one already-confirmed Codex batch alive across POSIX Web restarts."""

from contextlib import contextmanager
import os
from pathlib import Path
import subprocess
import sys
import threading

try:
    import fcntl
except ImportError:
    fcntl = None

from goodteam_os.dispatch_workspace import dispatch_artifact_root, dispatch_workspace_lock
from goodteam_os.skills.filesystem import directory, open_lock_file


_workspaces = set()
BATCH_PROCESS_EXIT_ERROR = (
    "The original batch process exited before publishing a terminal report. "
    "Inspect retained evidence before retrying."
)


@contextmanager
def preserve_web_batches(workspace):
    workspace = Path(workspace).resolve()
    _workspaces.add(workspace)
    try:
        yield
    finally:
        _workspaces.discard(workspace)


def uses_batch_process(workspace, batch):
    tracks = batch.get("tracks", [])
    return (fcntl is not None and Path(workspace) in _workspaces
            and bool(tracks) and all(track.get("adapter") == "codex" for track in tracks)
            and not batch.get("current_recovery_attempt")
            and not batch.get("worker_setup") and not batch.get("candidate_source"))


@contextmanager
def _execution_slot(root, dispatch_id, *, create):
    if fcntl is None:
        yield None
        return
    path = dispatch_artifact_root(root, dispatch_id)
    if not create and not path.exists():
        yield None
        return
    with directory(path, create=create) as parent:
        try:
            descriptor = open_lock_file(parent, ".batch-process.lock", create=create)
        except FileNotFoundError:
            yield None
            return
        try:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                yield False
            else:
                yield descriptor
        finally:
            # Closing our copy keeps the same flock held by an inheriting child.
            os.close(descriptor)


def batch_process_active(root, batch):
    with _execution_slot(root, batch["dispatch_run_id"], create=False) as slot:
        return slot is False


def _record_launch_failure(workspace, project_key, root, run_id):
    from goodteam_os.project_iteration_execution import _settle_batch
    from goodteam_os.project_iteration_recovery import read_confirmed_project_batch

    _, batch = read_confirmed_project_batch(workspace, project_key, root, run_id)
    with dispatch_workspace_lock(root, batch["dispatch_run_id"]) as artifacts:
        _, batch = read_confirmed_project_batch(workspace, project_key, root, run_id)
        if batch.get("status") not in {"claimed", "running"} or batch.get("current_recovery_attempt"):
            return
        if not (artifacts / "report.json").exists():
            _settle_batch(workspace, project_key, root, batch, error=BATCH_PROCESS_EXIT_ERROR)


def start_batch_process(workspace, project_key, root, batch):
    dispatch_id = batch["dispatch_run_id"]
    run_id = batch["run_id"]
    package_parent = Path(__file__).resolve().parents[1]
    environment = os.environ.copy()
    for variable in ("GOODTEAM_STATE_DIR", "XDG_STATE_HOME", "GOODTEAM_HOME", "GOODTEAM_PROJECTS_REGISTRY",
                     "GOODTEAM_MODEL_CONFIG", "GOODTEAM_CODEX_PATH", "CODEX_HOME"):
        if path := environment.get(variable):
            environment[variable] = str(Path(path).expanduser().resolve())
    entry = (
        "import sys; sys.path.insert(0, sys.argv.pop(1)); "
        "from goodteam_os.project_batch_process import _run; _run(*sys.argv[1:])"
    )
    with _execution_slot(root, dispatch_id, create=True) as slot:
        if slot is False:
            return
        try:
            process = subprocess.Popen(
                [sys.executable, "-I", "-c", entry, str(package_parent),
                 str(workspace), project_key, str(root), run_id, str(slot)],
                cwd=package_parent, env=environment, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, start_new_session=True, pass_fds=(slot,),
            )
        except OSError:
            _record_launch_failure(workspace, project_key, root, run_id)
            return

    def reap():
        if process.wait() == 0:
            return
        # A replacement holding the same lease now owns projection. A report
        # already written by this process remains the sole terminal evidence.
        with _execution_slot(root, dispatch_id, create=False) as slot:
            if slot is not False:
                _record_launch_failure(workspace, project_key, root, run_id)

    threading.Thread(target=reap, daemon=True).start()


def _run(workspace, project_key, root, run_id, descriptor):
    from goodteam_os.native_worker_events import enable_cross_process_control
    from goodteam_os.project_iteration_execution import _execute_batch
    from goodteam_os.project_iteration_recovery import read_confirmed_project_batch

    workspace, root = Path(workspace), Path(root)
    descriptor = int(descriptor)
    try:
        os.set_inheritable(descriptor, False)
        _, batch = read_confirmed_project_batch(workspace, project_key, root, run_id)
        if batch.get("current_recovery_attempt"):
            return
        # The original immutable confirmation chooses scope and commands.
        path = dispatch_artifact_root(root, batch["dispatch_run_id"])
        with directory(path) as parent:
            expected = os.stat(".batch-process.lock", dir_fd=parent, follow_symlinks=False)
            if not os.path.samestat(expected, os.fstat(descriptor)):
                raise ValueError("The batch does not match the inherited execution slot.")
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        enable_cross_process_control()
        _execute_batch(workspace=workspace, project_key=project_key, root=root, batch=batch)
    finally:
        os.close(descriptor)
