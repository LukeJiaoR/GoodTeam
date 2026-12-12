"""[INPUT]: 项目模型、Team 成员与角色运行配置。
[OUTPUT]: 绑定作业的执行器、模型和运行参数。
[POS]: 派工使用 Team 的完整 Worker 解析，旧项目沿用 YAML 配置。
[PROTOCOL]: Update this header on change, then check AGENTS.md
"""

from goodteam_os.session_runtimes import SESSION_BACKENDS
from goodteam_os.worker_capabilities import REASONING_DEPTHS


def resolve_role_adapter(target: dict[str, object], role: str) -> str:
    """Read the per-role backend and project default from legacy YAML."""
    default_mode = str(dict(target.get("worker_backend", {})).get("mode", "codex") or "codex")
    per_role = str(dict(target.get("workers", {})).get(role, "") or "").strip()
    adapter = per_role or default_mode
    if adapter == "manual":
        adapter = "human"
    return adapter


def worker_type_settings_for_role(target: dict[object, object], role: str) -> dict[str, object]:
    """Read reasoning, prompt and Worker count from legacy YAML."""
    from goodteam_os.team_control_plane import MANAGER_ROLE

    all_settings = target.get("worker_type_settings", {})
    if not isinstance(all_settings, dict):
        all_settings = {}
    raw_settings = all_settings.get(role, {})
    if not isinstance(raw_settings, dict):
        raw_settings = {}
    reasoning_depth = str(raw_settings.get("reasoning_depth", "default") or "default").strip().lower()
    if reasoning_depth not in REASONING_DEPTHS:
        reasoning_depth = "default"
    additional_prompt = str(raw_settings.get("additional_prompt", "") or "").strip()
    try:
        desired_instances = int(raw_settings.get("desired_instances", 1) or 1) if role != MANAGER_ROLE else 1
    except (TypeError, ValueError):
        desired_instances = 1
    desired_instances = min(max(desired_instances, 1), 8)
    adapter = resolve_role_adapter(target, role)
    pi_thinking_level = reasoning_depth if adapter in SESSION_BACKENDS and reasoning_depth != "default" else ""
    return {
        "reasoning_depth": reasoning_depth,
        "additional_prompt": additional_prompt,
        **({"desired_instances": desired_instances} if role != MANAGER_ROLE else {}),
        "pi_thinking_level": pi_thinking_level,
    }


def _worker_job_fields(
    target: dict[object, object],
    role: str,
    role_models: dict[str, dict[str, str]],
    *,
    worker_id: str | None = None,
    explicit_role_model: bool = False,
) -> dict[str, object]:
    """Resolve the dispatching Worker for a role, enforcing Team gates.

    Fails closed: a disabled TeamRole or a TeamRole without an active,
    runtime-eligible Worker raises TeamDispatchBlocked. The resolved Worker's
    runtime is authoritative; the role-level model profile only fills in when
    the Worker has no explicit model configured.
    """
    from goodteam_os.team_control_plane import resolve_worker_for_role

    resolution = resolve_worker_for_role(target, role, worker_id=worker_id)
    adapter = resolution["adapter"] if resolution else resolve_role_adapter(target, role)
    primary = str(dict(role_models.get(role, {})).get("primary", "")).strip()
    fallback_model = primary.split(":", 1)[-1].strip()
    if adapter == "codebuddy" and not explicit_role_model and not primary.startswith("codebuddy:"):
        # 模型留空时沿用 CodeBuddy 默认值。Codex 档位并非 CodeBuddy 模型 ID。
        fallback_model = ""
    from goodteam_os.provider_protocols import AGENT_PROTOCOLS, canonical_agent
    from goodteam_os.providers import ProviderStore

    if canonical_agent(adapter) in AGENT_PROTOCOLS:
        current = ProviderStore().active(adapter)
        if current and not explicit_role_model:
            # The queued job captures the binding and its Agent default together.
            fallback_model = ""
    if resolution is None:
        return {
            "adapter": adapter,
            "model": fallback_model,
            **worker_type_settings_for_role(target, role),
        }
    # The selected Worker owns the complete execution settings.
    return {
        "adapter": resolution["adapter"],
        "model": resolution["model"] or fallback_model,
        "worker_id": resolution["worker_id"],
        "worker_name": resolution["worker_name"],
        "reasoning_depth": resolution["reasoning_depth"],
        "additional_prompt": resolution["additional_prompt"],
        "pi_thinking_level": resolution["pi_thinking_level"],
        **({"desired_instances": resolution["desired_instances"]} if "desired_instances" in resolution else {}),
    }
