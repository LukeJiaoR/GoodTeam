"""Native Agent protocols and bounded model-service checks for Settings."""

import json
import re
from urllib.parse import quote, urlsplit

import httpx


OPENAI_PROTOCOLS = ("responses", "chat_completions")
PROTOCOLS = (*OPENAI_PROTOCOLS, "anthropic", "gemini")
# The first mutually supported fallback is used when the service's primary protocol is unavailable.
AGENT_PROTOCOLS = {
    "codex": ("responses",),
    "claude": ("anthropic",),
    "codebuddy": ("responses", "chat_completions"),
    "gemini": ("gemini",),
    "agy": ("gemini",),
    "opencode": ("chat_completions", "responses", "anthropic", "gemini"),
    "pi": ("responses", "chat_completions", "anthropic", "gemini"),
}
AGENT_NAMES = {"codex": "Codex", "claude": "Claude Code", "codebuddy": "CodeBuddy",
               "gemini": "Gemini CLI", "agy": "Antigravity", "opencode": "OpenCode", "pi": "Pi"}
MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,199}")


class ProviderError(ValueError):
    def __init__(self, code, message, status=400):
        super().__init__(message)
        self.code, self.status = code, status


def canonical_agent(agent):
    return {"anthropic": "claude", "pi-rpc": "pi", "antigravity": "agy"}.get(agent, agent)


def supported_protocols(connection):
    return connection.get("protocols", [connection.get("protocol", "responses")])


def matching_protocol(agent, connection):
    native = AGENT_PROTOCOLS.get(canonical_agent(agent), ())
    primary, *additional = supported_protocols(connection)
    return primary if primary in native else next((p for p in native if p in additional), None)


def native_protocol(agent, connection, requested=None):
    agent = canonical_agent(agent)
    native = AGENT_PROTOCOLS.get(agent, ())
    offered = supported_protocols(connection)
    selected = requested or matching_protocol(agent, connection)
    if selected not in native or selected not in offered:
        raise ProviderError("unsupported_provider_protocol", f"{agent} needs a compatible native API protocol.")
    if agent != "codex" and not connection["api_key"]:
        raise ProviderError(f"{agent}_provider_key_required", f"{AGENT_NAMES[agent]} requires an API key for a saved connection.")
    return selected


def native_base(base_url, protocol):
    # OpenAI clients expect the version in the URL. Anthropic and Google clients append it.
    base = base_url.rstrip("/")
    if protocol in OPENAI_PROTOCOLS:
        return base if urlsplit(base).path else base + "/v1"
    return re.sub(r"/(?:v1|v1beta)$", "", base)


def _request(connection, protocol, resource, *, body=None):
    if protocol not in PROTOCOLS:
        raise ProviderError("unsupported_provider_protocol", "Choose a supported API protocol.")
    headers = {}
    key = connection["api_key"]
    if protocol == "anthropic":
        headers["anthropic-version"] = "2023-06-01"
        if key:
            headers["x-api-key"] = key
    elif protocol == "gemini":
        if key:
            headers["x-goog-api-key"] = key
    elif key:
        headers["Authorization"] = "Bearer " + key
    url = native_base(connection["base_url"], protocol) + resource
    try:
        with httpx.Client(follow_redirects=False, timeout=10) as client:
            with client.stream("POST" if body else "GET", url, headers=headers, json=body) as response:
                response.raise_for_status()
                raw = bytearray()
                for chunk in response.iter_bytes():
                    raw.extend(chunk)
                    if len(raw) > 1024 * 1024:
                        raise ValueError
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            raise ValueError
        return payload
    except (httpx.HTTPError, OSError, ValueError) as exc:
        status = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else None
        code = "provider_auth_failed" if status in {401, 403} else "provider_models_unavailable"
        message = ("Protocol test failed. Check the protocol, Base URL, API key and model."
                   if body else "Model discovery failed. Check the Base URL and API Key.")
        raise ProviderError(code, message) from None


def fetch_models(connection, protocol=None):
    protocol = protocol or connection.get("protocol", "responses")
    path = {"anthropic": "/v1/models", "gemini": "/v1beta/models"}.get(protocol, "/models")
    payload = _request(connection, protocol, path)
    items = payload.get("data", payload.get("models"))
    if not isinstance(items, list):
        raise ProviderError("provider_models_unavailable", "Could not read the model list. You can enter a model ID manually.")
    names = set()
    for item in items:
        if isinstance(item, dict):
            model = item.get("name") if protocol == "gemini" else item.get("id", item.get("slug"))
            if isinstance(model, str):
                model = model.removeprefix("models/") if protocol == "gemini" else model
                if MODEL_ID.fullmatch(model):
                    names.add(model)
    return {"models": sorted(names)[:2000], "source": "provider"}


def probe_protocol(connection, protocol, model):
    if not isinstance(model, str) or not MODEL_ID.fullmatch(model):
        raise ProviderError("invalid_provider_model", "Choose a model for the protocol test.")
    prompt = "Reply OK."
    messages = [{"role": "user", "content": prompt}]
    if protocol == "responses":
        data = _request(connection, protocol, "/responses",
                        body={"model": model, "input": prompt, "max_output_tokens": 16, "store": False})
        ok = data.get("object") == "response" and data.get("status") in {"completed", "incomplete"} and isinstance(data.get("output"), list)
    elif protocol == "chat_completions":
        data = _request(connection, protocol, "/chat/completions",
                        body={"model": model, "messages": messages, "max_tokens": 16})
        ok = isinstance(data.get("choices"), list) and any(isinstance(c, dict) and isinstance(c.get("message"), dict) for c in data["choices"])
    elif protocol == "anthropic":
        data = _request(connection, protocol, "/v1/messages",
                        body={"model": model, "messages": messages, "max_tokens": 16})
        ok = data.get("type") == "message" and isinstance(data.get("content"), list)
    elif protocol == "gemini":
        path = "/v1beta/models/" + quote(model.removeprefix("models/"), safe="") + ":generateContent"
        data = _request(connection, protocol, path, body={"contents": [{"parts": [{"text": prompt}]}],
                                                         "generationConfig": {"maxOutputTokens": 16}})
        ok = isinstance(data.get("candidates"), list) and any(isinstance(c, dict) and "content" in c for c in data["candidates"])
    else:
        raise ProviderError("unsupported_provider_protocol", "Choose a supported API protocol.")
    if not ok:
        raise ProviderError("provider_protocol_mismatch", "The response did not match the selected API protocol.")
    return {"protocol": protocol, "model": model, "verified": True}
