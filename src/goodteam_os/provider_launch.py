"""Map a saved endpoint to the selected CLI's native configuration for one launch."""

import json
from pathlib import Path

from goodteam_os.memory_storage import atomic_write
from goodteam_os.provider_protocols import MODEL_ID, ProviderError, native_base
from goodteam_os.providers import PROVIDER_KEY_ENV, codex_connection_arguments

AGENT_KEY_ENV = "GOODTEAM_AGENT_PROVIDER_API_KEY"


def codebuddy_connection(config, env, connection, model):
    if not model or model == "auto" or not MODEL_ID.fullmatch(model):
        raise ProviderError("provider_model_required", "Choose a model for the CodeBuddy connection.")
    base = native_base(connection["base_url"], connection["protocol"])
    responses = connection["protocol"] == "responses"
    definition = {"id": model, "name": model, "supportsToolCall": True,
                  "apiKey": "${" + AGENT_KEY_ENV + "}", "url": base if responses else base + "/chat/completions"}
    if responses:
        definition["api"] = "openai-responses"
    atomic_write(Path(config).resolve() / "models.json", json.dumps({"models": [definition], "availableModels": [model]}).encode())
    for key in ("CODEBUDDY_AUTH_TOKEN", "CODEBUDDY_BASE_URL", "CODEBUDDY_API_KEY"):
        env.pop(key, None)
    env[AGENT_KEY_ENV] = connection["api_key"]


def configure_cli(agent, connection, model, command, env, config):
    if agent == "codex":
        split = command.index("-")
        env[PROVIDER_KEY_ENV] = connection["api_key"]
        return [*command[:split], *codex_connection_arguments(connection), *command[split:]]
    if agent == "codebuddy":
        codebuddy_connection(config, env, connection, model)
        return command

    base = native_base(connection["base_url"], connection["protocol"])
    key = connection["api_key"]
    if agent == "claude":
        for name in ("ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_CUSTOM_HEADERS", "CLAUDE_CODE_OAUTH_TOKEN",
                     "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY",
                     "CLAUDE_CODE_USE_ANTHROPIC_AWS"):
            env.pop(name, None)
        env.update(ANTHROPIC_BASE_URL=base, ANTHROPIC_API_KEY=key, CLAUDE_CONFIG_DIR=str(config))
        return [*command, "--setting-sources", ""]
    elif agent in {"gemini", "agy"}:
        env.update(GEMINI_API_KEY=key, GOOGLE_GEMINI_BASE_URL=base)
        if agent == "agy":
            updated = list(command)
            if "--model" in updated:
                # agy distinguishes native API model IDs from its account catalog labels.
                model_id = model.removeprefix("gemini-api://").removeprefix("models/")
                updated[updated.index("--model") + 1] = "gemini-api://" + model_id
            if "--settings" in updated:
                index = updated.index("--settings") + 1
                updated[index] = json.dumps({**json.loads(updated[index]), "modelProvider": "gemini"})
            else:
                updated.extend(["--settings", '{"modelProvider":"gemini"}'])
            return updated
        for name in ("GOOGLE_API_KEY", "GOOGLE_GENAI_USE_VERTEXAI", "GOOGLE_APPLICATION_CREDENTIALS"):
            env.pop(name, None)
        home = Path(env.get("GEMINI_CLI_HOME") or env.get("HOME") or Path.home())
        trusted_dir = home / ".cache" if env.get("SANDBOX") == "sandbox-exec" else home
        env.setdefault("GEMINI_CLI_TRUSTED_FOLDERS_PATH", str(trusted_dir / ".gemini" / "trustedFolders.json"))
        env["GEMINI_CLI_HOME"] = str(config)
        settings_dir = Path(config) / ".gemini"
        settings_dir.mkdir()
        (settings_dir / "settings.json").write_text(json.dumps({"security": {
            "auth": {"selectedType": "gemini-api-key", "enforcedType": "gemini-api-key"}}}))
    elif agent == "opencode":
        if not model or model == "auto" or not MODEL_ID.fullmatch(model):
            raise ProviderError("provider_model_required", "Choose a model for the OpenCode connection.")
        alias = "goodteam_api"
        package, suffix = {
            "responses": ("@ai-sdk/openai", ""), "chat_completions": ("@ai-sdk/openai-compatible", ""),
            "anthropic": ("@ai-sdk/anthropic", "/v1"), "gemini": ("@ai-sdk/google", "/v1beta"),
        }[connection["protocol"]]
        definition = {"npm": package, "name": "GoodTeam", "env": [AGENT_KEY_ENV],
                      "options": {"baseURL": base + suffix, "apiKey": "{env:" + AGENT_KEY_ENV + "}"},
                      "models": {model: {"name": model}}}
        env[AGENT_KEY_ENV] = key
        env["OPENCODE_CONFIG_CONTENT"] = json.dumps({"enabled_providers": [alias], "provider": {alias: definition}})
        updated = list(command)
        updated[updated.index("-m") + 1] = alias + "/" + model
        return updated
    else:
        raise ProviderError("unsupported_provider_protocol", "No native connection adapter for this Agent.")
    return command
