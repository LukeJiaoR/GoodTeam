"""GoodTeam adapter for the local operator's portable personal Skill."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import UTC, datetime
from hashlib import sha256
from importlib.resources import files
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

    def learning_method(self):
        with directory(self.path) as fd:
            try:
                raw, _ = regular_file(fd, "LEARNING.md", maximum=16 * 1024)
            except FileNotFoundError:
                raw = files("goodteam_os").joinpath("personal_learning", "SKILL.md").read_bytes()
        try:
            text = raw.decode("utf-8")
        except UnicodeError as exc:
            raise model.ProfileError("The learning Skill must be UTF-8.") from exc
        if not text.strip() or "\x00" in text:
            raise model.ProfileError("The learning Skill must contain readable instructions.")
        return {"text": text, "sha256": sha256(raw).hexdigest()}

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


def settings(workspace, request=None, *, current_only=False):
    try:
        store = ProfileStore(workspace)
        if request is None:
            profile = store.read()
        else:
            profile, _ = store.update(lambda p: model.edit_profile(p, request,
                now=datetime.now(UTC).isoformat(), new_id=uuid4().hex))
        if current_only:
            return model.current_skill(profile)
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
        store = ProfileStore(runtime.workspace, runtime.root)
        profile = store.read()
        if not profile["enabled"] or _human(runtime.store.read(), message_id) is None:
            return None
        return {"profile": model.context_for(profile, _project(runtime), text), "method": store.learning_method()}
    except (model.ProfileError, SkillError, OSError):
        return None


def learning_spec():
    text = {"type": "string", "minLength": 1, "maxLength": 800}
    return {"type": "function", "name": "goodteam_personal_skill",
            "description": "Record a provisional understanding and a prospective trial. notice needs quote, understanding, "
                "situation and prediction. try needs entry_id and prediction. compare needs entry_id, trial_id, "
                "quote, reading and reason, with optional refinement. clarify needs entry_id and an exact quote "
                "in which the user explicitly corrects their preference. Each quote must come from this user turn.",
            "inputSchema": {"type": "object", "additionalProperties": False, "required": ["action"],
                "properties": {"action": {"type": "string", "enum": ["notice", "try", "compare", "clarify"]},
                    "reading": {"type": "string", "enum": list(model.READINGS)},
                    **{k: text for k in ("entry_id", "trial_id", "quote", "understanding", "situation",
                                         "prediction", "reason", "refinement")}}}}


def record(runtime, session, message_id, data, generation, *, method_digest=None):
    row = _human(session, message_id)
    if row is None:
        raise model.ProfileError("A direct user message is required for personal learning.")
    try:
        store = ProfileStore(runtime.workspace, runtime.root)
        source = {"id": message_id, "content": row["content"], "at": row["created_at"]}
        if method_digest:
            source["method_digest"] = method_digest
        _, result = store.update(lambda p: model.learn(p, data, project=_project(runtime), source=source,
            now=datetime.now(UTC).isoformat(), generation=generation))
        return result
    except (OSError, SkillError) as exc:
        raise model.ProfileError("Personal Skill storage is unavailable.", status=503) from exc
