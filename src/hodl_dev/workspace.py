"""Git worktree isolation boundary for development runs."""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path

from hodl_dev.errors import WorkspaceError
from hodl_dev.models import DevelopmentRun, validate_run_id


@dataclass(frozen=True, slots=True)
class RepositoryInfo:
    path: Path
    branch: str
    sha: str


@dataclass(frozen=True, slots=True)
class IsolatedWorkspace:
    path: Path
    branch: str
    base_sha: str


def assert_isolated_workspace(source: Path, workspace: Path) -> None:
    """Require source and workspace to be disjoint filesystem trees."""

    source_path = source.expanduser().resolve()
    workspace_path = workspace.expanduser().resolve()
    if (
        source_path == workspace_path
        or source_path in workspace_path.parents
        or workspace_path in source_path.parents
    ):
        raise WorkspaceError(
            "protected source checkout and writable run workspace must be disjoint"
        )


class WorktreeManager:
    """Creates and validates run-owned git worktrees without editing source files."""

    def __init__(self, workspace_root: Path) -> None:
        self.workspace_root = workspace_root.expanduser().resolve()

    def inspect_repository(self, repository: Path, ref: str = "HEAD") -> RepositoryInfo:
        requested = repository.expanduser().resolve()
        top_level = Path(_git(requested, "rev-parse", "--show-toplevel")).resolve()
        branch = _git(top_level, "rev-parse", "--abbrev-ref", ref)
        if branch == "HEAD":
            branch = "DETACHED"
        sha = _git(top_level, "rev-parse", "--verify", f"{ref}^{{commit}}")
        return RepositoryInfo(path=top_level, branch=branch, sha=sha)

    def create(self, run_id: str, repository: RepositoryInfo) -> IsolatedWorkspace:
        validate_run_id(run_id)
        workspace = (self.workspace_root / run_id).resolve()
        assert_isolated_workspace(repository.path, workspace)
        if workspace.exists():
            raise WorkspaceError(f"workspace already exists: {workspace}")
        self.workspace_root.mkdir(mode=0o700, parents=True, exist_ok=True)
        branch = f"hodl-dev/{run_id}"
        _git(
            repository.path,
            "worktree",
            "add",
            "--quiet",
            "-b",
            branch,
            str(workspace),
            repository.sha,
        )
        created = Path(_git(workspace, "rev-parse", "--show-toplevel")).resolve()
        if created != workspace:
            raise WorkspaceError(f"git created an unexpected worktree: {created}")
        return IsolatedWorkspace(path=workspace, branch=branch, base_sha=repository.sha)

    def validate_run_workspace(self, run: DevelopmentRun) -> None:
        source = Path(run.repository).resolve()
        workspace = Path(run.workspace_path).resolve()
        assert_isolated_workspace(source, workspace)
        if not workspace.is_dir():
            raise WorkspaceError(f"run workspace does not exist: {workspace}")
        top_level = Path(_git(workspace, "rev-parse", "--show-toplevel")).resolve()
        if top_level != workspace:
            raise WorkspaceError("run workspace is not the expected git worktree root")
        branch = _git(workspace, "branch", "--show-current")
        if branch != run.workspace_branch:
            raise WorkspaceError(
                f"workspace branch mismatch: expected {run.workspace_branch}, found {branch}"
            )


def _git(repository: Path, *arguments: str) -> str:
    try:
        completed = subprocess.run(
            ["git", "-C", str(repository), *arguments],
            check=True,
            capture_output=True,
            text=True,
        )
    except (OSError, subprocess.CalledProcessError) as exc:
        if isinstance(exc, subprocess.CalledProcessError):
            detail = exc.stderr.strip() or exc.stdout.strip() or str(exc)
        else:
            detail = str(exc)
        raise WorkspaceError(f"git command failed for {repository}: {detail}") from exc
    return completed.stdout.strip()
