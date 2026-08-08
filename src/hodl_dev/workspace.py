"""Git worktree isolation, identity validation, evidence, and safe cleanup."""

from __future__ import annotations

import hashlib
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from hodl_dev.errors import WorkspaceError
from hodl_dev.models import DevelopmentRun, RunStatus, WorkspaceState, validate_run_id

_GIT_ENV = {"PATH": "/usr/bin:/bin", "LANG": "C", "LC_ALL": "C", "TZ": "UTC"}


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
        assert_isolated_workspace(repository.path, self.workspace_root)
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
        if run.workspace_state is WorkspaceState.CLEANED:
            raise WorkspaceError("run workspace was explicitly cleaned")
        source = Path(run.repository).resolve()
        workspace = Path(run.workspace_path).resolve()
        recorded_root = (
            Path(run.workspace_root).resolve() if run.workspace_root else workspace.parent.resolve()
        )
        expected_workspace = recorded_root / run.run_id
        assert_isolated_workspace(source, recorded_root)
        assert_isolated_workspace(source, workspace)
        if workspace != expected_workspace:
            raise WorkspaceError(
                f"workspace ownership mismatch: expected {expected_workspace}, found {workspace}"
            )
        if not workspace.is_dir():
            raise WorkspaceError(f"run workspace does not exist: {workspace}")
        source_top = Path(_git(source, "rev-parse", "--show-toplevel")).resolve()
        workspace_top = Path(_git(workspace, "rev-parse", "--show-toplevel")).resolve()
        if source_top != source:
            raise WorkspaceError("protected source path is no longer its git top level")
        if workspace_top != workspace:
            raise WorkspaceError("run workspace is not the expected git worktree root")
        source_common = _resolved_git_path(source, "--git-common-dir")
        workspace_common = _resolved_git_path(workspace, "--git-common-dir")
        if source_common != workspace_common:
            raise WorkspaceError("workspace no longer belongs to the protected repository")
        branch = _git(workspace, "branch", "--show-current")
        if branch != run.workspace_branch:
            raise WorkspaceError(
                f"workspace branch mismatch: expected {run.workspace_branch}, found {branch}"
            )
        workspace_head = _git(workspace, "rev-parse", "HEAD")
        if workspace_head != run.base_sha:
            raise WorkspaceError(
                f"workspace HEAD mismatch: expected base {run.base_sha}, found {workspace_head}"
            )
        if run.base_branch != "DETACHED":
            current_base = _git(source, "rev-parse", "--verify", f"{run.base_branch}^{{commit}}")
            if current_base != run.base_sha:
                raise WorkspaceError(
                    f"stale base: {run.base_branch} moved from {run.base_sha} to {current_base}"
                )
        if not _worktree_registration_matches(source, workspace, run.workspace_branch):
            raise WorkspaceError("git worktree registration does not match durable run identity")
        current_source_digest = self.protected_source_digest(source)
        if run.protected_source_digest:
            if current_source_digest != run.protected_source_digest:
                raise WorkspaceError("protected source checkout changed after run creation")
        else:
            # Explicit schema-v1 adoption: the old schema had no source fingerprint.
            run.protected_source_digest = current_source_digest
        if not run.workspace_root:
            run.workspace_root = str(recorded_root)

    def protected_source_digest(self, repository: Path) -> str:
        repository = repository.resolve()
        digest = hashlib.sha256()
        for arguments in (
            ("rev-parse", "HEAD"),
            ("branch", "--show-current"),
            ("status", "--porcelain=v1", "-z", "--untracked-files=all"),
            ("diff", "--binary", "--no-ext-diff", "--no-textconv", "HEAD", "--"),
        ):
            digest.update(_git_bytes(repository, *arguments))
            digest.update(b"\x00")
        for relative in _untracked_files(repository):
            digest.update(relative.encode("utf-8"))
            digest.update(b"\x00")
            digest.update(_hash_file(repository / relative))
        return digest.hexdigest()

    def changed_files(self, run: DevelopmentRun) -> list[str]:
        workspace = Path(run.workspace_path).resolve()
        tracked = _nul_paths(
            _git_bytes(
                workspace,
                "diff",
                "--name-only",
                "--no-renames",
                "-z",
                run.base_sha,
                "--",
            ),
            "changed files",
        )
        return sorted(set(tracked).union(_untracked_files(workspace)))

    def diff_digest(self, run: DevelopmentRun) -> str:
        workspace = Path(run.workspace_path).resolve()
        digest = hashlib.sha256()
        digest.update(
            _git_bytes(
                workspace,
                "diff",
                "--binary",
                "--no-ext-diff",
                "--no-textconv",
                run.base_sha,
                "--",
            )
        )
        for relative in _untracked_files(workspace):
            digest.update(relative.encode("utf-8"))
            digest.update(b"\x00")
            digest.update(_hash_file(workspace / relative))
        return digest.hexdigest()

    def cleanup(self, run: DevelopmentRun) -> None:
        if run.status not in {RunStatus.READY_FOR_PR, RunStatus.BLOCKED}:
            raise WorkspaceError("only terminal runs may be cleaned")
        self.validate_run_workspace(run)
        source = Path(run.repository).resolve()
        workspace = Path(run.workspace_path).resolve()
        assert_isolated_workspace(source, workspace)
        branch_sha = _git(source, "rev-parse", "--verify", f"{run.workspace_branch}^{{commit}}")
        if branch_sha != run.base_sha:
            raise WorkspaceError(
                "refusing cleanup because the run branch no longer equals base SHA"
            )
        _git(source, "worktree", "remove", "--force", str(workspace))
        if workspace.exists():
            raise WorkspaceError(f"git did not remove the exact run workspace: {workspace}")
        _git(source, "branch", "-D", run.workspace_branch)
        run.workspace_state = WorkspaceState.CLEANED


