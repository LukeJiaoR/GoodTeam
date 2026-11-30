"""[INPUT]: PostgreSQL 文档存储与原生 API 协议。
[OUTPUT]: Provider 引用、精确版本与 Worker 启动解析、原生连接配置。
[POS]: 各 Agent 独立选择共享连接和默认模型。保存和模型发现仅在原 API 地址继承密钥。
[PROTOCOL]: Update this header on change, then check AGENTS.md
"""
from __future__ import annotations

import json
from pathlib import Path
import re
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

from goodteam_os.provider_protocols import (
    AGENT_NAMES, AGENT_PROTOCOLS, MODEL_ID, OPENAI_PROTOCOLS, PROTOCOLS, ProviderError, canonical_agent,
    fetch_models, matching_protocol, native_base, native_protocol, probe_protocol, supported_protocols,
)

from goodteam_os.database import database_configured
from goodteam_os import state_documents
from goodteam_os.service import service_state_dir

PROVIDER_KEY_ENV = "GOODTEAM_CODEX_PROVIDER_API_KEY"
PI_PROVIDER_KEY_ENV = "GOODTEAM_PI_PROVIDER_API_KEY"
PI_PROVIDER_ALIAS = "goodteam_api"
_PUBLIC_FIELDS = ("id", "revision", "name", "protocol", "base_url", "model")


def valid_reference(reference):
    return (isinstance(reference, dict) and {"id", "revision"} <= reference.keys() <= {"id", "revision", "protocol", "model"}
            and isinstance(reference["id"], str) and re.fullmatch(r"provider-[a-f0-9]{32}", reference["id"]) is not None
            and type(reference["revision"]) is int and reference["revision"] > 0
            and reference.get("protocol", "responses") in PROTOCOLS
            and isinstance(reference.get("model", ""), str)
            and (not reference.get("model") or MODEL_ID.fullmatch(reference["model"]) is not None))


def _text(value, label, maximum, *, optional=False):
    if not isinstance(value, str) or len(value) > maximum or any(ord(c) < 32 for c in value):
        raise ProviderError("invalid_provider", f"Invalid {label}.")
    value = value.strip()
    if not value and not optional:
        raise ProviderError("invalid_provider", f"{label} is required.")
    return value


def normalize_connection(request, previous=None):
    previous = previous or {}
    protocols = request.get("protocols", [request["protocol"]] if "protocol" in request else supported_protocols(previous))
    if (not isinstance(protocols, list) or not protocols or len(protocols) > len(PROTOCOLS)
            or any(p not in PROTOCOLS for p in protocols) or len(set(protocols)) != len(protocols)):
        raise ProviderError("unsupported_provider_protocol", "Choose one or more supported API protocols.")
    base_url = _text(request.get("base_url", ""), "Base URL", 2048)
    try:
        url = urlsplit(base_url)
        if (url.scheme not in {"https", "http"} or not url.hostname or url.username or url.password
                or url.query or url.fragment or any(c.isspace() or c in "{}\\\"'" for c in base_url)):
            raise ValueError
        url.port
    except ValueError:
        raise ProviderError("invalid_provider_url", "Use an HTTP(S) Base URL without credentials, query or fragment.") from None
    path = url.path.rstrip("/") or "/v1"
    if path.endswith(("/responses", "/chat/completions", "/models", "/embeddings", "/messages")):
        raise ProviderError("invalid_provider_url", "Enter the API base URL, such as https://api.example.com/v1.")
    base_url = urlunsplit((url.scheme, url.netloc, path, "", ""))
    saved_key = previous.get("api_key", "") if base_url == previous.get("base_url") else ""
    model = _text(request.get("model", previous.get("model", "")), "Model", 200, optional=True)
    if model and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]*", model) is None:
        raise ProviderError("invalid_provider_model", "Enter a model identifier without spaces.")
    return {
        "protocol": protocols[0], "protocols": protocols,
        "name": _text(request.get("name", ""), "Provider name", 100),
        "base_url": base_url, "model": model,
        "api_key": _text(request.get("api_key", saved_key), "API Key", 8192, optional=True),
    }


def public_connection(value):
    return {**{key: value[key] for key in _PUBLIC_FIELDS}, "protocols": supported_protocols(value),
            "agent_protocols": {agent: protocol for agent in AGENT_PROTOCOLS
                                if (protocol := matching_protocol(agent, value))},
            "has_api_key": bool(value["api_key"])}


