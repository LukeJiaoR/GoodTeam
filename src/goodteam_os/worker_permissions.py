"""Resolve new ordinary Codex Worker permissions at batch confirmation."""
from hashlib import sha256
import json
import os


PERMISSION_COMMANDS = ("set_project_worker_permissions", "set_role_worker_permissions")


def modifies_worker_permissions(commands):
    return isinstance(commands, list) and any(
        isinstance(item, dict) and str(item.get("kind", "")).strip() in PERMISSION_COMMANDS
        for item in commands
    )


def permission_values(value):
    if not isinstance(value, dict) or set(value) - {"sandbox", "approval"}:
        raise ValueError("Codex permissions require sandbox and/or approval settings.")
    if ("sandbox" in value and value["sandbox"] not in ("read-only", "workspace-write")
            or "approval" in value and value["approval"] not in ("never", "auto_review")):
        raise ValueError("Unsupported Codex sandbox or approval setting.")
    if value.get("sandbox") == "read-only" and value.get("approval") == "auto_review":
        raise ValueError("Codex auto-review requires workspace-write.")
    return dict(value)


def role_permissions(value):
    if not isinstance(value, dict) or set(value) - {"mode", "values"}:
        raise ValueError("Role permissions require inherit, custom, or manager mode.")
    mode = value.get("mode")
    values = permission_values(value.get("values", {}))
    if mode not in ("inherit", "custom", "manager") or mode == "inherit" and values:
        raise ValueError("Role permissions require inherit, custom, or manager mode.")
    return {"mode": mode, "values": values}


def host_sandbox():
    mode = os.environ.get("GOODTEAM_CODEX_SANDBOX_MODE") or "workspace-write"
    if mode not in ("workspace-write", "read-only"):
        raise ValueError("GOODTEAM_CODEX_SANDBOX_MODE must be workspace-write or read-only.")
    return mode


def permission_authority(state):
    project = state.get("worker_permissions", {})
    roles = {name: role["worker_permissions"] for name, role in state.get("roles", {}).items()
             if role.get("worker_permissions", {}).get("mode") in {"custom", "manager"}}
    if not project and not roles:
        return None
    return sha256(json.dumps({"project": project, "roles": roles}, sort_keys=True).encode()).hexdigest()



def resolve_permissions(state, task, adapter):
    request = task.get("runtime_permissions")
    if request is None:
        return None
    request = permission_values(request)
    project = state.get("worker_permissions", {})
    role = state.get("roles", {}).get(task["role"], {}).get("worker_permissions", {})
    if adapter != "codex" or task["role"] == "code_review" or task.get("execution_policy") == "read_only":
        if request:
            raise ValueError("Runtime permission selection requires an ordinary Codex Worker without a protected read-only contract.")
        return None
    if not (project or role.get("mode") in {"custom", "manager"} or request):
        return None
    values = {"sandbox": "workspace-write", "approval": "never"}
    sources = dict.fromkeys(values, "default")
    for source, settings in (("project", project), ("role", role.get("values", {}))):
        values.update(settings)
        sources.update(dict.fromkeys(settings, source))
    if request:
        if role.get("mode") != "manager":
            raise ValueError("Enable Manager selection for this Role before selecting task runtime permissions.")
        for key, choice in request.items():
            restricted = "read-only" if key == "sandbox" else "never"
            if choice != restricted and choice != values[key]:
                raise ValueError("Manager task permissions exceed the configured Role allowance.")
            values[key], sources[key] = choice, "manager"
    if host_sandbox() == "read-only":
        values["sandbox"], sources["sandbox"] = "read-only", "environment"
    if values["sandbox"] == "read-only" and values["approval"] == "auto_review":
        raise ValueError("Codex auto-review requires workspace-write. Keep approval set to never for read-only.")
    if values["sandbox"] == "read-only" and task.get("write_domains"):
        raise ValueError("A task with declared write paths needs a workspace-write sandbox.")
    return {**values, "sources": sources, "requested": request}


def confirmed_permissions(value):
    if not isinstance(value, dict) or set(value) != {"sandbox", "approval", "sources", "requested"}:
        raise ValueError("The original Worker permissions are invalid.")
    settings = permission_values({"sandbox": value["sandbox"], "approval": value["approval"]})
    sources = value["sources"]
    if (not isinstance(sources, dict) or set(sources) != set(settings)
            or any(source not in ("default", "project", "role", "manager", "environment") for source in sources.values())
            or settings == {"sandbox": "read-only", "approval": "auto_review"}):
        raise ValueError("The original Worker permissions are invalid.")
    return {**settings, "sources": dict(sources), "requested": permission_values(value["requested"])}
