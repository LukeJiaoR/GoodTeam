"""[INPUT]: GoodTeam 请求、工作区与项目服务。
[OUTPUT]: Dashboard HTTP 响应、当前项目状态和历史证据查询，以及任务执行入口。
[POS]: 校验项目导入、软移除、团队配置和任务 HTTP 请求，按原批次读取派工报告。
[PROTOCOL]: Update this header on change, then check AGENTS.md
"""
import ipaddress
import json
import logging
import os
import re
import signal
import subprocess
import threading
from collections.abc import Callable, Mapping
from contextvars import ContextVar
from datetime import datetime, UTC
from html import escape
from goodteam_os.http_transport import (
    BoundedHTTPRequestHandler as BaseHTTPRequestHandler,
    BoundedThreadingHTTPServer as ThreadingHTTPServer,
    RequestBodyError,
    read_request_body,
)
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, quote, unquote_to_bytes, urlparse
from uuid import uuid4

from goodteam_os.database import provider_environment
from goodteam_os.frontend_assets import FrontendAssetsNotFound, resolve_frontend_dist
from goodteam_os.manager_execution import ManagerExecutionError
from goodteam_os.task_assistant import TaskAssistantService
from goodteam_os.assistant_drafts import handle_draft_action
from goodteam_os.task_assistant_session import TaskAssistantSessionStore
from goodteam_os.team_control_plane import (
    TeamControlPlaneError,
    TeamControlPlaneStore,
    execute_team_commands,
)
from goodteam_os.models import _parse_simple_yaml, list_model_profiles
from goodteam_os.native_picker import choose_native_path
from goodteam_os.projects import check_project_target, load_project_target
from goodteam_os.project_runtime import distinct_project_directories, resolve_project_runtime_root
from goodteam_os.project_import import (
    ProjectImportError,
    confirm_project_mode,
    import_project,
    read_bound_project_readiness,
)
from goodteam_os.project_registry import ProjectRegistry, ProjectRegistryReadError
from goodteam_os.project_readiness import IGNORED_NAMES, build_capabilities
from goodteam_os.project_readiness_executor import (
    ProjectReadinessExecutor,
    ReadinessExecutionError,
)
from goodteam_os.repository_access import AnchoredRepository, canonical_relative_path
from goodteam_os.repository_snapshot import RepositorySnapshotError, inspect_repository_git
from goodteam_os._trusted_system_executable import (
    TrustedExecutableError,
    open_verified_executable,
    resolve_trusted_system_git,
)
from goodteam_os.service import task_input_state_dir
from goodteam_os.skills.library import SkillLibraryService
from goodteam_os.skills.models import SkillConflict, SkillError
from goodteam_os.memory import RoleMemoryStore
from goodteam_os.project_runtime import normalize_project_key
from goodteam_os.tasks import (
    LocalTaskStore,
)
from goodteam_os.team_workspace import build_team_workspace
from goodteam_os.assistant_workspace import build_project_assistant
from goodteam_os.assistant_queue import QUEUE_ACTIONS, handle_queue_action
from goodteam_os.workers import BUILTIN_WORKER_MODES, CLI_BACKENDS, SESSION_BACKENDS, WorkerJobStore, discover_installed_agents
from goodteam_os.workspace_entry import WorkspaceConversationStore, WorkspaceEntryError, WorkspaceProjectEntryService

if TYPE_CHECKING:
    from goodteam_os.skills.codex_runtime import CodexReviewAdmission


_PREFERRED_WORKER_BACKEND_ORDER = ("codex", "claude", "codebuddy", "gemini", "agy", "opencode", "pi", "fake", "noop", "human")
WORKER_BACKEND_OPTIONS = [
    mode
    for mode in _PREFERRED_WORKER_BACKEND_ORDER
    if mode in {*BUILTIN_WORKER_MODES, *CLI_BACKENDS, *SESSION_BACKENDS}
]
FS_LIST_MAX_ENTRIES = 500
FS_LIST_IGNORED_NAMES = {".git", ".github", ".venv", "__pycache__", "node_modules", ".next", "dist", "build"}

IMPORT_ERROR_STATUS = {
    "project_root_not_absolute": 400,
    "project_root_not_found": 404,
    "project_root_not_directory": 400,
    "project_root_not_readable": 403,
    "project_workspace_not_isolated": 400,
    "project_readiness_mismatch": 409,
}
IMPORT_ERROR_RECOVERY = {
    "project_root_not_absolute": ["choose_another_directory"],
    "project_root_not_found": ["choose_another_directory"],
    "project_root_not_directory": ["choose_another_directory"],
    "project_root_not_readable": ["fix_permissions", "choose_another_directory"],
    "project_workspace_not_isolated": ["choose_another_directory"],
    "project_readiness_mismatch": ["reload_project", "return_to_projects"],
}

READINESS_ERROR_STATUS = {
    "project_mode_unconfirmed": 409,
    "project_root_identity_missing": 409,
    "project_root_changed": 409,
    "project_entry_changed": 409,
    "readiness_artifact_mismatch": 409,
    "readiness_artifact_not_found": 404,
    "readiness_idempotency_conflict": 409,
    "readiness_input_conflict": 409,
    "readiness_input_invalid": 400,
    "readiness_input_not_expected": 409,
    "readiness_input_not_supported": 400,
    "readiness_not_ready": 409,
    "readiness_not_started": 409,
    "readiness_retry_required": 409,
    "readiness_step_binding_mismatch": 409,
    "readiness_step_not_found": 404,
    "readiness_step_not_retryable": 409,
}


class ProjectApiError(ValueError):
    def __init__(
        self,
        code: str,
        message: str,
        status: int,
        *,
        details: dict[str, object] | None = None,
        recovery: list[str] | None = None,
    ):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.details = details or {}
        self.recovery = recovery or []


class ProjectConfigNotFoundError(ValueError):
    """No local project config exists; distinct from a broken configured project."""


def _request_origin_is_same_origin(*, origin: str, host: str) -> bool:
    if not origin:
        return True
    if not host:
        return False
    parsed = urlparse(origin)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return False
    request_host = host.split("@")[-1].lower()
    origin_host = parsed.netloc.lower()
    if origin_host == request_host:
        return True
    local_hosts = {"localhost", "127.0.0.1", "::1", "[::1]"}
    origin_name = (parsed.hostname or "").lower()
    request_name = request_host.rsplit(":", 1)[0]
    return origin_name in local_hosts and request_name in local_hosts


def _request_host_is_loopback(host: str) -> bool:
    if not host:
        return False
    try:
        parsed = urlparse(f"//{host}")
        hostname = (parsed.hostname or "").lower()
    except ValueError:
        return False
    if hostname == "localhost":
        return True
    try:
        return ipaddress.ip_address(hostname).is_loopback
    except ValueError:
        return False


def _configured_origin_is_trusted(*, origin: str, request_host: str,
                                         server_host: str, server_port: int, fetch_site: str = "") -> bool:
    """The HTTP dashboard's exact origin, anchored to its configured listener.

    Missing Origin is retained for explicit non-browser JSON clients; it is not
    authenticated human approval. A browser cross-site marker is never trusted.
    """
    if fetch_site and fetch_site not in {"same-origin", "none"}:
        return False
    try:
        target = urlparse("//" + request_host)
        hostname = (target.hostname or "").lower()
        configured = server_host.strip("[]").lower()
        local_names = {"localhost", "127.0.0.1", "::1"}
        allowed = local_names if configured in local_names or configured in {"0.0.0.0", "::"} else {configured}
        if (hostname not in allowed or (target.port or 80) != server_port
                or target.username is not None or target.password is not None
                or target.path or target.query or target.fragment):
            return False
        if not origin:
            return True
        source = urlparse(origin)
        return (source.scheme == "http" and source.hostname == hostname
                and (source.port or 80) == (target.port or 80)
                and source.username is None and source.password is None
                and not source.path and not source.query and not source.fragment)
    except ValueError:
        return False


def _native_picker_request_targets_local_server(*, request_host: str, port: int) -> bool:
    if not request_host:
        return False
    try:
        parsed = urlparse(f"//{request_host}")
        request_port = parsed.port if parsed.port is not None else 80
    except ValueError:
        return False
    hostname = (parsed.hostname or "").lower()
    if hostname == "localhost":
        is_loopback = True
    else:
        try:
            is_loopback = ipaddress.ip_address(hostname).is_loopback
        except ValueError:
            is_loopback = False
    return is_loopback and request_port == port


def _native_picker_origin_is_trusted(*, origin: str, request_host: str, port: int) -> bool:
    if not origin:
        return True
    try:
        parsed = urlparse(origin)
        origin_port = parsed.port if parsed.port is not None else (443 if parsed.scheme == "https" else 80)
    except ValueError:
        return False
    if parsed.scheme not in {"http", "https"}:
        return False
    origin_hostname = (parsed.hostname or "").lower()
    try:
        origin_is_loopback = origin_hostname == "localhost" or ipaddress.ip_address(origin_hostname).is_loopback
    except ValueError:
        origin_is_loopback = False
    if not origin_is_loopback:
        return False

    # The production console must use the exact server authority. Vite's fixed
    # development port is the sole cross-port exception because it proxies /api.
    if parsed.netloc.lower() == request_host.lower():
        return True
    return origin_port == 8790 and port != 8790


def _server_action_audit_dir(root: Path) -> Path:
    return root / ".goodteam" / "server-actions"


SERVER_ACTION_AUDIT_FIELDS = (
    "id",
    "timestamp",
    "started_at",
    "finished_at",
    "actor",
    "origin",
    "action",
    "returncode",
    "timed_out",
    "argv",
    "typed_confirmation",
    "audit_path",
    "stdout_tail",
    "stderr_tail",
    "rollback_hint",
)


def _server_action_audit_limit(limit: object) -> int:
    try:
        parsed = int(limit)
    except (TypeError, ValueError):
        parsed = 25
    return min(max(parsed, 1), 100)


def _sanitize_server_action_audit_record(record: dict[str, object]) -> dict[str, object]:
    return {field: record[field] for field in SERVER_ACTION_AUDIT_FIELDS if field in record}


def build_server_action_audit_log(root: Path | None, *, limit: int = 25) -> dict[str, object]:
    warnings: list[str] = []
    if root is None:
        return {
            "available": False,
            "audit_dir": "",
            "records": [],
            "warnings": ["no project selected"],
            "generated_at": datetime.now(UTC).isoformat(),
        }

    audit_dir = _server_action_audit_dir(root.resolve())
    records: list[dict[str, object]] = []
    if audit_dir.is_dir():
        for path in sorted(audit_dir.glob("*.json")):
            try:
                raw_record = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                warnings.append(f"ignored malformed audit record: {path.name}")
                continue
            if not isinstance(raw_record, dict):
                warnings.append(f"ignored malformed audit record: {path.name}")
                continue
            records.append(_sanitize_server_action_audit_record(raw_record))

    records.sort(key=lambda record: str(record.get("timestamp", "")), reverse=True)
    return {
        "available": True,
        "audit_dir": str(audit_dir),
        "records": records[: _server_action_audit_limit(limit)],
        "warnings": warnings,
        "generated_at": datetime.now(UTC).isoformat(),
    }


def build_team_view_payload(workspace: Path, project_key: str, *, include_events: bool = True) -> dict[str, object]:
    """Read Team capability and, when requested, its audit history."""
    key = normalize_project_key(project_key)
    config_path = _project_config_for_key(workspace, key)
    from goodteam_os.team_control_plane import build_team_capability_view, ensure_team_state

    state = ensure_team_state(workspace, key, config_path)
    if state is None:
        raise ProjectApiError(
            "team_state_unavailable",
            "Team control-plane state is unavailable for this project.",
            404,
            recovery=["reload_project"],
        )
    store = TeamControlPlaneStore(workspace, key)
    state = store.reconcile_pending_audit() or state
    payload: dict[str, object] = {"team": build_team_capability_view(state)}
    if include_events:
        payload["events"] = store.read_events(limit=200)
    return payload


def build_team_events_payload(workspace: Path, project_key: str) -> dict[str, object]:
    key = normalize_project_key(project_key)
    _project_config_for_key(workspace, key)
    store = TeamControlPlaneStore(workspace, key)
    store.reconcile_pending_audit()
    events = store.read_events(limit=500)
    return {
        "schema_version": "team_decision_ledger.v1",
        "project_key": key,
        "event_count": len(events),
        "events": events,
    }


_project_config_paths_in_work_state: ContextVar[dict[tuple[Path, str], Path] | None] = ContextVar(
    "project_config_paths_in_work_state", default=None,
)


