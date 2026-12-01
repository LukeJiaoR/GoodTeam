"""Portable personal-skill.v1 model. No host, provider, filesystem or task dependencies."""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime
from hashlib import sha256
import json
import re


SCHEMA = "personal-skill.v1"
READINGS = ("supports", "challenges", "unclear")


class ProfileError(ValueError):
    def __init__(self, message, *, status=400):
        super().__init__(message)
        self.status = status


def empty_profile():
    return {"schema": SCHEMA, "id": None, "revision": 0, "generation": 0, "last_correction": 0,
            "enabled": False, "entries": []}


def decode_profile(raw):
    """Read a portable v1 archive; never reinterpret an unknown version as an empty profile."""
    def strings(row, *keys):
        return isinstance(row, dict) and all(isinstance(row.get(key), str) for key in keys)

    try:
        profile = json.loads(raw)
        if (profile["schema"] != SCHEMA or type(profile["enabled"]) is not bool
                or any(type(profile[key]) is not int or not 0 <= profile[key] <= profile["revision"]
                       for key in ("revision", "generation", "last_correction"))
                or not (isinstance(profile["id"], str) or (profile["id"] is None and profile["revision"] == 0))
                or not isinstance(profile["entries"], list)):
            raise ValueError
        ids = set()
        for entry in profile["entries"]:
            if (not strings(entry, "id", "situation", "understanding", "updated_at") or entry["id"] in ids
                    or any(type(entry[k]) is not bool for k in ("personal", "archived", "user_edited"))
                    or not isinstance(entry["history"], list) or not isinstance(entry["trials"], list)
                    or not all(strings(v, "situation", "understanding") for v in entry["history"])):
                raise ValueError
            ids.add(entry["id"])
            for version in entry["history"]:
                clarification = version.get("clarification")
                if clarification is not None and (not strings(clarification, "message_id", "quote", "at")
                        or not strings(clarification.get("project"), "id", "label")):
                    raise ValueError
            origin = entry["origin"]
            if origin["kind"] == "conversation":
                if not strings(origin, "at", "quote", "message_id") or not strings(entry["project"], "id", "label") or not entry["trials"]:
                    raise ValueError
            elif origin["kind"] != "owner" or not strings(origin, "at") or entry["project"] is not None or not entry["personal"]:
                raise ValueError
            for trial in entry["trials"]:
                if (not strings(trial, "id", "prediction", "opened_from", "at", "situation", "understanding")
                        or not strings(trial["project"], "id", "label") or datetime.fromisoformat(trial["at"]).tzinfo is None):
                    raise ValueError
                feedback = trial["feedback"]
                if feedback is not None and (not strings(feedback, "message_id", "quote", "at", "reason")
                                             or feedback["reading"] not in READINGS):
                    raise ValueError
    except (ValueError, KeyError, TypeError, UnicodeError, RecursionError) as exc:
        raise ProfileError("The personal Skill file has an unreadable or unsupported format.", status=503) from exc
    return profile


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def _text(data, key, limit=800):
    value = data.get(key)
    if not isinstance(value, str) or not value.strip() or len(value) > limit or "\x00" in value:
        raise ProfileError(f"{key} must contain 1–{limit} characters.")
    return value.strip()


def _flag(data, key):
    if type(data.get(key)) is not bool:
        raise ProfileError(f"{key} must be true or false.")
    return data[key]


def _entry(profile, key):
    for item in profile["entries"]:
        if item["id"] == key:
            return item
    raise ProfileError("Personal Skill entry is unavailable.", status=404)


def _new_entry(identifier, data, origin, project, now):
    return {"id": identifier, "understanding": _text(data, "understanding"), "situation": _text(data, "situation"),
            "origin": origin, "project": project, "personal": project is None, "user_edited": project is None,
            "archived": False, "updated_at": now, "history": [], "trials": []}


def _remember_version(entry, now, actor):
    entry["history"].append({k: deepcopy(entry[k]) for k in
                             ("understanding", "situation", "personal", "archived", "user_edited")} |
                            {"replaced_at": now, "changed_by": actor})


def edit_profile(profile, data, *, now, new_id):
    """Owner edits use compare-and-swap and invalidate outstanding learning capabilities."""
    if type(data.get("expected_revision")) is not int or data["expected_revision"] != profile["revision"]:
        raise ProfileError("The profile changed. Reload to review it before saving.", status=409)
    action = data.get("action")
    if action == "toggle":
        profile["enabled"] = _flag(data, "enabled")
    elif action == "add":
        profile["entries"].append(_new_entry(new_id, data, {"kind": "owner", "at": now}, None, now))
    elif action in ("edit", "archive"):
        entry = _entry(profile, data.get("entry_id"))
        if action == "archive":
            changes = {"archived": _flag(data, "archived")}
        else:
            personal = _flag(data, "personal")
            if not personal and entry["project"] is None:
                raise ProfileError("This owner entry has no originating project.")
            changes = {"understanding": _text(data, "understanding"), "situation": _text(data, "situation"),
                       "personal": personal, "user_edited": True}
        _remember_version(entry, now, "owner" if action == "edit" else "archive")
        entry.update(changes, updated_at=now)
    else:
        raise ProfileError("Unknown personal Skill edit.")
    if profile["id"] is None:
        profile["id"] = new_id
    profile["revision"] += 1
    profile["generation"] += 1