class ProviderStore:
    def __init__(self):
        self.root = Path(service_state_dir()).expanduser().resolve() / "providers"
        self.path = self.root / "connections.json"

    def _read(self):
        try:
            data = state_documents.read_json(self.path)
        except FileNotFoundError:
            return {"version": 1, "revision": 0, "providers": [], "active": {}}
        try:
            assert data["version"] == 1 and type(data["revision"]) is int
            assert isinstance(data["providers"], list) and isinstance(data["active"], dict)
            ids = set()
            for item in data["providers"]:
                assert re.fullmatch(r"provider-[a-f0-9]{32}", item["id"]) and item["id"] not in ids
                assert type(item["revision"]) is int and item["revision"] > 0
                normalized = normalize_connection(item)
                assert normalized == {**{k: item[k] for k in normalized if k != "protocols"},
                                      "protocols": supported_protocols(item)}
                ids.add(item["id"])
            assert all(k in AGENT_PROTOCOLS and v in ids for k, v in data["active"].items())
            assert isinstance(data.get("agent_models", {}), dict)
            for agent, model in data.get("agent_models", {}).items():
                assert agent in data["active"] and isinstance(model, str) and (not model or MODEL_ID.fullmatch(model))
            embedding = data.get("embeddings")
            if embedding is not None:
                assert set(embedding) == {"provider_id", "model", "revision"}
                assert embedding["provider_id"] in ids
                assert type(embedding["revision"]) is int and embedding["revision"] > 0
                assert re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,199}", embedding["model"])
            return data
        except (AssertionError, KeyError, ValueError, TypeError):
            raise ProviderError("provider_store_invalid", "GoodTeam provider settings are unreadable.", 500) from None

    def read(self):
        state_documents.ensure_storage_config(self.path)
        if not database_configured():
            return {"version": 1, "revision": 0, "providers": [], "active": {}}
        with state_documents.document_lock(self.path):
            return self._read()

    def view(self):
        return self._view(self.read(), configured=database_configured())

    @staticmethod
    def _view(data, *, configured):
        return {"configured": configured, "storage": "postgresql",
                "revision": data["revision"], "active": data["active"],
                "embeddings": data.get("embeddings"), "agent_models": data.get("agent_models", {}),
                "protocols": list(PROTOCOLS),
                "providers": [public_connection(p) for p in data["providers"]],
                "agents": [{"id": agent, "name": AGENT_NAMES[agent], "protocols": list(protocols),
                            "requires_key": agent != "codex", "manager": agent in {"codex", "codebuddy"}}
                           for agent, protocols in AGENT_PROTOCOLS.items()]}

    def active_connections(self):
        data = self.read()
        by_id = {p["id"]: p for p in data["providers"]}
        models = data.get("agent_models", {})
        return {agent: {**by_id[identifier], "protocol": native_protocol(agent, by_id[identifier]),
                        **({"model": models[agent], "agent_model": models[agent]} if agent in models else {})}
                for agent, identifier in data["active"].items()}

    def active(self, agent="codex"):
        return self.active_connections().get(canonical_agent(agent))

    def embedding_connection(self):
        data = self.read()
        setting = data.get("embeddings")
        if setting is None:
            return None
        provider = next(p for p in data["providers"] if p["id"] == setting["provider_id"])
        return {**provider, "model": setting["model"], "embedding_revision": setting["revision"]}

    def update(self, request):
        if not database_configured():
            raise ProviderError("provider_database_required", "Configure GoodTeam PostgreSQL before managing providers.", 409)
        with state_documents.document_lock(self.path), state_documents.connection() as conn, conn.transaction():
            data = self._read()
            if type(request.get("expected_revision")) is not int or request["expected_revision"] != data["revision"]:
                raise ProviderError("provider_settings_changed", "Provider settings changed. Refresh and try again.", 409)
            action = request.get("action")
            identifier = request.get("id", "")
            previous = next((p for p in data["providers"] if p["id"] == identifier), None)
            if identifier and previous is None:
                raise ProviderError("provider_not_found", "Provider no longer exists.", 404)
            if action == "save":
                item = normalize_connection(request, previous)
                item.update(id=identifier or "provider-" + uuid4().hex,
                            revision=(previous["revision"] + 1 if previous else 1))
                for agent, active_id in data["active"].items():
                    if active_id == identifier:
                        native_protocol(agent, item)
                if identifier and identifier == (data.get("embeddings") or {}).get("provider_id") and not any(p in OPENAI_PROTOCOLS for p in item["protocols"]):
                    raise ProviderError("provider_in_use", "Choose another embedding provider before changing its protocols.", 409)
                data["providers"] = [item if p["id"] == identifier else p for p in data["providers"]]
                if previous is None:
                    if len(data["providers"]) >= 100:
                        raise ProviderError("provider_limit", "At most 100 providers can be saved.")
                    data["providers"].append(item)
            elif action == "activate":
                agent = request.get("agent", "codex")
                if not isinstance(agent, str) or canonical_agent(agent) not in AGENT_PROTOCOLS:
                    raise ProviderError("invalid_provider", "Unknown agent.")
                agent = canonical_agent(agent)
                models = data.setdefault("agent_models", {})
                if previous is None:
                    models.pop(agent, None)
                    data["active"].pop(agent, None)
                else:
                    native_protocol(agent, previous)
                    if "model" in request:
                        model = _text(request["model"], "Default model", 200, optional=True)
                        if model and not MODEL_ID.fullmatch(model):
                            raise ProviderError("invalid_provider_model", "Enter a valid model ID.")
                        models[agent] = model
                    elif data["active"].get(agent) != identifier:
                        models.pop(agent, None)
                    data["active"][agent] = identifier
            elif action == "delete" and previous:
                if identifier in data["active"].values() or identifier == (data.get("embeddings") or {}).get("provider_id"):
                    raise ProviderError("provider_in_use", "Switch the active provider before deleting it.", 409)
                data["providers"] = [p for p in data["providers"] if p["id"] != identifier]
            elif action == "configure_embeddings":
                provider_id = request.get("provider_id", "")
                if not isinstance(provider_id, str):
                    raise ProviderError("invalid_provider", "Choose a saved embedding provider.")
                if provider_id:
                    selected = next((p for p in data["providers"] if p["id"] == provider_id), None)
                    if selected is None:
                        raise ProviderError("provider_not_found", "Choose a saved embedding provider.", 404)
                    if not any(p in OPENAI_PROTOCOLS for p in supported_protocols(selected)):
                        raise ProviderError("unsupported_provider_protocol", "Memory retrieval requires an OpenAI-compatible embeddings endpoint.")
                    model = _text(request.get("model", ""), "Embedding model", 200)
                    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]*", model) is None:
                        raise ProviderError("invalid_provider_model", "Enter a model identifier without spaces.")
                    from goodteam_os.memory_embeddings import ensure_index
                    ensure_index(conn)
                    data["embeddings"] = {"provider_id": provider_id, "model": model, "revision": data["revision"] + 1}
                else:
                    data["embeddings"] = None
            else:
                raise ProviderError("invalid_provider_action", "Unknown provider action.")
            data["revision"] += 1
            state_documents.write_json(self.path, data, storage_root=self.root)
            return self._view(data, configured=True)

    def capture(self, agent="codex"):
        return self.reference(self.active(agent))

    @staticmethod
    def reference(current):
        return ({"id": current["id"], "revision": current["revision"],
                 **({"protocol": current["protocol"]} if current["protocol"] != "responses" else {}),
                 **({"model": current["agent_model"]} if "agent_model" in current else {})} if current else None)

    def resolve_worker(self, reference, *, agent="codex"):
        """Use the current configuration of the connection selected for this Worker."""
        return self._resolve(reference, agent=agent, require_revision=False)

    def resolve(self, reference, *, agent="codex"):
        return self._resolve(reference, agent=agent, require_revision=True)

    def _resolve(self, reference, *, agent, require_revision):
        if reference is None:
            return None  # Historical/local jobs never acquire a newly activated connection.
        data = self.read()
        for item in data["providers"]:
            if (valid_reference(reference) and reference["id"] == item["id"]
                    and (not require_revision or reference["revision"] == item["revision"])):
                protocol = native_protocol(agent, item, reference.get("protocol", "responses"))
                return {**item, "protocol": protocol, "model": reference.get("model", item["model"])}
        if not require_revision:
            raise ProviderError("provider_not_found", "This job's provider is unavailable. Choose another provider for a new task.", 409)
        raise ProviderError("provider_connection_changed", "This job's provider was edited or removed. Create a new task.", 409)

    def _draft(self, request):
        previous = None
        if request.get("id"):
            previous = next((p for p in self.read()["providers"] if p["id"] == request["id"]), None)
            if previous is None:
                raise ProviderError("provider_not_found", "Provider no longer exists.", 404)
        defaults = {key: previous[key] for key in ("name", "base_url", "model")} if previous else {}
        return normalize_connection({**defaults, **request}, previous)

    def fetch_models(self, request):
        connection = self._draft(request)
        return fetch_models(connection, request.get("test_protocol", connection["protocol"]))

    def test_protocol(self, request):
        connection = self._draft(request)
        return probe_protocol(connection, request.get("test_protocol", connection["protocol"]), request.get("test_model"))


