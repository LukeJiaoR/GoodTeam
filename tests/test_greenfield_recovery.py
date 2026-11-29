"""Representative regressions from the real StockFlow greenfield trial."""


import pytest

from goodteam_os import web
from goodteam_os.project_import import import_project


def test_empty_project_can_initialize_git_without_a_mode_confirmation(tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    workspace, root = tmp_path / "workspace", tmp_path / "stockflow"
    root.mkdir()
    key = import_project(workspace, str(root))["project"]["project_key"]
    home = web.build_project_home(workspace, key)
    assert home["readiness"]["project_mode"] == "unconfirmed"
    assert home["git_baseline"]["scaffold_available"] is True
    assert list(root.iterdir()) == []
    (root / ".DS_Store").write_bytes(b"ignored Finder metadata")
    recovered = web.initialize_project_git_for_request(workspace, {"project_key": key, "scaffold_new_project": True})
    assert recovered["state"] == "valid_head" and recovered["remote_created"] is False
    assert (root / "README.md").is_file() and (root / ".gitignore").is_file()
    (root / "business.txt").write_text("Do not scaffold an existing project")
    with pytest.raises(ValueError, match="empty imported project"):
        web.initialize_project_git_for_request(workspace, {"project_key": key, "scaffold_new_project": True})