def _goal_page_limit(query, *, default=1):
    raw = query.get("goal_limit", [str(default)])[0]
    if not isinstance(raw, str) or len(raw) > 2 or not raw.isascii() or not raw.isdecimal() or not 1 <= int(raw) <= 50:
        raise ProjectApiError("invalid_goal_page", "Goal page limit must be between 1 and 50.", 400)
    return int(raw)


def build_goal_history(workspace: Path, project_key: str, *, limit: int = 20, before: str = ""):
    from goodteam_os.goal_continuation import goal_views
    from goodteam_os.goals import GoalError, GoalStore

    key = normalize_project_key(project_key)
    _project_config_for_key(workspace, key)
    from goodteam_os.goals import goal_store_exists

    if not goal_store_exists(workspace):
        if before:
            raise ProjectApiError("invalid_goal_page", "Unknown Goal history cursor.", 400)
        return {"goals": [], "next_before": "", "project_key": key}
    try:
        page = GoalStore(workspace, key).page_goals(limit=limit, before=before)
    except GoalError as exc:
        raise ProjectApiError("invalid_goal_page", str(exc), 400) from exc
    return {**page, "goals": goal_views(workspace, page["goals"]), "project_key": key}


def build_project_work_state(workspace: Path, project_key: str, *, goal_limit: int | None = None) -> dict[str, object]:
    # Reuse only path resolution within this projection. Config contents stay
    # live, and subsequent requests/mutations perform their own lookup.
    token = _project_config_paths_in_work_state.set({})
    try:
        return _build_project_work_state(workspace, project_key, goal_limit=goal_limit)
    finally:
        _project_config_paths_in_work_state.reset(token)


def _build_project_work_state(workspace: Path, project_key: str, *, goal_limit: int | None = None) -> dict[str, object]:
    project_config = _project_config_for_key(workspace, project_key)
    target = load_project_target(project_config, workspace=workspace)
    project_root = resolve_project_runtime_root(dict(target.get("repos", {})))
    worker_backend = target.get("worker_backend")
    worker_mode = worker_backend.get("mode") if isinstance(worker_backend, dict) else None
    task_assistant_session = (
        TaskAssistantService(workspace, project_config=project_config).session(project_key, project_root, **({"goal_limit": goal_limit} if goal_limit is not None else {}))
        if project_root is not None
        else None
    )
    from goodteam_os.project_iteration import project_iteration_backlog, latest_iteration_choice
    iteration_backlog = project_iteration_backlog(project_root, project_key)
    worker_job_records = WorkerJobStore(project_root).list_jobs() if project_root is not None else []
    team_payload = None
    try:
        team_payload = build_team_view_payload(workspace, project_key, include_events=False)["team"]
    except (ProjectApiError, ValueError):
        team_payload = None
    team_workspace = build_team_workspace(
        task_assistant_session, project_root=project_root, project_key=project_key, worker_jobs=worker_job_records,
    )
    return {
        "type": "project",
        "start_context": {
            "project_name": str(target.get("name") or "GoodTeam"),
            "worker_backend": {"mode": str(worker_mode or "codex")},
            "worker_backend_options": WORKER_BACKEND_OPTIONS,
        },
        "team": team_payload,
        "task_assistant_session": task_assistant_session,
        "iteration_backlog": iteration_backlog,
        "iteration_choice": latest_iteration_choice(task_assistant_session, iteration_backlog),
        "team_workspace": team_workspace,
        "project_assistant": build_project_assistant(
            task_assistant_session, project_key=project_key, jobs=worker_job_records,
        ),
    }


def maybe_send_favicon_response(handler: object, path: str) -> bool:
    if path != "/favicon.ico":
        return False
    handler.send_response(204)
    handler.send_header("Content-Length", "0")
    handler.end_headers()
    return True


def _allowed_cors_origin(origin: str, *, host: str, port: int) -> str:
    if not origin:
        return ""
    parsed = urlparse(origin)
    if parsed.scheme not in {"http", "https"}:
        return ""
    hostname = parsed.hostname or ""
    allowed_hosts = {"localhost", "127.0.0.1", "::1"}
    if host not in {"0.0.0.0", "::"}:
        allowed_hosts.add(host)
    if hostname not in allowed_hosts:
        return ""
    expected_port = port if parsed.scheme == "http" else 443
    origin_port = parsed.port if parsed.port is not None else (80 if parsed.scheme == "http" else 443)
    if origin_port != expected_port:
        return ""
    return origin


def _send_cors_headers(handler: object, *, host: str, port: int) -> None:
    origin = _allowed_cors_origin(str(handler.headers.get("Origin", "")), host=host, port=port)
    if origin:
        handler.send_header("Access-Control-Allow-Origin", origin)
        handler.send_header("Vary", "Origin")


class FsListBadRequestError(ValueError):
    pass


class FsListNotFoundError(ValueError):
    pass


class FsListPermissionError(ValueError):
    pass


class FsMkdirConflictError(ValueError):
    pass


def list_directory_for_picker(path_value: str | None) -> dict[str, object]:
    raw_path = "" if path_value is None else path_value.strip()
    if not raw_path:
        requested = Path.home()
    else:
        requested = Path(raw_path)
        if not requested.is_absolute():
            raise FsListBadRequestError("path must be absolute.")

    try:
        resolved = requested.resolve(strict=True)
    except FileNotFoundError as exc:
        raise FsListNotFoundError("path not found.") from exc
    except (OSError, RuntimeError, ValueError) as exc:
        raise FsListBadRequestError("path is invalid.") from exc

    if not resolved.is_dir():
        raise FsListNotFoundError("path is not a directory.")

    parent = None if resolved.parent == resolved else str(resolved.parent)
    entries: list[dict[str, object]] = []
    try:
        children = sorted(resolved.iterdir(), key=lambda item: item.name.lower())
    except PermissionError as exc:
        raise FsListPermissionError("path is not readable.") from exc
    except OSError as exc:
        raise FsListBadRequestError("path cannot be read.") from exc

    for child in children:
        if len(entries) >= FS_LIST_MAX_ENTRIES:
            break
        if child.name in FS_LIST_IGNORED_NAMES:
            continue
        try:
            is_dir = child.is_dir()
            child_path = child.resolve(strict=True)
            is_git_repo = is_dir and (child / ".git").exists()
        except (OSError, RuntimeError, ValueError):
            continue
        entries.append(
            {"name": child.name, "path": str(child_path), "is_dir": is_dir, "is_git_repo": is_git_repo}
        )

    return {"path": str(resolved), "parent": parent, "entries": entries}


def validate_single_path_segment(name_value: object) -> str:
    name = "" if name_value is None else str(name_value)
    if not name or name in {".", ".."} or "\x00" in name:
        raise FsListBadRequestError("name must be a non-empty single path segment.")
    if "/" in name or "\\" in name or ".." in name or set(name) == {"."}:
        raise FsListBadRequestError("name must be a non-empty single path segment.")
    return name


def create_subdirectory(parent_value: str | Path | None, name_value: object) -> dict[str, object]:
    raw_parent = "" if parent_value is None else str(parent_value).strip()
    if not raw_parent:
        raise FsListBadRequestError("parent is required.")
    parent = Path(raw_parent).expanduser()
    if not parent.is_absolute():
        raise FsListBadRequestError("parent must be absolute.")
    name = validate_single_path_segment(name_value)
    try:
        resolved_parent = parent.resolve(strict=True)
    except FileNotFoundError as exc:
        raise FsListNotFoundError("parent not found.") from exc
    except (OSError, RuntimeError, ValueError) as exc:
        raise FsListBadRequestError("parent is invalid.") from exc
    if not resolved_parent.is_dir():
        raise FsListNotFoundError("parent is not a directory.")
    target = resolved_parent / name
    if target.exists():
        raise FsMkdirConflictError("path already exists.")
    try:
        target.mkdir()
        resolved_target = target.resolve(strict=True)
    except FileExistsError as exc:
        raise FsMkdirConflictError("path already exists.") from exc
    except OSError as exc:
        raise FsListBadRequestError("directory cannot be created.") from exc
    return {"path": str(resolved_target)}


GIT_INIT_SUBPROCESS_TIMEOUT_SECONDS = 30


def _request_bool(value: object, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"1", "true", "yes", "on"}:
            return True
        if normalized in {"0", "false", "no", "off"}:
            return False
    return bool(value)


def _run_git_project_command(
    command: list[str],
    root_path: Path,
    warnings: list[str],
    *,
    env: dict[str, str] | None = None,
    expected_identity: dict[str, int] | None = None,
) -> subprocess.CompletedProcess[str] | None:
    executable_fd = None
    try:
        if command[0] == "git":
            executable, _, identity = resolve_trusted_system_git(root_path)
            executable_fd = open_verified_executable(executable, identity)
            command = [executable, "-c", "core.fsmonitor=false", *command[1:]]
            env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
            env["GIT_TERMINAL_PROMPT"] = "0"
        with AnchoredRepository(root_path, expected_identity=expected_identity) as repository:
            result = subprocess.run(
                command,
                cwd=root_path,
                env=provider_environment(env),
                capture_output=True,
                text=True,
                timeout=GIT_INIT_SUBPROCESS_TIMEOUT_SECONDS,
                check=False,
            )
            repository.verify_root()
            return result
    except FileNotFoundError:
        warnings.append(f"{command[0]} not available")
    except subprocess.TimeoutExpired:
        warnings.append(f"{command[0]} timed out")
    except OSError as exc:
        warnings.append(f"{command[0]} failed: {exc.__class__.__name__}")
    except TrustedExecutableError:
        warnings.append("Trusted Git executable is unavailable or changed; repair Git installation and retry.")
    finally:
        if executable_fd is not None:
            os.close(executable_fd)
    return None


def _project_git_baseline(root_path: Path) -> dict[str, object]:
    try:
        state = inspect_repository_git(root_path)
    except (RepositorySnapshotError, OSError) as exc:
        return {
            "state": "invalid",
            "head_sha": None,
            "baseline_required": True,
            "error": f"Git baseline inspection failed: {exc} Repair the repository root or Git metadata and retry.",
        }
    state["baseline_required"] = state["state"] != "valid_head"
    if state["baseline_required"]:
        state["error"] = (
            "Writing tasks, configured setup and Git delivery require an initial commit. "
            "Choose the initial files in Git baseline and recovery, or create the commit manually."
        )
    return state


def _initial_git_files(value: object) -> list[str] | None:
    if value is None:
        return None
    if not isinstance(value, list) or not value or any(not isinstance(item, str) for item in value):
        raise ValueError("initial_files must be a non-empty list of relative file paths.")
    paths = [canonical_relative_path(item) for item in value]
    if any(path.split("/")[0] in {".git", ".goodteam"} for path in paths):
        raise ValueError("initial_files cannot include Git metadata or GoodTeam state.")
    return list(dict.fromkeys(paths))


def _git_configured_identity(root_path: Path, warnings: list[str], expected_identity: dict[str, int]) -> bool:
    name = _run_git_project_command(["git", "-C", str(root_path), "config", "--get", "user.name"], root_path, warnings, expected_identity=expected_identity)
    email = _run_git_project_command(["git", "-C", str(root_path), "config", "--get", "user.email"], root_path, warnings, expected_identity=expected_identity)
    return bool(
        name is not None
        and name.returncode == 0
        and name.stdout.strip()
        and email is not None
        and email.returncode == 0
        and email.stdout.strip()
    )


def _empty_project_git_files(project_name: str) -> dict[str, str]:
    return {"README.md": f"# {project_name}\n",
            ".gitignore": ".DS_Store\n.env\n.venv/\n__pycache__/\n.goodteam/\n"}