def codex_connection_arguments(connection):
    alias = "goodteam_api"
    options = {"model_provider": alias,
               f"model_providers.{alias}": {"name": connection["name"], "base_url": connection["base_url"],
                   "wire_api": "responses", "requires_openai_auth": False,
                   **({"env_key": PROVIDER_KEY_ENV} if connection["api_key"] else {})}}
    # One inline table replaces the entire provider definition, so inherited
    # headers/auth cannot leak into the selected endpoint. Secrets are env-only.
    provider = options.pop(f"model_providers.{alias}")
    encoded = "{ " + ", ".join(f"{k} = {json.dumps(v)}" for k, v in provider.items()) + " }"
    return ["-c", f'model_provider={json.dumps(alias)}', "-c", f"model_providers.{alias}={encoded}"]


def pi_connection_configuration(connection, model):
    protocol = native_protocol("pi", connection, connection.get("protocol", "responses"))
    if not model:
        raise ProviderError("pi_provider_model_required", "Choose a Pi model or set a default model on the shared connection.")
    base = native_base(connection["base_url"], protocol)
    return {"providers": {PI_PROVIDER_ALIAS: {
        "baseUrl": base + "/v1beta" if protocol == "gemini" else base, "api": {
            "responses": "openai-responses", "chat_completions": "openai-completions",
            "anthropic": "anthropic-messages", "gemini": "google-generative-ai",
        }[protocol],
        "apiKey": "$" + PI_PROVIDER_KEY_ENV, "models": [{"id": model}],
    }}}
