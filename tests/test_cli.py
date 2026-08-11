from __future__ import annotations

import json
from pathlib import Path

import pytest

from hodl_dev.cli import build_parser, main
from hodl_dev.models import VerificationPolicy


def test_cli_run_status_and_resume(
    tmp_path: Path, git_repository: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    state_dir = tmp_path / "control-state"
    workspace_root = tmp_path / "control-workspaces"
    run_id = "cli-test-run"

    assert (
        main(
            [
                "run",
                "--repo",
                str(git_repository),
                "--objective",
                "Implement profile MVP",
                "--run-id",
                run_id,
                "--executor",
                "checkpoint",
                "--json",
                "--quiet",
                "--state-dir",
                str(state_dir),
                "--workspace-root",
                str(workspace_root),
            ]
        )
        == 0
    )
    created = json.loads(_read_stdout(capsys))
    assert created["current_phase"] == "INSPECT"
    assert created["verification_policy"] == "repository-defaults"
    assert Path(created["workspace_path"]).is_relative_to(workspace_root)

    assert main(["status", run_id, "--state-dir", str(state_dir), "--json"]) == 0
    status = json.loads(_read_stdout(capsys))
    assert status["run_id"] == run_id
    assert status["current_phase"] == "INSPECT"

    assert (
        main(
            [
                "resume",
                run_id,
                "--state-dir",
                str(state_dir),
                "--workspace-root",
                str(workspace_root),
                "--executor",
                "checkpoint",
                "--json",
                "--quiet",
            ]
        )
        == 0
    )
    resumed = json.loads(_read_stdout(capsys))
    assert resumed["transition"]["from"] == "INSPECT"
    assert resumed["transition"]["to"] == "SCOPE"


def test_cli_explicit_only_reaches_created_run(
    tmp_path: Path, git_repository: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    state_dir = tmp_path / "control-state"
    workspace_root = tmp_path / "control-workspaces"

    assert (
        main(
            [
                "run",
                "--repo",
                str(git_repository),
                "--objective",
                "Use only operator-approved verification proposals",
                "--run-id",
                "cli-explicit-only",
                "--verification-policy",
                "explicit-only",
                "--executor",
                "checkpoint",
                "--json",
                "--quiet",
                "--state-dir",
                str(state_dir),
                "--workspace-root",
                str(workspace_root),
            ]
        )
        == 0
    )

    created = json.loads(_read_stdout(capsys))
    assert created["verification_policy"] == "explicit-only"


def test_cli_rejects_invalid_verification_policy(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as error:
        build_parser().parse_args(
            [
                "run",
                "--repo",
                "/tmp/repository",
                "--objective",
                "Reject an agent-selected policy",
                "--verification-policy",
                "agent-controlled",
            ]
        )

    assert error.value.code == 2
    stderr = capsys.readouterr().err
    assert "--verification-policy" in stderr
    assert "agent-controlled" in stderr


def test_cli_parser_default_is_repository_defaults() -> None:
    arguments = build_parser().parse_args(
        ["run", "--repo", "/tmp/repository", "--objective", "Use safe defaults"]
    )

    assert arguments.verification_policy is VerificationPolicy.REPOSITORY_DEFAULTS


def _read_stdout(capsys: pytest.CaptureFixture[str]) -> str:
    return capsys.readouterr().out
