"""[INPUT]: 本地 Worker 作业、隔离工作区、运行配置和任务锁。
[OUTPUT]: WorkerJobStore、CLI 与会话执行入口，校验 Git 或只读目录工作区。
[POS]: 保存作业引用，调用原生运行器并记录结果。
[PROTOCOL]: Update this header on change, then check AGENTS.md
"""
import fcntl
import json
import os
import pty
import re
import select
import subprocess
import tempfile
import threading
import time
import tomllib
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from shutil import copy2, which
from typing import Any, TYPE_CHECKING
from uuid import uuid4

from goodteam_os import codebuddy_worker
from goodteam_os.skills.pi_methods import (
    METHOD_MODES, ORDINARY_METHODS, ORDINARY_PI_METHODS, READONLY_CODEX_METHODS, RoleMethodInput,
)
from goodteam_os.web_search import search_policy
from goodteam_os.database import provider_environment
from goodteam_os.skills.worker_creation_lock import serialized_worker_creation
from goodteam_os.memory import RoleMemoryStore, default_embedder, runtime_role_memory_store
from goodteam_os.memory_handoff import MemoryHandoffStore, PreparedMemoryRecord, digest as memory_digest
from goodteam_os.roles import role_definition, stable_role_prompt
from goodteam_os.pi_rpc import PiRpcError
from goodteam_os.worker_capabilities import BACKEND_REASONING_DEPTHS, REASONING_DEPTHS
from goodteam_os.providers import (
    ProviderStore, ProviderError, PROVIDER_KEY_ENV, codex_connection_arguments,
)
from goodteam_os.provider_usage import record_codex_usage
from goodteam_os.native_worker_events import NativeWorkerAborted
from goodteam_os.session_runtimes import (
    SESSION_BACKENDS,
    PiSessionRuntime,
    capabilities_dict,
    pi_backend_doctor,
    pi_runtime_config,
)

if TYPE_CHECKING:
    from goodteam_os.execution.task_snapshot import TaskExecutionSnapshot
    from goodteam_os.execution.task_snapshot_store import TaskSnapshotStore


MEMORY_WRITEBACK_PROMPT = """## Memory Write-Back Sections
End your final response with these markdown sections when you have concise, non-secret takeaways to preserve. Omit a section only when it has no useful bullets.
Do not copy the parenthetical guidance text itself into your final answer.

## Learned
(one short bullet per reusable fact or lesson — omit this section if none)

## Caveats
(one short bullet per risk, gotcha, flaky command, environment constraint, or future-worker warning — omit this section if none)

## Decisions
(one short bullet per durable decision or changed contract — omit this section if none)

## Open Questions
(one short bullet per unresolved question or follow-up decision needed next — omit this section if none)

Keep each bullet short, factual, and free of secrets."""


DEFAULT_CODEX_PATH = os.getenv("GOODTEAM_CODEX_PATH", "/opt/homebrew/bin/codex")
DEFAULT_CODEX_MODEL = os.getenv("GOODTEAM_CODEX_MODEL", "gpt-5.6-sol")
CODEX_AUTH_ENV_NAMES = ("OPENAI_API_KEY", "CODEX_API_KEY", "CODEX_ACCESS_TOKEN")
DEFAULT_CLAUDE_PATH = os.getenv("GOODTEAM_CLAUDE_PATH", "claude")
DEFAULT_CLAUDE_MODEL = "claude-sonnet-4-6"
CLAUDE_AUTH_ENV_NAMES = ("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN")
DEFAULT_CODEBUDDY_PATH = os.getenv("GOODTEAM_CODEBUDDY_PATH", "codebuddy")
DEFAULT_GEMINI_PATH = os.getenv("GOODTEAM_GEMINI_PATH", "gemini")
DEFAULT_GEMINI_MODEL = "auto"
DEFAULT_AGY_PATH = os.getenv("GOODTEAM_AGY_PATH", "agy")
DEFAULT_AGY_MODEL = os.getenv("GOODTEAM_AGY_MODEL", "auto")
AGY_AUTH_ENV_NAMES = ()
DEFAULT_OPENCODE_PATH = os.getenv("GOODTEAM_OPENCODE_PATH", "opencode")
DEFAULT_OPENCODE_MODEL = os.getenv("GOODTEAM_OPENCODE_MODEL", "auto")
OPENCODE_AUTH_ENV_NAMES = ()
GEMINI_AUTH_ENV_NAMES = (
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "GOOGLE_APPLICATION_CREDENTIALS",
    "CLOUDSDK_AUTH_CREDENTIAL_FILE_OVERRIDE",
)
CODEX_ISOLATED_HOME_ALLOWED_ENTRIES = (
    "auth.json",
    "config.toml",
    "version.json",
)
BUILTIN_WORKER_MODES = ("fake", "noop", "human")
WORKER_HEARTBEAT_INTERVAL_SECONDS = 10
WORKER_STALE_AFTER_SECONDS = 120
WORKER_MAX_ATTEMPTS = 3
# Whole ordinary input, in UTF-8 bytes; protected inputs retain their own limits.
MAX_ORDINARY_PROMPT_BYTES = 192 * 1024
WORKER_RETRY_BACKOFF_SECONDS = (2, 8, 30)
CLI_WORKER_TIMEOUT_SECONDS = 1800
CLI_WORKER_MAX_TIMEOUT_SECONDS = 3600
PI_OVERALL_TIMEOUT_SECONDS = 1800
WORKER_JOB_IDENTITY_FIELDS = (
    "profile_id",
    "approval",
    "gate",
    "phase",
    "artifact_key",
    "artifact_path",
    "artifact_version",
    "dispatch_group_id",
    "attempt",
    "idempotency_key",
    "original_failed_job_id",
    "retry_attempt",
    "retry_of_idempotency_key",
)
MEMORY_WRITEBACK_SECTION_HORIZONS = {
    "decisions": "long-term",
    "learned": "mid-term",
    "caveats": "mid-term",
    "open questions": "short-term",
}
MEMORY_WRITEBACK_MAX_ITEMS_PER_SECTION = 10

_MEMORY_WRITEBACK_SECTION_RE = re.compile(r"^\s{0,3}#{2,3}\s+(.+?)\s*$")
_MARKDOWN_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s+")
_MEMORY_WRITEBACK_BULLET_RE = re.compile(r"^\s*[-*•]\s+(.+?)\s*$")
_sleep = time.sleep


def _is_host_cli_timeout(summary: str, exit_code: int | None) -> bool:
    return exit_code is None and re.fullmatch(r".+ timed out after \d+(?:\.\d+)? seconds\.", summary) is not None


def classify_worker_failure(summary: str, exit_code: int | None, stderr: str = "") -> str:
    # A host deadline is authoritative; a CLI transcript can mention auth or
    # network errors from unrelated tools, source files, or successful checks.
    if _is_host_cli_timeout(summary, exit_code):
        return "timeout"
    del exit_code  # phase-1 classifier is text-pattern based.
    # Codex stderr includes source excerpts and tool output. Its terminal
    # ERROR describes the failed invocation; earlier text is not its cause.
    terminal_errors = re.findall(r"(?im)^[ \t]*ERROR:[ \t]*(?!Reconnecting\b)(\S.*)$", stderr)
    text = (terminal_errors[-1] if terminal_errors else f"{summary}\n{stderr}").lower()
    if re.search(r"\b(?:401|403)\b", text) or any(
        token in text
        for token in (
            "invalid api key",
            "invalid_api_key",
            "unauthorized",
            "forbidden",
            "refresh token",
            "token_expired",
            "authentication",
        )
    ):
        return "auth"
    if re.search(r"\b429\b", text) or any(token in text for token in ("rate limit", "too many requests")):
        return "rate_limit"
    if re.search(r"\b50[234]\b", text) or any(
        token in text
        for token in (
            "5xx",
            "econn",
            "network",
            "registry",
            "npmmirror",
            "timed out connecting",
        )
    ):
        return "network"
    if any(token in text for token in ("timed out", "timeout")):
        return "timeout"
    if "stream disconnected" in text:
        return "stream_disconnect"
    if any(token in text for token in ("better-sqlite3", "abi", "module not found", "cannot find module")):
        return "scaffold"
    return "unknown"


def is_transient(failure_class: str) -> bool:
    return failure_class in {"auth", "rate_limit", "network", "timeout", "stream_disconnect"}


def _worker_attempt_limit(job: dict[str, Any]) -> int:
    raw_limit = os.environ.get("GOODTEAM_WORKER_MAX_ATTEMPTS", str(WORKER_MAX_ATTEMPTS))
    if raw_limit not in {str(value) for value in range(1, WORKER_MAX_ATTEMPTS + 1)}:
        raise ValueError(f"GOODTEAM_WORKER_MAX_ATTEMPTS must be between 1 and {WORKER_MAX_ATTEMPTS}.")
    captured = job.get("max_attempts", WORKER_MAX_ATTEMPTS)
    if type(captured) is not int or not 1 <= captured <= WORKER_MAX_ATTEMPTS:
        raise ValueError("Worker max_attempts is invalid.")
    return min(int(raw_limit), captured)


def _cli_worker_timeout_seconds(value: object) -> int:
    if type(value) is not int or not 1 <= value <= CLI_WORKER_MAX_TIMEOUT_SECONDS:
        raise ValueError("CLI Worker timeout must be an integer between 1 and 3600 seconds.")
    return value


def _configured_cli_worker_timeout_seconds() -> int:
    raw = os.environ.get("GOODTEAM_CLI_WORKER_TIMEOUT_SECONDS", str(CLI_WORKER_TIMEOUT_SECONDS))
    try:
        value = int(raw)
    except ValueError:
        raise ValueError("GOODTEAM_CLI_WORKER_TIMEOUT_SECONDS must be an integer between 1 and 3600.") from None
    return _cli_worker_timeout_seconds(value)


def _worker_safe_sandbox_context(context: dict[str, Any]) -> dict[str, Any]:
    claimed_paths = context.get("claimed_paths", [])
    if not isinstance(claimed_paths, list):
        claimed_paths = []
    safe = {
        "available": bool(context.get("available")),
        "schema_version": str(context.get("schema_version", "")),
        "execution_id": str(context.get("execution_id", "")),
        "sandbox_id": str(context.get("sandbox_id", "")),
        "workspace_path": str(context.get("workspace_path", "")),
        "worktree_path": str(context.get("worktree_path", "")),
        "mode": str(context.get("mode", "")),
        "branch_name": str(context.get("branch_name", "")),
        "claimed_paths": [str(path) for path in claimed_paths],
    }
    if context.get("worker_setup"):
        safe["worker_setup"] = context["worker_setup"]
    if context.get("project_environment"):
        safe["project_environment"] = context["project_environment"]
    return safe


def _worker_sandbox_context_prompt(job: dict[str, Any]) -> str:
    context = job.get("sandbox_context")
    if not isinstance(context, dict):
        return "No sandbox context provided."
    visible = {key: value for key, value in context.items() if key != "worker_setup"}
    if "project_environment" in visible:
        visible["project_environment"] = {key: value for key, value in visible["project_environment"].items() if key != "setup"}
    return json.dumps(visible, indent=2, sort_keys=True)


def parse_result_sections(text: str) -> list[tuple[str, str]]:
    return [(horizon, item) for horizon, item, _ in parse_categorized_result_sections(text)]


def parse_categorized_result_sections(text: str) -> list[tuple[str, str, str]]:
    parsed: list[tuple[str, str, str]] = []
    lines = text.splitlines()
    index = 0
    while index < len(lines):
        match = _MEMORY_WRITEBACK_SECTION_RE.match(lines[index])
        if match is None:
            index += 1
            continue
        section_name = _normalize_memory_section_name(match.group(1))
        horizon = MEMORY_WRITEBACK_SECTION_HORIZONS.get(section_name)
        index += 1
        if horizon is None:
            continue
        section_lines: list[str] = []
        while index < len(lines) and _MARKDOWN_HEADING_RE.match(lines[index]) is None:
            section_lines.append(lines[index])
            index += 1
        parsed.extend(
            (horizon, item, section_name.replace(" ", "_"))
            for item in _parse_memory_section_items(section_lines)[:MEMORY_WRITEBACK_MAX_ITEMS_PER_SECTION]
        )
    return parsed


def _normalize_memory_section_name(value: str) -> str:
    name = value.strip()
    if name.endswith(":"):
        name = name[:-1]
    return " ".join(name.lower().split())


def _parse_memory_section_items(lines: list[str]) -> list[str]:
    bullets = []
    for line in lines:
        match = _MEMORY_WRITEBACK_BULLET_RE.match(line)
        if match is None:
            continue
        item = match.group(1).strip()
        if item:
            bullets.append(item)
    if bullets:
        return bullets

    paragraph = []
    for line in lines:
        stripped = line.strip()
        if not stripped:
            if paragraph:
                break
            continue
        if stripped in {"-", "*", "•"}:
            continue
        paragraph.append(stripped)
    return [" ".join(paragraph)] if paragraph else []


def _role_prompt_for_job(role: str) -> tuple[dict[str, str], str]:
    try:
        role_config = role_definition(role)
        return role_config, stable_role_prompt(role)
    except ValueError:
        role_config = {
            "name": role,
            "key": role,
            "artifact": "result",
            "description": "Ad-hoc dispatch role.",
            "next_action": "Complete the assigned dispatch task.",
        }
        prompt = "\n".join(
            [
                f"# Role Prompt: {role}",
                "",
                f"You are the {role} dispatch role. Execute the assigned task inside the configured project root.",
                "",
                "## Role Boundary",
                "",
                f"- Key: `{role}`",
                "- Default artifact: `result`",
                "- Responsibility: Ad-hoc dispatch work.",
                "- Next action rule: Complete the assigned dispatch task.",
                "",
                "Concrete task instructions belong in task.md. Project evidence belongs in context.md.",
            ]
        )
        return role_config, f"{prompt}\n"


@dataclass(frozen=True)
class CliBackendSpec:
    """One agentic coding CLI worker backend. Register a spec in CLI_BACKENDS to
    add a new CLI (e.g. an antigravity/gemini CLI) without touching dispatch."""

    name: str
    which_name: str
    # default_path is a callable so it re-reads the (env-overridable, test-monkeypatchable)
    # module global on each run instead of freezing the value at import time.
    default_path: Callable[[], str]
    model_default: str
    models: tuple[str, ...]
    auth_env: tuple[str, ...]
    capture: str  # "output_file" | "stdout"
    label: str
    build_command: Callable[[str, str, Path, Path], list[str]]
    summarize: Callable[[int, str], str]
    not_available_message: str
    prompt_via: str = "stdin"
    isolated_home: bool = False
    # Some CLIs (e.g. agy's bubbletea TUI) require a controlling terminal and hang
    # on a plain pipe. needs_pty routes them through a real PTY in _run_cli_worker.
    needs_pty: bool = False
    result_from_stdout: Callable[[str], str] | None = None


@dataclass(frozen=True)
class WorkerRuntimeContext:
    runtime_cwd: Path
    workspace_context_available: bool
    workspace_cwd_fallback: bool
    workspace_cwd_fallback_reason: str
    runtime_workspace_mode: str
    runtime_workspace_status: str
    root_identity: dict[str, int] | None = None
    git_common: Path | None = None


def _codex_build_command(binary: str, model: str, project_root: Path, result_path: Path) -> list[str]:
    return [
        binary,
        "exec",
        "--json",
        "--model",
        model,
        "--skip-git-repo-check",
        "--cd",
        str(project_root),
        "--sandbox", "workspace-write",
        "-c", 'approval_policy="never"',
        "--output-last-message",
        str(result_path),
        "-",
    ]


