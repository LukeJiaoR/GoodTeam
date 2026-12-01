"""The portable profile, prospective trials and local host boundaries."""
from datetime import UTC, datetime
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from goodteam_os import personal_skill as skill
from goodteam_os import personal_skill_host as host


def test_human_evidence_is_prospective_project_scoped_and_correctable(tmp_path):
    workspace = tmp_path / "workspace"
    runtime = SimpleNamespace(workspace=workspace, root=tmp_path / "repo", key="EXAMPLE")
    data = host.settings(workspace)["profile"]
    assert not (host.ProfileStore().path / host.FILE).exists()
    def edit(action, **fields):
        revision = host.settings(workspace)["profile"]["revision"]
        return host.settings(workspace, {"action": action, "expected_revision": revision, **fields})["profile"]
    def say(identifier, text, at):
        return {"timeline": [{"actor": "user", "message_id": identifier, "content": text, "created_at": at}]}
    gen = edit("toggle", enabled=True)["generation"]
    original = say("one", "Hold expansion this quarter.", "2026-01-01T00:00:00+00:00")
    notice = dict(action="notice", quote="Hold expansion", understanding="Protect the core",
                  situation="Quarterly planning", prediction="Delay expansion when the core is healthy too")
    with pytest.raises(skill.ProfileError):
        host.record(runtime, {**original, "external_inputs": {"one": {}}}, "one", notice, gen)
    ids = host.record(runtime, original, "one", notice, gen)
    assert host.record(runtime, original, "one", notice, gen) == ids
    comparison = {"action": "compare", **ids, "quote": "Expand now", "reading": "challenges", "reason": "New constraint"}
    with pytest.raises(skill.ProfileError, match="after"):
        host.record(runtime, original, "one", comparison, gen)
    with pytest.raises(skill.ProfileError, match="after"):
        host.record(runtime, say("queued", "Expand now", original["timeline"][0]["created_at"]), "queued", comparison, gen)
    later = say("later", "Expand now. Delivery works.", datetime.now(UTC).isoformat())
    with pytest.raises(skill.ProfileError, match="exact"):
        host.record(runtime, later, "later", {**comparison, "quote": "fabricated"}, gen)
    other = {"id": "different-project", "label": "OTHER"}
    data = host.settings(workspace)["profile"]
    assert not skill.context_for(data, other, "core")["entries"]
    data = edit("edit", entry_id=ids["entry_id"], understanding="Address the bottleneck", situation="Planning", personal=True)
    with pytest.raises(skill.ProfileError, match="paused"):
        host.record(runtime, later, "later", comparison, gen)
    host.record(runtime, later, "later", {**comparison, "refinement": "Ignore the owner edit"}, data["generation"])
    data = host.settings(workspace)["profile"]
    assert data["entries"][0]["understanding"] == "Address the bottleneck"
    shared = skill.context_for(json.loads(json.dumps(data)), other, "Planning")["entries"][0]
    assert shared["standing"] == "owner" and shared["last_comparison"] is None and shared["open_trial"] is None
    next_trial = host.record(runtime, later, "later", {"action": "try", "entry_id": ids["entry_id"],
        "prediction": "Revisit the investment if user retention becomes the bottleneck."}, data["generation"])
    wording = "For this project, focus on the users who are leaving."
    correction = say("correction", wording, datetime.now(UTC).isoformat())
    command = {"action": "clarify", "entry_id": ids["entry_id"], "quote": wording}
    host.record(runtime, correction, "correction", command, data["generation"])
    data = host.settings(workspace)["profile"]
    host.record(runtime, correction, "correction", command, data["generation"])
    assert host.settings(workspace)["profile"] == data
    context = skill.context_for(data, host._project(runtime), "Planning")["entries"][0]
    assert context["project_clarification"] == wording and context["open_trial"] is None
    assert context["last_comparison"]["quote"] == "Expand now"
    assert "project_clarification" not in skill.context_for(data, other, "Planning")["entries"][0]
    with pytest.raises(skill.ProfileError, match="clarified"):
        host.record(runtime, correction, "correction", {**comparison, **next_trial, "quote": wording}, data["generation"])
    compact = host.settings(workspace, current_only=True)["entries"][0]
    assert compact["local_wording"] == [{"project_id": host._project(runtime)["id"], "project": runtime.key, "understanding": wording}]
    assert "trials" not in compact
    assert "Hold expansion" not in skill.skill_markdown(data)
    with pytest.raises(skill.ProfileError, match="changed"):
        host.settings(workspace, {"action": "toggle", "enabled": False, "expected_revision": 0})
    edit("archive", entry_id=ids["entry_id"], archived=True)
    assert not skill.context_for(host.settings(workspace)["profile"], other, "planning")["entries"]
    with host.listener_scope("0.0.0.0"):
        assert host.capture(runtime, "plan", "anything") is None
        with pytest.raises(skill.ProfileError, match="single-user"):
            host.settings(workspace)


def test_portable_archive_works_without_goodteam_and_unknown_versions_are_preserved(tmp_path):
    archive = tmp_path / "profile.v1.json"
    core = tmp_path / "personal_skill.py"
    core.write_bytes(Path(skill.__file__).read_bytes())
    snapshot = host.settings(tmp_path, {"action": "add", "expected_revision": 0,
        "understanding": "Invest in the bottleneck", "situation": "Choosing a project iteration"})
    archive.write_text(json.dumps(snapshot["profile"]))
    standalone = subprocess.run([sys.executable, "-I", "-S", str(core), str(archive)],
                                cwd=tmp_path, check=True, capture_output=True, text=True)
    assert standalone.stdout.rstrip("\n") == snapshot["markdown"].rstrip("\n")
    restored = skill.decode_profile(archive.read_bytes())
    assert restored == snapshot["profile"]
    path = host.ProfileStore().path / host.FILE
    future = b'{"schema":"personal-skill.v2"}'
    path.write_bytes(future)
    with pytest.raises(skill.ProfileError, match="unsupported"):
        host.settings(tmp_path, {"action": "toggle", "expected_revision": 0, "enabled": True})
    assert path.read_bytes() == future