def _worktree_registration_matches(source: Path, workspace: Path, branch: str) -> bool:
    output = _git(source, "worktree", "list", "--porcelain")
    expected_branch = f"refs/heads/{branch}"
    for block in output.split("\n\n"):
        lines = block.splitlines()
        registered_path: Path | None = None
        registered_branch: str | None = None
        for line in lines:
            if line.startswith("worktree "):
                registered_path = Path(line.removeprefix("worktree ")).resolve()
            elif line.startswith("branch "):
                registered_branch = line.removeprefix("branch ")
        if registered_path == workspace:
            return registered_branch == expected_branch
    return False


def _resolved_git_path(repository: Path, argument: str) -> Path:
    raw = Path(_git(repository, "rev-parse", argument))
    if not raw.is_absolute():
        raw = repository / raw
    return raw.resolve()


def _untracked_files(repository: Path) -> list[str]:
    raw = _git_bytes(repository, "ls-files", "--others", "--exclude-standard", "-z")
    return _nul_paths(raw, "untracked files")


def _nul_paths(raw: bytes, field_name: str) -> list[str]:
    paths: list[str] = []
    for part in raw.split(b"\x00"):
        if not part:
            continue
        try:
            value = part.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise WorkspaceError(f"{field_name} contain a non-UTF-8 path") from exc
        pure = PurePosixPath(value)
        if pure.is_absolute() or ".." in pure.parts or "\\" in value:
            raise WorkspaceError(f"{field_name} contain an unsafe path: {value}")
        paths.append(value)
    return paths


def _hash_file(path: Path) -> bytes:
    if path.is_symlink():
        return hashlib.sha256(os.readlink(path).encode("utf-8")).digest()
    if not path.is_file():
        return hashlib.sha256(f"special:{path.stat().st_mode}".encode()).digest()
    digest = hashlib.sha256()
    try:
        with path.open("rb") as handle:
            while chunk := handle.read(1024 * 1024):
                digest.update(chunk)
    except OSError as exc:
        raise WorkspaceError(f"could not fingerprint file {path}: {exc}") from exc
    return digest.digest()


def _git(repository: Path, *arguments: str) -> str:
    return _git_bytes(repository, *arguments).decode("utf-8", errors="strict").strip()


def _git_bytes(repository: Path, *arguments: str) -> bytes:
    try:
        completed = subprocess.run(
            ["git", "-C", str(repository), *arguments],
            check=True,
            capture_output=True,
            env=_GIT_ENV,
            timeout=60,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        if isinstance(exc, subprocess.CalledProcessError):
            stderr = exc.stderr.decode("utf-8", errors="replace").strip()
            stdout = exc.stdout.decode("utf-8", errors="replace").strip()
            detail = stderr or stdout or str(exc)
        else:
            detail = str(exc)
        raise WorkspaceError(f"git command failed for {repository}: {detail}") from exc
    return completed.stdout