def _initialize_project_git(
    *,
    root_path: Path,
    project_name: str,
    project_key: str,
    init_git: bool,
    create_remote: bool,
    remote_private: bool,
    initial_files: list[str] | None = None,
    scaffold_new_project: bool = False,
) -> dict[str, object]:
    result: dict[str, object] = {"initialized": False, "remote_created": False, "warnings": []}
    warnings = result["warnings"]
    assert isinstance(warnings, list)
    selected_files = _initial_git_files(initial_files)
    baseline = _project_git_baseline(root_path)
    existing_git = baseline["state"] != "non_git"
    if baseline["state"] == "invalid":
        return {**result, **baseline, "warnings": [baseline["error"]]}
    root_identity = baseline["root_identity"]

    def run(command: list[str], *, env: dict[str, str] | None = None):
        if scaffold_new_project and command[0] == "git":
            command = ["git", "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgSign=false", *command[1:]]
        return _run_git_project_command(command, root_path, warnings, env=env, expected_identity=root_identity)

    if init_git and baseline["state"] != "valid_head" and (selected_files or scaffold_new_project):
        if selected_files is not None:
            # Only regular files below the pinned root are accepted; directory
            # pathspecs would silently include files the caller did not select.
            with AnchoredRepository(root_path, expected_identity=root_identity) as repository:
                for path in selected_files:
                    repository.read_bytes(path, max_bytes=0)
        if scaffold_new_project:
            selected_files = []
            for name, content in _empty_project_git_files(project_name).items():
                path = root_path / name
                try:
                    with path.open("x", encoding="utf-8") as handle:
                        handle.write(content)
                    selected_files.append(path.name)
                except OSError as exc:
                    warnings.append(f"git scaffold file {path.name} skipped: {exc.__class__.__name__}")

        init = None
        if baseline["state"] == "non_git":
            init = run(["git", "-C", str(root_path), "init", "-b", "main",
                        *(["--template="] if scaffold_new_project else [])])
        if baseline["state"] == "non_git" and (init is None or init.returncode != 0):
            stderr = "" if init is None else init.stderr.strip()
            warnings.append(f"git init failed{f': {stderr}' if stderr else ''}")
        elif selected_files:
            add = run(["git", "--literal-pathspecs", "-C", str(root_path), "add", "--", *selected_files])
            if add is None or add.returncode != 0:
                stderr = "" if add is None else add.stderr.strip()
                warnings.append(f"git add failed{f': {stderr}' if stderr else ''}")
            else:
                commit_command = ["git", "-C", str(root_path), "--literal-pathspecs", "commit", "--only", "-m", "Initial commit (GoodTeam scaffold)", "--", *selected_files]
                if not _git_configured_identity(root_path, warnings, root_identity):
                    commit_command[3:3] = ["-c", "user.name=GoodTeam", "-c", "user.email=noreply@goodteam.local"]
                commit = run(commit_command)
                if commit is None or commit.returncode != 0:
                    stderr = "" if commit is None else commit.stderr.strip()
                    warnings.append(f"git commit failed{f': {stderr}' if stderr else ''}")
                else:
                    result["initialized"] = _project_git_baseline(root_path)["state"] == "valid_head"

    baseline = _project_git_baseline(root_path)
    result.update(baseline)
    if baseline.get("error"):
        warnings.append(baseline["error"])

    if create_remote:
        if baseline["baseline_required"]:
            warnings.append("create-remote skipped: establish a valid Git baseline first")
        elif existing_git:
            warnings.append("create-remote skipped: project root already contains .git")
        else:
            token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
            if not token:
                warnings.append("create-remote requested but no GITHUB_TOKEN/GH_TOKEN set")
            else:
                visibility = "--private" if remote_private else "--public"
                gh = run(
                    [
                        "gh",
                        "repo",
                        "create",
                        project_key.lower(),
                        visibility,
                        "--source",
                        str(root_path),
                        "--remote",
                        "origin",
                        "--push",
                    ],
                    env={**os.environ, "GH_TOKEN": token},
                )
                if gh is not None and gh.returncode == 0:
                    result["remote_created"] = True
                else:
                    stderr = "" if gh is None else gh.stderr.strip()
                    warnings.append(f"gh repo create failed{f': {stderr}' if stderr else ''}")
    return result


def _can_scaffold_project(root: Path, readiness: dict[str, object]) -> bool:
    return readiness.get("project_mode") in {"new_project", "unconfirmed"} and all(
        entry.name in {".git", ".goodteam", *IGNORED_NAMES} for entry in root.iterdir()
    )


def initialize_project_git_for_request(workspace: Path, request: dict[str, object], *,
                                       expected_root: Path | None = None) -> dict[str, object]:
    project_key = str(request.get("project_key", "") or "").strip()
    if not project_key:
        raise ValueError("project_key is required.")
    project_config = _project_config_for_key(workspace, project_key)
    target = load_project_target(project_config)
    root_path = resolve_project_runtime_root(dict(target.get("repos", {})))
    if root_path is None:
        raise ValueError(f"No runtime root found for project: {normalize_project_key(project_key)}")
    if expected_root is not None and root_path != expected_root:
        raise ValueError("The configured project root changed before Git initialization.")
    scaffold = request.get("scaffold_new_project") is True
    if scaffold:
        readiness = read_bound_project_readiness(workspace, normalize_project_key(project_key), root_path)
        if not _can_scaffold_project(root_path, readiness):
            raise ValueError("Scaffolding requires an empty imported project. Select existing files explicitly instead.")
    project_name = str(target.get("name", "") or target.get("key", "") or project_key)
    return _initialize_project_git(
        root_path=root_path,
        project_name=project_name,
        project_key=project_key,
        init_git=True,
        create_remote=_request_bool(request.get("create_remote"), False),
        remote_private=_request_bool(request.get("remote_private"), True),
        initial_files=_initial_git_files(request.get("initial_files")),
        scaffold_new_project=scaffold,
    )


def resolve_runtime_model_config(model_config: Path) -> Path:
    """Resolve the default model catalog independently of the server cwd."""
    candidate = model_config.expanduser()
    if candidate.is_file():
        return candidate.resolve()
    if str(model_config) not in {"models.yaml", "./models.yaml"}:
        return candidate
    configured = os.getenv("GOODTEAM_MODEL_CONFIG", "").strip()
    if configured:
        configured_path = Path(configured).expanduser()
        if configured_path.is_file():
            return configured_path.resolve()
    repository_default = Path(__file__).resolve().parents[2] / "models.yaml"
    return repository_default.resolve() if repository_default.is_file() else candidate


def remove_project(workspace: Path, key: str, root: object) -> dict[str, object]:
    if not isinstance(root, str):
        raise ProjectApiError("invalid_request", "The displayed project root is required.", 400)
    matches = []
    active_configs, removed_configs = _partition_project_configs(workspace)
    for config, configured_key, target in _project_config_entries(active_configs + removed_configs):
        if configured_key != key:
            continue
        current_root = resolve_project_runtime_root(dict(target.get("repos", {})))
        if str(current_root or "") == root:
            matches.append(config)
    if not matches:
        raise ProjectApiError("project_not_found", "The selected project could not be found.", 404)
    ProjectRegistry().set_configs_removed(matches, removed=True)
    return {"removed": True, "project_key": key}


def _workspace_product_settings_path(workspace: Path) -> Path:
    return workspace / ".goodteam" / "product-settings.json"


def _workspace_model_profiles(model_config: Path = Path("models.yaml")) -> list[str]:
    model_config = resolve_runtime_model_config(model_config)
    if not model_config.is_file():
        return ["balanced"]
    profiles = list_model_profiles(model_config)
    return profiles or ["balanced"]


def read_workspace_product_settings(workspace: Path) -> dict[str, str]:
    defaults = {
        "worker_backend": "codex",
        "model_profile": "balanced",
    }
    path = _workspace_product_settings_path(workspace)
    if not path.is_file():
        return defaults
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ProjectApiError(
            "workspace_settings_invalid",
            "GoodTeam could not read the workspace product settings.",
            500,
            recovery=["repair_workspace_settings", "retry_request"],
        ) from exc
    if not isinstance(payload, dict):
        raise ProjectApiError(
            "workspace_settings_invalid",
            "Workspace product settings must be a JSON object.",
            500,
            recovery=["repair_workspace_settings", "retry_request"],
        )
    return {
        "worker_backend": str(payload.get("worker_backend", defaults["worker_backend"])),
        "model_profile": str(payload.get("model_profile", defaults["model_profile"])),
    }


def build_workspace_product_settings(workspace: Path) -> dict[str, object]:
    defaults = read_workspace_product_settings(workspace)
    return {
        "defaults": defaults,
        "options": {
            "worker_backends": WORKER_BACKEND_OPTIONS,
            "model_profiles": _workspace_model_profiles(),
        },
        "diagnostics": {
            "workspace": str(workspace.expanduser().resolve()),
            "settings_path": str(_workspace_product_settings_path(workspace)),
            "project_count": len(discover_project_configs(workspace)),
        },
    }


