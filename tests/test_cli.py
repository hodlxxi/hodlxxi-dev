from __future__ import annotations

import json
from pathlib import Path

import pytest

from hodl_dev.cli import main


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


def _read_stdout(capsys: pytest.CaptureFixture[str]) -> str:
    return capsys.readouterr().out