def _same_project(source, project):
    return source is not None and source["id"] == project["id"]


def _visible(entry, project):
    return not entry["archived"] and (entry["personal"] or _same_project(entry["project"], project))


def _quote(data, source):
    quote = _text(data, "quote", 500)
    if quote not in source["content"]:
        raise ProfileError("Quote an exact passage from the current user's message.")
    evidence = {"message_id": source["id"], "quote": quote, "at": source["at"]}
    if "method_digest" in source:
        evidence["method_digest"] = source["method_digest"]
    return evidence


def _open_trial(trial):
    return trial["feedback"] is None and "superseded_by" not in trial


def _clarify(profile, entry, data, project, source, now):
    clarification = {**_quote(data, source), "project": project}
    for version in reversed(entry["history"]):
        previous = version.get("clarification")
        if previous and _same_project(previous["project"], project) and previous["message_id"] == source["id"]:
            if previous != clarification:
                raise ProfileError("This message already supplied a different clarification.", status=409)
            return {"entry_id": entry["id"]}
    if datetime.fromisoformat(source["at"]) <= datetime.fromisoformat(entry["updated_at"]):
        raise ProfileError("A clarification needs a user message received after the current wording.", status=409)
    _remember_version(entry, now, "conversation")
    entry["history"][-1]["clarification"] = clarification
    if not entry["personal"]:
        entry.update(understanding=clarification["quote"], user_edited=True)
    for trial in entry["trials"]:
        if _same_project(trial["project"], project) and _open_trial(trial):
            trial["superseded_by"] = source["id"]
    entry["updated_at"] = now
    profile["revision"] += 1
    profile["last_correction"] = profile["revision"]
    return {"entry_id": entry["id"]}


def learn(profile, data, *, project, source, now, generation):
    """The host authenticates the current human message, its origin and its admission time."""
    if not profile["enabled"] or profile["generation"] != generation:
        raise ProfileError("The personal Skill changed or was paused.", status=409)
    action = data.get("action")
    if action in ("notice", "try"):
        prediction = _text(data, "prediction")
    if action == "notice":
        original = _quote(data, source)
        identifier = digest([project["id"], source["id"], original["quote"]])[:32]
        existing = next((e for e in profile["entries"] if e["id"] == identifier), None)
        if existing is not None:
            first = existing["trials"][0]
            if any(_text(data, key) != first[key] for key in ("understanding", "situation", "prediction")):
                raise ProfileError("This observation already owns a different hypothesis.", status=409)
            return {"entry_id": identifier, "trial_id": first["id"]}
        entry = _new_entry(identifier, data, {"kind": "conversation", **original}, project, now)
        profile["entries"].append(entry)
    else:
        entry = _entry(profile, data.get("entry_id"))
        if not _visible(entry, project):
            raise ProfileError("Personal Skill entry is unavailable.", status=404)
    if action == "clarify":
        return _clarify(profile, entry, data, project, source, now)
    if action in ("notice", "try"):
        identifier = digest([project["id"], source["id"], entry["id"]])[:32]
        previous = next((trial for trial in entry["trials"] if trial["id"] == identifier), None)
        if previous:
            if previous["prediction"] != prediction:
                raise ProfileError("This turn already recorded a different prediction.", status=409)
            return {"entry_id": entry["id"], "trial_id": identifier}
        if any(_same_project(t["project"], project) and _open_trial(t) for t in entry["trials"]):
            raise ProfileError("This project already has an open prediction for this idea.", status=409)
        entry["trials"].append({"id": identifier, "project": project, "prediction": prediction, "at": now,
                                "opened_from": source["id"], "understanding": entry["understanding"],
                                "situation": entry["situation"], "feedback": None})
        if "method_digest" in source:
            entry["trials"][-1]["method_digest"] = source["method_digest"]
    elif action == "compare":
        trial = next((t for t in entry["trials"] if t["id"] == data.get("trial_id") and _same_project(t["project"], project)), None)
        if not trial:
            raise ProfileError("No matching trial in this project.")
        if "superseded_by" in trial:
            raise ProfileError("The user clarified this idea after the prediction was recorded.", status=409)
        if source["id"] == trial["opened_from"] or datetime.fromisoformat(source["at"]) <= datetime.fromisoformat(trial["at"]):
            raise ProfileError("A prediction needs a new human message received after it was recorded.", status=409)
        reading = data.get("reading")
        if reading not in READINGS:
            raise ProfileError("Choose supports, challenges or unclear.")
        feedback = {**_quote(data, source), "reading": reading, "reason": _text(data, "reason")}
        if data.get("refinement"):
            feedback["refinement"] = _text(data, "refinement")
        if trial["feedback"] is not None:
            if trial["feedback"] != feedback:
                raise ProfileError("This trial already has a different comparison.", status=409)
            return {"entry_id": entry["id"], "trial_id": trial["id"]}
        trial["feedback"] = feedback
        if "refinement" in feedback and not entry["user_edited"]:
            _remember_version(entry, now, "manager")
            entry["understanding"] = feedback["refinement"]
        if reading == "challenges" or "refinement" in feedback:
            profile["last_correction"] = profile["revision"] + 1
        identifier = trial["id"]
    else:
        raise ProfileError("Unknown personal Skill learning operation.")
    entry["updated_at"] = now
    profile["revision"] += 1
    return {"entry_id": entry["id"], "trial_id": identifier}


