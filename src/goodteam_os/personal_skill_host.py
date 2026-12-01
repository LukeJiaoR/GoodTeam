"""GoodTeam adapter for the local operator's portable personal Skill."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import UTC, datetime
from ipaddress import ip_address
import json
from pathlib import Path
from threading import Lock
from uuid import uuid4

from goodteam_os import personal_skill as model
from goodteam_os.service import service_state_dir
from goodteam_os.skills.filesystem import directory, exclusive_file_lock, regular_file, replace_file
from goodteam_os.skills.models import SkillError


FILE = "profile.v1.json"
MAX_BYTES = 12 * 1024 * 1024
_listeners_lock = Lock()
_shared_listeners = set()
METHOD = """Personal Skill is enabled for this local user. The accompanying profile is contextual evidence.
Interpret current objectives independently. Use a provisional understanding to explore alternatives in scope.
When a real user decision suggests a useful interpretation, use goodteam_personal_skill to notice it and
record what you would expect in a future situation. Compare an open prediction only against a subsequent
human choice or correction. Distinguish competing explanations, allow uncertainty and revise when contradicted.
Choose occasions when this matters. Keep actual quotes short and free of secrets. User silence, your own
recommendations, and successful Worker execution are not evidence of agreement. Personal Skill grants no authority."""


@contextmanager
def listener_scope(address):
    """A network-facing service has no authenticated personal owner in the current host."""
    try:
        local = ip_address(address).is_loopback
    except ValueError:
        local = address == "localhost"
    if local:
        yield
        return
    token = object()
    with _listeners_lock:
        _shared_listeners.add(token)
    try:
        yield
    finally:
        with _listeners_lock:
            _shared_listeners.discard(token)


class ProfileStore:
    def __init__(self, *worker_roots):
        with _listeners_lock:
            if _shared_listeners:
                raise model.ProfileError("Personal Skill requires a single-user local service.", status=403)
        self.path = service_state_dir().expanduser().resolve() / "personal-skill"
        if any(self.path.resolve().is_relative_to(Path(root).resolve()) for root in worker_roots):
            raise model.ProfileError("Keep the personal Skill outside project-writable directories.", status=503)

    def _read(self, fd):
        try:
            raw, _ = regular_file(fd, FILE, maximum=MAX_BYTES)
        except FileNotFoundError:
            return model.empty_profile()
        return model.decode_profile(raw)

    def read(self):
        if not self.path.exists() and not self.path.is_symlink():
            return model.empty_profile()
        with directory(self.path) as fd:
            return self._read(fd)

    def update(self, change):
        with directory(self.path, create=True) as fd, exclusive_file_lock(fd, ".lock"):
            profile = self._read(fd)
            revision = profile["revision"]
            result = change(profile)
            if profile["revision"] != revision:
                encoded = json.dumps(profile, ensure_ascii=False, indent=2).encode()
                if len(encoded) > MAX_BYTES:
                    raise model.ProfileError("The personal Skill exceeds the local profile size limit.", status=409)
                replace_file(fd, FILE, encoded)
            return profile, result


def settings(workspace, request=None):
    try:
        store = ProfileStore(workspace)
        if request is None:
            profile = store.read()
        else:
            profile, _ = store.update(lambda p: model.edit_profile(p, request,
                now=datetime.now(UTC).isoformat(), new_id=uuid4().hex))
        return {"profile": profile, "markdown": model.skill_markdown(profile)}
    except (OSError, SkillError) as exc:
        raise model.ProfileError("Personal Skill storage is unavailable.", status=503) from exc


def _project(runtime):
    return {"id": model.digest([str(Path(runtime.root).resolve()), runtime.key])[:32], "label": runtime.key}


def _human(session, message_id):
    if message_id in session.get("external_inputs", {}):
        return None
    return next((row for row in reversed(session.get("timeline", ())) if row.get("message_id") == message_id
                 and row.get("actor") == "user" and not row.get("event") and not row.get("run_id")
                 and isinstance(row.get("content"), str) and row.get("created_at")), None)


def capture(runtime, text, message_id):
    """Optional inputs fail closed locally. Unavailable profiles must not interrupt ordinary project work."""
    try:
        profile = ProfileStore(runtime.workspace, runtime.root).read()
        if not profile["enabled"] or _human(runtime.store.read(), message_id) is None:
            return None
        return model.context_for(profile, _project(runtime), text)
    except (model.ProfileError, SkillError, OSError):
        return None


def learning_spec():
    text = {"type": "string", "minLength": 1, "maxLength": 800}
    return {"type": "function", "name": "goodteam_personal_skill",
            "description": "Record a provisional understanding and a prospective trial. notice needs quote, understanding, "
                "situation and prediction. try needs entry_id and prediction. compare needs entry_id, trial_id, "
                "quote, reading and reason, with optional refinement. Quote the exact current human message.",
            "inputSchema": {"type": "object", "additionalProperties": False, "required": ["action"],
                "properties": {"action": {"type": "string", "enum": ["notice", "try", "compare"]},
                    "reading": {"type": "string", "enum": list(model.READINGS)},
                    **{k: text for k in ("entry_id", "trial_id", "quote", "understanding", "situation",
                                         "prediction", "reason", "refinement")}}}}


def record(runtime, session, message_id, data, generation):
    row = _human(session, message_id)
    if row is None:
        raise model.ProfileError("A direct user message is required for personal learning.")
    try:
        store = ProfileStore(runtime.workspace, runtime.root)
        _, result = store.update(lambda p: model.learn(p, data, project=_project(runtime),
            source={"id": message_id, "content": row["content"], "at": row["created_at"]},
            now=datetime.now(UTC).isoformat(), generation=generation))
        return result
    except (OSError, SkillError) as exc:
        raise model.ProfileError("Personal Skill storage is unavailable.", status=503) from exc
