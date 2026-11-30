"""Codex filesystem policies with network access for GoodTeam agents."""
import json


WORKSPACE_WRITE_ARGS = ("--sandbox", "workspace-write", "-c", "sandbox_workspace_write.network_access=true")


def read_only_config(identity: str) -> dict[str, str | bool]:
    # Codex merges named profiles across config layers. Scope the name to the
    # invocation or admitted contract so it cannot pick up a project's write grants.
    profile = "goodteam-read-only-" + identity
    return {
        "sandbox_mode": "read-only",
        "default_permissions": profile,
        f"permissions.{profile}.extends": ":read-only",
        f"permissions.{profile}.network.enabled": True,
    }


def read_only_args(identity: str) -> tuple[str, ...]:
    return tuple(arg for key, value in read_only_config(identity).items()
                 for arg in ("-c", f"{key}={json.dumps(value)}"))
