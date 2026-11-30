"""Run a local CodeBuddy command in the authenticated project's macOS sandbox."""
from functools import partial
import json
from pathlib import Path
import re
from shutil import which
import sys

from goodteam_os._repository_content_policy import SENSITIVE_PATH_PATTERNS, redact_observation_text
from goodteam_os.repository_access import AnchoredRepository


_SANDBOX = Path("/usr/bin/sandbox-exec")
_MAX_COMMAND = 4000
_TOOL_PATH = ("/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin")
_TOOLS = (*_TOOL_PATH, "/System", "/Library/Apple", "/Library/Developer/CommandLineTools",
          "/usr/lib", "/usr/libexec", "/usr/share", "/usr/local/lib", "/usr/local/share",
          "/opt/homebrew/Cellar", "/opt/homebrew/opt", "/opt/homebrew/lib", "/opt/homebrew/share")
# Seatbelt regex does not honor the case-insensitive inline flag on supported macOS.
_SENSITIVE_NAMES = "|".join(re.sub(r"[a-z]", lambda m: f"[{m[0]}{m[0].upper()}]",
                                  name.replace(".", "[.]").replace("*", "[^/]*"))
                            for name in SENSITIVE_PATH_PATTERNS)


def terminal_available() -> bool:
    return sys.platform == "darwin" and _SANDBOX.is_file()


def terminal_spec(*, writable: bool) -> dict:
    scope = "the assigned isolated workspace" if writable else "the current workspace read-only"
    return {"type": "function", "name": "goodteam_terminal",
            "description": f"Run a short local shell command with access to {scope}. "
                           "Use for Git status, tools, diagnostics and checks. Returns exit code and output. "
                           "Use TMPDIR for scratch files.",
            "inputSchema": {"type": "object", "properties": {"command": {
                "type": "string", "minLength": 1, "maxLength": _MAX_COMMAND}},
                "required": ["command"], "additionalProperties": False}}


def _path_filters(paths, kind="subpath"):
    return " ".join(f"({kind} {json.dumps(str(path), ensure_ascii=False)})" for path in paths)


def _seatbelt(argv, scratch, env, *, root, writable, git_common):
    tools, path = list(_TOOLS), list(_TOOL_PATH)
    # Permit the installed Node version without exposing the user's home or config.
    node = which("node")
    if node:
        install = Path(node).resolve().parent.parent
        if install.is_relative_to(Path.home() / ".nvm/versions/node"):
            tools.append(install)
            path.insert(0, str(install / "bin"))
    env.update(PATH=":".join(path), HOME=str(scratch), TMPDIR=str(scratch), LC_ALL="C",
               GIT_OPTIONAL_LOCKS="0", GIT_CONFIG_NOSYSTEM="1")
    readable = _path_filters([root, scratch, *tools, *([git_common] if git_common else [])])
    parents = _path_filters(root.parents, "literal")
    write = _path_filters([scratch, root] if writable else [scratch])
    goodteam = _path_filters([root / ".goodteam"])
    git = _path_filters([root / ".git"])
    profile = f'''(version 1)
(deny default)
(allow process-exec process-fork sysctl-read file-read-metadata)
(allow signal (target self))
(allow network* (local ip) (remote ip))
(allow network-outbound (literal "/private/var/run/mDNSResponder"))
(allow mach-lookup (global-name "com.apple.dnssd.service")
                   (global-name "com.apple.trustd") (global-name "com.apple.trustd.agent"))
(allow file-read* (literal "/private/etc/hosts") (literal "/private/etc/resolv.conf")
                  (literal "/private/var/run/resolv.conf") (subpath "/private/etc/resolver")
                  (literal "/private/etc/ssl/openssl.cnf"))
(allow file-read* {readable} {parents} (literal "/dev/null") (literal "/dev/urandom") (literal "/dev/random"))
(allow file-write* {write} (literal "/dev/null"))
(deny file-read* {goodteam} (regex #"/({_SENSITIVE_NAMES})(/|$)"))
(deny file-write* {goodteam} {git} (regex #"/({_SENSITIVE_NAMES})(/|$)"))
; The system CA bundle is public and matches the sensitive *.pem rule above.
(allow file-read* (literal "/private/etc/ssl/cert.pem"))
'''
    return [str(_SANDBOX), "-p", profile, *argv]


def run_terminal(root: Path, arguments: dict, *, writable: bool, check_current, expected_identity=None,
                 git_common: Path | None = None) -> dict:
    from goodteam_os.execution.candidate_process import MAX_REVIEW_OUTPUT_BYTES, run_explicit_command

    command = arguments.get("command") if isinstance(arguments, dict) else None
    if (not isinstance(command, str) or not command.strip() or "\x00" in command
            or len(command) > _MAX_COMMAND or arguments.keys() != {"command"}):
        raise ValueError("Provide one nonempty shell command of up to 4000 characters.")
    if not terminal_available():
        raise ValueError("The project terminal requires an available macOS sandbox.")
    with AnchoredRepository(root, expected_identity=expected_identity) as repository:
        def verify():
            check_current()
            repository.verify_root()

        result = run_explicit_command(["/bin/bash", "--noprofile", "--norc", "-c", command], root,
                                      seconds=30, capture_review_output=True, check_current=verify,
                                      prepare_command=partial(_seatbelt, root=root, writable=writable, git_common=git_common))
    output = result.get("review_output", {})
    response = {"cwd": str(root), "status": result["status"], "exit_code": result["exit_code"],
                "reason": result["reason"], **{name: redact_observation_text(output.get(name, ""))[0]
                                               for name in ("stdout", "stderr")}}
    if not output and any(item["bytes"] for item in result["output"].values()):
        response["output_note"] = f"Output is incomplete, is not UTF-8, or exceeds {MAX_REVIEW_OUTPUT_BYTES} bytes. Narrow the command or filter its output."
    return response
