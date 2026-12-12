import pytest

from goodteam_os.cli import build_parser


def test_retired_operator_commands_are_rejected():
    parser = build_parser()
    for command in ("board", "workers", "memory-append", "smoke"):
        with pytest.raises(SystemExit, match="2"):
            parser.parse_args([command, "--help"])


def test_execution_parser_only_supports_archived_replay_and_review():
    args = ["--execution-id", "archive", "--project-root", "."]
    parser = build_parser()
    for command in ("replay", "review"):
        assert parser.parse_args(["execution", command, *args]).execution_command == command

    with pytest.raises(SystemExit, match="2"):
        parser.parse_args(["execution", "validate-candidate", *args])
