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

from goodteam_os.dispatch_workspace import dispatch_artifact_root
from goodteam_os.skills.filesystem import directory, open_lock_file


_workspaces = set()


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


def start_batch_process(workspace, project_key, root, batch):
    dispatch_id = batch["dispatch_run_id"]
    with _execution_slot(root, dispatch_id, create=True) as slot:
        if slot is False:
            return
        process = subprocess.Popen(
            [sys.executable, "-m", "goodteam_os.project_batch_process",
             str(workspace), project_key, str(root), batch["run_id"], str(slot)],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True, pass_fds=(slot,),
        )
    # Reap during normal operation; if Web dies, the OS adopts this process.
    threading.Thread(target=process.wait, daemon=True).start()


def _run(workspace, project_key, root, run_id, descriptor):
    from goodteam_os.native_worker_events import enable_cross_process_control
    from goodteam_os.project_iteration_execution import _execute_batch
    from goodteam_os.project_iteration_recovery import read_confirmed_project_batch

    workspace, root = Path(workspace), Path(root)
    descriptor = int(descriptor)
    try:
        os.set_inheritable(descriptor, False)
        _, batch = read_confirmed_project_batch(workspace, project_key, root, run_id)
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


if __name__ == "__main__":
    _run(*sys.argv[1:])