def save_workspace_product_settings(
    workspace: Path,
    request: dict[str, object],
) -> dict[str, object]:
    worker_backend = str(request.get("worker_backend", "")).strip()
    model_profile = str(request.get("model_profile", "")).strip()
    if worker_backend not in WORKER_BACKEND_OPTIONS:
        raise ProjectApiError(
            "invalid_worker_backend",
            "Choose a configured GoodTeam worker backend.",
            400,
            details={"worker_backend": worker_backend},
            recovery=["choose_worker_backend"],
        )
    model_profiles = _workspace_model_profiles()
    if model_profile not in model_profiles:
        raise ProjectApiError(
            "invalid_model_profile",
            "Choose an available GoodTeam model profile.",
            400,
            details={"model_profile": model_profile},
            recovery=["choose_model_profile"],
        )
    path = _workspace_product_settings_path(workspace)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        temporary.write_text(
            json.dumps(
                {
                    "worker_backend": worker_backend,
                    "model_profile": model_profile,
                },
                indent=2,
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    return build_workspace_product_settings(workspace)


def _partition_project_configs(workspace: Path) -> tuple[list[Path], list[Path]]:
    configs = (path for directory in _project_config_dirs(workspace) for path in directory.glob("*.local.yaml"))
    try:
        active, removed = ProjectRegistry().partition_configs(configs)
    except ProjectRegistryReadError as exc:
        raise ProjectApiError("project_registry_unavailable", "The project registry could not be read.", 503,
                              recovery=["retry_request"]) from exc
    return sorted(active, key=lambda path: path.name.lower()), sorted(removed, key=lambda path: path.name.lower())


def _register_project_from_web(workspace: Path, root: str, **options) -> dict:
    active_configs, removed_configs = _partition_project_configs(workspace)
    result = import_project(workspace, root, existing_configs=active_configs + removed_configs, **options)
    config = Path(str(result["project"]["config_path"]))
    if config.resolve() in removed_configs:
        ProjectRegistry().set_configs_removed([config], removed=False)
    return result


def discover_project_configs(workspace: Path) -> list[Path]:
    active, _removed = _partition_project_configs(workspace)
    return active


def _project_config_dirs(workspace: Path) -> list[Path]:
    candidates = [
        workspace / "projects",
        workspace.parent / "projects",
    ]
    goodteam_home = os.getenv("GOODTEAM_HOME")
    if goodteam_home:
        candidates.append(Path(goodteam_home).expanduser() / "projects")
    else:
        candidates.append(Path.home() / ".goodteam" / "projects")
    return distinct_project_directories(candidates)


def _project_config_entries(paths):
    for path in paths:
        config = _parse_simple_yaml(path)
        yield path, normalize_project_key(str(config.get("key", path.stem))), config


def _project_config_for_key(workspace: Path, project_key: str) -> Path:
    key = normalize_project_key(project_key)
    paths = _project_config_paths_in_work_state.get()
    cache_key = (workspace, key)
    if paths is not None and cache_key in paths:
        return paths[cache_key]
    configs = discover_project_configs(workspace)
    for path, configured_key, _config in _project_config_entries(configs):
        if configured_key == key:
            break
    else:
        path = workspace / "projects" / f"{key.lower()}.local.yaml"
        if path.resolve() not in configs:
            raise ProjectConfigNotFoundError(f"No local project config found for project: {key}")
    if paths is not None:
        paths[cache_key] = path
    return path



def _project_target_and_root(
    workspace: Path,
    project_key: str,
) -> tuple[str, dict[str, object], Path]:
    key = normalize_project_key(project_key)
    try:
        config = _project_config_for_key(workspace, key)
    except ValueError as exc:
        raise ProjectApiError(
            "project_not_found",
            str(exc),
            404,
            details={"project_key": key},
            recovery=["return_to_projects"],
        ) from exc
    target = load_project_target(config, workspace=workspace)
    loaded_key = normalize_project_key(str(target.get("key", key)))
    if loaded_key != key:
        raise ProjectApiError(
            "project_config_changed",
            "The project configuration changed while it was being read.",
            409,
            details={"project_key": key},
            recovery=["reload_project", "return_to_projects"],
        )
    root = resolve_project_runtime_root(dict(target.get("repos", {})))
    if root is None:
        raise ProjectApiError(
            "project_root_unavailable",
            f"Project root is unavailable: {key}",
            409,
            details={"project_key": key},
            recovery=["edit_project_settings", "return_to_projects"],
        )
    return key, target, root


def build_project_home(
    workspace: Path,
    project_key: str,
    *,
    readiness_override: dict[str, object] | None = None,
) -> dict[str, object]:
    key, target, root = _project_target_and_root(workspace, project_key)
    readiness = readiness_override
    if readiness is None:
        try:
            readiness = ProjectReadinessExecutor(workspace).status(key, root)
        except ValueError as exc:
            if not str(exc).startswith("No readiness found for project:"):
                raise
            raise ProjectApiError(
                "project_readiness_missing",
                f"Project readiness is missing: {key}",
                409,
                details={"project_key": key},
                recovery=["return_to_projects", "reload_project"],
            ) from exc
    worker_preflight = check_project_target(target).get("worker_backend_preflight", {})
    worker_preflight = dict(worker_preflight) if isinstance(worker_preflight, Mapping) else {}
    pending = next(
        (
            step
            for step in readiness["steps"]
            if isinstance(step, dict) and step.get("status") != "complete"
        ),
        None,
    )
    readiness_inputs = readiness.get("inputs", {})
    readiness_inputs = dict(readiness_inputs) if isinstance(readiness_inputs, Mapping) else {}
    command_confirmation = readiness_inputs.get("command_verification", {})
    command_confirmation = dict(command_confirmation) if isinstance(command_confirmation, Mapping) else {}
    command_values = command_confirmation.get("values", {})
    command_values = dict(command_values) if isinstance(command_values, Mapping) else {}
    confirmed_command_ids = {
        str(value)
        for value in command_values.get("confirmed_command_ids", [])
        if str(value)
    }
    constraints_confirmation = readiness_inputs.get("constraints_confirmation", {})
    constraints_confirmation = dict(constraints_confirmation) if isinstance(constraints_confirmation, Mapping) else {}
    constraint_values = constraints_confirmation.get("values", {})
    constraint_values = dict(constraint_values) if isinstance(constraint_values, Mapping) else {}
    confirmed_commands: list[str] = []
    constraints: list[str] = []
    artifacts = readiness.get("artifacts", {})
    for artifact in artifacts.values() if isinstance(artifacts, Mapping) else []:
        if not isinstance(artifact, Mapping):
            continue
        content = artifact.get("content", {})
        if not isinstance(content, Mapping):
            continue
        commands = content.get("commands", [])
        for command in commands if isinstance(commands, list) else []:
            if not isinstance(command, Mapping) or str(command.get("id", "")) not in confirmed_command_ids:
                continue
            value = str(command.get("command", "") or command.get("value", "")).strip()
            if value and value not in confirmed_commands:
                confirmed_commands.append(value)
        raw_constraints = content.get("constraints", [])
        values = raw_constraints if isinstance(raw_constraints, list) else [raw_constraints]
        for value in values:
            normalized = str(value).strip()
            if normalized and normalized not in constraints:
                constraints.append(normalized)
    for value in (readiness_inputs.get("constraints", ""), constraint_values.get("note", "")):
        for line in str(value).splitlines():
            normalized = line.strip()
            if normalized and normalized not in constraints:
                constraints.append(normalized)
    git_baseline = _project_git_baseline(root)
    if git_baseline["state"] in {"unborn", "non_git"}:
        git_baseline["scaffold_available"] = _can_scaffold_project(root, readiness)
    return {
        "project": {
            "project_key": key,
            "display_name": str(target.get("name", key)),
            "root": str(root),
        },
        "facts": {
            "root": str(root),
            "detected_mode": readiness["project_mode"],
            "project_goal": str(readiness.get("inputs", {}).get("goal", "")),
            "constraints": constraints,
            "constraints_confirmed": constraint_values.get("confirmed") is True,
            "confirmed_commands": confirmed_commands,
            "prohibited_operations": str(readiness_inputs.get("prohibited_operations", "")),
            "worker_status": "ready" if worker_preflight.get("ready") is True else "unavailable",
            "worker_backend": str(worker_preflight.get("mode", "")),
            "worker_hint": str(worker_preflight.get("hint", "")),
        },
        "readiness": readiness,
        "git_baseline": git_baseline,
        "capabilities": {
            **build_capabilities(readiness),
        },
        "next_action": pending
        or {"id": "shared_readiness_complete", "status": "complete"},
    }


def _project_attention_snapshot(workspace, key, readiness):
    from goodteam_os.project_attention import build_project_attention

    # Do not call build_project_work_state or TaskAssistantService.session here:
    # those routes may initialize/migrate Team/session state. A cross-project
    # scan must never dispatch, reconcile or write another project's records.
    session = TaskAssistantSessionStore(workspace, key).read()
    if session.get("project_key") != key:
        raise ValueError("Attention source belongs to another project")
    active = any(batch.get("status") in {"claimed", "running"} and batch.get("confirmed") is True
                 and batch.get("project_root") == readiness["canonical_root"]
                 for batch in session.get("project_task_batches", {}).values())
    return build_project_attention(project_key=key, readiness=readiness, session=session), active


def build_project_list(workspace: Path) -> dict[str, object]:
    projects: list[dict[str, object]] = []
    for _config_path, key, target in _project_config_entries(discover_project_configs(workspace)):
        root = resolve_project_runtime_root(dict(target.get("repos", {})))
        readiness = None
        if root is not None:
            try:
                readiness = read_bound_project_readiness(workspace, key, root)
            except ValueError as exc:
                if not str(exc).startswith("No readiness found for project:"):
                    raise
        if readiness is None:
            readiness = {
                "schema_version": 1,
                "project_key": key,
                "canonical_root": str(root or ""),
                "project_mode": "legacy",
                "lifecycle": "legacy",
                "steps": [],
                "updated_at": None,
            }
        steps = readiness.get("steps", [])
        attention_count = sum(
            1
            for step in steps
            if isinstance(step, dict) and step.get("status") in {"needs_input", "failed"}
        )
        try:
            attention, has_active_batch = _project_attention_snapshot(workspace, key, readiness)
        except (ValueError, OSError, TypeError, KeyError):
            # Unknown is not an empty queue. Keep ordinary project navigation
            # available if an optional attention source cannot be read.
            attention, has_active_batch = None, False
        projects.append(
            {
                "attention": attention,
                "project": {
                    "project_key": key,
                    "display_name": str(target.get("name", key)),
                    "root": str(root or ""),
                },
                "readiness": readiness,
                "capabilities": build_capabilities(readiness),
                "attention_count": attention_count,
                "has_active_batch": has_active_batch,
                }
        )
    return {"projects": projects}


def handle_project_api_get(
    workspace: Path,
    path: str,
    *, codex_review_admission: "CodexReviewAdmission | None" = None,
) -> tuple[int, dict[str, object]] | None:

    if path == "/api/workspace/chat":
        return 200, WorkspaceProjectEntryService(workspace).session()
    if path == "/api/workspace/manager-profile":
        try:
            return 200, WorkspaceConversationStore(workspace).manager_profile()
        except WorkspaceEntryError as exc:
            raise ProjectApiError(exc.code, exc.message, exc.status, details=exc.details, recovery=exc.recovery) from exc
    entry_match = re.fullmatch(r"/api/workspace/projects/([^/]+)", path)
    if entry_match:
        try:
            return 200, WorkspaceProjectEntryService(workspace).git_entry(unquote_to_bytes(entry_match[1]).decode())
        except WorkspaceEntryError as exc:
            raise ProjectApiError(exc.code, exc.message, exc.status, details=exc.details, recovery=exc.recovery) from exc
    if path == "/api/providers":
        from goodteam_os.providers import ProviderStore
        return 200, ProviderStore().view()

    if path == "/api/skills":
        return 200, SkillLibraryService(task_input_state_dir(), worker_roots=(workspace,)).list_library()
    skill_proposal_match = re.fullmatch(r"/api/skills/proposals/(proposal-[0-9a-f]{32})", path)
    if skill_proposal_match:
        return 200, SkillLibraryService(task_input_state_dir(), worker_roots=(workspace,)).get_proposal(skill_proposal_match.group(1))
    if path == "/api/projects":
        return 200, build_project_list(workspace)
    if path == "/api/settings":
        return 200, build_workspace_product_settings(workspace)
    home_match = re.fullmatch(r"/api/projects/([^/]+)/home", path)
    if home_match:
        encoded_key = home_match.group(1)
        return 200, build_project_home(workspace, _decode_project_api_key(encoded_key))
    batch_match = re.fullmatch(r"/api/projects/([^/]+)/iteration-batches/(task-batch-[0-9a-f]{64})", path)
    if batch_match:
        from goodteam_os.project_iteration_execution import iteration_batch_report
        from goodteam_os.project_iteration_quality import project_batch_quality_evidence
        from goodteam_os.project_iteration_recovery import effective_dispatch_id, project_batch_recovery_evidence, read_confirmed_project_batch
        from goodteam_os.dispatch_workspace import dispatch_artifact_root

        key, _target, root = _project_target_and_root(workspace, _decode_project_api_key(batch_match.group(1)))
        try:
            run_id = batch_match.group(2)
            scope = {"workspace": workspace, "project_key": key, "root": root, "run_id": run_id}
            _, batch = read_confirmed_project_batch(**scope)
            dispatch_id = effective_dispatch_id(batch)
            recovery = project_batch_recovery_evidence(**scope)
            report = {"run_id": dispatch_id, "batch_run_id": run_id,
                      "project_root": str(Path(root).resolve()), "status": batch["status"]}
            if (dispatch_artifact_root(root, dispatch_id) / "report.json").exists():
                report = iteration_batch_report(**scope)
            quality = project_batch_quality_evidence(**scope)
            return 200, {**report, "recovery": recovery,
                         **({"quality": quality} if quality["required"] or batch.get("manager_acceptance") else {})}
        except (OSError, ValueError) as exc:
            raise ProjectApiError("iteration_batch_report_unavailable", str(exc), 409) from exc
    team_events_match = re.fullmatch(r"/api/projects/([^/]+)/team/events", path)
    if team_events_match:
        key = _decode_project_api_key(team_events_match.group(1))
        return 200, build_team_events_payload(workspace, key)
    team_match = re.fullmatch(r"/api/projects/([^/]+)/team", path)
    if team_match:
        key = _decode_project_api_key(team_match.group(1))
        return 200, build_team_view_payload(workspace, key)
    if path.startswith("/api/projects/") and path.endswith("/home"):
        encoded_key = path.removeprefix("/api/projects/").removesuffix("/home")
        _decode_project_api_key(encoded_key)
    artifact_match = re.fullmatch(
        r"/api/projects/([^/]+)/readiness/steps/([^/]+)/artifact",
        path,
    )
    if artifact_match:
        key = _decode_project_api_key(artifact_match.group(1))
        step_id = _decode_readiness_step_id(artifact_match.group(2))
        key, _target, root = _project_target_and_root(workspace, key)
        return 200, ProjectReadinessExecutor(workspace).step_artifact(key, root, step_id)
    return None


def handle_skill_api_post(
    workspace: Path,
    path: str,
    request: dict[str, object],
) -> tuple[int, dict[str, object]] | None:
    service = SkillLibraryService(task_input_state_dir(), worker_roots=(workspace,))
    try:
        if path == "/api/skills/local/preview":
            source_path = str(request.get("path", "") or "")
            command_key = str(request.get("command_key", "") or "")
            if not source_path.strip() or not command_key.strip():
                raise ProjectApiError(
                    "invalid_request",
                    "Local Skill preview requires path and command_key.",
                    400,
                    recovery=["retry_request"],
                )
            return 200, service.preview_local(source_path, command_key=command_key)
        if path == "/api/skills/local/install":
            proposal_id = str(request.get("proposal_id", "") or "")
            if not proposal_id.strip():
                raise ProjectApiError(
                    "invalid_request",
                    "Local Skill install requires proposal_id.",
                    400,
                    recovery=["retry_request"],
                )
            return 200, service.install(proposal_id)
    except SkillConflict as exc:
        recovery = ["repreview_skill"] if exc.code == "proposal_expired" else ["reload_skill_library", "retry_request"]
        raise ProjectApiError(exc.code, str(exc), 409, recovery=recovery) from exc
    except SkillError as exc:
        status = 404 if exc.code == "proposal_missing" else 409 if exc.code in {"proposal_changed"} else 400
        recovery = ["repreview_skill"] if exc.code == "proposal_changed" else ["retry_request"]
        raise ProjectApiError(exc.code, str(exc), status, recovery=recovery) from exc
    return None


def handle_project_api_post(
    workspace: Path,
    path: str,
    request: dict[str, object],
    *,
    codex_review_admission: "CodexReviewAdmission | None" = None,
    codex_correction_admission=None,
    local_worker_permissions_authorized=False,
) -> tuple[int, dict[str, object]] | None:

    if path == "/api/workspace/manager-profile":
        try:
            return 200, WorkspaceConversationStore(workspace).save_manager_profile(request)
        except WorkspaceEntryError as exc:
            raise ProjectApiError(exc.code, exc.message, exc.status, details=exc.details, recovery=exc.recovery) from exc
    if path == "/api/workspace/chat/messages":
        try:
            return 200, WorkspaceProjectEntryService(workspace).send_message(
                message_id=str(request.get("message_id", "")),
                text=str(request.get("text", "")),
                attachment_ids=request.get("attachments"),
            )
        except WorkspaceEntryError as exc:
            raise ProjectApiError(exc.code, exc.message, exc.status, details=exc.details, recovery=exc.recovery) from exc
    if path == "/api/workspace/chat/attachments":
        return 201, {"attachment": WorkspaceProjectEntryService(workspace).upload_attachment(request)}
    if path == "/api/workspace/projects":
        try:
            defaults = read_workspace_product_settings(workspace)
            service = WorkspaceProjectEntryService(workspace, register_project=_register_project_from_web)
            kind = request.get("action") or "create_empty_project"
            common = {"operation_id": str(request.get("operation_id", "")),
                      "source_message_ids": request.get("source_message_ids", [])}
            display_name = str(request.get("display_name") or "")
            options = {"default_model_profile": defaults["model_profile"], "default_worker_mode": defaults["worker_backend"]}
            if kind == "create_empty_project":
                result = service.create_empty_project(
                    parent=str(request.get("parent") or ""), name=str(request.get("name") or ""),
                    display_name=display_name, start_message_id=str(request.get("start_message_id") or ""), **common, **options)
            elif kind == "import_local_project":
                result = service.import_local_project(root=str(request.get("root") or ""), display_name=display_name, **common, **options)
            elif kind == "clone_git_project":
                result = service.clone_git_project(
                    source=str(request.get("source") or ""), destination=str(request.get("destination") or ""),
                    branch=str(request.get("branch") or ""), display_name=display_name, **common)
            elif kind == "open_registered_project":
                def resolve_project(project_key):
                    key, target, root = _project_target_and_root(workspace, project_key)
                    return {"project_key": key, "name": str(target.get("name") or key), "root": str(root),
                            "config_path": str(_project_config_for_key(workspace, key))}

                result = service.open_registered_project(project_key=str(request.get("project_key") or ""),
                                                         resolve_project=resolve_project, **common)
            else:
                raise WorkspaceEntryError("invalid_entry_action", "Choose a supported project entry action.", status=400)
            if kind == "clone_git_project" and not result.get("project"):
                return 202, result
            return (201 if result["created"] else 200), result
        except WorkspaceEntryError as exc:
            raise ProjectApiError(exc.code, exc.message, exc.status, details=exc.details, recovery=exc.recovery) from exc
    entry_action = re.fullmatch(r"/api/workspace/projects/([^/]+)/(cancel|retry|complete)", path)
    if entry_action:
        try:
            options = {}
            if entry_action[2] == "complete":
                defaults = read_workspace_product_settings(workspace)
                options = {"default_model_profile": defaults["model_profile"], "default_worker_mode": defaults["worker_backend"]}
            service = WorkspaceProjectEntryService(workspace, register_project=_register_project_from_web)
            return 200, service.git_entry(unquote_to_bytes(entry_action[1]).decode(), action=entry_action[2], **options)
        except WorkspaceEntryError as exc:
            raise ProjectApiError(exc.code, exc.message, exc.status, details=exc.details, recovery=exc.recovery) from exc
    if path in {"/api/providers", "/api/providers/models", "/api/providers/test"}:
        from goodteam_os.providers import ProviderStore, ProviderError
        try:
            store = ProviderStore()
            if path.endswith("/test"):
                return 200, store.test_protocol(request)
            return 200, store.fetch_models(request) if path.endswith("/models") else store.update(request)
        except ProviderError as exc:
            raise ProjectApiError(exc.code, str(exc), exc.status) from None

    if path == "/api/settings":
        return 200, save_workspace_product_settings(workspace, request)
    if path == "/api/projects/import":
        root = str(request.get("root", "")).strip()
        if not root:
            raise ProjectApiError(
                "invalid_project_root",
                "Project root is required.",
                400,
                recovery=["choose_another_directory"],
            )
        defaults = read_workspace_product_settings(workspace)
        result = _register_project_from_web(
            workspace,
            root,
            display_name=str(request.get("display_name", "")),
            requested_key=str(request.get("project_key", "")),
            default_model_profile=defaults["model_profile"],
            default_worker_mode=defaults["worker_backend"],
        )
        imported_project = dict(result.get("project", {}) or {})
        imported_key = normalize_project_key(str(imported_project.get("project_key", "")))
        imported_root = Path(str(imported_project.get("root", "")))
        readiness = ProjectReadinessExecutor(workspace).status(imported_key, imported_root)
        result["readiness"] = readiness
        result["capabilities"] = build_capabilities(readiness)
        return (201 if result["created"] else 200), result
    remove_match = re.fullmatch(r"/api/projects/([^/]+)/remove", path)
    if remove_match:
        return 200, remove_project(workspace, _decode_project_api_key(remove_match.group(1)), request.get("root"))
    attachment_upload_match = re.fullmatch(r"/api/projects/([^/]+)/task-assistant/attachments", path)
    if attachment_upload_match:
        from goodteam_os.conversation_attachments import upload_attachment

        key = _decode_project_api_key(attachment_upload_match.group(1))
        key, _target, root = _project_target_and_root(workspace, key)
        return 201, {"attachment": upload_attachment(workspace, key, root, request)}
    task_assistant_message_match = re.fullmatch(
        r"/api/projects/([^/]+)/task-assistant/messages",
        path,
    )
    if task_assistant_message_match:
        key = _decode_project_api_key(task_assistant_message_match.group(1))
        key, _target, root = _project_target_and_root(workspace, key)
        project_config = _project_config_for_key(workspace, key)
        try:
            service = TaskAssistantService(workspace, project_config=project_config)
            inputs = dict(project_key=key, root=root,
                          message_id=str(request.get("message_id", "")), text=str(request.get("text", "")),
                          context_run_id=request.get("context_run_id", ""), attachments=request.get("attachments", []))
            if request.get("background") is True:
                from goodteam_os.assistant_requests import execute_message

                return 202, execute_message(service, **inputs, background=True)
            return 200, service.send_message(**inputs)
        except ManagerExecutionError as exc:
            if exc.code == "manager_resource_busy":
                raise ProjectApiError("manager_resource_busy", str(exc), 409, recovery=["retry_request"]) from exc
            raise ProjectApiError("manager_execution_failed", str(exc), 502) from exc
        except ValueError as exc:
            raise ProjectApiError("invalid_request", str(exc), 409) from exc
    task_assistant_action_match = re.fullmatch(
        r"/api/projects/([^/]+)/task-assistant/actions",
        path,
    )
    if task_assistant_action_match:
        key = _decode_project_api_key(task_assistant_action_match.group(1))
        action = str(request.get("action", ""))
        if action == "stop_project_continuation":
            from goodteam_os.project_iteration_continuation import stop_project_continuation

            try:
                value = stop_project_continuation(workspace=workspace, project_key=key,
                                                  continuation_id=request.get("continuation_id"))
                return 200, {"project_continuation": value,
                             "task_assistant_session": TaskAssistantSessionStore(workspace, key).read()}
            except ValueError as exc:
                raise ProjectApiError("project_continuation_unavailable", str(exc), 409) from exc
        if action == "stop_goal":
            from goodteam_os.goal_continuation import stop_goal_action

            try:
                result = stop_goal_action(workspace, key, request)
            except ValueError as exc:
                raise ProjectApiError("goal_action_unavailable", str(exc), 409, recovery=["reload_project"]) from exc
            # Stop is already durable. Projection failure cannot undo it or
            # falsely report that revocation failed. Outbox retains card sync.
            try:
                key, target, root = _project_target_and_root(workspace, key)
                from goodteam_os.goals import GoalStore

                GoalStore(workspace, key).sync_tasks(result["goal"]["id"], LocalTaskStore(root, key))
                result["task_assistant_session"] = TaskAssistantService(
                    workspace, project_config=_project_config_for_key(workspace, key),
                ).session(key, root)
            except Exception:
                result["projection_unavailable"] = True
            return 200, result
        key, target, root = _project_target_and_root(workspace, key)
        if action in {"retry_project_batch", "abandon_project_batch"}:
            from goodteam_os.project_iteration_recovery import recover_project_batch

            allowed = {"action", "run_id", "expected_recovery_version", "idempotency_key", "confirmed"}
            if action == "retry_project_batch":
                allowed |= {"billing_acknowledged", "retry_task_ids", "resume_continuation", "continuation_id"}
            if set(request) - allowed:
                raise ProjectApiError("batch_recovery_input_invalid", "Recovery accepts only the displayed original batch and task scope.", 409)
            try:
                result = recover_project_batch(workspace=workspace, project_key=key, root=root, request=request)
                result["task_assistant_session"] = TaskAssistantService(
                    workspace, project_config=_project_config_for_key(workspace, key)).session(key, root)
                return 202 if action == "retry_project_batch" else 200, result
            except (ValueError, OSError) as exc:
                raise ProjectApiError("batch_recovery_unavailable", str(exc), 409,
                                      recovery=["inspect_project_batch_evidence"]) from exc
        if action == "advance_project_batch_quality":
            from goodteam_os.project_iteration_quality import advance_project_batch_quality

            allowed = {"action", "run_id", "expected_input_digest", "confirmed", "billing_acknowledged"}
            if set(request) - allowed:
                raise ProjectApiError("batch_quality_input_invalid",
                                      "This action accepts only the existing batch and its frozen input identity.", 409)
            try:
                return 200, advance_project_batch_quality(
                    workspace=workspace, project_key=key, root=root, run_id=request.get("run_id"),
                    expected_input_digest=request.get("expected_input_digest"),
                    confirmed=request.get("confirmed") is True,
                    billing_acknowledged=request.get("billing_acknowledged") is True,
                    codex_review_admission=codex_review_admission,
                    codex_correction_admission=codex_correction_admission,
                )
            except (ValueError, OSError) as exc:
                raise ProjectApiError("batch_quality_unavailable", str(exc), 409,
                                      recovery=["inspect_project_batch_evidence"]) from exc
        if action in {"start_project_continuation", "accept_project_batch_delivery"}:
            from goodteam_os.project_iteration_continuation import (
                accept_project_batch_delivery, configure_project_continuation,
            )

            try:
                if action == "start_project_continuation":
                    result = {"project_continuation": configure_project_continuation(
                        workspace=workspace, project_key=key, root=root,
                        project_config=_project_config_for_key(workspace, key), request=request,
                    )}
                else:
                    result = accept_project_batch_delivery(workspace=workspace, project_key=key,
                                                           root=root, request=request)
                result["task_assistant_session"] = TaskAssistantService(
                    workspace, project_config=_project_config_for_key(workspace, key),
                ).session(key, root)
                return 200, result
            except (ValueError, OSError) as exc:
                raise ProjectApiError("project_continuation_unavailable", str(exc), 409,
                                      recovery=["reload_project"]) from exc
        if action == "plan_next_iteration":
            from goodteam_os.project_iteration_planner import plan_next_iteration

            try:
                result = plan_next_iteration(
                    workspace=workspace, project_key=key, root=root,
                    project_config=_project_config_for_key(workspace, key),
                    expected_backlog_version=request.get("expected_backlog_version"),
                    confirmed=request.get("confirmed") is True,
                )
                result["task_assistant_session"] = TaskAssistantService(
                    workspace, project_config=_project_config_for_key(workspace, key),
                ).session(key, root)
                return 200, result
            except ManagerExecutionError as exc:
                raise ProjectApiError("manager_execution_failed", str(exc), 502) from exc
            except ValueError as exc:
                raise ProjectApiError("iteration_plan_unavailable", str(exc), 409, recovery=["reload_project"]) from exc
        if action == "queue_iteration_choice":
            from goodteam_os.assistant_queue import queue_manager_iteration_choice

            if request.get("confirmed") is not True:
                raise ProjectApiError("iteration_queue_unavailable",
                                      "Confirm handing the Manager selection to the ordinary task queue.", 409)
            try:
                result = queue_manager_iteration_choice(
                    workspace=workspace, project_key=key, root=root,
                    expected_backlog_version=request.get("expected_backlog_version"),
                )
                result["task_assistant_session"] = TaskAssistantService(
                    workspace, project_config=_project_config_for_key(workspace, key),
                ).session(key, root)
                return 200, result
            except ValueError as exc:
                raise ProjectApiError("iteration_queue_unavailable", str(exc), 409,
                                      recovery=["reload_project"]) from exc
        if action in {"start_iteration_choice", "start_queued_task_batch"}:
            from goodteam_os.project_iteration_execution import run_queued_iteration_batch, start_recommended_iteration

            try:
                inputs = dict(workspace=workspace, project_key=key, root=root,
                    project_config=_project_config_for_key(workspace, key), confirmed=request.get("confirmed") is True)
                if action == "start_iteration_choice":
                    result = start_recommended_iteration(**inputs,
                        expected_choice_event_id=request.get("expected_choice_event_id"))
                else:
                    result = run_queued_iteration_batch(**inputs, proposal_ids=request.get("proposal_ids"),
                        expected_revisions=request.get("expected_revisions"), background=True)
                return 202, result
            except ValueError as exc:
                raise ProjectApiError("task_batch_unavailable", str(exc), 409, recovery=["reload_project"]) from exc
        if action in {"create_goal", "decide_goal_gate", "retry_goal_assessment"}:
            from goodteam_os.goal_continuation import handle_goal_action

            try:
                result = handle_goal_action(workspace, key, root, request)
                result["task_assistant_session"] = TaskAssistantService(
                    workspace, project_config=_project_config_for_key(workspace, key),
                ).session(key, root)
                return 200, result
            except ValueError as exc:
                raise ProjectApiError("goal_action_unavailable", str(exc), 409, recovery=["reload_project"]) from exc
        if action in QUEUE_ACTIONS:
            service = TaskAssistantService(workspace, project_config=_project_config_for_key(workspace, key))
            try:
                return 200, handle_queue_action(service, project_key=key, root=root, request=request)
            except ValueError as exc:
                raise ProjectApiError("task_draft_unavailable", str(exc), 409, recovery=["reload_project"]) from exc
        if action in {"edit_task", "resolve_draft", "confirm_project_mode"}:
            service = TaskAssistantService(workspace, project_config=_project_config_for_key(workspace, key))
            try:
                return 200, handle_draft_action(service, project_key=key, root=root, request=request)
            except ValueError as exc:
                raise ProjectApiError("task_draft_unavailable", str(exc), 409, recovery=["reload_project"]) from exc
        if action == "stop_manager_request":
            from goodteam_os.assistant_requests import stop_message

            service = TaskAssistantService(workspace, project_config=_project_config_for_key(workspace, key))
            try:
                return 200, stop_message(service, project_key=key, root=root,
                    message_id=str(request.get("message_id", "")), expected_attempt=request.get("expected_attempt"))
            except ManagerExecutionError as exc:
                raise ProjectApiError("manager_execution_failed", str(exc), 502) from exc
            except ValueError as exc:
                raise ProjectApiError("invalid_request", str(exc), 409) from exc
        if action in {"retry_message", "check_runtime"}:
            service = TaskAssistantService(workspace, project_config=_project_config_for_key(workspace, key))
            try:
                if action == "check_runtime":
                    if request.get("confirmed") is not True:
                        raise ValueError("Confirm the potentially billable runtime check first.")
                    return 200, service.check_runtime(project_key=key, root=root, message_id=str(request.get("message_id", "")))
                if request.get("background") is True:
                    from goodteam_os.assistant_requests import retry_message

                    return 202, retry_message(service, project_key=key, root=root,
                        message_id=str(request.get("message_id", "")), expected_attempt=request.get("expected_attempt"),
                        background=True)
                return 200, service.retry_message(
                    project_key=key, root=root, message_id=str(request.get("message_id", "")),
                    expected_attempt=request.get("expected_attempt"),
                )
            except ManagerExecutionError as exc:
                if exc.code == "manager_resource_busy":
                    raise ProjectApiError("manager_resource_busy", str(exc), 409, recovery=["retry_request"]) from exc
                raise ProjectApiError("manager_execution_failed", str(exc), 502) from exc
            except ValueError as exc:
                raise ProjectApiError("invalid_request", str(exc), 409) from exc
        if action in {"confirm_team_decision", "dismiss_team_decision"}:
            proposal_id = str(request.get("proposal_id", ""))
            service = TaskAssistantService(workspace, project_config=_project_config_for_key(workspace, key))
            try:
                if action == "confirm_team_decision":
                    session = service.confirm_pending_team_decision(project_key=key, proposal_id=proposal_id)
                else:
                    session = service.dismiss_pending_team_decision(project_key=key, proposal_id=proposal_id)
            except ValueError as exc:
                raise ProjectApiError(
                    "team_decision_unavailable",
                    str(exc),
                    409,
                    recovery=["reload_project", "retry_request"],
                ) from exc
            return 200, {
                "task_assistant_session": session,
                "applied": action == "confirm_team_decision",
                "team": build_team_view_payload(workspace, key, include_events=False)["team"],
            }
        if action not in {"confirm_task", "continue_preparation"}:
            raise ProjectApiError(
                "invalid_request",
                "Unknown Task Assistant action.",
                400,
                recovery=["retry_request"],
            )
        executor = ProjectReadinessExecutor(workspace)
        from goodteam_os.assistant_drafts import start_selected_project_task

        service = TaskAssistantService(workspace, readiness_executor=executor,
                                       project_config=_project_config_for_key(workspace, key))
        try:
            selected_result = start_selected_project_task(service, project_key=key, root=root, request=request)
        except ValueError as exc:
            raise ProjectApiError("task_draft_unavailable", str(exc), 409, recovery=["reload_project"]) from exc
        return 202, selected_result
    team_commands_match = re.fullmatch(r"/api/projects/([^/]+)/team/commands", path)
    if team_commands_match:
        from goodteam_os.worker_permissions import modifies_worker_permissions

        if modifies_worker_permissions(request.get("commands")) and local_worker_permissions_authorized is not True:
            raise ProjectApiError("same_origin_required", "Configure Codex Worker permissions from the local GoodTeam origin.", 403)
        key = _decode_project_api_key(team_commands_match.group(1))
        config_path = _project_config_for_key(workspace, key)
        raw_commands = request.get("commands", [])
        if not isinstance(raw_commands, list) or not raw_commands:
            raise ProjectApiError(
                "invalid_request",
                "Team commands payload must include a non-empty commands list.",
                400,
                recovery=["retry_request"],
            )
        commands = [dict(item) for item in raw_commands if isinstance(item, dict)]
        if len(commands) != len(raw_commands):
            raise ProjectApiError(
                "invalid_request",
                "Each team command must be a JSON object.",
                400,
                recovery=["retry_request"],
            )
        expected_team_revision = request.get("expected_team_revision")
        if expected_team_revision is not None and type(expected_team_revision) is not int:
            raise ProjectApiError(
                "invalid_request",
                "expected_team_revision must be an integer.",
                400,
                recovery=["reload_team", "retry_request"],
            )
        try:
            outcome = execute_team_commands(
                workspace,
                key,
                commands,
                actor="user",
                surface="team_ui",
                reason=str(request.get("reason", "") or "")[:300],
                source_ref={"client_context": dict(request.get("client_context") or {})} if request.get("client_context") else None,
                command_key=str(request.get("command_key", "") or "")[:200],
                config_path=config_path,
                expected_revision=expected_team_revision,
            )
        except TeamControlPlaneError as exc:
            raise ProjectApiError(
                "team_command_rejected",
                str(exc),
                409,
                recovery=["reload_team", "retry_request"],
            ) from exc
        return 200, {
            "ok": True,
            "decision_id": outcome["decision_id"],
            "changed": outcome["changed"],
            "replayed": outcome["replayed"],
            "team_revision": outcome["team_revision"],
            "events": outcome["events"],
            "team": outcome["team"],
        }
    mode_match = re.fullmatch(r"/api/projects/([^/]+)/mode", path)
    if mode_match:
        key = _decode_project_api_key(mode_match.group(1))
        mode = str(request.get("mode", ""))
        if mode not in {"new_project", "existing_project"}:
            raise ProjectApiError(
                "invalid_project_mode",
                "Project mode must be new_project or existing_project.",
                400,
                details={"mode": mode},
                recovery=["choose_project_mode"],
            )
        key, _target, root = _project_target_and_root(workspace, key)
        try:
            readiness = confirm_project_mode(workspace, key, root, mode)
        except ValueError as exc:
            if not str(exc).startswith("No readiness found for project:"):
                raise
            raise ProjectApiError(
                "project_readiness_missing",
                f"Project readiness is missing: {key}",
                409,
                details={"project_key": key},
                recovery=["return_to_projects", "reload_project"],
            ) from exc
        return 200, build_project_home(
            workspace,
            key,
            readiness_override=readiness,
        )

    readiness_match = re.fullmatch(
        r"/api/projects/([^/]+)/readiness/(start|input|retry|cancel)",
        path,
    )
    if readiness_match:
        key = _decode_project_api_key(readiness_match.group(1))
        action = readiness_match.group(2)
        key, _target, root = _project_target_and_root(workspace, key)
        executor = ProjectReadinessExecutor(workspace)
        if action == "start":
            raw_inputs = request.get("inputs", {})
            if not isinstance(raw_inputs, dict):
                raise ProjectApiError(
                    "invalid_request",
                    "Readiness inputs must be a JSON object.",
                    400,
                    recovery=["retry_request"],
                )
            executor.start(
                key,
                root,
                raw_inputs,
                idempotency_key=str(request.get("idempotency_key", "")),
            )
            return 202, build_project_home(workspace, key)
        if action == "input":
            raw_values = request.get("values", {})
            if not isinstance(raw_values, dict):
                raise ProjectApiError(
                    "invalid_request",
                    "Readiness input values must be a JSON object.",
                    400,
                    recovery=["retry_request"],
                )
            executor.submit_input(
                key,
                root,
                str(request.get("step_id", "")),
                raw_values,
            )
            return 202, build_project_home(workspace, key)
        if action == "retry":
            executor.retry(key, root, str(request.get("step_id", "")))
            return 202, build_project_home(workspace, key)
        return 200, build_project_home(
            workspace,
            key,
            readiness_override=executor.cancel(key, root),
        )
    return None


def _decode_project_api_key(encoded_key: str) -> str:
    try:
        if re.search(r"%(?![0-9A-Fa-f]{2})", encoded_key):
            raise ValueError("malformed percent escape")
        decoded = unquote_to_bytes(encoded_key).decode("utf-8", errors="strict")
        if "/" in decoded or "\x00" in decoded:
            raise ValueError("project key must be one URL segment")
        return normalize_project_key(decoded)
    except (UnicodeDecodeError, ValueError) as exc:
        raise ProjectApiError(
            "invalid_project_key",
            "Project key must be one valid UTF-8 URL segment.",
            400,
            details={"project_key": encoded_key},
            recovery=["return_to_projects", "choose_project"],
        ) from exc


def _decode_readiness_step_id(encoded_step_id: str) -> str:
    try:
        if re.search(r"%(?![0-9A-Fa-f]{2})", encoded_step_id):
            raise ValueError("malformed percent escape")
        decoded = unquote_to_bytes(encoded_step_id).decode("utf-8", errors="strict")
    except (UnicodeDecodeError, ValueError) as exc:
        raise ProjectApiError(
            "invalid_readiness_step_id",
            "Readiness step ID must be one valid URL segment.",
            400,
            recovery=["reload_project"],
        ) from exc
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", decoded):
        raise ProjectApiError(
            "invalid_readiness_step_id",
            "Readiness step ID must be one valid URL segment.",
            400,
            recovery=["reload_project"],
        )
    return decoded


def _is_skill_api_post_path(path: str) -> bool:
    return path in {"/api/skills/local/preview", "/api/skills/local/install"}


def _local_workspace_path(path):
    return path.startswith("/api/workspace/")


def _check_local_settings_request(handler, path, *, read=False, worker_permissions=False):
    if (not worker_permissions and not _local_workspace_path(path)
            and path not in {"/api/providers", "/api/providers/models", "/api/providers/test"}):
        return
    client = ipaddress.ip_address(str(handler.client_address[0]))
    if not client.is_loopback or not _configured_origin_is_trusted(
        origin=str(handler.headers.get("Origin", "")), request_host=str(handler.headers.get("Host", "")),
        server_host=str(handler.server.server_address[0]), server_port=handler.server.server_port,
        fetch_site=str(handler.headers.get("Sec-Fetch-Site", "")),
    ):
        message = ("Configure Codex Worker permissions from the local GoodTeam origin." if worker_permissions else
                   "Open Workspace chat from the local GoodTeam origin." if _local_workspace_path(path)
                   else "Configure providers from the local GoodTeam origin.")
        raise ProjectApiError("same_origin_required", message, 403)
    if not read and str(handler.headers.get("Content-Type", "")).split(";", 1)[0].strip().lower() != "application/json":
        message = ("Codex Worker permission settings require application/json." if worker_permissions else
                   "Workspace requests require application/json." if _local_workspace_path(path)
                   else "Provider requests require application/json.")
        raise ProjectApiError("json_content_type_required", message, 415)


def _is_project_api_post_path(path: str) -> bool:
    return bool(
        path in {"/api/workspace/manager-profile",
                 "/api/workspace/chat/messages", "/api/workspace/chat/attachments", "/api/workspace/projects",
                 "/api/projects/import", "/api/settings", "/api/providers",
                 "/api/providers/models", "/api/providers/test"}
        or re.fullmatch(r"/api/workspace/projects/[^/]+/(cancel|retry|complete)", path)
        or re.fullmatch(
            r"/api/projects/[^/]+/(remove|mode|readiness/(start|input|retry|cancel)|task-assistant/(messages|actions|attachments)|team/commands)",
            path,
        )
    )


def _parse_project_api_request(raw_body: bytes) -> dict[str, object]:
    try:
        request = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ProjectApiError(
            "invalid_request",
            "Request body must be a JSON object.",
            400,
            recovery=["retry_request"],
        ) from exc
    if not isinstance(request, dict):
        raise ProjectApiError(
            "invalid_request",
            "Request body must be a JSON object.",
            400,
            recovery=["retry_request"],
        )
    return request


def _project_api_error_response(
    error: Exception,
) -> tuple[int, dict[str, object]]:
    request_id = uuid4().hex
    if isinstance(error, (ProjectApiError, RequestBodyError)):
        status = error.status
        code = error.code
        message = error.message
        details = error.details
        recovery = error.recovery
    elif isinstance(error, ProjectImportError):
        status = IMPORT_ERROR_STATUS.get(error.code, 400)
        code = error.code
        message = str(error)
        details = error.details
        recovery = IMPORT_ERROR_RECOVERY.get(error.code, [])
    elif isinstance(error, ReadinessExecutionError):
        status = READINESS_ERROR_STATUS.get(error.code, 400)
        code = error.code
        message = str(error)
        details = error.details
        recovery = error.recovery
    elif isinstance(error, (PermissionError, FsListPermissionError)):
        status = 403
        code = "permission_denied"
        message = str(error) or "Permission denied."
        details = {}
        recovery = ["fix_permissions", "retry_request"]
    elif isinstance(error, FsListNotFoundError):
        status = 404
        code = "path_not_found"
        message = str(error)
        details = {}
        recovery = ["choose_another_directory"]
    elif isinstance(error, FsMkdirConflictError):
        status = 409
        code = "path_conflict"
        message = str(error)
        details = {}
        recovery = ["choose_another_directory"]
    elif isinstance(error, (ValueError, FsListBadRequestError)):
        status = 400
        code = "invalid_request"
        message = str(error)
        details = {}
        recovery = ["retry_request"]
    else:
        logging.getLogger(__name__).exception(
            "Unexpected project API error (request_id=%s)",
            request_id,
        )
        status = 500
        code = "internal_error"
        message = "GoodTeam could not complete this request."
        details = {}
        recovery = ["retry", "report_request_id"]
    return status, {
        "code": code,
        "message": message,
        "details": details,
        "recovery": recovery,
        "request_id": request_id,
    }


def is_product_spa_path(path: str) -> bool:
    return bool(
        path in {"/", "/projects", "/settings"}
        or re.fullmatch(
            r"/projects/[^/]+/(?:work|knowledge|team|settings)",
            path,
        )
    )


def _send_chat_attachment(handler, workspace, path):
    match = re.fullmatch(r"/api/projects/([^/]+)/task-assistant/attachments/([0-9a-f]{64})", path)
    workspace_match = re.fullmatch(r"/api/workspace/chat/attachments/([0-9a-f]{64})", path)
    if not match and not workspace_match:
        return False
    from goodteam_os.conversation_attachments import read_attachment

    try:
        if workspace_match:
            metadata, original, _text = WorkspaceProjectEntryService(workspace).read_attachment(workspace_match.group(1))
        else:
            key, _target, root = _project_target_and_root(workspace, _decode_project_api_key(match.group(1)))
            metadata, original, _text = read_attachment(workspace, key, root, match.group(2))
        body = original.read_bytes()
        handler.send_response(200)
        handler.send_header("Content-Type", metadata["media_type"])
        handler.send_header("Content-Length", str(len(body)))
        handler.send_header("Cache-Control", "private, no-store")
        handler.send_header("X-Content-Type-Options", "nosniff")
        disposition = "inline" if metadata["media_type"].startswith("image/") else "attachment"
        handler.send_header("Content-Disposition", f"{disposition}; filename*=UTF-8''{quote(metadata['name'], safe='')}")
        handler.end_headers()
        handler.wfile.write(body)
    except Exception as exc:
        handler._send_api_error(exc)
    return True


def handle_execution_get(path: str, query: dict[str, list[str]]) -> tuple[int, dict[str, object]] | None:
    match = re.fullmatch(r"/api/executions/([^/]+)(?:/(ledger|review-workbench))?", path)
    if match is None:
        return None
    execution_id = match.group(1)
    from goodteam_os.execution.api import ExecutionAPI

    try:
        api = ExecutionAPI(_execution_project_root_from_query(query))
        if match.group(2) == "review-workbench":
            return 200, api.get_review_workbench(execution_id)
        return 200, api.replay(execution_id)
    except ValueError as exc:
        return _execution_error_response(exc)


def _execution_project_root_from_query(query: dict[str, list[str]]) -> Path:
    values = query.get("project_root", [])
    value = values[0] if values else ""
    if not value.strip():
        raise ValueError("project_root is required")
    return Path(value)


def _execution_error_response(exc: ValueError) -> tuple[int, dict[str, object]]:
    message = str(exc)
    status = 404 if message.startswith("Execution run not found: ") else 400
    return status, {"status": "error", "error": message}


def build_memory_event_citations(project_root: Path, event_id: str) -> list[dict[str, str]]:
    job_root = WorkerJobStore(project_root).root
    if not job_root.is_dir():
        return []
    citations: list[dict[str, str]] = []
    for path in sorted(job_root.iterdir(), key=lambda item: item.name):
        job = _read_json_file(path / "job.json")
        status = _read_json_file(path / "status.json")
        if job is None or status is None:
            continue
        memory_citations = status.get("memory_citations", [])
        if not isinstance(memory_citations, list) or event_id not in {str(item) for item in memory_citations}:
            continue
        merged = {**job, **status}
        citations.append(
            {
                "id": str(merged.get("id", path.name)),
                "role": str(merged.get("role", "")),
                "adapter": str(merged.get("adapter", "")),
                "status": str(merged.get("status", "")),
                "updated_at": str(merged.get("updated_at", "")),
                "summary": str(merged.get("summary", "")),
            }
        )
    return citations


def _memory_job_sort_key(job: dict[str, object]) -> tuple[str, str, str]:
    return (
        str(job.get("updated_at", "")),
        str(job.get("created_at", "")),
        str(job.get("id", "")),
    )


def _read_json_file(path: Path) -> dict[str, object] | None:
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None
    return payload if isinstance(payload, dict) else None


def _normalize_relevant_event(event: dict[str, object]) -> dict[str, object]:
    score = event.get("score", 0.0)
    try:
        normalized_score = float(score)
    except (TypeError, ValueError):
        normalized_score = 0.0
    return {
        "id": str(event.get("id", "")),
        "score": normalized_score,
        "horizon": str(event.get("horizon", "")),
        "text": str(event.get("text", "")),
        "source": str(event.get("source", "")),
        "timestamp": str(event.get("timestamp", "")),
    }


def build_memory_overview(project_root: Path | None, project_key: str) -> dict[str, object]:
    if project_root is None:
        return {"project_key": project_key, "roles": []}

    memory_root = project_root / ".goodteam" / "memory" / "roles"
    if not memory_root.is_dir():
        return {"project_key": project_key, "roles": []}

    role_store = RoleMemoryStore(project_root)
    job_store = WorkerJobStore(project_root)
    latest_jobs: dict[str, dict[str, object]] = {}
    for job in job_store.list_jobs():
        role_key = str(job.get("role", "")).strip()
        if not role_key:
            continue
        current = latest_jobs.get(role_key)
        if current is None or _memory_job_sort_key(job) > _memory_job_sort_key(current):
            latest_jobs[role_key] = job

    roles: list[dict[str, object]] = []
    for role_dir in sorted(path for path in memory_root.iterdir() if path.is_dir()):
        role_key = role_dir.name
        packet = role_store.build_pickup_packet(role_key)
        role_payload: dict[str, object] = {
            "role": role_key,
            "summaries": {
                "long-term": str(dict(packet.get("summaries", {})).get("long-term", "")),
                "mid-term": str(dict(packet.get("summaries", {})).get("mid-term", "")),
            },
            "short_term": str(packet.get("short_term", "")),
            "event_count": int(packet.get("event_count", 0)),
            "context_status": packet.get("context_status", "unavailable"),
            "context_reasons": packet.get("context_reasons", []),
        }
        latest_job = latest_jobs.get(role_key)
        if latest_job is not None:
            job_id = str(latest_job.get("id", ""))
            pickup_packet = _read_json_file(job_store.root / job_id / "role_pickup_packet.json")
            if pickup_packet is not None:
                role_payload["latest_retrieval"] = {
                    "job_id": job_id,
                    "relevant_events": [
                        _normalize_relevant_event(event)
                        for event in pickup_packet.get("relevant_events", [])
                        if isinstance(event, dict)
                    ],
                }
        roles.append(role_payload)

    return {"project_key": project_key, "roles": roles}


def build_memory_events(
    project_root: Path | None,
    project_key: str,
    role: str,
    *,
    query: str = "",
    limit: int = 50,
    include_execution: bool = False,
) -> dict[str, object]:
    if project_root is None:
        return {"project_key": project_key, "role": role, "events": []}

    role_store = RoleMemoryStore(project_root)
    if not role_store.role_root(role).is_dir():
        return {"project_key": project_key, "role": role, "events": []}
    return {
        "project_key": project_key,
        "role": role,
        "events": role_store.list_events(role, query=query, limit=limit, include_execution=include_execution),
    }


def build_memory_event_detail(project_root: Path | None, event_id: str) -> dict[str, object] | None:
    if project_root is None:
        return None

    role_store = RoleMemoryStore(project_root)
    event = role_store.find_event(event_id)
    if event is None:
        return None
    supersede_info = role_store.event_supersede_info(event_id) or {
        "supersedes": "",
        "superseded_by": [],
        "is_superseded": False,
    }
    return {
        "id": event_id,
        "role": str(event.get("role_key", "")),
        "horizon": str(event.get("horizon", "")),
        "timestamp": str(event.get("timestamp", "")),
        "source": str(event.get("source", "")),
        "text": str(event.get("text", "")),
        "action": str(event.get("action", "")),
        "supersedes": str(supersede_info.get("supersedes", "")),
        "superseded_by": list(supersede_info.get("superseded_by", [])),
        "is_superseded": bool(supersede_info.get("is_superseded", False)),
        "cited_by_jobs": build_memory_event_citations(project_root, event_id),
    }


def render_frontend_assets_diagnostic(workspace: Path, error: FrontendAssetsNotFound) -> str:
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>GoodTeam React frontend unavailable</title>
  <style>
    body {{ margin: 0; padding: 32px; font: 15px/1.5 ui-monospace, SFMono-Regular, Menlo, monospace; background: #f7f7f7; color: #17211d; }}
    main {{ max-width: 920px; margin: 0 auto; background: white; border: 2px solid #e5e5e5; border-radius: 16px; padding: 24px; }}
    h1 {{ font: 800 24px/1.2 system-ui, sans-serif; }}
    code, pre {{ white-space: pre-wrap; overflow-wrap: anywhere; }}
    pre {{ background: #f1f1f1; border-radius: 10px; padding: 16px; }}
  </style>
</head>
<body>
  <main>
    <h1>GoodTeam React frontend is unavailable</h1>
    <p>The server is using this data workspace:</p>
    <pre>{escape(str(workspace.expanduser().resolve()))}</pre>
    <p>Application assets are resolved independently from the data workspace. The legacy dashboard was not loaded.</p>
    <pre>{escape(str(error))}</pre>
  </main>
</body>
</html>"""


def _dashboard_query(workspace: Path, path: str, query: dict[str, list[str]]):
    def param(name, default=""):
        return query.get(name, [default])[0]

    def integer(name, default):
        try:
            return int(param(name, default))
        except ValueError:
            return default

    project_key = param("project")

    def project_root():
        config = _project_config_for_key(workspace, project_key)
        return resolve_project_runtime_root(dict(load_project_target(config).get("repos", {})))

    if path == "/api/goal-history":
        return 200, build_goal_history(workspace, project_key, limit=_goal_page_limit(query, default=20),
                                       before=param("before"))
    if path == "/api/state":
        options = {"goal_limit": _goal_page_limit(query)} if "goal_limit" in query else {}
        return 200, build_project_work_state(workspace, project_key, **options)
    if path == "/api/server-actions/audit":
        try:
            root = project_root() if project_key else None
        except Exception:
            root = None
        return 200, build_server_action_audit_log(root, limit=_server_action_audit_limit(param("limit", "25")))
    if path == "/api/fs/list":
        return 200, list_directory_for_picker(param("path"))
    if path == "/api/memory":
        if not project_key:
            return 200, {"project_key": "", "roles": []}
        return 200, build_memory_overview(project_root(), project_key)
    if path == "/api/memory/events":
        role = param("role").strip()
        if not project_key or not role:
            raise ValueError("project and role are required.")
        return 200, build_memory_events(project_root(), project_key, role, query=param("q").strip(),
                                        limit=integer("limit", 50), include_execution=param("include_execution") == "true")
    if path == "/api/memory/event":
        event_id = param("id").strip()
        if not project_key or not event_id:
            raise ValueError("project and id are required.")
        detail = build_memory_event_detail(project_root(), event_id)
        if detail is None:
            raise ProjectApiError("memory_event_not_found", f"Memory event not found: {event_id}", 404,
                                  details={"event_id": event_id}, recovery=["return_to_project_knowledge"])
        return 200, detail
    if path == "/api/agents":
        provider = param("provider").strip()
        return 200, {"agents": discover_installed_agents(provider) if provider else discover_installed_agents()}
    return None


def serve(
    workspace: Path,
    host: str = "127.0.0.1",
    port: int = 8788,
    frontend_dist: Path | None = None,
    ready_file: Path | None = None,
    ready_token: str = "",
    heartbeat_callback: Callable[[], None] | None = None,
    *,
    codex_review_admission: "CodexReviewAdmission | None" = None,
    codex_correction_admission=None,
) -> None:
    from goodteam_os.skills.codex_runtime import review_worker_kwargs
    from goodteam_os.execution.correction_native import correction_worker_kwargs

    runtime_kwargs = review_worker_kwargs(codex_review_admission)
    correction_kwargs = correction_worker_kwargs(codex_correction_admission)
    if frontend_dist is not None:
        dist_dir = resolve_frontend_dist(environ={"GOODTEAM_FRONTEND_DIST": str(frontend_dist)})
        frontend_error: FrontendAssetsNotFound | None = None
    else:
        try:
            dist_dir = resolve_frontend_dist()
            frontend_error = None
        except FrontendAssetsNotFound as exc:
            dist_dir = None
            frontend_error = exc

    class DashboardHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            if _local_workspace_path(parsed.path):
                try:
                    _check_local_settings_request(self, parsed.path, read=True)
                except ProjectApiError as exc:
                    self._send_api_error(exc)
                    return
            if _send_chat_attachment(self, workspace, parsed.path):
                return
            query = parse_qs(parsed.query)
            if maybe_send_favicon_response(self, parsed.path):
                return
            if parsed.path in {"/", "/index.html"} and frontend_error is not None:
                self._send_html(503, render_frontend_assets_diagnostic(workspace, frontend_error))
                return
            response = handle_execution_get(parsed.path, query)
            if response is None:
                try:
                    response = handle_project_api_get(workspace, parsed.path, **runtime_kwargs)
                    if response is None:
                        response = _dashboard_query(workspace, parsed.path, query)
                except Exception as exc:
                    self._send_api_error(exc)
                    return
            if response is not None:
                self._send_json(*response)
                return
            if not parsed.path.startswith("/api/") and dist_dir is not None:
                rel_path = parsed.path.lstrip("/")
                if not rel_path or rel_path == "index.html":
                    filepath = dist_dir / "index.html"
                else:
                    filepath = (dist_dir / rel_path).resolve()
                if not filepath.is_file() and is_product_spa_path(parsed.path):
                    filepath = dist_dir / "index.html"
                
                if filepath.is_file() and filepath.is_relative_to(dist_dir):
                    try:
                        import mimetypes
                        content_type, _ = mimetypes.guess_type(str(filepath))
                        if not content_type:
                            if filepath.suffix == ".css":
                                content_type = "text/css"
                            elif filepath.suffix == ".js":
                                content_type = "application/javascript"
                            else:
                                content_type = "application/octet-stream"
                        body = filepath.read_bytes()
                        self.send_response(200)
                        self.send_header("Content-Type", content_type)
                        self.send_header("Content-Length", str(len(body)))
                        _send_cors_headers(self, host=host, port=port)
                        self.end_headers()
                        self.wfile.write(body)
                        return
                    except Exception:
                        pass

            self.send_error(404)

        def do_POST(self) -> None:
            project_path = urlparse(self.path).path
            try:
                _check_local_settings_request(self, project_path)
            except ProjectApiError as exc:
                self._send_api_error(exc)
                return
            is_project_path = _is_project_api_post_path(project_path)
            is_skill_path = _is_skill_api_post_path(project_path)
            normalized_path = project_path
            if normalized_path.startswith("/api/"):
                normalized_path = normalized_path.removeprefix("/api")
            if not is_project_path and not is_skill_path and normalized_path not in {
                "/fs/choose", "/fs/mkdir", "/git-init",
            }:
                self.send_error(404)
                return
            if not _request_origin_is_same_origin(
                origin=str(self.headers.get("Origin", "")),
                host=str(self.headers.get("Host", "")),
            ):
                self._send_api_error(
                    ProjectApiError(
                        "same_origin_required",
                        "Cross-origin POST requests are not allowed.",
                        403,
                        recovery=["retry_from_goodteam_origin"],
                    )
                )
                return
            if is_skill_path:
                try:
                    client = ipaddress.ip_address(str(self.client_address[0]))
                except ValueError:
                    client = None
                if (
                    client is None
                    or not client.is_loopback
                    or not _request_host_is_loopback(str(self.headers.get("Host", "")))
                ):
                    self._send_api_error(
                        ProjectApiError(
                            "local_skill_import_requires_loopback",
                            "Local Skill import is available only from a loopback GoodTeam client.",
                            403,
                            recovery=["use_git_skill_source", "retry_from_local_goodteam"],
                        )
                    )
                    return
            if normalized_path == "/fs/choose" and not _native_picker_request_targets_local_server(
                request_host=str(self.headers.get("Host", "")),
                port=port,
            ):
                self._send_api_error(
                    ProjectApiError(
                        "same_origin_required",
                        "Native picker requires the local GoodTeam origin.",
                        403,
                        recovery=["retry_from_goodteam_origin"],
                    )
                )
                return
            if normalized_path == "/fs/choose" and not _native_picker_origin_is_trusted(
                origin=str(self.headers.get("Origin", "")),
                request_host=str(self.headers.get("Host", "")),
                port=port,
            ):
                self._send_api_error(
                    ProjectApiError(
                        "same_origin_required",
                        "Native picker requires the local GoodTeam origin.",
                        403,
                        recovery=["retry_from_goodteam_origin"],
                    )
                )
                return
            try:
                raw_body = read_request_body(self)
                if is_project_path or is_skill_path:
                    request = _parse_project_api_request(raw_body)
                    from goodteam_os.worker_permissions import modifies_worker_permissions

                    local_worker_permissions = (bool(re.fullmatch(r"/api/projects/[^/]+/team/commands", project_path))
                                                and modifies_worker_permissions(request.get("commands")))
                    if local_worker_permissions:
                        _check_local_settings_request(self, project_path, worker_permissions=True)
                    project_response = (
                        handle_project_api_post(workspace, project_path, request, **runtime_kwargs, **correction_kwargs,
                                                **({"local_worker_permissions_authorized": True} if local_worker_permissions else {}))
                        if is_project_path
                        else handle_skill_api_post(workspace, project_path, request)
                    )
                    assert project_response is not None
                    status, result = project_response
                    self._send_json(status, result)
                    return
                request = json.loads(raw_body.decode("utf-8") or "{}")
                if normalized_path == "/fs/choose":
                    mode = str(request.get("mode", "")).strip().lower()
                    if mode not in {"file", "directory"}:
                        raise ValueError("mode must be file or directory")
                    result = choose_native_path(
                        mode,
                        str(request.get("initial_path", "")),
                        host=host,
                    )
                    self._send_json(500 if result.get("status") == "error" else 200, result)
                    return
                if normalized_path == "/fs/mkdir":
                    result = create_subdirectory(
                        parent_value=request.get("parent", ""),
                        name_value=request.get("name", ""),
                    )
                elif normalized_path == "/git-init":
                    result = initialize_project_git_for_request(workspace, request)
                self._send_json(200, result)
            except Exception as exc:
                self._send_api_error(exc)

        def do_OPTIONS(self) -> None:
            self.send_response(204)
            _send_cors_headers(self, host=host, port=port)
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")
            self.end_headers()

        def _send_json(self, status: int, payload: dict[str, object]) -> None:
            body = json.dumps(payload, indent=2).encode("utf-8")
            try:
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                if _local_workspace_path(urlparse(self.path).path):
                    self.send_header("Cache-Control", "no-store")
                _send_cors_headers(self, host=host, port=port)
                self.end_headers()
                self.wfile.write(body)
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                self.close_connection = True

        def _send_api_error(self, error: Exception) -> None:
            status, payload = _project_api_error_response(error)
            self._send_json(status, payload)

        def _send_html(self, status: int, payload: str) -> None:
            body = payload.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            _send_cors_headers(self, host=host, port=port)
            self.end_headers()
            self.wfile.write(body)
            self.wfile.flush()

        def log_message(self, format: str, *args: object) -> None:
            return

    server = ThreadingHTTPServer((host, port), DashboardHandler)
    if heartbeat_callback is not None:
        parent_service_actions = getattr(server, "service_actions", None)

        def heartbeat_service_actions() -> None:
            heartbeat_callback()
            if parent_service_actions is not None:
                parent_service_actions()

        server.service_actions = heartbeat_service_actions
    goal_service_stop = None
    previous_signals = {}
    stopping = False

    def request_server_stop(_signum, _frame):
        nonlocal stopping
        if stopping:
            return
        stopping = True
        raise SystemExit(0)

    try:
        # The CLI/supervisor web process runs serve on its main thread. A TERM
        # must unwind through finally rather than kill a claimed Goal tick.
        if threading.current_thread() is threading.main_thread():
            for signum in (signal.SIGTERM, signal.SIGINT):
                previous_signals[signum] = signal.getsignal(signum)
                signal.signal(signum, request_server_stop)
        # Start only after binding succeeds. Persisted explicit Goal authorization
        # is the sole source of continuation; GET handlers remain projections.
        from goodteam_os.goal_continuation import start_goal_service

        from goodteam_os.project_batch_process import preserve_web_batches

        with preserve_web_batches(workspace):
            goal_service_stop = start_goal_service(workspace)
            if heartbeat_callback is not None:
                heartbeat_callback()
            if ready_file is not None:
                ready_file.write_text(ready_token, encoding="utf-8")
            server.serve_forever()
    finally:
        stopping = True
        if goal_service_stop is not None:
            goal_service_stop.set()
        if ready_file is not None:
            ready_file.unlink(missing_ok=True)
        try:
            close_server = getattr(server, "server_close", None)
            if close_server is not None:
                close_server()
            if goal_service_stop is not None:
                goal_service_stop.join()
        finally:
            for signum, previous in previous_signals.items():
                signal.signal(signum, previous)
