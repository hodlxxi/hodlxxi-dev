from __future__ import annotations

import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

from hodl_dev.models import SCHEMA_VERSION, DevelopmentRun


@pytest.fixture
def run_factory(tmp_path: Path) -> Callable[[], DevelopmentRun]:
    def make_run() -> DevelopmentRun:
        return DevelopmentRun(
            schema_version=SCHEMA_VERSION,
            run_id="test-run",
            objective="Implement a bounded change",
            repository=str((tmp_path / "source").resolve()),
            base_branch="main",
            base_sha="a" * 40,
            workspace_path=str((tmp_path / "workspace").resolve()),
            workspace_branch="hodl-dev/test-run",
        )

    return make_run


@pytest.fixture
def git_repository(tmp_path: Path) -> Path:
    repository = tmp_path / "product-repository"
    repository.mkdir()
    _run_git(repository, "init", "-b", "main")
    _run_git(repository, "config", "user.email", "tests@example.invalid")
    _run_git(repository, "config", "user.name", "HODLXXI Tests")
    (repository / "README.md").write_text("# Product repository\n", encoding="utf-8")
    _run_git(repository, "add", "README.md")
    _run_git(repository, "commit", "-m", "Initial commit")
    return repository


def _run_git(repository: Path, *arguments: str) -> str:
    completed = subprocess.run(
        ["git", "-C", str(repository), *arguments],
        check=True,
        capture_output=True,
        text=True,
    )
    return completed.stdout.strip()
