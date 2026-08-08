from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from hodl_dev.errors import StateValidationError, WorkspaceError
from hodl_dev.orchestrator import DevelopmentOrchestrator
from hodl_dev.persistence import RunStore
from hodl_dev.workspace import WorktreeManager, assert_isolated_workspace


def test_protected_source_checkout_cannot_be_writable_workspace(tmp_path: Path) -> None:
    source = tmp_path / "source"

    with pytest.raises(WorkspaceError, match="must be disjoint"):
        assert_isolated_workspace(source, source)
    with pytest.raises(WorkspaceError, match="must be disjoint"):
        assert_isolated_workspace(source, source / ".worktrees" / "run")


def test_worktree_is_created_on_run_owned_branch(tmp_path: Path, git_repository: Path) -> None:
    manager = WorktreeManager(tmp_path / "isolated-worktrees")
    repository = manager.inspect_repository(git_repository)
    source_readme = (git_repository / "README.md").read_text(encoding="utf-8")

    workspace = manager.create("run-001", repository)
    (workspace.path / "README.md").write_text("changed only in worktree\n", encoding="utf-8")

    assert workspace.path != git_repository.resolve()
    assert workspace.branch == "hodl-dev/run-001"
    assert (git_repository / "README.md").read_text(encoding="utf-8") == source_readme
    assert _git(workspace.path, "branch", "--show-current") == workspace.branch


def test_workspace_root_inside_source_is_rejected(git_repository: Path) -> None:
    manager = WorktreeManager(git_repository / ".run-workspaces")
    repository = manager.inspect_repository(git_repository)

    with pytest.raises(WorkspaceError, match="must be disjoint"):
        manager.create("unsafe-run", repository)


def test_invalid_objective_is_rejected_before_worktree_creation(
    tmp_path: Path, git_repository: Path
) -> None:
    workspace_root = tmp_path / "workspaces"
    orchestrator = DevelopmentOrchestrator(
        RunStore(tmp_path / "state" / "runs"),
        WorktreeManager(workspace_root),
    )

    with pytest.raises(StateValidationError, match="objective"):
        orchestrator.create_run(git_repository, "   ", run_id="invalid-objective")

    assert not workspace_root.exists()


def test_inspection_records_requested_base_branch(tmp_path: Path, git_repository: Path) -> None:
    _git(git_repository, "branch", "feature/base")
    manager = WorktreeManager(tmp_path / "workspaces")

    repository = manager.inspect_repository(git_repository, "feature/base")

    assert repository.branch == "feature/base"


def _git(repository: Path, *arguments: str) -> str:
    completed = subprocess.run(
        ["git", "-C", str(repository), *arguments],
        check=True,
        capture_output=True,
        text=True,
    )
    return completed.stdout.strip()