def _query_codex_models(command_path: str) -> dict[str, dict[str, Any]] | None:
    try:
        completed = subprocess.run(
            [command_path, "debug", "models"],
            env=provider_environment(),
            check=False,
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if completed.returncode != 0:
        return None
    try:
        payload = json.loads(completed.stdout)
    except json.JSONDecodeError:
        return None

    models = payload.get("models") if isinstance(payload, dict) else None
    if not isinstance(models, list):
        return None

    catalog: dict[str, dict[str, Any]] = {}
    for model in models:
        if not isinstance(model, dict) or model.get("visibility") != "list":
            continue
        slug = model.get("slug")
        if not isinstance(slug, str) or not slug.strip():
            continue
        levels = model.get("supported_reasoning_levels")
        capabilities: dict[str, Any] = {}
        if isinstance(levels, list):
            capabilities["reasoning_depths"] = list(dict.fromkeys(
                level["effort"] for level in levels
                if isinstance(level, dict) and isinstance(level.get("effort"), str)
                and level["effort"] in REASONING_DEPTHS and level["effort"] != "default"
            ))
        default = model.get("default_reasoning_level")
        if isinstance(default, str) and default in capabilities.get("reasoning_depths", []):
            capabilities["reasoning_default"] = default
        catalog[slug.strip()] = capabilities
    return catalog or None


def _query_agy_models(command_path: str) -> tuple[str, ...] | None:
    try:
        completed = subprocess.run(
            [command_path, "models"],
            env=provider_environment(),
            check=False,
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if completed.returncode != 0:
        return None

    output = completed.stdout.strip()
    if not output:
        return None

    try:
        payload = json.loads(output)
    except json.JSONDecodeError:
        models = [line.strip() for line in output.splitlines() if line.strip()]
        return tuple(dict.fromkeys(models)) or None

    candidates = payload.get("models") if isinstance(payload, dict) else payload
    if not isinstance(candidates, list):
        return None

    models: list[str] = []
    for item in candidates:
        if isinstance(item, str) and item.strip():
            models.append(item.strip())
            continue
        if not isinstance(item, dict):
            continue
        for key in ("slug", "name", "label", "id"):
            value = item.get(key)
            if isinstance(value, str) and value.strip():
                models.append(value.strip())
                break
    return tuple(dict.fromkeys(models)) or None


def _query_opencode_models(command_path: str) -> tuple[str, ...] | None:
    try:
        completed = subprocess.run(
            [command_path, "models", "--refresh"],
            env=provider_environment(),
            check=False,
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if completed.returncode != 0:
        return None

    models = [line.strip() for line in completed.stdout.splitlines() if "/" in line and line.strip()]
    return tuple(dict.fromkeys(models)) or None


def _claude_build_command(binary: str, model: str, project_root: Path, result_path: Path) -> list[str]:
    return [binary, "-p", "--model", model, "--dangerously-skip-permissions"]


def _gemini_build_command(binary: str, model: str, project_root: Path, result_path: Path) -> list[str]:
    return [binary, "-p", "--approval-mode", "yolo", "--model", model]


def _agy_build_command(binary: str, model: str, project_root: Path, result_path: Path) -> list[str]:
    # agy (Antigravity) CLI: `-p`/`--print` runs one prompt non-interactively,
    # `--dangerously-skip-permissions` auto-approves tool use (its YOLO), and
    # `--print-timeout` bounds the run. prompt_via="arg" inserts the prompt
    # right after `-p`.
    command = [binary, "-p", "--dangerously-skip-permissions", "--print-timeout", "30m"]
    model = model.strip()
    if model and model.lower() != "auto":
        command.extend(["--model", model])
    return command


def _opencode_build_command(binary: str, model: str, project_root: Path, result_path: Path) -> list[str]:
    command = [
        binary,
        "run",
        "--dir",
        str(project_root),
        "--dangerously-skip-permissions",
    ]
    model = model.strip()
    if model and model.lower() != "auto":
        command.extend(["-m", model])
    return command


def _command_with_prompt(command: list[str], prompt: str, *, prompt_via: str) -> list[str]:
    if prompt_via == "stdin":
        return list(command)
    if prompt_via == "positional_arg":
        return [*command, prompt]
    if prompt_via != "arg":
        raise ValueError(f"Unsupported prompt_via value: {prompt_via}")
    updated = list(command)
    try:
        prompt_index = updated.index("-p")
    except ValueError:
        try:
            prompt_index = updated.index("--prompt")
        except ValueError as exc:
            raise ValueError("prompt_via='arg' requires -p or --prompt in command.") from exc
    updated.insert(prompt_index + 1, prompt)
    return updated


def _command_with_reasoning_depth(
    command: list[str],
    *,
    adapter: str,
    reasoning_depth: str,
) -> list[str]:
    depth = str(reasoning_depth or "default").strip().lower()
    if (depth == "default" or depth not in REASONING_DEPTHS
            or adapter == "codebuddy" and depth not in codebuddy_worker.REASONING_EFFORTS):
        return list(command)
    normalized_adapter = {
        "anthropic": "claude",
        "antigravity": "agy",
    }.get(adapter, adapter)
    arguments = {
        "codex": ["--config", f'model_reasoning_effort="{depth}"'],
        "codebuddy": ["--effort", depth],
        "claude": ["--effort", depth],
        "agy": ["--effort", depth],
        "opencode": ["--variant", depth],
    }.get(normalized_adapter)
    if arguments is None:
        return list(command)
    updated = list(command)
    if normalized_adapter == "codex" and "-" in updated:
        prompt_index = updated.index("-")
        return [*updated[:prompt_index], *arguments, *updated[prompt_index:]]
    return [*updated, *arguments]


def _command_with_execution_policy(
    command: list[str],
    *,
    adapter: str,
    execution_policy: str,
) -> list[str]:
    if execution_policy != "read_only":
        return list(command)
    normalized_adapter = {
        "anthropic": "claude",
        "antigravity": "agy",
    }.get(adapter, adapter)
    updated = [
        value for value in command
        if value not in {"--dangerously-bypass-approvals-and-sandbox", "--dangerously-skip-permissions"}
    ]
    if normalized_adapter == "codex":
        if "--sandbox" in updated:
            index = updated.index("--sandbox")
            del updated[index:index + 2]
        arguments = ["--sandbox", "read-only", "--ignore-user-config", "--ignore-rules", "--ephemeral"]
        if "-" in updated:
            prompt_index = updated.index("-")
            return [*updated[:prompt_index], *arguments, *updated[prompt_index:]]
        return [*updated, *arguments]
    if normalized_adapter == "claude":
        return [*updated, "--safe-mode", "--tools", ""]
    if normalized_adapter == "agy":
        return [*updated, "--mode", "plan", "--sandbox", "--disable-slash-commands"]
    if normalized_adapter == "gemini":
        try:
            approval_index = updated.index("--approval-mode")
            updated[approval_index + 1] = "plan"
        except (ValueError, IndexError):
            updated.extend(["--approval-mode", "plan"])
        return updated
    raise ValueError(f"Adapter does not support enforced read-only execution: {adapter}")


_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07]*\x07")


def _strip_terminal_control(text: str) -> str:
    """Remove ANSI escape sequences and stray carriage returns from PTY output."""
    cleaned = _ANSI_ESCAPE_RE.sub("", text)
    return cleaned.replace("\r", "")


def _run_command_in_pty(
    command: list[str],
    *,
    cwd: Path | str | None,
    env: dict[str, str] | None,
    process_input: str | None,
    timeout_seconds: float,
) -> tuple[int, str, str]:
    """Run ``command`` attached to a real PTY so TUIs that require a controlling
    terminal (e.g. agy's bubbletea loop) don't hang on a plain pipe.

    Returns ``(returncode, stdout, stderr)``. With a single PTY the child's stdout
    and stderr are merged onto one stream, so the returned stderr is always "".
    The accumulated output has ANSI escape codes stripped. On timeout the owned
    process group is stopped before ``subprocess.TimeoutExpired`` is raised, so
    callers can reuse their existing timeout handling.
    """
    master_fd, slave_fd = pty.openpty()
    proc = subprocess.Popen(
        command,
        cwd=cwd,
        env=env,
        stdin=(subprocess.PIPE if process_input is not None else slave_fd),
        stdout=slave_fd,
        stderr=slave_fd,
        text=False,
        close_fds=True,
        start_new_session=True,
    )
    os.close(slave_fd)
    if process_input is not None and proc.stdin is not None:
        try:
            proc.stdin.write(process_input.encode("utf-8"))
            proc.stdin.close()
        except (BrokenPipeError, OSError):
            pass
    chunks: list[bytes] = []
    deadline = time.time() + timeout_seconds
    try:
        while True:
            remaining = deadline - time.time()
            if remaining <= 0:
                output = _strip_terminal_control(b"".join(chunks).decode("utf-8", errors="replace"))
                raise subprocess.TimeoutExpired(command, timeout_seconds, output=output)
            ready, _, _ = select.select([master_fd], [], [], min(remaining, 1.0))
            if not ready:
                continue
            try:
                data = os.read(master_fd, 65536)
            except OSError:
                # EIO is raised on the master fd when the child has exited.
                break
            if not data:
                break
            chunks.append(data)
        returncode = proc.wait(timeout=max(deadline - time.time(), 0))
    except subprocess.TimeoutExpired as exc:
        from goodteam_os.skills.review_process import _terminate

        _terminate(proc)
        output = _strip_terminal_control(b"".join(chunks).decode("utf-8", errors="replace"))
        raise subprocess.TimeoutExpired(command, timeout_seconds, output=output) from exc
    finally:
        try:
            os.close(master_fd)
        except OSError:
            pass
        if proc.stdin is not None:
            proc.stdin.close()
    text = b"".join(chunks).decode("utf-8", errors="replace")
    return returncode, _strip_terminal_control(text), ""


def _codex_summary(exit_code: int, stderr: str) -> str:
    if exit_code == 0:
        return "Codex CLI exited with code 0."
    relevant_error = _last_relevant_error(stderr)
    normalized_relevant_error = relevant_error.lower()
    normalized = normalized_relevant_error or stderr.lower()
    if "invalid_api_key" in normalized or "invalid api key" in normalized:
        return f"Codex CLI exited with code {exit_code}: invalid API key."
    if "401 unauthorized" in normalized:
        return f"Codex CLI exited with code {exit_code}: 401 Unauthorized."
    status_match = re.search(r"unexpected status\s+(\d{3})\s+([^:,.\n]+(?:\s+[^:,.\n]+)?)", relevant_error, re.IGNORECASE)
    if status_match is None:
        status_match = re.search(r"last status:?\s*(\d{3})\s+([^\n,:]+)", relevant_error, re.IGNORECASE)
    if status_match:
        return f"Codex CLI exited with code {exit_code}: {status_match.group(1)} {status_match.group(2).strip()}."
    if "stream disconnected" in normalized:
        return f"Codex CLI exited with code {exit_code}: stream disconnected before response.completed."
    return f"Codex CLI exited with code {exit_code}."


def _claude_summary(exit_code: int, stderr: str) -> str:
    if exit_code == 0:
        return "Claude Code CLI exited with code 0."
    normalized = stderr.lower()
    if "invalid_api_key" in normalized or "invalid api key" in normalized or "authentication" in normalized:
        return f"Claude Code CLI exited with code {exit_code}: authentication failed (check ANTHROPIC_API_KEY)."
    if "401 unauthorized" in normalized:
        return f"Claude Code CLI exited with code {exit_code}: 401 Unauthorized."
    if "rate limit" in normalized or " 429 " in f" {normalized} ":
        return f"Claude Code CLI exited with code {exit_code}: rate limited."
    return f"Claude Code CLI exited with code {exit_code}."


def _gemini_summary(exit_code: int, stderr: str) -> str:
    if exit_code == 0:
        return "Gemini CLI exited with code 0."
    normalized = stderr.lower()
    if "invalid_api_key" in normalized or "invalid api key" in normalized or "authentication" in normalized:
        return f"Gemini CLI exited with code {exit_code}: authentication failed."
    if "401 unauthorized" in normalized:
        return f"Gemini CLI exited with code {exit_code}: 401 Unauthorized."
    if "rate limit" in normalized or " 429 " in f" {normalized} ":
        return f"Gemini CLI exited with code {exit_code}: rate limited."
    return f"Gemini CLI exited with code {exit_code}."


def _cli_preflight(spec: CliBackendSpec, binary: str, model: str) -> dict[str, Any]:
    executable = Path(binary)
    preflight: dict[str, Any] = {
        f"{spec.which_name}_command": binary,
        f"{spec.which_name}_available": bool(which(spec.which_name) or executable.is_file()),
        "model": model,
        "auth_env": {name: bool(os.getenv(name)) for name in spec.auth_env},
        "http_proxy": bool(os.getenv("http_proxy") or os.getenv("HTTP_PROXY")),
        "https_proxy": bool(os.getenv("https_proxy") or os.getenv("HTTPS_PROXY")),
    }
    if spec.which_name == "codex":
        preflight["codex_home"] = os.getenv("CODEX_HOME", "")
    return preflight


CODEX_BACKEND = CliBackendSpec(
    name="codex",
    which_name="codex",
    default_path=lambda: DEFAULT_CODEX_PATH,
    model_default=DEFAULT_CODEX_MODEL,
    models=(DEFAULT_CODEX_MODEL, "gpt-5.4", "gpt-5.4-mini", "gpt-5.5"),
    auth_env=CODEX_AUTH_ENV_NAMES,
    capture="output_file",
    label="Codex CLI",
    build_command=_codex_build_command,
    summarize=_codex_summary,
    not_available_message="Codex CLI is not available. Install codex or add it to PATH before running codex workers.",
    isolated_home=True,
)

CLAUDE_BACKEND = CliBackendSpec(
    name="anthropic",
    which_name="claude",
    default_path=lambda: DEFAULT_CLAUDE_PATH,
    model_default=DEFAULT_CLAUDE_MODEL,
    models=(
        DEFAULT_CLAUDE_MODEL,
        "claude-opus-4-5",
        "claude-sonnet-4-6",
        "claude-haiku-4-5-20251001",
        "opus",
        "sonnet",
        "haiku",
    ),
    auth_env=CLAUDE_AUTH_ENV_NAMES,
    capture="stdout",
    label="Claude Code CLI",
    build_command=_claude_build_command,
    summarize=_claude_summary,
    not_available_message=(
        "Claude Code CLI is not available. Install `claude` or add it to PATH before running anthropic workers."
    ),
)

CODEBUDDY_BACKEND = CliBackendSpec(
    name="codebuddy",
    which_name="codebuddy",
    default_path=lambda: DEFAULT_CODEBUDDY_PATH,
    model_default="auto",
    models=(),
    auth_env=codebuddy_worker.AUTH_ENV,
    capture="stdout",
    label="CodeBuddy Code",
    build_command=codebuddy_worker.build_command,
    summarize=lambda code, _: "CodeBuddy Code completed." if code == 0 else f"CodeBuddy Code exited with code {code}.",
    not_available_message="Install CodeBuddy Code or set GOODTEAM_CODEBUDDY_PATH to the local CLI.",
    result_from_stdout=codebuddy_worker.result_from_stdout,
)

GEMINI_BACKEND = CliBackendSpec(
    name="gemini",
    which_name="gemini",
    default_path=lambda: DEFAULT_GEMINI_PATH,
    model_default=DEFAULT_GEMINI_MODEL,
    models=("auto", "gemini-2.5-pro", "gemini-2.5-flash", "gemini-2.5-flash-lite"),
    auth_env=GEMINI_AUTH_ENV_NAMES,
    capture="stdout",
    label="Gemini CLI",
    build_command=_gemini_build_command,
    summarize=_gemini_summary,
    not_available_message="Gemini CLI is not available. Install gemini or add it to PATH before running gemini workers.",
    prompt_via="arg",
)

AGY_BACKEND = CliBackendSpec(
    name="agy",
    which_name="agy",
    default_path=lambda: DEFAULT_AGY_PATH,
    model_default=DEFAULT_AGY_MODEL,
    models=("auto",),
    auth_env=AGY_AUTH_ENV_NAMES,
    capture="stdout",
    label="Antigravity (agy) CLI",
    build_command=_agy_build_command,
    summarize=_gemini_summary,
    not_available_message="Antigravity CLI (agy) is not available. Install agy or add it to PATH before running agy workers.",
    prompt_via="arg",
    needs_pty=True,
)

OPENCODE_BACKEND = CliBackendSpec(
    name="opencode",
    which_name="opencode",
    default_path=lambda: DEFAULT_OPENCODE_PATH,
    model_default=DEFAULT_OPENCODE_MODEL,
    models=(DEFAULT_OPENCODE_MODEL,),
    auth_env=OPENCODE_AUTH_ENV_NAMES,
    capture="stdout",
    label="OpenCode CLI",
    build_command=_opencode_build_command,
    summarize=_gemini_summary,
    not_available_message="OpenCode CLI is not available. Install opencode or add it to PATH before running opencode workers.",
    prompt_via="positional_arg",
)

# Registry of agentic CLI worker backends. Add a CliBackendSpec here to support a
# new CLI. Aliases point at the same backend spec.
CLI_BACKENDS: dict[str, CliBackendSpec] = {
    "codex": CODEX_BACKEND,
    "anthropic": CLAUDE_BACKEND,
    "claude": CLAUDE_BACKEND,
    "codebuddy": CODEBUDDY_BACKEND,
    "gemini": GEMINI_BACKEND,
    "agy": AGY_BACKEND,
    "antigravity": AGY_BACKEND,
    "opencode": OPENCODE_BACKEND,
}

PROVIDER_BY_ADAPTER = {
    "codex": "openai",
    "anthropic": "anthropic",
    "claude": "anthropic",
    "codebuddy": "tencent",
    "gemini": "google",
    "agy": "antigravity",
    "antigravity": "antigravity",
    "opencode": "opencode",
}

INVOCATION_ATTEMPT_REASON_BY_ADAPTER = {
    "codex": "Codex CLI invocation attempted",
    "anthropic": "Claude Code CLI invocation attempted",
    "claude": "Claude Code CLI invocation attempted",
    "codebuddy": "CodeBuddy Code CLI invocation attempted",
    "gemini": "Gemini CLI invocation attempted",
    "agy": "Antigravity CLI invocation attempted",
    "antigravity": "Antigravity CLI invocation attempted",
    "opencode": "OpenCode CLI invocation attempted",
}

BUILTIN_INVOCATION_EVIDENCE = {
    "fake": {
        "kind": "builtin",
        "provider": "none",
        "external_invocation": False,
        "reason": "fake adapter completed without external invocation",
    },
    "noop": {
        "kind": "builtin",
        "provider": "none",
        "external_invocation": False,
        "reason": "noop adapter completed without external invocation",
    },
    "human": {
        "kind": "manual",
        "provider": "none",
        "external_invocation": False,
        "reason": "human/manual adapter waits for operator-provided result",
    },
}


def _invocation_evidence(job: dict[str, Any], *, summary: str, extra: dict[str, Any]) -> dict[str, Any]:
    adapter = str(job.get("adapter", ""))
    if adapter in BUILTIN_INVOCATION_EVIDENCE:
        return {
            **BUILTIN_INVOCATION_EVIDENCE[adapter],
            "adapter": adapter,
            "command": "",
            "command_available": None,
            "model": str(job.get("model", "")),
        }

    command = _invocation_command(extra.get("command"))
    preflight = extra.get("preflight") if isinstance(extra.get("preflight"), dict) else {}
    spec = CLI_BACKENDS.get(adapter)
    available_key = f"{spec.which_name}_available" if spec else ""
    command_available = preflight.get(available_key) if available_key else None
    if not isinstance(command_available, bool):
        command_available = None
    provider = PROVIDER_BY_ADAPTER.get(adapter, adapter or "unknown")
    model = str(extra.get("model") or job.get("model") or "")
    unavailable = command_available is False
    return {
        "kind": "unavailable" if unavailable else "provider",
        "adapter": adapter,
        "provider": provider,
        "external_invocation": not unavailable,
        "command": command,
        "command_available": command_available,
        "model": model,
        "reason": summary
        if unavailable
        else INVOCATION_ATTEMPT_REASON_BY_ADAPTER.get(adapter, "provider invocation attempted"),
    }


def _invocation_command(command: object) -> str:
    if isinstance(command, list) and command:
        return str(command[0])
    if isinstance(command, str):
        return command
    return ""


_NO_TASK_SKILL_CONTEXT = object()
_CAPTURE_PROVIDER_CONNECTION = object()


@dataclass(frozen=True)
class _ValidatedWorkerMemory:
    fragment: str
    citations: tuple[str, ...]
    packet_digest: str | None
    validation_data: bytes

    @property
    def validation(self) -> dict[str, Any]:
        return json.loads(self.validation_data)


class _PreparedWorkerPrompt(str):
    """String-compatible prompt with bounded, per-call internal metadata."""

    def __new__(cls, prompt: str, memory: _ValidatedWorkerMemory, record: PreparedMemoryRecord | None):
        value = super().__new__(cls, prompt)
        value.memory = memory
        value.record = record
        return value


class _WorkerOutcome(dict):
    """Keep prepared identity out of persisted/public status dictionary keys."""

    def __init__(self, status, prompt=None, transport_ref=None):
        super().__init__(status)
        self.prepared_prompt = prompt
        self.transport_ref = transport_ref


class _WritebackOutcome(dict):
    def __init__(self, status, receipt):
        super().__init__(status)
        self.receipt = receipt


class WorkerJobStore:
    def __init__(self, project_root: Path, *, codex_review_admission=None, codex_correction_admission=None, launch_authorizer=None):
        self._launch_authorizer = launch_authorizer
        # Internal service composition only; never loaded from job/Team JSON,
        # environment variables, a Skill package, or a persisted success flag.
        if codex_review_admission is not None:
            from goodteam_os.skills.codex_runtime import CodexReviewAdmission
            if not isinstance(codex_review_admission, CodexReviewAdmission):
                raise ValueError("Codex Reviewer needs a control-plane admission authority, not configuration.")
        self._codex_review_admission = codex_review_admission
        from goodteam_os.execution.correction_native import correction_worker_kwargs
        correction_worker_kwargs(codex_correction_admission)
        self._codex_correction_admission = codex_correction_admission
        self.project_root = project_root
        self.root = project_root / ".goodteam" / "workers" / "jobs"
        self._task_input_store = None
        self._correction_input_stores = {}

    def _input_store(self, snapshot=None, *, job_id="") -> "TaskSnapshotStore":
        from goodteam_os.execution.task_snapshot import TaskInputError
        from goodteam_os.execution.task_snapshot_store import store_for_project

        resolved = store_for_project(self.project_root)
        if resolved is None:
            raise TaskInputError("task_input_scope_missing")
        if self._task_input_store is None:
            self._task_input_store = resolved
        elif self._task_input_store.scope != resolved.scope or self._task_input_store.root != resolved.root:
            raise TaskInputError("task_input_scope_mismatch")
        from goodteam_os.execution.correction_input import CorrectionAttemptInput, CORRECTION_JOB_PREFIX
        if isinstance(snapshot, CorrectionAttemptInput):
            job_id = snapshot.job_id
        if job_id.startswith(CORRECTION_JOB_PREFIX):
            from goodteam_os.execution.correction_store import CorrectionAttemptStore
            if job_id not in self._correction_input_stores:
                self._correction_input_stores[job_id] = CorrectionAttemptStore(
                    self.project_root, job_id, original_store=self._task_input_store,
                    codex_correction_admission=self._codex_correction_admission)
            return self._correction_input_stores[job_id]
        return self._task_input_store

    def admit_task_input(self, job_id: str, job: dict[str, Any] | None = None) -> "TaskExecutionSnapshot | None":
        from goodteam_os.execution.task_snapshot import INPUT_JOB_PREFIX, TaskInputError
        from goodteam_os.execution.correction_input import CORRECTION_JOB, CORRECTION_JOB_PREFIX

        correction = str(job_id).startswith(CORRECTION_JOB_PREFIX)
        if not correction and not str(job_id).startswith(INPUT_JOB_PREFIX):
            if job and "task_input_snapshot" in job:
                raise TaskInputError("task_input_job_mismatch")
            if job is not None:
                self._reject_input_downgrade(job)
            return None
        if not (CORRECTION_JOB.fullmatch(job_id) if correction else re.fullmatch(r"job-input-[a-f0-9]{64}", job_id)):
            raise TaskInputError("task_input_job_mismatch")
        if job is None:
            try:
                job = self._read_json(self.root / job_id / "job.json")
            except (OSError, ValueError) as exc:
                raise TaskInputError("task_input_job_missing") from exc
        return self._input_store(job_id=job_id).admit(job_id, job)

    def _reject_input_downgrade(self, request: dict[str, Any]) -> None:
        from goodteam_os.execution.task_snapshot import TaskInputError
        from goodteam_os.execution.task_snapshot_store import store_for_project

        authority = store_for_project(self.project_root, existing_only=True)
        if authority is None:
            return
        for key in ("execution_id", "run_id"):
            identity = request.get(key)
            if isinstance(identity, str) and identity and authority.load(identity) is not None:
                raise TaskInputError("task_input_job_mismatch")

    def _input_receipt(self, job_root: Path, job: dict[str, Any], prompt: str, *, stage: str):
        from goodteam_os.execution.task_snapshot import digest

        snapshot = self.admit_task_input(job_root.name, job)
        if snapshot is not None:
            return self._input_store(snapshot).record(snapshot, stage=stage, input_digest=digest(prompt.encode("utf-8")))
        return None

    def _admit_input_dispatch(self, job_root: Path, job: dict[str, Any]):
        snapshot = self.admit_task_input(job_root.name, job)
        if snapshot is not None:
            self._input_store(snapshot).assert_dispatchable(snapshot)
        return snapshot

    @serialized_worker_creation
    def create_job(
        self,
        *,
        run_id: str,
        role: str,
        adapter: str,
        model: str = "",
        task: str,
        context: str,
        task_source: str = "",
        constraints_source: str = "",
        research_report_source: str = "",
        constraints: list[str] | None = None,
        expected_artifacts: list[str] | None = None,
        profile_id: str = "",
        approval: str = "",
        gate: str = "",
        phase: str = "",
        artifact_key: str = "",
        artifact_path: str = "",
        artifact_version: str = "",
        dispatch_group_id: str = "",
        attempt: str | int = "",
        idempotency_key: str = "",
        original_failed_job_id: str = "",
        retry_attempt: str | int = "",
        retry_of_idempotency_key: str = "",
        session_policy: str = "new",
        worker_session_ref: str = "",
        execution_id: str = "",
        project_key: str = "",
        pi_path: str = "",
        pi_provider: str = "",
        pi_model: str = "",
        pi_thinking_level: str = "",
        pi_session_dir: str = "",
        reasoning_depth: str = "",
        additional_prompt: str = "",
        desired_instances: int = 1,
        execution_policy: str = "standard",
        worker_id: str = "",
        worker_name: str = "",
        project_task_id: str = "",
        track_id: str = "",
        task_skill_context: object = _NO_TASK_SKILL_CONTEXT,
        skill_subject: str = "",
        skill_loader_version: str = "goodteam.worker-metadata.v1",
        required_skill_ids: tuple[str, ...] = (),
        method_loading_mode: str = "",
        method_workspace_mode: str = "",
        review_target: dict[str, str] | None = None,
        task_input: "TaskExecutionSnapshot | None" = None,
        provider_connection: object = _CAPTURE_PROVIDER_CONNECTION,
        web_search: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if (method_loading_mode or method_workspace_mode) and task_skill_context is _NO_TASK_SKILL_CONTEXT:
            raise ValueError("Method loading mode requires a captured Role task")
        web_search = search_policy(web_search)
        if web_search is not None and (adapter not in SESSION_BACKENDS
                or (task_skill_context is not _NO_TASK_SKILL_CONTEXT
                    and method_loading_mode not in ORDINARY_PI_METHODS) or task_input is not None):
            raise ValueError("Web Search is opt-in for ordinary Pi jobs only")
        associations = {"project_task_id": project_task_id, "track_id": track_id}
        if any(not isinstance(value, str) or value != value.strip() or len(value) > 256
               for value in associations.values()):
            raise ValueError("Worker task associations must be exact task/track identifiers.")
        if any(associations.values()) and (task_input is not None or
                task_skill_context is not _NO_TASK_SKILL_CONTEXT and method_loading_mode not in ORDINARY_METHODS):
            raise ValueError("Protected Workers retain their original task association protocol.")
        if task_skill_context is not _NO_TASK_SKILL_CONTEXT:
            if task_input is not None:
                from goodteam_os.execution.task_snapshot import TaskInputError
                raise TaskInputError("task_input_protocol_conflict")
            skill_request = locals().copy()
            if web_search is None:
                skill_request.pop("web_search")
            skill_request.pop("associations")
            return self._create_skill_job(skill_request)[0]
        if review_target is not None or skill_subject or required_skill_ids or skill_loader_version != "goodteam.worker-metadata.v1":
            raise ValueError("Skill Worker input requires an explicit task Skill context; legacy fallback is forbidden.")
        if idempotency_key:
            from goodteam_os.skills.worker_requests import reject_legacy_key_collision

            reject_legacy_key_collision(self, idempotency_key)
        from goodteam_os.skills.legacy_task_guard import reject_legacy_task_downgrade

        reject_legacy_task_downgrade(self, {"run_id": run_id, "project_key": project_key, "execution_id": execution_id})
        if task_input is None:
            self._reject_input_downgrade({"run_id": run_id, "execution_id": execution_id})
        if task_input is not None:
            from goodteam_os.execution.task_snapshot import TaskExecutionSnapshot, TaskInputError
            from goodteam_os.execution.correction_input import CorrectionAttemptInput
            from goodteam_os.execution.task_context import task_worker_fields

            if not isinstance(task_input, (TaskExecutionSnapshot, CorrectionAttemptInput)):
                raise TaskInputError("task_input_invalid")
            self._input_store(task_input).accept(task_input)
            if {"task": task, "context": context, "constraints": constraints or [],
                    "expected_artifacts": expected_artifacts or []} != task_worker_fields(task_input):
                raise TaskInputError("task_input_operation_conflict")
        ordinary_cli = adapter in CLI_BACKENDS and task_input is None
        max_attempts = (1 if role == "orchestrator" else _worker_attempt_limit({})) if ordinary_cli else None
        cli_timeout = _configured_cli_worker_timeout_seconds() if ordinary_cli else None
        job_id = task_input.job_id if task_input is not None else f"job-{uuid4()}"
        job_root = self.root / job_id
        if task_input is not None and isinstance(task_input, CorrectionAttemptInput):
            self._input_store(task_input).check_job_projection(task_input, create=True)
        else:
            job_root.mkdir(parents=True, exist_ok=True)
        now = self._now()
        job = {
            "id": job_id,
            "run_id": run_id,
            "role": role,
            "adapter": adapter,
            "model": _codex_model_name(model) if model else "",
            "status": "queued",
            "created_at": now,
            "updated_at": now,
            "task_source": task_source,
            "constraints_source": constraints_source,
            "research_report_source": research_report_source,
            "expected_artifacts": expected_artifacts or [],
            "session_policy": session_policy,
            "worker_session_ref": worker_session_ref,
            "execution_id": execution_id,
            "project_key": project_key,
            "reasoning_depth": reasoning_depth,
            "additional_prompt": additional_prompt,
            "desired_instances": desired_instances,
            "execution_policy": execution_policy,
        }
        if web_search is not None:
            job["web_search"] = web_search
        if task_input is None:
            job.update({key: value for key, value in associations.items() if value})
            job["task_summary"] = str(task).strip().split("\n", 1)[0][:240]
        if max_attempts is not None:
            job["max_attempts"] = max_attempts
            job["cli_timeout_seconds"] = cli_timeout
        if (adapter == "codex" and not job_id.startswith("job-correction-")
                or adapter in SESSION_BACKENDS and task_input is None):
            # Only new requests capture the active provider. Explicit None is
            # the original local configuration, including pre-provider jobs.
            reference = (ProviderStore().capture("codex" if adapter == "codex" else "pi")
                         if provider_connection is _CAPTURE_PROVIDER_CONNECTION else provider_connection)
            if reference is not None or adapter == "codex":
                job["provider_connection"] = reference
        for key, value in {
            "pi_path": pi_path,
            "pi_provider": pi_provider,
            "pi_model": pi_model,
            "pi_thinking_level": pi_thinking_level,
            "pi_session_dir": pi_session_dir,
            "worker_id": worker_id,
            "worker_name": worker_name,
        }.items():
            if value:
                job[key] = value
        job.update(
            _clean_identity_fields(
                {
                    "profile_id": profile_id,
                    "approval": approval,
                    "gate": gate,
                    "phase": phase,
                    "artifact_key": artifact_key,
                    "artifact_path": artifact_path,
                    "artifact_version": artifact_version,
                    "dispatch_group_id": dispatch_group_id,
                    "attempt": attempt,
                    "idempotency_key": idempotency_key,
                    "original_failed_job_id": original_failed_job_id,
                    "retry_attempt": retry_attempt,
                    "retry_of_idempotency_key": retry_of_idempotency_key,
                }
            )
        )
        if task_input is not None:
            job["task_input_snapshot"] = task_input.reference
            authority = self._input_store(task_input)
            authority.admit(job_id, job, require_ready=False)
            if (job_root / "job.json").exists():
                previous = self._read_json(job_root / "job.json")
                authority.admit(job_id, previous, require_ready=False)
                try:
                    authority.admit(job_id, previous)
                    authority.admit(job_id, job)
                    return previous
                except TaskInputError as exc:
                    if exc.code != "task_input_job_not_ready":
                        raise
                    # No adapter can run before the protected ready marker.
                    # Finish an interrupted initial materialization below.
            if isinstance(task_input, CorrectionAttemptInput):
                authority.assert_preparable(task_input)
            else:
                authority.assert_dispatchable(task_input)
        if task_input is None:
            MemoryHandoffStore(self.project_root).reserve(job)
        self._write_json(job_root / "job.json", job)
        role_config, role_prompt = _role_prompt_for_job(role)
        (job_root / "role_prompt.md").write_text(role_prompt, encoding="utf-8")
        role_memory_store = runtime_role_memory_store(self.project_root, local_embedder=default_embedder)
        role_memory_paths = role_memory_store.ensure_role_memory(
            role_key=role,
            role_name=str(role_config.get("name", role)),
        )
        self._write_json(
            job_root / "role_memory_paths.json",
            {horizon: str(path) for horizon, path in role_memory_paths.items()},
        )
        self._write_json(
            job_root / "role_pickup_packet.json",
            role_memory_store.build_pickup_packet(role, query=task),
        )
        (job_root / "task.md").write_text(task, encoding="utf-8")
        research_report_path = Path(research_report_source) if research_report_source else None
        if research_report_path and research_report_path.is_file():
            (job_root / "research-report.md").write_text(research_report_path.read_text(encoding="utf-8"), encoding="utf-8")
        (job_root / "context.md").write_text(context, encoding="utf-8")
        (job_root / "constraints.md").write_text("\n".join(f"- {item}" for item in constraints or []), encoding="utf-8")
        (job_root / "expected_artifacts.json").write_text(json.dumps(expected_artifacts or [], indent=2), encoding="utf-8")
        (job_root / "result.md").write_text("", encoding="utf-8")
        if task_input is not None:
            self._input_store(task_input).bind_job(task_input, job)
        else:
            from goodteam_os.memory_storage import read_bytes
            packet_bytes = read_bytes(job_root / "role_pickup_packet.json")
            if packet_bytes is None:
                raise ValueError("memory_handoff_packet_missing")
            MemoryHandoffStore(self.project_root).capture(job, packet_bytes)
        return job

    def _create_skill_job(self, values):
        from goodteam_os.skills.worker_requests import create_skill_worker_job

        reference = values.pop("provider_connection")
        ordinary = values.get("method_loading_mode") in ORDINARY_METHODS
        if ordinary:
            if reference is not _CAPTURE_PROVIDER_CONNECTION:
                values["provider_connection"] = reference
        elif reference is not _CAPTURE_PROVIDER_CONNECTION:
            raise ValueError("Provider connections cannot replace the protected Skill execution protocol.")
        return create_skill_worker_job(self, values, capture_provider=ordinary and reference is _CAPTURE_PROVIDER_CONNECTION)

    @serialized_worker_creation
    def create_or_reuse_job(self, **job_spec: Any) -> tuple[dict[str, Any], bool]:
        if job_spec.get("task_input") is not None:
            from goodteam_os.execution.task_snapshot import TaskExecutionSnapshot, TaskInputError
            from goodteam_os.execution.correction_input import CorrectionAttemptInput

            snapshot = job_spec["task_input"]
            if not isinstance(snapshot, (TaskExecutionSnapshot, CorrectionAttemptInput)):
                raise TaskInputError("task_input_invalid")
            # Protected deterministic identity, not a mutable project's key scan.
            existed = (self.root / snapshot.job_id / "job.json").is_file()
            return self.create_job(**job_spec), not existed
        if job_spec.get("task_skill_context") is not None:
            import inspect
            bound = inspect.signature(type(self).create_job).bind(self, **job_spec)
            bound.apply_defaults()
            values = dict(bound.arguments)
            if values.get("web_search") is None:
                values.pop("web_search")
            elif values.get("method_loading_mode") not in ORDINARY_PI_METHODS:
                raise ValueError("Protected Skill workers cannot acquire search authority")
            if (values.get("project_task_id") or values.get("track_id")) and values.get("method_loading_mode") not in ORDINARY_METHODS:
                raise ValueError("Protected Workers retain their original task association protocol.")
            return self._create_skill_job(values)
        from goodteam_os.skills.worker_requests import has_skill_fields, is_skill_job_id

        if has_skill_fields(job_spec) or job_spec.get("required_skill_ids"):
            raise ValueError("Skill Worker input requires its explicit original task context.")
        from goodteam_os.skills.legacy_task_guard import reject_legacy_task_downgrade

        reject_legacy_task_downgrade(self, job_spec)
        self._reject_input_downgrade(job_spec)
        idempotency_key = str(job_spec.get("idempotency_key", "") or "").strip()
        if idempotency_key:
            from goodteam_os.skills.worker_requests import reject_legacy_key_collision

            reject_legacy_key_collision(self, idempotency_key)
            existing = self.find_job_by_idempotency_key(idempotency_key)
            if existing is not None:
                if existing.get("web_search") != job_spec.get("web_search"):
                    raise ValueError("The original Worker search authorization changed")
                if is_skill_job_id(existing.get("id")) or has_skill_fields(existing):
                    raise ValueError("A Skill-backed job cannot be replayed as legacy input.")
                if any(key in existing and existing[key] != job_spec.get(key, "")
                       for key in ("project_task_id", "track_id")):
                    raise ValueError("The original Worker invocation belongs to another task or track.")
                return existing, False
        return self.create_job(**job_spec), True

    def find_job_by_idempotency_key(self, idempotency_key: str) -> dict[str, Any] | None:
        wanted = str(idempotency_key).strip()
        if not wanted:
            return None
        for job in self.list_jobs():
            if str(job.get("idempotency_key", "") or "").strip() == wanted:
                return job
        return None

    def list_jobs(self) -> list[dict[str, Any]]:
        if not self.root.is_dir():
            return []
        jobs = []
        for path in sorted(self.root.iterdir(), key=lambda item: item.name):
            job_path = path / "job.json"
            if not job_path.is_file():
                continue
            job = self._read_json(job_path)
            # Routing keeps the protected Skill identity even if job.json was altered.
            if path.name.startswith(("job-skill-", "job-input-", "job-correction-")):
                job["id"] = path.name
            status_path = path / "status.json"
            if status_path.is_file():
                status_payload = self._read_json(status_path)
                job = {
                    **job,
                    **{
                        key: value
                        for key, value in status_payload.items()
                        if key
                        in {
                            "status",
                            "summary",
                            "updated_at",
                            "heartbeat_at",
                            "pid",
                            "stdout_path",
                            "stderr_path",
                            "result_path",
                            "changed_files",
                            "exit_code",
                            "failure_class",
                            "disposition",
                            "invocation_evidence",
                            "profile_id",
                            "approval",
                            "gate",
                            "phase",
                            "artifact_key",
                            "artifact_path",
                            "artifact_version",
                            "dispatch_group_id",
                            "attempt",
                            "idempotency_key",
                            "original_failed_job_id",
                            "retry_attempt",
                            "retry_of_idempotency_key",
                            "skill_preflight_status",
                            "skill_preflight_attempt_id",
                            "skill_error_code",
                            "skill_runtime_status",
                            "method_input_status",
                            "method_packages_status",
                            "method_items",
                            "sandbox_context",
                            "runtime_cwd",
                            "runtime_adapter",
                            "runtime_binary",
                            "runtime_version",
                            "runtime_version_warning",
                            "runtime_version_warning_reason",
                            "runtime_version_failure_reason",
                            "runtime_model",
                            "runtime_workspace_mode",
                            "runtime_workspace_status",
                            "runtime_sandbox_mode",
                            "runtime_approval_policy",
                            "runtime_unsafe_mode",
                            "runtime_policy_warning",
                            "runtime_policy_warning_reason",
                            "runtime_transcript_path",
                            "workspace_context_available",
                            "workspace_cwd_fallback",
                            "workspace_cwd_fallback_reason",
                            "pythonpath_workspace_src",
                            "runtime_kind",
                            "runtime_provider",
                            "runtime_thinking_level",
                            "runtime_capabilities",
                            "runtime_events_path",
                            "runtime_session_metadata_path",
                            "pi_session_id",
                            "pi_session_file",
                            "session_status",
                            "last_entry_cursor",
                            "isStreaming",
                            "isCompacting",
                            "pendingMessageCount",
                            "process_alive",
                        }
                    },
                }
                if (
                    status_payload.get("status") == "running"
                    and _has_worker_runtime_paths(status_payload)
                    and _is_stale_heartbeat(_heartbeat_reference(status_payload))
                ):
                    job = reconcile_stale_job(job, status_payload)
            jobs.append(job)
        return jobs

    def invocation_context(self, *, project_key: str, run_ids: set[str]) -> dict[str, Any]:
        """Read existing invocation records; no dispatch, control or liveness claim."""
        rows = []
        for job in self.list_jobs():
            if (job.get("run_id") not in run_ids or job.get("role") == "orchestrator"
                    or job.get("project_key") not in {None, "", project_key}):
                continue
            rows.append({"job_id": str(job["id"]), "run_id": str(job.get("run_id", "")),
                         "role": str(job.get("role", "")), "status": str(job.get("status", "unknown")),
                         "adapter": str(job.get("adapter", "")),
                         "task_summary": str(job.get("task_summary", ""))[:240],
                         "task_association": "recorded" if job.get("project_task_id") else "unavailable_legacy_or_direct",
                         **{key: job[key] for key in ("project_task_id", "track_id", "updated_at", "heartbeat_at") if job.get(key)},
                         "summary": str(job.get("summary", ""))[:500]})
        rows.sort(key=lambda row: (row.get("updated_at", ""), row["job_id"]), reverse=True)
        terminal = {"completed", "failed", "review_received", "needs_review", "cancelled", "aborted"}
        current = [row for row in rows if row["status"] not in terminal]
        history = [row for row in rows if row["status"] in terminal]
        return {"available": True, "read_only": True, "source": "WorkerJobStore",
                "current": current[:50], "recent_history": history[:10],
                "omitted_current": max(0, len(current) - 50), "omitted_history": max(0, len(history) - 10),
                "notice": "job_id identifies one created invocation, not a reusable Team member. Current lists nonterminal "
                          "records, including work blocked before startup; it does not assert scheduling or capacity use. Queued is not running; "
                          "persisted running status and heartbeat do not prove the process is alive. "
                          "History includes returned results awaiting review, not just successful work. "
                          "Ended invocations remain historical records. This context provides no mutating job-control action."}

    def native_events(self, job_id: str, *, after: int = 0, limit: int = 50, tail: bool = False) -> dict[str, Any]:
        """Read native progress for the original job without treating output as authority."""
        job_root, job = self._native_job(job_id)
        from goodteam_os.native_worker_events import read_native_worker_events

        status = self._read_json(job_root / "status.json") if (job_root / "status.json").is_file() else {}
        if status and (status.get("job_id") != job_id or status.get("run_id") != job.get("run_id")):
            raise ValueError("Native Worker status does not match the original invocation.")
        return {**read_native_worker_events(job_root, after=after, limit=limit, tail=tail),
                "job_id": job_id, "run_id": job.get("run_id"),
                **{key: job[key] for key in ("project_key", "execution_id") if job.get(key)},
                "status": status.get("status", job.get("status", "unknown")),
                "heartbeat": str(status.get("heartbeat_at") or "")}

    def abort_native_job(self, job_id: str, *, wait_for_ack: bool = True) -> dict[str, Any]:
        """Cancel an exact, currently owned native process, never a saved PID."""
        job_root, _job = self._native_job(job_id)
        from goodteam_os.native_worker_events import abort_native_worker

        return {"job_id": job_id, **abort_native_worker(job_root, wait_for_ack=wait_for_ack)}

    def _native_job(self, job_id: str) -> tuple[Path, dict[str, Any]]:
        if not job_id or Path(job_id).name != job_id:
            raise ValueError("job_id is invalid")
        job_root = self.root / job_id
        if job_root.resolve().parent != self.root.resolve():
            raise ValueError("Native Worker job is outside this project's job store.")
        job = self._read_json(job_root / "job.json")
        if job.get("id") != job_id or job.get("adapter") != "codex":
            raise ValueError("This job has no supported native Worker event/control channel.")
        from goodteam_os.skills.worker_requests import reject_unverified_runtime_entry

        method_input = (RoleMethodInput(self, job_id, prepare=False)
                        if job.get("method_loading_mode") == READONLY_CODEX_METHODS else None)
        reject_unverified_runtime_entry(job_root, job, method_input=method_input)
        return job_root, job

    def run_job(self, job_id: str, *, sandbox_context: dict[str, Any] | None = None) -> dict[str, Any]:
        from goodteam_os.skills.worker_requests import is_skill_job_id

        if is_skill_job_id(job_id):
            job = self._read_json(self.root / job_id / "job.json")
            if job.get("method_loading_mode") in METHOD_MODES:
                from goodteam_os.skills.pi_methods import ordinary_execution_slot
                with ordinary_execution_slot(self, job_id):
                    return self._run_job(job_id, sandbox_context=sandbox_context)
        return self._run_job(job_id, sandbox_context=sandbox_context)

    def _run_job(self, job_id: str, *, sandbox_context: dict[str, Any] | None = None) -> dict[str, Any]:
        from goodteam_os.skills.worker_requests import has_skill_fields, is_skill_job_id, run_skill_worker_job

        if is_skill_job_id(job_id):
            return run_skill_worker_job(self, job_id, sandbox_context=sandbox_context)
        job_root = self.root / job_id
        job = self._read_json(job_root / "job.json")
        if job.get("phase") == "project_running_observation" and self._launch_authorizer is None:
            raise ValueError("Running observation requires its live continuation launch authority.")
        self._admit_input_dispatch(job_root, job)
        if self._codex_correction_admission is not None and not job_id.startswith("job-correction-"):
            raise ValueError("correction_native_task_mismatch")
        if has_skill_fields(job):
            raise ValueError("Unregistered Skill Worker input cannot enter the legacy Runtime path.")
        from goodteam_os.skills.legacy_task_guard import reject_legacy_task_downgrade

        reject_legacy_task_downgrade(self, job)
        from goodteam_os.skills.codex_local import LocalCodexReviewAdmission
        from goodteam_os.skills.codex_trusted import TrustedCodexReviewAdmission

        if isinstance(self._codex_review_admission, (LocalCodexReviewAdmission, TrustedCodexReviewAdmission)):
            return self._write_status(job_root, job, "failed", "Local execution requires its captured task protocol.",
                extra={"error_code": "local_codex_task_capture_required", "invocation_evidence": {
                    "kind": "unavailable", "adapter": str(job["adapter"]), "provider": "none",
                    "external_invocation": False, "reason": "local_codex_task_capture_required"}})
        if sandbox_context is not None:
            job = self._attach_sandbox_context(job_root, job, sandbox_context)
        if isinstance(job.get("sandbox_context"), dict) and job["sandbox_context"].get("mode") == "dispatch_isolated":
            self._worker_runtime_cwd(job)
        handoff = self._ordinary_memory_handoff(job_root, job)
        if handoff is not None:
            handoff.load(job)  # Retained partial enrollment cannot become legacy.
        adapter = str(job["adapter"])
        # Compatibility references for builtin adapters are host observations only.
        memory_citations = list(self._validated_worker_memory(job_root, role=str(job["role"])).citations) if adapter in BUILTIN_WORKER_MODES else []
        if str(job.get("execution_policy", "standard")) == "read_only" and (
            adapter in SESSION_BACKENDS or adapter == "opencode"
        ):
            status_payload = self._write_status(
                job_root,
                job,
                status="failed",
                summary=f"Adapter does not support enforced read-only execution: {adapter}",
            )
        elif adapter == "codex" and job_id.startswith("job-correction-") and self._codex_correction_admission is not None:
            status_payload = self._run_native_correction(job_root, job)
        elif adapter in {"noop", "fake"}:
            if job_root.name.startswith("job-correction-"):
                prompt = self._worker_prompt(job_root, job, model="builtin-simulation")
                self._input_receipt(job_root, job, prompt, stage="transport_attempt")
            complete = self._complete_noop if adapter == "noop" else self._complete_fake
            status_payload = complete(job_root, job)
        elif adapter == "human":
            status_payload = self._wait_for_human(job_root, job)
        elif adapter in SESSION_BACKENDS:
            status_payload = self._run_session_backend(job_root, job)
        else:
            spec = CLI_BACKENDS.get(adapter)
            if spec is None:
                raise ValueError(f"Unsupported worker adapter: {adapter}")
            ordinary = self.admit_task_input(job_id, job) is None
            max_attempts = _worker_attempt_limit(job) if ordinary else WORKER_MAX_ATTEMPTS
            attempts = 0
            retried = False
            last_failure_class = "unknown"
            attempt_history = []
            while True:
                attempts += 1
                status_payload = self._run_cli_backend(job_root, job, spec)
                status_payload["attempts"] = attempts
                completed = status_payload.get("status") == "completed"
                disposition = "completed"
                if not completed:
                    stderr = ""
                    stderr_path = status_payload.get("stderr_path")
                    if isinstance(stderr_path, str) and stderr_path:
                        try:
                            stderr = Path(stderr_path).read_text(encoding="utf-8")
                        except OSError:
                            stderr = ""
                    summary = str(status_payload.get("summary", ""))
                    exit_code = status_payload.get("exit_code")
                    last_failure_class = classify_worker_failure(summary, exit_code, stderr=stderr)
                    status_payload["failure_class"] = last_failure_class
                    if status_payload.get("status") == "aborted":
                        disposition = "stopped"
                    elif job_root.name.startswith("job-correction-") or _is_host_cli_timeout(summary, exit_code):
                        disposition = "human_handoff"
                    elif not is_transient(last_failure_class) or attempts >= max_attempts:
                        disposition = "escalated"
                    else:
                        disposition = "retrying"
                    status_payload["disposition"] = disposition
                if ordinary:
                    status_payload["max_attempts"] = max_attempts
                    attempt_history.append(self._retain_cli_attempt(job_root, status_payload, disposition=disposition))
                    status_payload["attempt_history"] = list(attempt_history)
                if completed:
                    # The public job outcome keeps its historical recovery fields;
                    # the successful attempt above has no failure of its own.
                    if retried:
                        status_payload["failure_class"] = last_failure_class
                        status_payload["disposition"] = "recovered"
                    break
                if disposition != "retrying":
                    break
                retried = True
                backoff = WORKER_RETRY_BACKOFF_SECONDS[min(attempts - 1, len(WORKER_RETRY_BACKOFF_SECONDS) - 1)]
                _sleep(backoff)
        prepared_prompt = getattr(status_payload, "prepared_prompt", None)
        transport_ref = getattr(status_payload, "transport_ref", None)
        if isinstance(prepared_prompt, _PreparedWorkerPrompt):
            memory_citations = list(prepared_prompt.memory.citations)
        status_payload["memory_citations"] = memory_citations
        if status_payload.get("status") == "completed" and not (
                job_id.startswith("job-correction-") and self._codex_correction_admission is not None):
            try:
                writeback = self._write_back_memory(job_root, job)
                status_payload["memory_writeback"] = writeback
                self._record_memory_writeback(handoff, job, writeback, kind="result",
                                              prompt=prepared_prompt, transport_ref=transport_ref)
            except Exception as exc:  # pragma: no cover - exercised via monkeypatch safety test
                status_payload["memory_writeback"] = {"status": "error", "error": str(exc)}
            try:
                provenance_job = dict(job)
                provenance_job["status"] = status_payload.get("status")
                if "failure_class" in status_payload:
                    provenance_job["failure_class"] = status_payload["failure_class"]
                provenance = self._write_back_provenance(job_root, provenance_job)
                status_payload["memory_provenance"] = provenance
                self._record_memory_writeback(handoff, job, provenance, kind="provenance",
                                              prompt=prepared_prompt, transport_ref=transport_ref)
            except Exception as exc:  # pragma: no cover - exercised via monkeypatch safety test
                status_payload["memory_provenance"] = {"status": "error", "error": str(exc)}
        self._write_json(job_root / "status.json", status_payload)
        task_input = self.admit_task_input(job_root.name, job)
        if task_input is not None and status_payload.get("status") in {"completed", "failed"}:
            from goodteam_os.memory_storage import read_bytes
            from goodteam_os.execution.task_snapshot import digest
            result_bytes = read_bytes(job_root / "result.md", maximum=2 * 1024 * 1024) or b""
            self._input_store(task_input).record_host_return(task_input,
                status=status_payload["status"], output_digest=digest(result_bytes))
        return status_payload

    def _retain_cli_attempt(self, job_root: Path, status: dict[str, Any], *, disposition: str) -> dict[str, Any]:
        retained = Path(tempfile.mkdtemp(prefix="attempt-", dir=job_root))
        retained_status = {**status, "disposition": disposition}
        copied_paths = {}
        for name in ("stdout", "stderr", "result"):
            source = job_root / (f"{name}.md" if name == "result" else f"{name}.txt")
            if source.is_file():
                target = retained / source.name
                copy2(source, target)
                copied_paths[str(source)] = str(target)
                retained_status[f"{name}_path"] = str(target)
        release_notes = job_root / "release-notes.md"
        if release_notes.is_file() and release_notes.resolve().is_relative_to(job_root.resolve()):
            copy2(release_notes, retained / release_notes.name)
        # Output aliases must refer to the retained bytes, without changing the
        # live outcome's nested evidence or its private prompt/transport identity.
        evidence = status.get("invocation_evidence")
        if isinstance(evidence, dict):
            retained_status["invocation_evidence"] = dict(evidence)
        for metadata in (retained_status, retained_status.get("invocation_evidence", {})):
            if isinstance(metadata, dict):
                for key in ("stdout_path", "stderr_path", "result_path", "runtime_transcript_path"):
                    value = metadata.get(key)
                    if isinstance(value, str) and value in copied_paths:
                        metadata[key] = copied_paths[value]
        self._write_json(retained / "status.json", retained_status)
        return {"attempt": status["attempts"], "status": status.get("status"),
                "status_path": str(retained / "status.json")}

    def _ordinary_memory_handoff(self, job_root: Path, job: dict[str, Any]) -> MemoryHandoffStore | None:
        if job_root.name.startswith(("job-input-", "job-correction-")) or job.get("method_loading_mode") == READONLY_CODEX_METHODS:
            return None
        if job_root.name != job.get("id"):
            raise ValueError("memory_handoff_job_root_mismatch")
        return MemoryHandoffStore(self.project_root)

    def _memory_transport(self, job_root: Path, job: dict[str, Any], prompt: str) -> str | None:
        handoff = self._ordinary_memory_handoff(job_root, job)
        if handoff is None:
            return None
        record = prompt.record if isinstance(prompt, _PreparedWorkerPrompt) else None
        return handoff.transport(job, record)

    @staticmethod
    def _record_memory_writeback(handoff, job, outcome, *, kind, prompt, transport_ref):
        if handoff is not None and isinstance(outcome, _WritebackOutcome):
            try:
                handoff.writeback(job, kind=kind, receipt=outcome.receipt,
                                 prepared=prompt.record if isinstance(prompt, _PreparedWorkerPrompt) else None,
                                 transport_ref=transport_ref)
            except Exception:
                # The memory event may already be committed. Preserve actual
                # counts/outcomes and never change or retry the worker result.
                outcome["status"] = "error"
                outcome["error"] = "memory_handoff_writeback_receipt_unavailable"

    def _run_session_backend(self, job_root: Path, job: dict[str, Any], *, method_input=None) -> dict[str, Any]:
        """Run a persistent session backend without entering the one-shot CLI loop."""
        from goodteam_os.skills.worker_requests import reject_unverified_runtime_entry

        reject_unverified_runtime_entry(job_root, job, method_input=method_input)
        if job.get("phase") == "project_running_observation" and (
                self._launch_authorizer is None or method_input is None or not method_input.manager_tools):
            raise ValueError("Running observation requires its original atomic Manager prompt authority")
        self._admit_input_dispatch(job_root, job)
        runtime_context = (method_input.runtime_context() if method_input is not None
                           else self._worker_runtime_cwd(job))
        from goodteam_os.session_runtimes import pi_connection_config

        connection = ProviderStore().resolve_worker(job.get("provider_connection"), agent="pi")
        config = pi_connection_config(pi_runtime_config(self.project_root, job), job, connection)
        preflight = pi_backend_doctor(self.project_root, job)
        if preflight.get("command_path"):
            # Execute the binary the existing doctor checked, not a namesake
            # supplied by the project's dependency PATH at process launch.
            config = replace(config, binary=str(preflight["command_path"]))
        result_path = job_root / "result.md"
        stdout_path = job_root / "stdout.txt"
        stderr_path = job_root / "stderr.txt"
        protocol_path = job_root / "pi_protocol.jsonl"
        events_path = job_root / "pi_events.jsonl"
        metadata_path = job_root / "pi_session.json"
        command = [config.binary, "--mode", "rpc", "--name", f"goodteam-{job['id']}", "--session-dir", str(config.session_dir)]
        if config.provider:
            command.extend(["--provider", config.provider])
        if config.model:
            command.extend(["--model", config.model])
        runtime_evidence = {
            **_worker_runtime_evidence(
                runtime_context,
                pythonpath_workspace_src=(runtime_context.runtime_cwd / "src").is_dir(),
            ),
            **({"provider_connection": {key: connection[key] for key in ("id", "revision")}} if connection else {}),
            "runtime_adapter": "pi",
            "runtime_kind": "persistent_session",
            "runtime_binary": str(preflight.get("command_path") or config.binary),
            "runtime_version": str(preflight.get("version") or "unknown"),
            "runtime_version_warning": not bool(preflight.get("version")),
            "runtime_version_warning_reason": "" if preflight.get("version") else "runtime_version_unavailable",
            "runtime_version_failure_reason": "" if preflight.get("version") else "version command unavailable",
            "runtime_model": config.model or "auto",
            "runtime_provider": config.provider,
            "runtime_thinking_level": config.thinking_level or "default",
            "runtime_capabilities": list(capabilities_dict()),
            "runtime_sandbox_mode": "goodteam_worktree_or_project_root",
            "runtime_approval_policy": "unknown",
            "runtime_unsafe_mode": False,
            "runtime_policy_warning": True,
            "runtime_policy_warning_reason": "pi_has_no_builtin_permission_boundary",
            "runtime_transcript_path": str(protocol_path),
            "runtime_events_path": str(events_path),
            "runtime_session_metadata_path": str(metadata_path),
            "stdout_path": str(stdout_path),
            "stderr_path": str(stderr_path),
            "result_path": str(result_path),
        }
        base_extra = {
            **({"method_items": method_input.provider.describe(method_input.ref)["items"],
                "method_input_status": "prepared"} if method_input is not None else {}),
            "command": command,
            "model": config.model or "auto",
            "preflight": preflight,
            **runtime_evidence,
            "invocation_evidence": {
                **runtime_evidence,
                "kind": "session_runtime",
                "provider": config.provider or "pi-configured",
                "external_invocation": bool(preflight.get("available")),
                "command_available": bool(preflight.get("available")),
                "reason": "Pi RPC session invocation attempted",
            },
        }
        stdout_path.write_text("", encoding="utf-8")
        stderr_path.write_text("", encoding="utf-8")
        if not preflight.get("ready"):
            summary = str(preflight.get("hint") or "Pi preflight failed")
            return self._write_status(
                job_root,
                job,
                "failed",
                summary,
                extra={**base_extra, "exit_code": None,
                       "invocation_evidence": {**base_extra["invocation_evidence"], "external_invocation": False,
                                               "reason": "Pi runtime was not started"},
                       "failure_class": "pi_not_installed" if not preflight.get("available") else "pi_preflight_failed"},
            )
        runtime = PiSessionRuntime(
            project_root=self.project_root,
            job_root=job_root,
            job=job,
            runtime_cwd=runtime_context.runtime_cwd,
            config=config,
            stderr_path=stderr_path,
            method_input=method_input,
            **({"prompt_authorizer": lambda send: self._launch_authorizer(job, send,
                cleanup=lambda rpc: rpc.close(abort=True))}
               if job.get("phase") == "project_running_observation" else {}),
        )
        stop_heartbeat = threading.Event()
        heartbeat_thread: threading.Thread | None = None
        running_summary = "Pi RPC session is running."
        started_at = self._now()
        prompt = None
        transport_ref = None
        try:
            startup_heartbeat = 0.0
            def startup_tick():
                nonlocal startup_heartbeat
                if time.monotonic() - startup_heartbeat >= 1.0:
                    self._write_status(job_root, job, "running", "Starting Pi session.",
                        extra={**base_extra, "started_at": started_at,
                               "pid": runtime.rpc.pid if runtime.rpc else None, "heartbeat_at": self._now()})
                    startup_heartbeat = time.monotonic()
                self._process_pi_controls(job_root, job, runtime)
            state = runtime.start_or_resume(tick=startup_tick, connection=connection)
            session_extra = {
                **base_extra,
                "started_at": started_at,
                "pid": runtime.rpc.pid if runtime.rpc else None,
                "heartbeat_at": self._now(),
                "pi_session_id": str(state.get("sessionId") or ""),
                "pi_session_file": _relative_session_evidence_path(state.get("sessionFile"), config.session_dir),
                "session_status": "running",
                "isStreaming": bool(state.get("isStreaming")),
                "isCompacting": bool(state.get("isCompacting")),
                "pendingMessageCount": int(state.get("pendingMessageCount") or 0),
            }
            if method_input is not None:
                base_extra["method_packages_status"] = "broker_available"
                session_extra.update(method_packages_status="broker_available")
            self._write_status(job_root, job, "running", running_summary, extra=session_extra)
            heartbeat_thread = threading.Thread(
                target=self._heartbeat_until_stopped,
                args=(job_root, job, stop_heartbeat),
                kwargs={"summary": running_summary, "extra": session_extra},
                daemon=True,
            )
            heartbeat_thread.start()
            if not runtime.already_settled:
                if method_input is None:
                    prompt = self._worker_prompt(job_root, job, model=config.model or "auto")
                    self._input_receipt(job_root, job, prompt, stage="transport_attempt")
                    transport_ref = self._memory_transport(job_root, job, prompt)
                else:
                    prompt = method_input.prompt()
                if str(job.get("worker_session_ref") or "").strip():
                    runtime.send_resume_prompt(prompt)
                else:
                    runtime.send_prompt(prompt)
                if method_input is not None:
                    base_extra["method_input_status"] = "prompt_acknowledged"
                    session_extra["method_input_status"] = "prompt_acknowledged"

            def tick() -> None:
                self._process_pi_controls(job_root, job, runtime)

            runtime.wait_until_settled(PI_OVERALL_TIMEOUT_SECONDS, tick=tick)
            self._fail_pending_pi_controls(job_root, job, "Pi session settled before RPC acknowledgement")
            stop_heartbeat.set()
            heartbeat_thread.join(timeout=1)
            if runtime.aborted:
                aborted = PiRpcError("Pi session was aborted (local or Runtime cancellation)")
                aborted.failure_class = "pi_aborted"
                raise aborted
            state = runtime.get_state()
            stats = runtime.get_session_stats()
            runtime.get_entries()
            assistant_text = runtime.get_last_assistant_text()
            if assistant_text:
                result_path.write_text(assistant_text.rstrip() + "\n", encoding="utf-8")
            else:
                result_path.write_text(
                    "# Worker Result\n\nStatus: completed-without-assistant-text\n\nPi settled but returned no assistant text. Inspect local Pi evidence files.\n",
                    encoding="utf-8",
                )
            stdout_path.write_text(
                json.dumps({"session_state": state, "session_stats": stats}, indent=2), encoding="utf-8"
            )
            metadata = runtime.store.read_metadata() or {}
            return _WorkerOutcome(self._write_status(
                job_root,
                job,
                "completed",
                "Pi RPC session settled successfully.",
                extra={
                    **base_extra,
                    "started_at": started_at,
                    "exit_code": 0,
                    "pid": runtime.rpc.pid if runtime.rpc else None,
                    "pi_session_id": str(metadata.get("session_id") or ""),
                    "pi_session_file": _relative_session_evidence_path(metadata.get("session_file"), config.session_dir),
                    "session_status": str(metadata.get("status") or "settled"),
                    "last_entry_cursor": str(metadata.get("last_entry_id") or ""),
                    "pi_session_stats": stats,
                    "process_alive": False,
                },
            ), prompt, transport_ref)
        except (PiRpcError, TimeoutError, ValueError, FileNotFoundError) as exc:
            self._fail_pending_pi_controls(job_root, job, f"Pi session stopped before RPC acknowledgement: {exc}")
            stop_heartbeat.set()
            if heartbeat_thread is not None:
                heartbeat_thread.join(timeout=1)
            failure_class = getattr(exc, "failure_class", "pi_overall_timeout" if isinstance(exc, TimeoutError) else "pi_session_mismatch")
            summary = f"Pi session failed [{failure_class}]: {exc}"
            result_path.write_text(f"# Worker Result\n\nStatus: failed\n\n{summary}\n", encoding="utf-8")
            metadata = runtime.store.read_metadata() or {}
            metadata.update({"status": "aborted" if runtime.aborted else "failed", "last_error": str(exc)})
            runtime.store.write_metadata(metadata)
            runtime.store.append_event("failure", {"failure_class": failure_class, "summary": str(exc)[:500]})
            return _WorkerOutcome(self._write_status(
                job_root,
                job,
                "failed",
                summary,
                extra={
                    **base_extra,
                    "started_at": started_at,
                    "exit_code": None,
                    "pid": runtime.rpc.pid if runtime.rpc else None,
                    "failure_class": failure_class,
                    "session_status": metadata.get("status", "failed"),
                    "process_alive": False,
                },
            ), prompt, transport_ref)
        finally:
            stop_heartbeat.set()
            if heartbeat_thread is not None and heartbeat_thread is not threading.current_thread():
                heartbeat_thread.join(timeout=1)
            runtime.close()

    def _process_pi_controls(
        self,
        job_root: Path,
        job: dict[str, Any],
        runtime: PiSessionRuntime,
    ) -> None:
        path = job_root / "pi_control_queue.jsonl"
        if not path.is_file():
            return
        states = self._pi_control_ack_states(job_root)
        lines = path.read_text(encoding="utf-8").splitlines()
        for raw in lines:
            control_id = ""
            control: dict[str, Any] = {}
            try:
                control = json.loads(raw)
                control_id = str(control.get("id") or "")
                if not control_id:
                    raise ValueError("Pi control command is missing an id")
                self._reconcile_pi_control_terminal_audit(job_root, job, control)
                states = self._pi_control_ack_states(job_root)
                current_state = str(states.get(control_id, {}).get("state") or "queued")
                if current_state in {"rpc_accepted", "failed"}:
                    self._record_pi_control_terminal(
                        job_root,
                        job,
                        control,
                        current_state,
                        error=str(states.get(control_id, {}).get("error") or ""),
                        states=states,
                    )
                    continue
                if current_state == "processing":
                    self._record_pi_control_terminal(
                        job_root,
                        job,
                        control,
                        "failed",
                        error="Pi control acknowledgement is ambiguous after worker restart",
                        states=states,
                    )
                    continue
                self._append_pi_control_ack(job_root, control_id, "processing")
                states[control_id] = {"state": "processing"}
                action = str(control.get("action") or "")
                if action in {"steer", "follow_up"}:
                    if getattr(runtime, "method_input", None) is not None:
                        runtime.method_input.prompt()  # Current methods may be revoked; Stop stays available.
                    # Incremental explicit controls are not a second initial
                    # dispatch, but still require the original capture to live.
                    self.admit_task_input(job_root.name, job)
                if action == "steer":
                    runtime.steer(str(control.get("message") or ""))
                elif action == "follow_up":
                    runtime.follow_up(str(control.get("message") or ""))
                elif action == "abort":
                    runtime.abort()
                else:
                    raise ValueError(f"unknown Pi control action: {action}")
                self._record_pi_control_terminal(
                    job_root,
                    job,
                    control,
                    "rpc_accepted",
                    states=states,
                )
                runtime.store.append_event(
                    "operator_control_accepted",
                    {
                        "control_id": control_id,
                        "action": action,
                        "actor": str(control.get("actor") or "cli"),
                        "source": str(control.get("source") or "cli"),
                        "job_id": str(job.get("id") or ""),
                        "execution_id": str(job.get("execution_id") or job.get("run_id") or ""),
                        "reason": str(control.get("reason") or ""),
                        **(
                            {
                                str(key): str(value)
                                for key, value in control.get("audit_context", {}).items()
                            }
                            if isinstance(control.get("audit_context"), dict)
                            else {}
                        ),
                    },
                )
            except (json.JSONDecodeError, PiRpcError, ValueError) as exc:
                if control_id:
                    self._record_pi_control_terminal(
                        job_root,
                        job,
                        control,
                        "failed",
                        error=str(exc)[:500],
                        states=states,
                    )
                runtime.store.append_event(
                    "operator_control_failed",
                    {"control_id": control_id, "error": str(exc)[:500]},
                )

    def _fail_pending_pi_controls(self, job_root: Path, job: dict[str, Any], error: str) -> None:
        path = job_root / "pi_control_queue.jsonl"
        if not path.is_file():
            return
        states = self._pi_control_ack_states(job_root)
        for raw in path.read_text(encoding="utf-8").splitlines():
            try:
                control = json.loads(raw)
            except json.JSONDecodeError:
                continue
            control_id = str(control.get("id") or "")
            self._reconcile_pi_control_terminal_audit(job_root, job, control)
            states = self._pi_control_ack_states(job_root)
            state = str(states.get(control_id, {}).get("state") or "queued")
            if not control_id:
                continue
            terminal_state = state if state in {"rpc_accepted", "failed"} else "failed"
            terminal_error = str(states.get(control_id, {}).get("error") or "") if state == "failed" else ""
            if state not in {"rpc_accepted", "failed"}:
                terminal_error = error[:500]
            self._record_pi_control_terminal(
                job_root,
                job,
                control,
                terminal_state,
                error=terminal_error,
                states=states,
            )

    def _record_pi_control_terminal(
        self,
        job_root: Path,
        job: dict[str, Any],
        control: dict[str, Any],
        state: str,
        *,
        error: str = "",
        states: dict[str, dict[str, Any]] | None = None,
    ) -> None:
        if state not in {"rpc_accepted", "failed"}:
            raise ValueError(f"Pi control terminal state is invalid: {state}")
        control_id = str(control.get("id") or "")
        if not control_id:
            return
        lock_fd = os.open(job_root / ".pi_control_terminal.lock", os.O_WRONLY | os.O_CREAT, 0o600)
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX)
            current_states = self._pi_control_ack_states(job_root)
            current = current_states.get(control_id, {})
            current_state = str(current.get("state") or "queued")
            audit = self._telegram_terminal_control(job_root, control_id)

            if audit is not None:
                audit_state = str(audit.get("control_state") or "")
                if current_state in {"rpc_accepted", "failed"} and current_state != audit_state:
                    raise ValueError("Pi control terminal acknowledgement conflicts with its Telegram audit")
                if (
                    current_state == audit_state == "failed"
                    and str(current.get("error") or "") != str(audit.get("error") or "")
                ):
                    raise ValueError("Pi control terminal acknowledgement error conflicts with its Telegram audit")
                if state != audit_state:
                    raise ValueError("Pi control terminal state conflicts with its durable Telegram audit")
                state = audit_state
                error = str(audit.get("error") or "")
                if current_state not in {"rpc_accepted", "failed"}:
                    self._append_pi_control_ack(job_root, control_id, state, error=error)
                    current_states[control_id] = {
                        "control_id": control_id,
                        "state": state,
                        **({"error": error} if error else {}),
                    }
            elif current_state in {"rpc_accepted", "failed"}:
                if state != current_state:
                    raise ValueError("Pi control terminal state conflicts with its durable acknowledgement")
                state = current_state
                error = str(current.get("error") or "")
            else:
                self._append_pi_control_ack(job_root, control_id, state, error=error)
                current_states[control_id] = {
                    "control_id": control_id,
                    "state": state,
                    **({"error": error} if error else {}),
                }

            if states is not None:
                states[control_id] = current_states[control_id]
            if str(control.get("source") or "") != "telegram" or audit is not None:
                return
            audit_context = control.get("audit_context", {})
            payload = {
                **(
                    {str(key): str(value) for key, value in audit_context.items()}
                    if isinstance(audit_context, dict)
                    else {}
                ),
                "recorded_at": self._now(),
                "event": "telegram_runtime_control",
                "project_key": str(job.get("project_key") or ""),
                "job_id": str(job.get("id") or ""),
                "execution_id": str(job.get("execution_id") or job.get("run_id") or ""),
                "action": str(control.get("action") or ""),
                "control_id": control_id,
                "control_state": state,
                "actor_ref": str(control.get("actor") or ""),
            }
            if error:
                payload["error"] = error[:500]
            self._append_jsonl(job_root / "pi_events.jsonl", payload)
        finally:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
            os.close(lock_fd)

    def _reconcile_pi_control_terminal_audit(
        self,
        job_root: Path,
        job: dict[str, Any],
        control: dict[str, Any],
    ) -> None:
        if str(control.get("source") or "") != "telegram":
            return
        control_id = str(control.get("id") or "")
        if not control_id:
            return
        audit = self._telegram_terminal_control(job_root, control_id)
        if audit is None:
            return
        self._record_pi_control_terminal(
            job_root,
            job,
            control,
            str(audit.get("control_state") or ""),
            error=str(audit.get("error") or ""),
        )

    @staticmethod
    def _telegram_terminal_control(job_root: Path, control_id: str) -> dict[str, Any] | None:
        path = job_root / "pi_events.jsonl"
        if not path.is_file():
            return None
        matches: list[dict[str, Any]] = []
        for raw in path.read_text(encoding="utf-8").splitlines():
            try:
                event = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if (
                event.get("event") == "telegram_runtime_control"
                and event.get("control_state") in {"rpc_accepted", "failed"}
                and str(event.get("control_id") or "") == control_id
            ):
                matches.append(event)
        if len(matches) > 1:
            raise ValueError("Telegram control has multiple durable terminal audit events")
        return matches[0] if matches else None

    def _pi_control_ack_states(self, job_root: Path) -> dict[str, dict[str, Any]]:
        path = job_root / "pi_control_acks.jsonl"
        if not path.is_file():
            return {}
        states: dict[str, dict[str, Any]] = {}
        for raw in path.read_text(encoding="utf-8").splitlines():
            try:
                record = json.loads(raw)
            except json.JSONDecodeError:
                continue
            control_id = str(record.get("control_id") or "")
            if control_id:
                states[control_id] = record
        return states

    def _append_pi_control_ack(
        self,
        job_root: Path,
        control_id: str,
        state: str,
        *,
        error: str = "",
    ) -> None:
        payload = {
            "control_id": control_id,
            "state": state,
            "recorded_at": self._now(),
        }
        if error:
            payload["error"] = error
        self._append_jsonl(job_root / "pi_control_acks.jsonl", payload)

    @staticmethod
    def _append_jsonl(path: Path, payload: dict[str, Any]) -> None:
        encoded = (json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            os.write(fd, encoded)
            os.fsync(fd)
        finally:
            os.close(fd)

    def session_status(self, job_id: str) -> dict[str, Any]:
        job_root, job = self._session_job(job_id)
        status = self._read_json(job_root / "status.json") if (job_root / "status.json").is_file() else {}
        metadata = self._read_json(job_root / "pi_session.json") if (job_root / "pi_session.json").is_file() else {}
        return {
            "job_id": job_id,
            "execution_id": str(metadata.get("execution_id") or job.get("execution_id") or job.get("run_id") or ""),
            "pi_session_id": str(metadata.get("session_id") or ""),
            "session_status": str(metadata.get("status") or status.get("status") or "unknown"),
            "isStreaming": bool(metadata.get("isStreaming")),
            "isCompacting": bool(metadata.get("isCompacting")),
            "pendingMessageCount": int(metadata.get("pendingMessageCount") or 0),
            "model": str(metadata.get("model") or job.get("model") or "auto"),
            "provider": str(metadata.get("provider") or ""),
            "runtime_cwd": str(metadata.get("runtime_cwd") or status.get("runtime_cwd") or ""),
            "last_entry_cursor": str(metadata.get("last_entry_id") or ""),
            "heartbeat": str(status.get("heartbeat_at") or ""),
            "process_alive": (
                _pid_alive(status.get("pid"))
                and status.get("status") == "running"
                and not _is_stale_heartbeat(_heartbeat_reference(status))
            ),
        }

    def session_control(
        self,
        job_id: str,
        action: str,
        *,
        message: str = "",
        reason: str = "",
        actor: str = "cli",
        source: str = "cli",
        control_id: str = "",
        audit_context: dict[str, str] | None = None,
        wait_for_ack: bool = True,
    ) -> dict[str, Any]:
        job_root, job = self._session_job(job_id)
        if action in {"steer", "follow_up"}:
            self.admit_task_input(job_root.name, job)
        if action in {"steer", "follow_up"} and not message.strip():
            raise ValueError(f"{action} message must not be empty")
        requested_control_id = control_id.strip()
        if requested_control_id and (
            Path(requested_control_id).name != requested_control_id
            or not re.fullmatch(r"control-[A-Za-z0-9_-]{8,128}", requested_control_id)
        ):
            raise ValueError("control_id is invalid")
        if requested_control_id:
            existing = self._pi_control_request(job_root, requested_control_id)
            if existing is not None:
                if str(existing.get("action") or "") != action:
                    raise ValueError("control_id is already bound to another action")
                self._reconcile_pi_control_terminal_audit(job_root, job, existing)
                acknowledgement = self._pi_control_ack_states(job_root).get(requested_control_id, {})
                acknowledgement_state = str(acknowledgement.get("state") or "queued")
                if acknowledgement_state in {"rpc_accepted", "failed"}:
                    self._record_pi_control_terminal(
                        job_root,
                        job,
                        existing,
                        acknowledgement_state,
                        error=str(acknowledgement.get("error") or ""),
                    )
                return self._wait_for_pi_control_ack(
                    job_id,
                    job_root,
                    requested_control_id,
                    action,
                    idempotent=True,
                    timeout=None if wait_for_ack else 0,
                )

        status = self.session_status(job_id)
        if status["session_status"] != "running" or not status["process_alive"]:
            if action == "abort" and status["session_status"] == "aborted":
                return {**status, "accepted": True, "idempotent": True}
            raise ValueError(f"Pi session for job {job_id} is not active ({status['session_status']})")
        payload = {
            "id": requested_control_id or f"control-{uuid4()}",
            "created_at": self._now(),
            "action": action,
            "message": message,
            "reason": reason,
            "actor": actor,
            "source": source,
            "job_id": job_id,
            "execution_id": str(job.get("execution_id") or job.get("run_id") or ""),
        }
        if audit_context:
            payload["audit_context"] = {
                str(key): str(value)
                for key, value in audit_context.items()
                if value and key in {
                    "telegram_chat_id",
                    "telegram_message_id",
                    "telegram_user_id",
                    "command",
                    "project_key",
                }
            }
        self._append_jsonl(job_root / "pi_control_queue.jsonl", payload)
        return self._wait_for_pi_control_ack(job_id, job_root, payload["id"], action,
                                             timeout=None if wait_for_ack else 0)

    def session_control_result(self, job_id: str, control_id: str, action: str, *, wait_for_ack: bool = True) -> dict[str, Any]:
        """Wait for an existing control receipt only; never enqueue a command."""
        job_root, _job = self._session_job(job_id)
        request = self._pi_control_request(job_root, control_id)
        if not request or request.get("action") != action:
            raise ValueError("The original session control request is unavailable.")
        return self._wait_for_pi_control_ack(job_id, job_root, control_id, action, idempotent=True,
                                             timeout=None if wait_for_ack else 0)

    def _pi_control_request(self, job_root: Path, control_id: str) -> dict[str, Any] | None:
        path = job_root / "pi_control_queue.jsonl"
        if not path.is_file():
            return None
        matches: list[dict[str, Any]] = []
        for raw in path.read_text(encoding="utf-8").splitlines():
            try:
                record = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if str(record.get("id") or "") == control_id:
                matches.append(record)
        if len(matches) > 1:
            raise ValueError("Pi control identity is ambiguous within the worker job")
        return matches[0] if matches else None

    def find_project_session_control(
        self,
        control_id: str,
        *,
        project_key: str,
    ) -> tuple[str, dict[str, Any]] | None:
        matches: list[tuple[str, dict[str, Any]]] = []
        for job in self.list_jobs():
            if str(job.get("adapter") or "") not in SESSION_BACKENDS:
                continue
            if str(job.get("project_key") or "") != project_key:
                continue
            job_id = str(job.get("id") or "")
            request = self._pi_control_request(self.root / job_id, control_id)
            if request is not None:
                matches.append((job_id, request))
        if len(matches) > 1:
            raise ValueError("Telegram control identity is ambiguous within the configured project")
        return matches[0] if matches else None

    def find_session_control(
        self,
        control_id: str,
        *,
        project_key: str,
        run_id: str | None = None,
    ) -> tuple[str, dict[str, Any]] | None:
        """Compatibility wrapper; Telegram control lookup must be project-wide."""
        if run_id is not None:
            raise ValueError("run-scoped Telegram control lookup is unsafe")
        return self.find_project_session_control(control_id, project_key=project_key)

    def _wait_for_pi_control_ack(
        self,
        job_id: str,
        job_root: Path,
        control_id: str,
        action: str,
        *,
        idempotent: bool = False,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        if timeout is None:
            timeout = float(os.getenv("GOODTEAM_PI_CONTROL_ACK_TIMEOUT", "5"))
        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            acknowledgement = self._pi_control_ack_states(job_root).get(control_id, {})
            state = str(acknowledgement.get("state") or "queued")
            if state == "rpc_accepted":
                return {
                    **self.session_status(job_id),
                    "accepted": True,
                    "control_id": control_id,
                    "action": action,
                    "control_state": state,
                    "idempotent": idempotent,
                }
            if state == "failed":
                return {
                    **self.session_status(job_id),
                    "accepted": False,
                    "control_id": control_id,
                    "action": action,
                    "control_state": state,
                    "error": str(acknowledgement.get("error") or "Pi rejected the control command"),
                    "idempotent": idempotent,
                }
            if time.monotonic() >= deadline:
                break
            time.sleep(0.02)
        return {
            **self.session_status(job_id),
            "accepted": False,
            "control_id": control_id,
            "action": action,
            "control_state": state,
            "idempotent": idempotent,
        }

    def _session_job(self, job_id: str) -> tuple[Path, dict[str, Any]]:
        if not job_id or Path(job_id).name != job_id:
            raise ValueError("job_id is invalid")
        job_root = self.root / job_id
        path = job_root / "job.json"
        if not path.is_file():
            raise ValueError(f"Worker job not found: {job_id}")
        job = self._read_json(path)
        from goodteam_os.skills.worker_requests import reject_unverified_runtime_entry

        method_input = None
        if job.get("method_loading_mode") in {"ordinary_pi_methods.v1", "manager_pi_methods.v1", "readonly_pi_methods.v1"}:
            from goodteam_os.skills.pi_methods import PiMethodInput
            method_input = PiMethodInput(self, job_id, prepare=False)
        reject_unverified_runtime_entry(job_root, job, method_input=method_input)
        if str(job.get("adapter")) not in SESSION_BACKENDS:
            raise ValueError(f"Worker job {job_id} is not a persistent-session backend")
        return job_root, job

    def _memory_citations_from_pickup_packet(self, job_root: Path) -> list[str]:
        return list(self._validated_worker_memory(job_root).citations)

    def _attach_sandbox_context(
        self,
        job_root: Path,
        job: dict[str, Any],
        sandbox_context: dict[str, Any],
    ) -> dict[str, Any]:
        safe_context = _worker_safe_sandbox_context(sandbox_context)
        updated = {**job, "sandbox_context": safe_context}
        self._write_json(job_root / "sandbox_context.json", safe_context)
        self._write_json(job_root / "job.json", updated)
        return updated

    def _write_back_memory(self, job_root: Path, job: dict[str, Any]) -> dict[str, Any]:
        from goodteam_os.memory_storage import read_bytes
        from goodteam_os.memory_writeback import write_back_events

        result_bytes = read_bytes(job_root / "result.md", maximum=8 * 1024 * 1024)
        if result_bytes is None:
            raise ValueError("memory_writeback_result_missing")
        result_text = result_bytes.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
        status, receipt = write_back_events(RoleMemoryStore(self.project_root), str(job["role"]),
            items=parse_categorized_result_sections(result_text), source=f"{job['id']}/result.md", result_bytes=result_bytes)
        return _WritebackOutcome(status, receipt)

    def _write_back_provenance(self, job_root: Path, job: dict[str, Any]) -> dict[str, Any]:
        source = f"{job['id']}/provenance"
        task_excerpt = ""
        task_path = job_root / "task.md"
        if task_path.is_file():
            task_text = task_path.read_text(encoding="utf-8")
            task_excerpt = " ".join(task_text.split())
            if len(task_excerpt) > 200:
                task_excerpt = f"{task_excerpt[:200].rstrip()}..."
        if not task_excerpt:
            task_excerpt = "(task unavailable)"

        status = str(job.get("status", "completed"))
        failure_class = str(job.get("failure_class", "")).strip()
        failure_segment = f", failure_class={failure_class}" if failure_class else ""
        task_source = str(job.get("task_source", "")).strip()
        constraints_source = str(job.get("constraints_source", "")).strip()
        research_report_source = str(job.get("research_report_source", "")).strip()
        source_segments = []
        if task_source:
            source_segments.append(f"task_source={task_source}")
        if constraints_source:
            source_segments.append(f"constraints_source={constraints_source}")
        if research_report_source:
            source_segments.append(f"research_report_source={research_report_source}")
        source_segment = f" Sources: {'; '.join(source_segments)}." if source_segments else ""
        text = (
            f"Dispatched job {job['id']} (run {job['run_id']}, adapter={job['adapter']}, model={job['model']}) "
            f"for task: {task_excerpt}. Outcome: {status}{failure_segment}.{source_segment}"
        )

        from goodteam_os.memory_storage import read_bytes
        from goodteam_os.memory_writeback import write_back_events

        result_bytes = read_bytes(job_root / "result.md", maximum=8 * 1024 * 1024)
        if result_bytes is None:
            raise ValueError("memory_writeback_result_missing")
        status, receipt = write_back_events(RoleMemoryStore(self.project_root), str(job["role"]),
            items=[("short-term", text)], source=source, result_bytes=result_bytes, include_parsed=False)
        return _WritebackOutcome(status, receipt)

    def _complete_noop(self, job_root: Path, job: dict[str, Any]) -> dict[str, Any]:
        from goodteam_os.skills.worker_requests import reject_unverified_runtime_entry

        reject_unverified_runtime_entry(job_root, job)
        summary = "Completed by noop adapter. No external CLI was invoked."
        (job_root / "result.md").write_text(f"# Worker Result\n\n{summary}\n", encoding="utf-8")
        return self._write_status(job_root, job, "completed", summary)

    def _complete_fake(self, job_root: Path, job: dict[str, Any]) -> dict[str, Any]:
        from goodteam_os.skills.worker_requests import reject_unverified_runtime_entry

        reject_unverified_runtime_entry(job_root, job)
        summary = "Completed by fake smoke adapter. No external CLI was invoked."
        (job_root / "result.md").write_text(
            f"# Worker Result\n\nStatus: pass\n\n{summary}\n",
            encoding="utf-8",
        )
        return self._write_status(job_root, job, "completed", summary)

    def _wait_for_human(self, job_root: Path, job: dict[str, Any]) -> dict[str, Any]:
        from goodteam_os.skills.worker_requests import reject_unverified_runtime_entry

        reject_unverified_runtime_entry(job_root, job)
        summary = "Fill result.md manually, then update status.json when ready."
        return self._write_status(job_root, job, "needs_review", summary)

    def _run_role_codex(self, job_root, job, *, method_input):
        method_input.validate(job_root, job)
        with tempfile.TemporaryDirectory(prefix="goodteam-codex-methods-") as directory:
            package_root = Path(directory).resolve()
            method_input.provider.materialize(method_input.ref, package_root)
            return self._run_cli_backend(job_root, job, CLI_BACKENDS["codex"],
                                         method_input=method_input, package_root=package_root)

    def _run_cli_backend(
        self,
        job_root: Path,
        job: dict[str, Any],
        spec: "CliBackendSpec",
        *,
        method_input=None,
        package_root: Path | None = None,
    ) -> dict[str, Any]:
        """Run a registered coding CLI with the job's workspace and policy."""
        from goodteam_os.skills.worker_requests import reject_unverified_runtime_entry

        reject_unverified_runtime_entry(job_root, job, method_input=method_input)
        if method_input is not None and (job.get("method_loading_mode") != READONLY_CODEX_METHODS
                                         or spec is not CLI_BACKENDS["codex"] or package_root is None):
            raise ValueError("Role method input requires its original read-only Codex runtime.")
        task_input = self._admit_input_dispatch(job_root, job)
        binary = which(spec.which_name) or spec.default_path()
        connection = None
        if spec.which_name == "codex":
            providers = ProviderStore()
            resolve = providers.resolve_worker if task_input is None else providers.resolve
            connection = resolve(job.get("provider_connection"))
        raw = str(job.get("model", ""))
        bare = raw.split(":", 1)[1].strip() if ":" in raw else raw.strip()
        model = bare or (connection or {}).get("model") or spec.model_default
        result_path = job_root / "result.md"
        runtime_context = (method_input.runtime_context() if method_input is not None
                           else self._worker_runtime_cwd(job))
        preflight = _cli_preflight(spec, binary, model)
        adapter = str(job["adapter"])
        execution_policy = str(job.get("execution_policy") or "standard")
        command = spec.build_command(binary, model, runtime_context.runtime_cwd, result_path)
        if adapter == "codebuddy":
            try:
                if task_input is not None or runtime_context.runtime_workspace_mode != "dispatch_isolated":
                    raise ValueError("CodeBuddy Code requires an ordinary task in an isolated dispatch workspace.")
                worker_env = codebuddy_worker.worker_environment(runtime_context.runtime_cwd)
                command += codebuddy_worker.file_tool_options(runtime_context.runtime_cwd, read_only=execution_policy == "read_only")
            except ValueError as exc:
                return self._write_status(job_root, job, "failed", str(exc), extra={"preflight": preflight,
                    "invocation_evidence": {"kind": "unavailable", "adapter": adapter, "provider": "tencent",
                                            "external_invocation": False, "reason": str(exc)}})
        else:
            from goodteam_os.project_environment import runtime_environment

            worker_env = self._worker_env(job_root, spec, runtime_context.runtime_cwd)
            binding = (method_input.workspace_context if method_input is not None else job.get("sandbox_context")) or {}
            worker_env = runtime_environment(binding.get("project_environment"),
                                             worker_env or provider_environment(), workspace=runtime_context.runtime_cwd)
            command = _command_with_execution_policy(command, adapter=adapter, execution_policy=execution_policy)
        pythonpath_workspace_src = adapter != "codebuddy" and (runtime_context.runtime_cwd / "src").is_dir()
        if connection:
            worker_env[PROVIDER_KEY_ENV] = connection["api_key"]
            preflight["auth_present"] = bool(connection["api_key"])
        command = _command_with_reasoning_depth(
            command,
            adapter=adapter,
            reasoning_depth=str(job.get("reasoning_depth", "") or ""),
        )
        if connection:
            index = command.index("-")
            command[index:index] = codex_connection_arguments(connection)
        if adapter == "codex" and "--ignore-user-config" not in command:
            # Codex resolves this path against CODEX_HOME, which is isolated
            # per job. Keep the trusted local catalog bound to its source home.
            source_home = Path(os.environ.get("CODEX_HOME") or "~/.codex").expanduser()
            config = source_home / "config.toml"
            if config.is_file():
                with config.open("rb") as handle:
                    catalog = tomllib.load(handle).get("model_catalog_json")
                if isinstance(catalog, str) and catalog and not Path(catalog).is_absolute():
                    catalog_path = str((source_home / catalog).resolve())
                    index = command.index("-")
                    command[index:index] = ["-c", f"model_catalog_json={json.dumps(catalog_path)}"]
        sandbox_mode = os.environ.get("GOODTEAM_CODEX_SANDBOX_MODE", "")
        if adapter == "codex" and sandbox_mode:
            if sandbox_mode not in {"workspace-write", "read-only"}:
                raise ValueError("GOODTEAM_CODEX_SANDBOX_MODE must be workspace-write or read-only.")
            if str(job.get("execution_policy", "standard")) != "read_only":
                command = [value for value in command if value != "--dangerously-bypass-approvals-and-sandbox"]
                if "--sandbox" in command:
                    index = command.index("--sandbox")
                    del command[index:index + 2]
                prompt_index = command.index("-")
                command[prompt_index:prompt_index] = ["--sandbox", sandbox_mode, "-c", 'approval_policy="never"']
        runtime_evidence = {
            **({"provider_connection": {key: connection[key] for key in
                ("id", "revision", "name", "protocol", "base_url")}} if connection else {}),
            **_worker_runtime_evidence(
                runtime_context,
                pythonpath_workspace_src=pythonpath_workspace_src,
            ),
            **_cli_runtime_evidence(
                adapter=adapter,
                spec=spec,
                binary=binary,
                model=model,
                command=command,
                preflight=preflight,
                result_path=result_path,
                detect_version=True,
            ),
        }
        if not preflight[f"{spec.which_name}_available"]:
            return self._write_status(
                job_root,
                job,
                "failed",
                spec.not_available_message,
                extra={
                    "command": command,
                    "model": model,
                    "exit_code": None,
                    "preflight": preflight,
                    **runtime_evidence,
                    "invocation_evidence": runtime_evidence,
                },
            )
        config_directory = (
            tempfile.TemporaryDirectory(prefix="goodteam-codebuddy-") if adapter == "codebuddy" else nullcontext()
        )
        terminal_options = (codebuddy_worker.terminal_options(runtime_context.runtime_cwd,
                            read_only=execution_policy == "read_only", root_identity=runtime_context.root_identity,
                            git_common=runtime_context.git_common) if adapter == "codebuddy" else nullcontext([]))
        with config_directory as config, terminal_options as options:
            if config:
                worker_env["CODEBUDDY_CONFIG_DIR"] = config
            return self._run_cli_worker(
                job_root,
                job,
                command=[*command, *options],
                model=model,
                preflight=preflight,
                label=spec.label,
                capture=spec.capture,
                summarize=spec.summarize,
                prompt_via=spec.prompt_via,
                worker_env=worker_env,
                runtime_context=runtime_context,
                runtime_evidence=runtime_evidence,
                use_pty=spec.needs_pty,
                method_input=method_input,
                package_root=package_root,
                result_from_stdout=spec.result_from_stdout,
                timeout_seconds=(CLI_WORKER_TIMEOUT_SECONDS if task_input is not None else
                                 _cli_worker_timeout_seconds(job.get("cli_timeout_seconds", CLI_WORKER_TIMEOUT_SECONDS))),
            )

    def _run_native_correction(self, job_root, job):
        """No legacy command builder, auth projection, default model or retry."""
        value = self.admit_task_input(job_root.name, job)
        authority = self._input_store(value)
        admission = self._codex_correction_admission
        binding = admission.check(authority, value)
        spec = admission.command()
        return self._run_cli_worker(job_root, job, command=list(spec["command"]),
            model=binding["model_requested"], preflight={"available": True, "native_runtime": binding},
            label="Trusted native Codex correction", capture="stdout", summarize=_codex_summary,
            worker_env=spec["environment"], timeout_seconds=binding["max_seconds"],
            runtime_evidence={"kind": "trusted_native_correction", "external_invocation": True,
                              "native_runtime": binding, "provider_receipt": "unknown"})

    def _worker_runtime_cwd(self, job: dict[str, Any]) -> WorkerRuntimeContext:
        context = job.get("sandbox_context")
        if not isinstance(context, dict) or not context.get("available"):
            return WorkerRuntimeContext(
                runtime_cwd=self.project_root,
                workspace_context_available=False,
                workspace_cwd_fallback=False,
                workspace_cwd_fallback_reason="",
                runtime_workspace_mode="project_root",
                runtime_workspace_status="none",
            )
        workspace_path = Path(str(context.get("workspace_path", "")))
        workspace_mode = str(context.get("mode") or "workspace")
        workspace_status = str(context.get("status") or "unknown")
        directory_snapshot = False
        workspace_binding = {}
        if workspace_mode == "dispatch_isolated":
            from goodteam_os.dispatch_workspace import DirectoryDispatchWorkspace, prepare_dispatch_workspace

            workspace = prepare_dispatch_workspace(self.project_root, str(context.get("execution_id", "")),
                                                   None)
            if (str(context.get("sandbox_id", "")) != str(job["id"])
                    or workspace.workspace(str(job["id"])) != workspace_path
                    or context.get("worker_setup") != workspace.metadata.get("worker_setup")):
                raise ValueError("dispatch_workspace_mismatch")
            if job.get("adapter") == "codebuddy":
                workspace_binding = workspace.metadata["jobs"][job["id"]]
            directory_snapshot = isinstance(workspace, DirectoryDispatchWorkspace)
            if directory_snapshot:
                if job.get("execution_policy") != "read_only":
                    raise ValueError("Directory snapshot workspaces require read-only Worker execution.")
                workspace.require_original_input(job["id"])
        if directory_snapshot or _is_repo_workspace(workspace_path):
            git_common = workspace_binding.get("git_identity", {}).get("common")
            return WorkerRuntimeContext(
                runtime_cwd=workspace_path,
                workspace_context_available=True,
                workspace_cwd_fallback=False,
                workspace_cwd_fallback_reason="",
                runtime_workspace_mode=workspace_mode,
                runtime_workspace_status=workspace_status,
                root_identity=workspace_binding.get("root_identity"),
                git_common=Path(git_common) if git_common else None,
            )
        if workspace_mode == "dispatch_isolated":
            raise ValueError("dispatch_workspace_unavailable")
        return WorkerRuntimeContext(
            runtime_cwd=self.project_root,
            workspace_context_available=True,
            workspace_cwd_fallback=True,
            workspace_cwd_fallback_reason="workspace_missing_or_not_repo",
            runtime_workspace_mode=workspace_mode,
            runtime_workspace_status=workspace_status,
        )

    def _worker_env(self, job_root: Path, spec: "CliBackendSpec", runtime_cwd: Path) -> dict[str, str] | None:
        workspace_src = runtime_cwd / "src"
        needs_pythonpath = workspace_src.is_dir()
        if not spec.isolated_home and not needs_pythonpath and not any(
                key in os.environ for key in ("GOODTEAM_DATABASE_URL", "GOODTEAM_TEST_DATABASE_URL")):
            return None
        worker_env = provider_environment()
        if spec.isolated_home:
            isolated_home = self._prepare_isolated_codex_home(job_root)
            worker_env["CODEX_HOME"] = str(isolated_home)
        if needs_pythonpath:
            existing = worker_env.get("PYTHONPATH", "")
            worker_env["PYTHONPATH"] = str(workspace_src) if not existing else f"{workspace_src}{os.pathsep}{existing}"
        return worker_env

    def _prepare_isolated_codex_home(self, job_root: Path) -> Path:
        source_home = Path(os.environ.get("CODEX_HOME") or "~/.codex").expanduser()
        isolated_home = job_root / ".codex-home"
        isolated_home.mkdir(parents=True, exist_ok=True)
        for entry_name in CODEX_ISOLATED_HOME_ALLOWED_ENTRIES:
            source_path = source_home / entry_name
            if not source_path.exists():
                continue
            target_path = isolated_home / entry_name
            if target_path.exists() or target_path.is_symlink():
                continue
            try:
                target_path.symlink_to(source_path)
            except OSError:
                copy2(source_path, target_path)
        return isolated_home

    def _run_cli_worker(
        self,
        job_root: Path,
        job: dict[str, Any],
        *,
        command: list[str],
        model: str,
        preflight: dict[str, Any],
        label: str,
        capture: str,
        summarize: Any,
        prompt_via: str = "stdin",
        worker_env: dict[str, str] | None = None,
        runtime_context: WorkerRuntimeContext | None = None,
        runtime_evidence: dict[str, Any] | None = None,
        timeout_seconds: int = 1800,
        use_pty: bool = False,
        method_input=None,
        package_root: Path | None = None,
        result_from_stdout: Callable[[str], str] | None = None,
    ) -> dict[str, Any]:
        """Run an agentic coding CLI (codex/claude) over the job protocol files.

        ``capture`` controls where the worker result comes from: ``output_file``
        means the CLI wrote it (codex ``--output-last-message``); ``stdout`` means
        the final message is printed to stdout (claude ``-p``)."""
        from goodteam_os.skills.worker_requests import reject_unverified_runtime_entry

        reject_unverified_runtime_entry(job_root, job, method_input=method_input)
        if method_input is not None and (job.get("method_loading_mode") != READONLY_CODEX_METHODS
                                         or package_root is None or use_pty):
            raise ValueError("Role method input requires the read-only Codex pipe transport.")
        task_input = self._admit_input_dispatch(job_root, job)
        from goodteam_os.execution.correction_input import CorrectionAttemptInput
        correction = isinstance(task_input, CorrectionAttemptInput)
        if correction:
            if use_pty or os.name != "posix":
                raise ValueError("correction_transport_unsupported")
            authority = self._input_store(task_input)
            timeout_seconds = min(timeout_seconds, task_input.to_dict()["max_seconds"],
                                  int(authority.assert_dispatchable(task_input)))
            if timeout_seconds < 1:
                raise ValueError("correction_time_budget_exhausted")
            if self._codex_correction_admission is not None:
                timeout_seconds = min(timeout_seconds, self._codex_correction_admission.policy["max_seconds"])
                selected = self._codex_correction_admission.command()
                if (tuple(command) != selected["command"] or worker_env != selected["environment"]
                        or model != self._codex_correction_admission.policy["model"]
                        or prompt_via != "stdin" or capture != "stdout"):
                    raise ValueError("correction_native_command_mismatch")
        result_path = job_root / "result.md"
        stdout_path = job_root / "stdout.txt"
        stderr_path = job_root / "stderr.txt"
        runtime_context = runtime_context or self._worker_runtime_cwd(job)
        if correction and runtime_context.runtime_cwd != authority.check_runtime_context(task_input, job):
            raise ValueError("correction_workspace_mismatch")
        runtime_evidence = runtime_evidence or _worker_runtime_evidence(
            runtime_context,
            pythonpath_workspace_src=(runtime_context.runtime_cwd / "src").is_dir(),
        )
        runtime_evidence = _ensure_cli_runtime_evidence(
            job=job,
            runtime_evidence=runtime_evidence,
            command=command,
            model=model,
            preflight=preflight,
            result_path=result_path,
        )
        runtime_evidence = {
            **runtime_evidence,
            **_runtime_artifact_paths(stdout_path=stdout_path, stderr_path=stderr_path, result_path=result_path),
        }
        prompt = (method_input.prompt(package_root=package_root) if method_input is not None
                  else self._worker_prompt(job_root, job, model=model))
        process_command = _command_with_prompt(command, prompt, prompt_via=prompt_via)
        process_input = None if prompt_via == "arg" else prompt
        started_at = self._now()
        provider_key = (worker_env or {}).get(PROVIDER_KEY_ENV, "")
        secret_values = [provider_key] if provider_key else []
        if job.get("adapter") == "codebuddy":
            secret_values.extend(value for name in codebuddy_worker.AUTH_ENV if (value := (worker_env or {}).get(name)))

        def safe_output(value):
            text = value or ""
            for secret in secret_values:
                text = text.replace(secret, "[REDACTED]")
            return text

        def observed_usage(stdout, status):
            if job.get("adapter") != "codex" or "--json" not in command or capture != "output_file":
                return {}
            return record_codex_usage(job, model=model, provider=runtime_evidence.get("provider_connection", {}),
                                      started_at=started_at, status=status, stdout=stdout)

        running_summary = f"{label} is running."
        native_events = job.get("adapter") == "codex" and "--json" in command and not correction
        base_extra = {
            **({"method_items": method_input.provider.describe(method_input.ref)["items"],
                "method_packages_status": "materialized", "method_input_status": "prepared"}
               if method_input is not None else {}),
            "command": process_command,
            "model": model,
            "started_at": started_at,
            "stdout_path": str(stdout_path),
            "stderr_path": str(stderr_path),
            "result_path": str(result_path),
            "preflight": preflight,
            **runtime_evidence,
            "invocation_evidence": runtime_evidence,
        }
        if native_events:
            base_extra.update(runtime_events_path=str(job_root / "native_events.jsonl"),
                              runtime_capabilities=["event_stream", "abort"])
        stdout_path.write_text("", encoding="utf-8")
        stderr_path.write_text("", encoding="utf-8")
        process: subprocess.Popen[str] | None = None
        if job.get("role") == "implementation" and "release-notes.md" in job.get("expected_artifacts", []):
            # The final-response transport owns this file, outside the Worker
            # workspace. Never reuse an earlier attempt's release document.
            result_path.write_text("", encoding="utf-8")
            (job_root / "release-notes.md").unlink(missing_ok=True)
        stop_heartbeat = threading.Event()
        returncode = 1
        transport_ref = None
        try:
            if correction:
                timeout_seconds = min(timeout_seconds, int(authority.assert_dispatchable(task_input)))
                if timeout_seconds < 1:
                    raise ValueError("correction_time_budget_exhausted")
            base_extra["timeout_seconds"] = timeout_seconds
            self._input_receipt(job_root, job, prompt, stage="transport_attempt")
            if use_pty and self._launch_authorizer is not None:
                raise ValueError("Guarded Manager launch requires the pipe transport.")
            if use_pty:
                # The PTY path manages its own child process internally; we don't
                # hold a Popen here. Status starts running before the (blocking) run.
                running_extra = {**base_extra, "exit_code": None, "timeout_seconds": timeout_seconds, "pid": None}
                self._write_status(
                    job_root,
                    job,
                    "running",
                    running_summary,
                    extra={**running_extra, "heartbeat_at": self._now()},
                )
                heartbeat_thread = threading.Thread(
                    target=self._heartbeat_until_stopped,
                    args=(job_root, job, stop_heartbeat),
                    kwargs={"summary": running_summary, "extra": running_extra},
                    daemon=True,
                )
                heartbeat_thread.start()
                transport_ref = self._memory_transport(job_root, job, prompt)
                returncode, stdout, stderr = _run_command_in_pty(
                    process_command,
                    cwd=runtime_context.runtime_cwd,
                    env=worker_env,
                    process_input=process_input,
                    timeout_seconds=timeout_seconds,
                )
            else:
                transport_ref = self._memory_transport(job_root, job, prompt)
                if correction:
                    authority.check_native_current(task_input)
                def launch():
                    if method_input is not None:
                        method_input.provider.private_input(method_input.ref)
                    return subprocess.Popen(
                        process_command, cwd=runtime_context.runtime_cwd, env=worker_env,
                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                        text=True, start_new_session=True)
                process = self._launch_authorizer(job, launch) if self._launch_authorizer is not None else launch()
                if method_input is not None:
                    base_extra["method_input_status"] = "transport_attempted"
                running_extra = {**base_extra, "exit_code": None, "timeout_seconds": timeout_seconds, "pid": process.pid}
                self._write_status(
                    job_root,
                    job,
                    "running",
                    running_summary,
                    extra={**running_extra, "heartbeat_at": self._now()},
                )
                heartbeat_thread = threading.Thread(
                    target=self._heartbeat_until_stopped,
                    args=(job_root, job, stop_heartbeat),
                    kwargs={"summary": running_summary, "extra": running_extra},
                    daemon=True,
                )
                heartbeat_thread.start()
                if correction:
                    from goodteam_os.execution.correction_loop import CorrectionLoopService
                    from goodteam_os.execution.correction_process import communicate_correction
                    loop = CorrectionLoopService(self.project_root)
                    def check_current():
                        loop.admit_worker_dispatch(task_input)
                        authority.check_native_current(task_input)
                    stdout, stderr = communicate_correction(process, process_input, seconds=timeout_seconds,
                        check_current=check_current)
                elif native_events:
                    from goodteam_os.native_worker_events import communicate_native_worker

                    stdout, stderr = communicate_native_worker(process, process_input, timeout=timeout_seconds,
                        job_root=job_root, job=job, redact=safe_output)
                else:
                    stdout, stderr = process.communicate(input=process_input, timeout=timeout_seconds)
                returncode = int(process.returncode if process.returncode is not None else 1)
        except NativeWorkerAborted as exc:
            stop_heartbeat.set()
            stdout_path.write_text(safe_output(exc.stdout), encoding="utf-8")
            stderr_path.write_text(safe_output(exc.stderr), encoding="utf-8")
            result_path.write_text("Worker stopped by its owner. Result acceptance remains pending.\n", encoding="utf-8")
            return _WorkerOutcome(self._write_status(job_root, job, "aborted", "Native Worker stopped.",
                extra={**base_extra, "exit_code": process.returncode, "termination_confirmed": True}), prompt, transport_ref)
        except subprocess.TimeoutExpired as exc:
            stop_heartbeat.set()
            partial_stdout = safe_output(_timeout_text(exc.output))
            stdout_path.write_text(partial_stdout, encoding="utf-8")
            stderr_path.write_text(safe_output(_timeout_text(exc.stderr)), encoding="utf-8")
            if process is not None and not correction:
                from goodteam_os.skills.review_process import _terminate

                # Do not publish a terminal result or permit retry until the
                # tools launched by this ordinary Worker have also stopped.
                try:
                    _terminate(process)
                finally:
                    for stream in (process.stdin, process.stdout, process.stderr):
                        if stream is not None:
                            stream.close()
            summary = f"{label} timed out after {timeout_seconds} seconds."
            result_path.write_text(
                f"# Worker Result\n\nStatus: failed\n\n{summary}\n",
                encoding="utf-8",
            )
            return _WorkerOutcome(self._write_status(
                job_root,
                job,
                "failed",
                summary,
                extra={**base_extra, "exit_code": None, "timeout_seconds": timeout_seconds,
                       **observed_usage(partial_stdout, "failed")},
            ), prompt, transport_ref)
        finally:
            stop_heartbeat.set()
            if correction and process is not None:
                # A parent's successful exit does not prove descendants stopped.
                # Failure to confirm cleanup leaves the durable attempt unknown.
                from goodteam_os.execution.candidate_process import _terminate
                try:
                    _terminate(process)
                finally:
                    for stream in (process.stdin, process.stdout, process.stderr):
                        if stream is not None:
                            stream.close()
        stdout, stderr = safe_output(stdout), safe_output(stderr)
        if (job_root / "setup-result.json").is_file():
            base_extra["worker_setup"] = json.loads((job_root / "setup-result.json").read_text(encoding="utf-8"))
        stdout_path.write_text(stdout, encoding="utf-8")
        stderr_path.write_text(stderr, encoding="utf-8")
        if provider_key and result_path.is_file():
            result_path.write_text(safe_output(result_path.read_text(encoding="utf-8")), encoding="utf-8")
        returncode = int(returncode)
        status = "completed" if returncode == 0 else "failed"
        summary = summarize(returncode, stderr or "")
        if capture == "stdout" and status == "completed":
            try:
                response = result_from_stdout(stdout) if result_from_stdout is not None else stdout
            except ValueError as exc:
                status = "failed"
                summary = str(exc)
            else:
                if response.strip():
                    result_path.write_text(response, encoding="utf-8")
        if not result_path.is_file() or not result_path.read_text(encoding="utf-8").strip():
            result_path.write_text(
                f"# Worker Result\n\nStatus: {status}\n\n{summary}\n\nSee stdout.txt and stderr.txt.\n",
                encoding="utf-8",
            )
        return _WorkerOutcome(self._write_status(
            job_root,
            job,
            status,
            summary,
            extra={**base_extra, "exit_code": returncode, **observed_usage(stdout, status)},
        ), prompt, transport_ref)

    def _heartbeat_until_stopped(
        self,
        job_root: Path,
        job: dict[str, Any],
        stop_event: threading.Event,
        *,
        summary: str,
        extra: dict[str, Any],
    ) -> None:
        while not stop_event.wait(WORKER_HEARTBEAT_INTERVAL_SECONDS):
            self._write_status(
                job_root,
                job,
                "running",
                summary,
                extra={**extra, "heartbeat_at": self._now()},
            )

    def _worker_prompt(self, job_root: Path, job: dict[str, Any], *, model: str | None = None) -> str:
        from goodteam_os.skills.worker_requests import reject_unverified_runtime_entry

        # S6 has a captured method-free base, not a complete S5 Skill prompt.
        # Never append this legacy wrapper, Role/memory methods or templates to
        # a protected Skill job while the verified Runtime adapter is absent.
        reject_unverified_runtime_entry(job_root, job)
        task_input = self.admit_task_input(job_root.name, job)
        from goodteam_os.execution.correction_input import CorrectionAttemptInput
        if isinstance(task_input, CorrectionAttemptInput) and self._codex_correction_admission is not None:
            from goodteam_os.execution.correction_codex import correction_prompt
            authority = self._input_store(task_input)
            self._codex_correction_admission.check(authority, task_input)
            prompt = correction_prompt(authority)
            self._input_receipt(job_root, job, prompt, stage="worker_input_prepared")
            return prompt
        handoff = self._ordinary_memory_handoff(job_root, job)
        if handoff is not None:
            handoff.load(job)
        configured_model = (model or str(job.get("model", ""))).strip()
        if not configured_model:
            adapter = str(job.get("adapter", ""))
            spec = CLI_BACKENDS.get(adapter)
            configured_model = spec.model_default if spec is not None else "auto"
        memory = self._validated_worker_memory(job_root, role=str(job["role"]))
        pickup_context = memory.fragment
        sandbox_context = _worker_sandbox_context_prompt(job)
        environment = (job.get("sandbox_context") or {}).get("project_environment")
        if environment:
            from goodteam_os.project_environment import worker_environment_instructions

            from goodteam_os.worker_setup import configured_setup_tool

            setup_workspace = self._worker_runtime_cwd(job).runtime_cwd
            sandbox_context += "\n" + worker_environment_instructions(
                environment, workspace=setup_workspace,
                setup_tool=configured_setup_tool(job_root, job["sandbox_context"], workspace=setup_workspace))
        markdown_artifact = "Output markdown only." in (job_root / "constraints.md").read_text(encoding="utf-8")
        final_output_instruction = (
            "Return the complete requested markdown artifact as your final assistant response, "
            "not a changed-files or verification summary. The adapter saves this response as the current job result. "
            f"If you also write a deliverable file, write it under the current job directory {job_root}; "
            "shared project/docs files are not accepted as this job's output."
            if markdown_artifact else "At the end, summarize changed files, verification commands, and unresolved risks."
        )
        if job.get("role") == "implementation" and "release-notes.md" in job.get("expected_artifacts", []):
            final_output_instruction = (
                "Return the complete corrected release document as your final assistant response, starting with "
                "'# Release Notes' and including '## Release Identity', '## Verification', "
                "'## Risks and Limitations', and '## Rollback'. The adapter saves this response as the current "
                "job result; do not write into controller job directories or return a changed-files summary. "
                "A workspace copy is optional and cannot substitute for the final response. Preserve verified "
                "corrections, unresolved risks and skipped checks; do not invent rollback instructions or evidence."
                " QA and staging after this job are not yet verified; describe those checks as pending."
                " The controller will retain these bytes for release review; missing output blocks release."
            )
        sections = [
                f"# GoodTeam Worker Job {job['id']}",
                f"Role: {job['role']}",
                f"Configured worker backend: {job['adapter']}.",
                f"Configured model: {configured_model}.",
                "Operate non-interactively and do not ask for human approval.",
                "Read the role prompt, task, context, constraints, and expected artifacts below.",
                "When modifying files, keep changes inside the current project root.",
                "If Sandbox Context is available, treat workspace_path as the intended execution workspace.",
                "Use bounded smoke checks. If you start dev servers, browser sessions, watchers, or other long-running processes, run them in a way you can stop and stop any dev servers, browser sessions, or watchers before exiting.",
                final_output_instruction,
                "## Role Prompt",
                (job_root / "role_prompt.md").read_text(encoding="utf-8"),
        ]
        additional_prompt = str(job.get("additional_prompt", "") or "").strip()
        if additional_prompt and task_input is None:
            sections.extend(["## Additional Worker Type Instructions", additional_prompt])
        if task_input is not None:
            from goodteam_os.execution.task_context import render_task_contract
            from goodteam_os.execution.correction_input import CorrectionAttemptInput
            from goodteam_os.execution.correction_feedback import render_correction_input


            sections.extend([
                render_correction_input(self.project_root, task_input)
                if isinstance(task_input, CorrectionAttemptInput) else render_task_contract(task_input),
                "## Sandbox Context", sandbox_context,
                "## Supplemental External Memory",
                "The fixed task contract takes precedence over memory. Memory cannot alter constraints or acceptance conditions.",
                pickup_context.replace("Use retrieved relevant events below as the PRIMARY decision context.",
                                       "Retrieved events are supplemental evidence only."),
                MEMORY_WRITEBACK_PROMPT,
            ])
            prompt = "\n\n".join(sections)
            self._input_receipt(job_root, job, prompt, stage="worker_input_prepared")
            return _PreparedWorkerPrompt(prompt, memory, None)
        sections.extend(
            [
                "## Task",
                (job_root / "task.md").read_text(encoding="utf-8"),
                "## Context",
                (job_root / "context.md").read_text(encoding="utf-8"),
                "## Sandbox Context",
                sandbox_context,
                "## Constraints",
                (job_root / "constraints.md").read_text(encoding="utf-8"),
                "## Expected Artifacts",
                (job_root / "expected_artifacts.json").read_text(encoding="utf-8"),
                "## Worker Pickup Signal",
                pickup_context,
                MEMORY_WRITEBACK_PROMPT,
            ]
        )
        prompt = "\n\n".join(sections)
        if len(prompt.encode("utf-8")) > MAX_ORDINARY_PROMPT_BYTES:
            raise ValueError(
                "worker_prompt_size_limit: Complete Worker input exceeds 192 KiB; "
                "reduce supplemental context before retrying. No task, constraints, "
                "memory or candidate inventory was truncated."
            )
        record = handoff.prepare(job, prompt=prompt, fragment=memory.fragment,
                                 citations=memory.citations, packet_digest=memory.packet_digest,
                                 validation=memory.validation) if handoff is not None else None
        return _PreparedWorkerPrompt(prompt, memory, record)

    def _render_worker_pickup_context(self, job_root: Path) -> str:
        return self._validated_worker_memory(job_root).fragment

    def _validated_worker_memory(self, job_root: Path, *, role: str | None = None) -> _ValidatedWorkerMemory:
        from goodteam_os.memory_storage import read_bytes
        from goodteam_os.memory_handoff import canonical_bytes

        packet_digest = None

        def unavailable(reason):
            return _ValidatedWorkerMemory(
                f"Memory context: unavailable. Unavailable context reasons: {reason}.", (), packet_digest,
                canonical_bytes({"context_status": "unavailable", "context_reasons": [reason], "rendered_sources": []}))

        try:
            raw = read_bytes(job_root / "role_pickup_packet.json")
            if raw is None:
                return unavailable("pickup_missing")
            packet_digest = memory_digest(raw)
            packet = json.loads(raw)
            if role is None:
                role = str(self._read_json(job_root / "job.json")["role"])
            if isinstance(packet, dict) and packet.get("role_key") is not None and packet.get("role_key") != role:
                return unavailable("pickup_role_mismatch")
            packet = RoleMemoryStore(self.project_root).validate_pickup_packet(packet)
        except (OSError, UnicodeError, ValueError):
            return unavailable("pickup_unreadable")
        fragment = self._render_validated_worker_memory(packet)
        relevant = [event for event in packet.get("relevant_events", [])
                    if isinstance(event, dict) and isinstance(event.get("id"), str)
                    and event["id"] and str(event.get("text", "")).strip()]
        citations = tuple(str(event["id"]) for event in relevant)
        sources = [{"source_kind": "retrieved_event", "event_id": event["id"], "horizon": event.get("horizon", ""),
                    "rendered_text_digest": memory_digest(str(event["text"]).strip().encode("utf-8"))}
                   for event in relevant]
        provenance = packet.get("provenance", {})
        provenance = provenance if isinstance(provenance, dict) else {}
        generated = provenance.get("generated_sources", {})
        legacy = provenance.get("legacy_sources", {})
        summaries = packet.get("summaries")
        summaries = summaries if isinstance(summaries, dict) else {}
        for horizon in ("long-term", "mid-term"):
            summary = str(summaries.get(horizon, "")).strip()
            if not summary:
                continue
            source = generated.get(horizon, {}) if isinstance(generated, dict) else {}
            old = legacy.get(horizon, {}) if isinstance(legacy, dict) else {}
            source = source if isinstance(source, dict) else {}
            old = old if isinstance(old, dict) else {}
            # These are dependencies of the summary, not a claim that every
            # dependency event's text survived summarization/truncation.
            sources.append({"source_kind": "horizon_summary", "horizon": horizon,
                            "rendered_text_digest": memory_digest(summary.encode("utf-8")),
                            "generated_dependency_ids": source.get("event_ids", []),
                            "generated_digest": source.get("sha256"), "legacy_digest": old.get("sha256"),
                            "legacy_status": old.get("status", "unknown")})
        validation = {"context_status": packet.get("context_status", "unavailable"),
                      "context_reasons": packet.get("context_reasons", []), "rendered_sources": sources}
        return _ValidatedWorkerMemory(fragment, citations, packet_digest, canonical_bytes(validation))

    @staticmethod
    def _render_validated_worker_memory(packet: dict[str, Any]) -> str:
        relevant_events = packet.get("relevant_events")
        summaries = packet.get("summaries")
        lines = [
            "Use retrieved relevant events below as the PRIMARY decision context.",
            "Treat horizon summaries as display-only context.",
        ]
        if packet.get("context_status") in {"partial", "unavailable"}:
            lines.append(f"Memory context: {packet['context_status']}.")
            lines.append("Unavailable context reasons: " + ", ".join(packet.get("context_reasons", [])))
        if isinstance(relevant_events, list) and relevant_events:
            lines.append("")
            lines.append("### Retrieved Relevant Events (Primary Signal)")
            for event in relevant_events:
                if not isinstance(event, dict):
                    continue
                event_id = str(event.get("id", "")).strip()
                horizon = str(event.get("horizon", "")).strip()
                text = str(event.get("text", "")).strip()
                score = event.get("score")
                if not text:
                    continue
                prefix = f"- [{event_id}]"
                if horizon:
                    prefix += f" ({horizon})"
                if isinstance(score, int | float):
                    prefix += f" score={float(score):.4f}"
                lines.append(f"{prefix}: {text}")
        else:
            lines.append("")
            lines.append("### Retrieved Relevant Events (Primary Signal)")
            lines.append("- None retrieved for this query.")

        if isinstance(summaries, dict):
            long_summary = str(summaries.get("long-term", "")).strip()
            mid_summary = str(summaries.get("mid-term", "")).strip()
            if long_summary or mid_summary:
                lines.append("")
                lines.append("### Horizon Summary (Display-Only)")
                if long_summary:
                    lines.append(f"- long-term: {long_summary}")
                if mid_summary:
                    lines.append(f"- mid-term: {mid_summary}")
        return "\n".join(lines)

    def _write_status(
        self,
        job_root: Path,
        job: dict[str, Any],
        status: str,
        summary: str,
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        extra_payload = dict(extra or {})
        setup_result = job_root / "setup-result.json"
        if setup_result.is_file():
            extra_payload["worker_setup"] = json.loads(setup_result.read_text(encoding="utf-8"))
        now = str(extra_payload.get("heartbeat_at") or self._now())
        if status == "running" and "heartbeat_at" not in extra_payload:
            extra_payload["heartbeat_at"] = now
        job = {**job, "status": status, "updated_at": now}
        status_payload = {
            "job_id": job["id"],
            "run_id": job["run_id"],
            "role": job["role"],
            "adapter": job["adapter"],
            "status": status,
            "summary": summary,
            "updated_at": now,
            "artifacts": [],
            "changed_files": [],
        }
        status_payload.update(_clean_identity_fields(job))
        if isinstance(job.get("sandbox_context"), dict):
            status_payload["sandbox_context"] = job["sandbox_context"]
        if extra_payload:
            status_payload.update(extra_payload)
        provided_evidence = status_payload.get("invocation_evidence")
        if not isinstance(provided_evidence, dict):
            provided_evidence = {}
        status_payload["invocation_evidence"] = {
            **_invocation_evidence(job, summary=summary, extra=status_payload),
            **provided_evidence,
        }
        method_mode = job.get("method_loading_mode")
        if method_mode in METHOD_MODES:
            # This request is immutable; Runtime evidence belongs in status only.
            RoleMethodInput(self, job["id"], prepare=False)
            status_payload.update(method_loading_mode=method_mode,
                task_skill_context=job["task_skill_context"],
                skill_execution_snapshot_ref=job["skill_execution_snapshot_ref"],
                skill_runtime_status=method_mode.removesuffix(".v1"), strict_isolation_verified=False)
        else:
            self._write_json(job_root / "job.json", job)
        self._write_json(job_root / "status.json", status_payload)
        return status_payload

    def _read_json(self, path: Path) -> dict[str, Any]:
        return json.loads(path.read_text(encoding="utf-8"))

    def _write_json(self, path: Path, payload: dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, indent=2)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)

    def _now(self) -> str:
        return datetime.now(UTC).isoformat()


def _timeout_text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return str(value)


def _is_repo_workspace(path: Path) -> bool:
    return path.is_dir() and (path / ".git").exists()


def _pid_alive(value: object) -> bool:
    try:
        pid = int(value or 0)
        if pid <= 0:
            return False
        os.kill(pid, 0)
        return True
    except (OSError, TypeError, ValueError):
        return False


def _relative_session_evidence_path(value: object, session_root: Path) -> str:
    if not value:
        return ""
    try:
        return str(Path(str(value)).expanduser().resolve().relative_to(session_root.resolve()))
    except (OSError, ValueError):
        return ""


def _worker_runtime_evidence(
    context: WorkerRuntimeContext,
    *,
    pythonpath_workspace_src: bool,
) -> dict[str, Any]:
    return {
        "runtime_cwd": str(context.runtime_cwd),
        "runtime_workspace_mode": context.runtime_workspace_mode,
        "runtime_workspace_status": context.runtime_workspace_status,
        "workspace_context_available": context.workspace_context_available,
        "workspace_cwd_fallback": context.workspace_cwd_fallback,
        "workspace_cwd_fallback_reason": context.workspace_cwd_fallback_reason,
        "pythonpath_workspace_src": pythonpath_workspace_src,
    }


def _ensure_cli_runtime_evidence(
    *,
    job: dict[str, Any],
    runtime_evidence: dict[str, Any],
    command: list[str],
    model: str,
    preflight: dict[str, Any],
    result_path: Path,
) -> dict[str, Any]:
    if runtime_evidence.get("runtime_adapter"):
        return runtime_evidence
    adapter = str(job.get("adapter", ""))
    spec = CLI_BACKENDS.get(adapter)
    if spec is None:
        return runtime_evidence
    binary = _invocation_command(command)
    return {
        **runtime_evidence,
        **_cli_runtime_evidence(
            adapter=adapter,
            spec=spec,
            binary=binary,
            model=model,
            command=command,
            preflight=preflight,
            result_path=result_path,
            detect_version=False,
        ),
    }


def _cli_runtime_evidence(
    *,
    adapter: str,
    spec: CliBackendSpec,
    binary: str,
    model: str,
    command: list[str],
    preflight: dict[str, Any],
    result_path: Path,
    detect_version: bool,
) -> dict[str, Any]:
    available = preflight.get(f"{spec.which_name}_available") is True
    return {
        "runtime_adapter": adapter,
        "runtime_binary": binary,
        **_runtime_version_evidence(binary, available=available, detect=detect_version),
        "runtime_model": model,
        **_runtime_policy_evidence(command),
        "runtime_transcript_path": "",
        "stdout_path": "",
        "stderr_path": "",
        "result_path": str(result_path),
    }


def _runtime_version_evidence(binary: str, *, available: bool, detect: bool) -> dict[str, Any]:
    if not available:
        return _unknown_runtime_version("runtime binary unavailable")
    if not detect:
        return _unknown_runtime_version("version detection not attempted")
    try:
        completed = subprocess.run(
            [binary, "--version"],
            env=provider_environment(),
            check=False,
            capture_output=True,
            text=True,
            timeout=5,
        )
    except subprocess.TimeoutExpired:
        return _unknown_runtime_version("version command timed out")
    except (OSError, TypeError):
        return _unknown_runtime_version("version command failed to start")
    if completed.returncode != 0:
        return _unknown_runtime_version(f"version command exited with code {completed.returncode}")
    version = (completed.stdout or completed.stderr or "").strip().splitlines()
    if not version:
        return _unknown_runtime_version("version command returned empty output")
    return {
        "runtime_version": version[0].strip(),
        "runtime_version_warning": False,
        "runtime_version_warning_reason": "",
        "runtime_version_failure_reason": "",
    }


def _unknown_runtime_version(reason: str) -> dict[str, Any]:
    return {
        "runtime_version": "unknown",
        "runtime_version_warning": True,
        "runtime_version_warning_reason": "runtime_version_unavailable",
        "runtime_version_failure_reason": reason,
    }


def _runtime_policy_evidence(command: list[str]) -> dict[str, Any]:
    values = [str(item) for item in command]
    if "--dangerously-bypass-approvals-and-sandbox" in values:
        return _runtime_policy(
            sandbox_mode="disabled",
            approval_policy="bypass",
            unsafe=True,
            warning_reason="runtime_policy_unsafe",
        )
    if "--dangerously-skip-permissions" in values:
        return _runtime_policy(
            sandbox_mode="unknown",
            approval_policy="bypass",
            unsafe=True,
            warning_reason="runtime_policy_unsafe",
        )
    if _has_flag_value(values, "--approval-mode", "yolo"):
        return _runtime_policy(
            sandbox_mode="unknown",
            approval_policy="yolo",
            unsafe=True,
            warning_reason="runtime_policy_unsafe",
        )
    if _has_flag_value(values, "--sandbox", "read-only"):
        return _runtime_policy(
            sandbox_mode="read-only",
            approval_policy="non-interactive",
            unsafe=False,
            warning_reason="",
        )
    if _has_flag_value(values, "--sandbox", "workspace-write"):
        return _runtime_policy(
            sandbox_mode="workspace-write",
            approval_policy="non-interactive",
            unsafe=False,
            warning_reason="",
        )
    if "--safe-mode" in values and _has_flag_value(values, "--tools", ""):
        return _runtime_policy(
            sandbox_mode="tools-disabled",
            approval_policy="no-tools",
            unsafe=False,
            warning_reason="",
        )
    if _has_flag_value(values, "--approval-mode", "plan") or _has_flag_value(values, "--mode", "plan"):
        return _runtime_policy(
            sandbox_mode="plan",
            approval_policy="plan",
            unsafe=False,
            warning_reason="",
        )
    if _has_flag_value(values, "--agent", "plan"):
        return _runtime_policy(
            sandbox_mode="plan",
            approval_policy="plan",
            unsafe=False,
            warning_reason="",
        )
    return _runtime_policy(
        sandbox_mode="unknown",
        approval_policy="unknown",
        unsafe=False,
        warning_reason="runtime_policy_unverified",
    )


def _runtime_policy(
    *,
    sandbox_mode: str,
    approval_policy: str,
    unsafe: bool,
    warning_reason: str,
) -> dict[str, Any]:
    return {
        "runtime_sandbox_mode": sandbox_mode,
        "runtime_approval_policy": approval_policy,
        "runtime_unsafe_mode": unsafe,
        "runtime_policy_warning": bool(warning_reason),
        "runtime_policy_warning_reason": warning_reason,
    }


def _has_flag_value(values: list[str], flag: str, expected: str) -> bool:
    try:
        return values[values.index(flag) + 1].lower() == expected
    except (ValueError, IndexError):
        return False


def _runtime_artifact_paths(*, stdout_path: Path, stderr_path: Path, result_path: Path) -> dict[str, str]:
    return {
        "stdout_path": str(stdout_path),
        "stderr_path": str(stderr_path),
        "result_path": str(result_path),
    }


def _codex_model_name(value: str) -> str:
    model = value.strip() or DEFAULT_CODEX_MODEL
    if ":" in model:
        return model.split(":", 1)[1].strip() or DEFAULT_CODEX_MODEL
    return model


def _clean_identity_fields(payload: dict[str, Any]) -> dict[str, Any]:
    cleaned: dict[str, Any] = {}
    for key in WORKER_JOB_IDENTITY_FIELDS:
        value = payload.get(key)
        if value in (None, ""):
            continue
        cleaned[key] = str(value) if key in {"attempt", "retry_attempt"} else value
    return cleaned


def worker_backend_doctor(mode: str) -> dict[str, Any]:
    """Report whether the configured worker backend can actually run, so a
    user sees missing CLIs or credentials at doctor/init time instead of after
    a worker fails repeatedly. Never echoes secret values, only their presence.

    Routes through CLI_BACKENDS, so a newly registered spec is reported here too."""
    mode = (mode or "").strip() or "codex"
    if mode == "manual":  # config alias for the human worker
        mode = "human"
    if mode in BUILTIN_WORKER_MODES:
        return {
            "mode": mode,
            "kind": "builtin",
            "ready": True,
            "hint": f"The `{mode}` worker runs locally and needs no CLI or credentials.",
        }
    if mode in SESSION_BACKENDS:
        report = pi_backend_doctor()
        report["mode"] = "pi" if mode == "pi-rpc" else mode
        return report
    spec = CLI_BACKENDS.get(mode)
    if spec is None:
        known = ", ".join(["fake", *sorted(CLI_BACKENDS), *sorted(SESSION_BACKENDS), "noop", "human"])
        return {
            "mode": mode,
            "kind": "unknown",
            "ready": False,
            "hint": f"Unknown worker_backend.mode '{mode}'. Use one of: {known}.",
        }
    binary = which(spec.which_name) or spec.default_path()
    available = bool(which(spec.which_name) or Path(binary).is_file())
    auth_env = {name: bool(os.getenv(name)) for name in spec.auth_env}
    report: dict[str, Any] = {
        "mode": mode,
        "kind": "cli",
        "command": spec.which_name,
        "command_path": binary if available else "",
        "available": available,
        "auth_env": auth_env,
    }
    if spec.which_name == "codex":
        connection = ProviderStore().active()
        if connection:
            report.update(auth_present=bool(connection["api_key"]), ready=available,
                          provider_connection={"id": connection["id"], "name": connection["name"]},
                          hint="GoodTeam provider configured; connectivity is checked when a task runs.")
            return report
        codex_home = os.getenv("CODEX_HOME", "") or os.path.expanduser("~/.codex")
        auth_file = Path(codex_home) / "auth.json"
        auth_file_present = auth_file.is_file()
        auth_present = any(auth_env.values()) or auth_file_present
        report.update(
            {
                "auth_file": str(auth_file),
                "auth_file_present": auth_file_present,
                "auth_present": auth_present,
                "ready": available and auth_present,
                "hint": _codex_auth_hint(available, auth_env, auth_file_present),
            }
        )
    elif spec.which_name == "claude":
        auth_present = any(auth_env.values())
        # The claude CLI can also run from a `claude login` session we can't
        # detect here, so the binary being present is the hard requirement.
        report.update(
            {
                "auth_present": auth_present,
                "ready": available,
                "hint": _claude_auth_hint(available, auth_present),
            }
        )
    elif spec.which_name == "codebuddy":
        auth_present = any(auth_env.values())
        hint = _generic_cli_hint(spec, available, auth_present)
        if available and not auth_present:
            hint = "Uses the CodeBuddy CLI login. Run codebuddy as the GoodTeam service user to sign in."
        report.update(auth_present=auth_present, ready=available, hint=hint)
    else:
        auth_present = any(auth_env.values())
        report.update(
            {
                "auth_present": auth_present,
                "ready": available,
                "hint": _generic_cli_hint(spec, available, auth_present),
            }
        )
    return report


def worker_backend_local_preflight(
    mode: str,
    *,
    dry_run: bool,
    allow_real_worker: bool,
) -> dict[str, Any]:
    """Inspect CLI readiness without exposing target content or invoking an agent."""
    requested_mode = (mode or "").strip() or "codex"
    canonical_mode = "anthropic" if requested_mode == "claude" else requested_mode
    if canonical_mode in SESSION_BACKENDS:
        doctor = worker_backend_doctor(canonical_mode)
        version = str(doctor.get("version") or "")
        return {
            "mode": "pi",
            "kind": "session",
            "status": "ready" if doctor.get("ready") else "fail",
            "local_only": True,
            "external_invocation": False,
            "real_run_opt_in": allow_real_worker,
            "dry_run": dry_run,
            "checks": {
                "backend_selected": True,
                "binary_available": bool(doctor.get("available")),
                "version_readable": bool(version),
                "session_directory_writable": bool(doctor.get("session_directory_writable")),
                "config_ready": bool(doctor.get("ready")),
            },
            "version": version,
            "planned_command": ["pi", "--mode", "rpc", "--session-dir", "<local-session-dir>"],
            "cwd": "goodteam-runtime-workspace",
            "sandbox_mode": "goodteam-worktree-boundary",
            "capabilities": list(capabilities_dict()),
            "message": str(doctor.get("hint") or ""),
        }
    spec = CLI_BACKENDS.get(canonical_mode)
    if spec is None:
        return _non_cli_local_preflight(canonical_mode, dry_run, allow_real_worker)
    doctor = worker_backend_doctor(canonical_mode)
    available = bool(doctor.get("available"))
    version = _local_cli_version(spec, str(doctor.get("command_path", ""))) if available else None
    auth_present = bool(doctor.get("auth_present"))
    auth_safe_to_determine = spec.which_name not in {"claude", "codebuddy"} or auth_present
    status, message = _local_preflight_outcome(spec, available, version, auth_present, auth_safe_to_determine)
    return _cli_local_preflight_report(
        spec=spec,
        canonical_mode=canonical_mode,
        doctor=doctor,
        status=status,
        message=message,
        version=version,
        auth_present=auth_present,
        auth_safe_to_determine=auth_safe_to_determine,
        dry_run=dry_run,
        allow_real_worker=allow_real_worker,
    )


def _local_preflight_outcome(
    spec: CliBackendSpec,
    available: bool,
    version: str | None,
    auth_present: bool,
    auth_safe_to_determine: bool,
) -> tuple[str, str]:
    if not available:
        return "fail", f"{spec.label} binary is not available."
    if version is None:
        return "fail", f"{spec.label} version command failed locally."
    if not auth_present or not auth_safe_to_determine:
        return "warn", f"{spec.label} authentication readiness is incomplete or cannot be safely determined."
    return "ready", f"{spec.label} passed local readiness checks."


def _cli_local_preflight_report(
    *,
    spec: CliBackendSpec,
    canonical_mode: str,
    doctor: dict[str, Any],
    status: str,
    message: str,
    version: str | None,
    auth_present: bool,
    auth_safe_to_determine: bool,
    dry_run: bool,
    allow_real_worker: bool,
) -> dict[str, Any]:
    return {
        "mode": canonical_mode,
        "kind": "cli",
        "status": status,
        "local_only": True,
        "external_invocation": False,
        "real_run_opt_in": allow_real_worker,
        "dry_run": dry_run,
        "checks": {
            "backend_selected": True,
            "binary_available": bool(doctor.get("available")),
            "version_readable": version is not None,
            "auth_present": auth_present,
            "auth_safe_to_determine": auth_safe_to_determine,
            "config_ready": bool(doctor.get("ready")),
        },
        "version": version or "",
        "planned_command": _redacted_command_shape(spec),
        "cwd": "isolated-workspace",
        "sandbox_mode": "isolated-output-root",
        "message": message,
    }


def _non_cli_local_preflight(mode: str, dry_run: bool, allow_real_worker: bool) -> dict[str, Any]:
    doctor = worker_backend_doctor(mode)
    return {
        "mode": mode,
        "kind": str(doctor.get("kind", "unknown")),
        "status": "ready" if doctor.get("ready") else "fail",
        "local_only": True,
        "external_invocation": False,
        "real_run_opt_in": allow_real_worker,
        "dry_run": dry_run,
        "checks": {"backend_selected": True},
        "planned_command": [],
        "cwd": "isolated-workspace",
        "sandbox_mode": "isolated-output-root",
        "message": str(doctor.get("hint", "")),
    }


def _local_cli_version(spec: CliBackendSpec, binary: str) -> str | None:
    safe_env = {
        key: value
        for key, value in os.environ.items()
        if key in {"LANG", "LC_ALL", "PATH", "SHELL", "TERM", "TMPDIR"}
    }
    try:
        with tempfile.TemporaryDirectory(prefix="goodteam-worker-preflight-") as isolated_home:
            safe_env.update(
                {
                    "HOME": isolated_home,
                    "CODEX_HOME": isolated_home,
                    "XDG_CONFIG_HOME": isolated_home,
                }
            )
            completed = subprocess.run(
                [binary, "--version"],
                capture_output=True,
                text=True,
                check=False,
                timeout=5,
                env=safe_env,
            )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if completed.returncode != 0:
        return None
    output = (completed.stdout or completed.stderr).strip().splitlines()
    return _redact_version(output[0]) if output else None


def _redact_version(value: str) -> str:
    cleaned = re.sub(r"(?:/[^\s]+)+", "<redacted-path>", value.strip())
    return cleaned[:160]


def _redacted_command_shape(spec: CliBackendSpec) -> list[str]:
    shapes = {
        "codex": [
            "codex",
            "exec",
            "--model",
            "<model>",
            "--output-last-message",
            "<result-file>",
            "<prompt-via-stdin>",
        ],
        "claude": ["claude", "-p", "--model", "<model>", "<prompt-via-stdin>"],
        "codebuddy": ["codebuddy", "-p", "--output-format", "json", "<prompt-via-stdin>"],
        "gemini": ["gemini", "--model", "<model>", "-p", "<redacted-prompt>"],
        "agy": ["agy", "-p", "<redacted-prompt>", "--model", "<model>"],
        "opencode": ["opencode", "run", "--dir", "<workspace>", "--model", "<model>", "<redacted-prompt>"],
    }
    return shapes.get(spec.which_name, [spec.which_name, "<redacted-arguments>"])


def _discover_installed_agents(provider: str = "") -> list[dict[str, Any]]:
    """Discover distinct CLI backends registered in CLI_BACKENDS.

    Alias keys are collapsed into one canonical backend entry and reported with
    their alias list.
    """
    aliases_by_spec: dict[int, list[str]] = {}
    spec_by_id: dict[int, CliBackendSpec] = {}
    for backend_key, spec in CLI_BACKENDS.items():
        spec_id = id(spec)
        spec_by_id.setdefault(spec_id, spec)
        aliases_by_spec.setdefault(spec_id, []).append(backend_key)

    discovered: list[dict[str, Any]] = []
    canonical_by_spec: dict[int, str] = {}
    for spec_id, keys in aliases_by_spec.items():
        spec = spec_by_id[spec_id]
        canonical_by_spec[spec_id] = spec.which_name if spec.which_name in keys else spec.name

    for spec_id in sorted(aliases_by_spec, key=lambda value: canonical_by_spec[value]):
        spec = spec_by_id[spec_id]
        aliases = sorted(aliases_by_spec[spec_id])
        canonical = canonical_by_spec[spec_id]
        if provider and provider not in aliases:
            continue
        report = worker_backend_doctor(canonical)
        # Always query the installed agent. A failed probe must not masquerade
        # as a successful catalog using bundled or previously returned names.
        models: tuple[str, ...] = ()
        models_source = "unavailable" if spec.which_name in {"codex", "codebuddy", "agy", "opencode"} else "unsupported"
        model_capabilities: dict[str, dict[str, Any]] = {}
        connection = ProviderStore().active() if canonical == "codex" else None
        model_default = (connection or {}).get("model") or spec.model_default
        if spec.which_name == "claude" and report.get("available"):
            # Claude Code does not expose a stable non-interactive model-list
            # command. Its documented aliases and current full model names are
            # safe to offer once the CLI itself is present; dispatch still lets
            # Claude validate the selected model at runtime.
            models = spec.models
            models_source = "static"
        elif spec.which_name == "codex" and report.get("available"):
            if connection:
                from goodteam_os.providers import fetch_models
                try:
                    live_models = {name: {} for name in fetch_models(connection)["models"]}
                except ProviderError as exc:
                    live_models = None
                    report["hint"] = str(exc)
            else:
                live_models = _query_codex_models(str(report.get("command_path", "")))
            if live_models:
                models = tuple(live_models)
                model_capabilities = live_models
                models_source = "live"
        elif spec.which_name == "codebuddy" and report.get("available"):
            from goodteam_os.codebuddy_manager import query_codebuddy_models

            catalog = query_codebuddy_models(str(report["command_path"]))
            if catalog:
                model_capabilities, model_default = catalog
                models = tuple(model_capabilities)
                models_source = "live"
                report["hint"] = "CodeBuddy CLI returned its model list."
            else:
                report["hint"] = "CodeBuddy CLI did not return a model list. Check the CLI login and try again."
        elif spec.which_name == "agy" and report.get("available"):
            live_models = _query_agy_models(str(report.get("command_path", "")))
            if live_models:
                models = live_models
                models_source = "live"
        elif spec.which_name == "opencode" and report.get("available"):
            live_models = _query_opencode_models(str(report.get("command_path", "")))
            if live_models:
                models = live_models
                models_source = "live"
        discovered.append(
            {
                "backend": canonical,
                "aliases": aliases,
                "available": bool(report.get("available", False)),
                "ready": bool(report.get("ready", False)),
                "command": str(report.get("command", "")),
                "command_path": str(report.get("command_path", "")),
                "hint": str(report.get("hint", "")),
                "models": list(dict.fromkeys(models)),
                "models_source": models_source,
                "model_default": model_default,
                "model_capabilities": model_capabilities,
                "reasoning_depths": [] if connection else list(BACKEND_REASONING_DEPTHS.get(canonical, ())),
            }
        )
    if provider and provider not in {"pi", "pi-rpc"}:
        return discovered
    pi_report = worker_backend_doctor("pi")
    discovered.append(
        {
            "backend": "pi",
            "aliases": ["pi", "pi-rpc"],
            "available": bool(pi_report.get("available")),
            "ready": bool(pi_report.get("ready")),
            "command": "pi",
            "command_path": str(pi_report.get("command_path") or ""),
            "hint": str(pi_report.get("hint") or ""),
            "models": [],
            "models_source": "unsupported",
            "model_default": "auto",
            "reasoning_depths": list(BACKEND_REASONING_DEPTHS["pi"]),
            "runtime_kind": "persistent_session",
            "capabilities": list(capabilities_dict()),
        }
    )
    return sorted(discovered, key=lambda item: str(item["backend"]))


def discover_installed_agents(provider: str = "") -> list[dict[str, Any]]:
    """Share in-flight probes; each provider has an independent bounded slot."""
    from goodteam_os.model_discovery import discover

    return discover(provider)


def _generic_cli_hint(spec: CliBackendSpec, available: bool, auth_present: bool) -> str:
    if not available:
        return f"{spec.label} not found. Install `{spec.which_name}` or add it to PATH."
    if spec.auth_env and not auth_present:
        return f"No {' / '.join(spec.auth_env)} set for the {spec.name} worker."
    return f"Ready: {spec.label} detected."


def _codex_auth_hint(available: bool, auth_env: dict[str, bool], auth_file_present: bool) -> str:
    if not available:
        return "Codex CLI not found. Install `codex`, add it to PATH, or set GOODTEAM_CODEX_PATH."
    if auth_env.get("CODEX_API_KEY") and auth_file_present:
        return (
            "CODEX_API_KEY is set and can shadow ~/.codex/auth.json. If workers hit "
            "INVALID_API_KEY, retry with `env -u CODEX_API_KEY` so the auth.json session is used."
        )
    if not any(auth_env.values()) and not auth_file_present:
        return "No Codex credentials found. Run `codex login` or set OPENAI_API_KEY / CODEX_API_KEY."
    return "Ready: Codex CLI and credentials detected."


def _claude_auth_hint(available: bool, auth_present: bool) -> str:
    if not available:
        return "Claude Code CLI not found. Install `claude`, add it to PATH, or set GOODTEAM_CLAUDE_PATH."
    if not auth_present:
        return (
            "No ANTHROPIC_API_KEY / CLAUDE_CODE_OAUTH_TOKEN set. Workers will use your `claude login` "
            "session if you have one; otherwise run `claude login` or export ANTHROPIC_API_KEY."
        )
    return "Ready: Claude Code CLI and credentials detected."


def reconcile_stale_job(job: dict[str, Any], status_payload: dict[str, Any]) -> dict[str, Any]:
    reconciled = {**job, "raw_status": "running"}
    if _is_pid_alive(status_payload.get("pid")) is False:
        summary = "Worker heartbeat is stale and the process is no longer alive."
        return {
            **reconciled,
            "status": "failed",
            "failure_class": "stuck",
            "disposition": "abandoned",
            "summary": summary,
        }
    return {**reconciled, "status": "possibly_stuck"}


def _has_worker_runtime_paths(status_payload: dict[str, Any]) -> bool:
    return all(str(status_payload.get(key, "")).strip() for key in ("stdout_path", "stderr_path", "result_path"))


def _heartbeat_reference(status_payload: dict[str, Any]) -> str:
    return str(status_payload.get("heartbeat_at") or status_payload.get("updated_at") or "")


def _is_pid_alive(pid: object) -> bool | None:
    try:
        parsed_pid = int(pid)
    except (TypeError, ValueError):
        return None
    if parsed_pid <= 0:
        return None
    try:
        os.kill(parsed_pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _is_stale_heartbeat(value: str) -> bool:
    if not value.strip():
        return True
    try:
        heartbeat = datetime.fromisoformat(value)
    except ValueError:
        return True
    if heartbeat.tzinfo is None:
        heartbeat = heartbeat.replace(tzinfo=UTC)
    return (datetime.now(UTC) - heartbeat.astimezone(UTC)).total_seconds() > WORKER_STALE_AFTER_SECONDS


def _last_relevant_error(stderr: str) -> str:
    for line in reversed(stderr.splitlines()):
        stripped = line.strip()
        if not stripped:
            continue
        lowered = stripped.lower()
        if "reconnecting..." in lowered:
            continue
        if "plugin" in lowered or "featured plugin" in lowered:
            continue
        if "error:" in lowered or "unexpected status" in lowered or "stream disconnected" in lowered:
            return stripped
    return ""

