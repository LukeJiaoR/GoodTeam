from pathlib import Path
from shutil import which

from goodteam_os.models import _parse_simple_yaml


DEPLOYMENT_REQUIRED_FIELDS = [
    "staging_ssh_target",
    "staging_remote_dir",
    "staging_deploy_command",
    "staging_healthcheck_command",
]

DEPLOYMENT_PUBLIC_FIELDS = ("staging_ssh_target", "staging_remote_dir", "staging_git_ref", "staging_public_url")
DEPLOYMENT_COMMAND_FIELDS = ("staging_deploy_command", "staging_healthcheck_command", "staging_smoke_command")

EVIDENCE_ORDER = {
    "none": 0,
    "infrastructure": 1,
    "functional": 2,
}


def deployment_backend_config(project_config: Path) -> dict[str, object]:
    if not project_config.is_file():
        return {"mode": ""}
    return deployment_backend_from_target(_parse_simple_yaml(project_config))


def _deployment_fields(target: dict[str, object], fields: tuple[str, ...]) -> dict[str, str]:
    backend = target.get("deployment_backend")
    backend = backend if isinstance(backend, dict) else {}
    return {field: str(backend.get(field) or "") for field in fields}


def deployment_backend_from_target(target: dict[str, object]) -> dict[str, object]:
    return {
        **_deployment_fields(target, ("mode", *DEPLOYMENT_PUBLIC_FIELDS, *DEPLOYMENT_COMMAND_FIELDS)),
        "delivery_contract": delivery_contract_config(target),
    }


def deployment_backend_report(target: dict[str, object], *, ssh_available: bool | None = None) -> dict[str, object]:
    fields = _deployment_fields(target, ("mode", *DEPLOYMENT_PUBLIC_FIELDS, *DEPLOYMENT_COMMAND_FIELDS))
    mode = fields["mode"]
    resolved_ssh = bool(which("ssh")) if ssh_available is None else ssh_available
    if not mode:
        return {"mode": "", "configured": False, "missing_fields": [], "ssh_available": resolved_ssh}

    missing_fields = [field for field in DEPLOYMENT_REQUIRED_FIELDS if not fields[field].strip()]
    return {
        "mode": mode,
        "configured": mode == "ssh_compose" and not missing_fields,
        "missing_fields": missing_fields,
        "ssh_available": resolved_ssh,
        **{key: fields[key] for key in DEPLOYMENT_PUBLIC_FIELDS},
    }


def delivery_contract_config(target: dict[str, object]) -> dict[str, object]:
    raw_contract = target.get("delivery_contract", {})
    contract = dict(raw_contract) if isinstance(raw_contract, dict) else {}
    acceptance = _normalize_acceptance_checks(contract.get("staging_acceptance", {}))
    fatal_patterns = _normalize_named_values(contract.get("fatal_output_patterns", {}))
    required = _truthy(contract.get("required", False))
    minimum_evidence = str(contract.get("minimum_evidence", "") or ("functional" if required else "infrastructure"))
    if minimum_evidence not in EVIDENCE_ORDER:
        minimum_evidence = "functional" if required else "infrastructure"
    return {
        "required": required,
        "minimum_evidence": minimum_evidence,
        "fatal_output_patterns": fatal_patterns,
        "staging_acceptance": acceptance,
    }


def delivery_contract_report(target: dict[str, object]) -> dict[str, object]:
    contract = delivery_contract_config(target)
    acceptance = list(contract["staging_acceptance"])
    fatal_patterns = list(contract["fatal_output_patterns"])
    evidence_level = "functional" if acceptance else "infrastructure"
    minimum_evidence = str(contract["minimum_evidence"])
    missing_fields: list[str] = []
    if EVIDENCE_ORDER[evidence_level] < EVIDENCE_ORDER[minimum_evidence]:
        missing_fields.append("staging_acceptance")
    return {
        "required": bool(contract["required"]),
        "minimum_evidence": minimum_evidence,
        "configured": not missing_fields,
        "missing_fields": missing_fields,
        "evidence_level": evidence_level,
        "acceptance_count": len(acceptance),
        "fatal_output_patterns_count": len(fatal_patterns),
    }


def _normalize_acceptance_checks(value: object) -> list[dict[str, str]]:
    if isinstance(value, list):
        entries = enumerate(value)
    elif isinstance(value, dict):
        entries = value.items()
    else:
        return []
    checks: list[dict[str, str]] = []
    for key, item in entries:
        if not isinstance(item, dict):
            continue
        command = str(item.get("command") or "").strip()
        if not command:
            continue
        fallback_id = f"acceptance-{len(checks) + 1}" if isinstance(value, list) else key
        check_type = str(item.get("type") or "ssh_command")
        checks.append({
            "id": str(item.get("id") or fallback_id),
            "type": check_type if check_type in {"ssh_command", "local_command"} else "ssh_command",
            "command": command,
        })
    return checks


def _normalize_named_values(value: object) -> list[str]:
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    if isinstance(value, dict):
        return [str(item).strip() for item in value.values() if str(item).strip()]
    if isinstance(value, str) and value.strip():
        return [part.strip() for part in value.split(",") if part.strip()]
    return []


def _truthy(value: object) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "on", "required"}