def _terms(text):
    words = re.findall(r"[a-z0-9]+|[\u3400-\u9fff]+", text.casefold())
    return {part for word in words for part in
            ([word] if word.isascii() or len(word) == 1 else [word[i:i + 2] for i in range(len(word) - 1)])}


def _project_clarifications(entry):
    """A correction to a shared idea stays in the project where the user made it."""
    corrections = {}
    if entry["personal"]:
        for version in entry["history"]:
            if version.get("changed_by") == "owner":
                corrections.clear()
            elif note := version.get("clarification"):
                corrections[note["project"]["id"]] = note
    return corrections


def _has_current_wording(entry):
    if entry["user_edited"]:
        return True
    for trial in reversed(entry["trials"]):
        feedback = trial["feedback"]
        if feedback and feedback["reading"] != "unclear":
            if feedback.get("refinement") == entry["understanding"]:
                return True
            return feedback["reading"] == "supports" and trial["understanding"] == entry["understanding"]
    return False


def current_skill(profile):
    entries = []
    for entry in profile["entries"]:
        if not entry["archived"] and not _has_current_wording(entry):
            continue
        entries.append({key: entry[key] for key in ("id", "understanding", "situation", "personal", "archived")} | {
            "project": entry["project"]["label"] if entry["project"] else None,
            "local_wording": [{"project_id": project_id, "project": note["project"]["label"], "understanding": note["quote"]}
                              for project_id, note in _project_clarifications(entry).items()]})
    return {"enabled": profile["enabled"], "revision": profile["revision"], "entries": entries}


def context_for(profile, project, query):
    """Only interpretations can be shared across projects. Quotes and trials stay with their source."""
    if not profile["enabled"]:
        return None
    terms = _terms(query)
    visible = (entry for entry in profile["entries"] if _visible(entry, project))
    def rank(entry):
        return (len(terms & _terms(entry["situation"] + " " + entry["understanding"])), entry["updated_at"])
    items = []
    for entry in sorted(visible, key=rank, reverse=True)[:12]:
        trials = [trial for trial in entry["trials"] if _same_project(trial["project"], project)]
        latest = next((t for t in reversed(trials) if t["feedback"]), None)
        pending = next((t for t in reversed(trials) if _open_trial(t)), None)
        local = _project_clarifications(entry).get(project["id"])
        items.append({"id": entry["id"], "understanding": entry["understanding"], "situation": entry["situation"],
                      "standing": "owner" if entry["user_edited"] else "hypothesis",
                      **({"project_clarification": local["quote"]} if local else {}),
                      "original_quote": entry["origin"].get("quote") if _same_project(entry["project"], project) else None,
                      "last_comparison": {"tested_understanding": latest["understanding"], "prediction": latest["prediction"],
                                          "kind": latest["feedback"].get("kind", "later_message"),
                                          **{k: latest["feedback"][k] for k in ("quote", "reading", "reason")}} if latest else None,
                      "open_trial": {k: pending[k] for k in ("id", "understanding", "prediction")} if pending else None})
    return {"schema": SCHEMA, "id": profile["id"], "generation": profile["generation"],
            "last_correction": profile["last_correction"], "entries": items}


def skill_markdown(profile):
    lines = ["---", "name: personal-skill", "description: Contextual working preferences of the local user.",
             "---", "", "# Personal Skill", "", "Use these as context. Reconsider them with the user as circumstances change.",
             "Current requests and permissions take precedence.", ""]
    for entry in current_skill(profile)["entries"]:
        if entry["archived"]:
            continue
        scope = "Personal" if entry["personal"] else entry["project"]
        lines.extend([f"## {entry['understanding']}", "", scope, "", entry["situation"], ""])
        for note in entry["local_wording"]:
            lines.extend([f"{note['project']} · {note['understanding']}", ""])
    return "\n".join(lines)


if __name__ == "__main__":
    import argparse
    from pathlib import Path

    parser = argparse.ArgumentParser(description="Render a portable personal-skill.v1 archive as SKILL.md.")
    parser.add_argument("archive", type=Path)
    args = parser.parse_args()
    try:
        print(skill_markdown(decode_profile(args.archive.read_bytes())))
    except (OSError, ProfileError) as error:
        parser.exit(1, str(error) + "\n")
