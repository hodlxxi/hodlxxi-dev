from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from hodl_dev.errors import StateValidationError, WorkspaceError
from hodl_dev.models import SCHEMA_VERSION, DevelopmentRun
from hodl_dev.orchestrator import DevelopmentOrchestrator
from hodl_dev.persistence import RunStore
from hodl_dev.workspace import (
    WorktreeManager,
    assert_isolated_workspace,
    is_generated_artifact,
)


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


@pytest.mark.parametrize(
    ("relative_path", "expected"),
    [
        ("__pycache__/module.pyc", True),
        ("src/pkg/__pycache__/module.cpython-312.pyc", True),
        ("tests/__pycache__/test_x.pyo", True),
        ("src/pkg/__pycache__/module.py", False),
        ("src/pkg/__pycache__/module.PYC", False),
        ("src/pkg/not__pycache__/module.pyc", False),
        ("src/pkg/module.pyc", False),
        (".pytest_cache/cache.pyc", False),
        ("src//pkg/__pycache__/module.pyc", False),
        ("./src/pkg/__pycache__/module.pyc", False),
        ("src/pkg/../__pycache__/module.pyc", False),
        ("../__pycache__/module.pyc", False),
        ("/src/pkg/__pycache__/module.pyc", False),
        (r"src\pkg\__pycache__\module.pyc", False),
        ("src/pkg/__pycache__/module.pyc/source.py", False),
        ("", False),
    ],
)
def test_generated_artifact_contract_is_exact_and_canonical(
    relative_path: str, expected: bool
) -> None:
    assert is_generated_artifact(relative_path) is expected


def test_changed_files_excludes_python_and_test_bytecode(
    tmp_path: Path, git_repository: Path
) -> None:
    manager, run = _isolated_run(tmp_path, git_repository)
    workspace = Path(run.workspace_path)
    _write(workspace / "src/pkg/module.py", "VALUE = 1\n")
    _write_bytes(
        workspace / "src/pkg/__pycache__/module.cpython-312.pyc", b"generated source cache"
    )
    _write_bytes(workspace / "tests/__pycache__/test_x.cpython-312.pyc", b"generated test cache")
    _write_bytes(workspace / "tests/__pycache__/test_x.pyo", b"optimized test cache")

    assert manager.changed_files(run) == ["src/pkg/module.py"]


def test_real_untracked_source_remains_visible(tmp_path: Path, git_repository: Path) -> None:
    manager, run = _isolated_run(tmp_path, git_repository)
    workspace = Path(run.workspace_path)
    expected = [
        "hidden_source.js",
        "new_config.toml",
        "scripts/tool.sh",
        "src/new_file.py",
        "tests/new_test.py",
        "unexpected.json",
    ]
    for relative in expected:
        _write(workspace / relative, f"intentional source: {relative}\n")

    assert manager.changed_files(run) == expected


def test_non_contract_directories_and_metadata_remain_visible(
    tmp_path: Path, git_repository: Path
) -> None:
    manager, run = _isolated_run(tmp_path, git_repository)
    workspace = Path(run.workspace_path)
    expected = [
        ".custom/source.py",
        ".mypy_cache/state.json",
        ".pytest_cache/state.json",
        ".ruff_cache/state",
        ".venv/lib/source.py",
        "build/output.py",
        "coverage/report.json",
        "dist/output.py",
        "node_modules/pkg/index.js",
        "pkg.egg-info/PKG-INFO",
    ]
    for relative in expected:
        _write(workspace / relative, f"must remain visible: {relative}\n")

    assert manager.changed_files(run) == expected


def test_diff_digest_ignores_bytecode_creation_updates_and_deletion(
    tmp_path: Path, git_repository: Path
) -> None:
    manager, run = _isolated_run(tmp_path, git_repository)
    workspace = Path(run.workspace_path)
    source = workspace / "src/pkg/module.py"
    bytecode = workspace / "src/pkg/__pycache__/module.cpython-312.pyc"
    _write(source, "VALUE = 1\n")
    semantic_digest = manager.diff_digest(run)

    _write_bytes(bytecode, b"first generated value")
    assert manager.diff_digest(run) == semantic_digest
    _write_bytes(bytecode, b"second generated value")
    assert manager.diff_digest(run) == semantic_digest
    bytecode.unlink()
    assert manager.diff_digest(run) == semantic_digest

    _write(source, "VALUE = 2\n")
    assert manager.diff_digest(run) != semantic_digest


def test_diff_digest_encoding_stays_stable_when_tracked_bytecode_joins_a_rename_diff(
    tmp_path: Path, git_repository: Path
) -> None:
    bytecode_relative = "src/pkg/__pycache__/module.cpython-312.pyc"
    _write(git_repository / "src/old_name.py", "VALUE = 1\n")
    _write(git_repository / "src/other.py", "OTHER = 1\n")
    _write_bytes(git_repository / bytecode_relative, b"base generated value")
    _git(git_repository, "add", "src")
    _git(git_repository, "commit", "-m", "Add rename and bytecode fixtures")
    _git(git_repository, "config", "diff.renames", "true")
    manager, run = _isolated_run(tmp_path, git_repository)
    workspace = Path(run.workspace_path)
    _git(workspace, "mv", "src/old_name.py", "src/new_name.py")
    _write(workspace / "src/other.py", "OTHER = 2\n")
    expected_changed = ["src/new_name.py", "src/old_name.py", "src/other.py"]
    semantic_digest = manager.diff_digest(run)

    assert "R100\tsrc/old_name.py\tsrc/new_name.py" in _git(
        workspace, "diff", "--name-status", run.base_sha, "--"
    )
    assert manager.changed_files(run) == expected_changed

    _write_bytes(workspace / bytecode_relative, b"updated generated value")

    assert manager.changed_files(run) == expected_changed
    assert manager.diff_digest(run) == semantic_digest


@pytest.mark.parametrize("git_ignores_bytecode", [False, True])
def test_generated_artifact_boundary_is_gitignore_independent(
    tmp_path: Path, git_repository: Path, git_ignores_bytecode: bool
) -> None:
    if git_ignores_bytecode:
        _write(git_repository / ".gitignore", "__pycache__/\n")
        _git(git_repository, "add", ".gitignore")
        _git(git_repository, "commit", "-m", "Ignore bytecode")
    else:
        assert not (git_repository / ".gitignore").exists()
    manager, run = _isolated_run(tmp_path, git_repository)
    workspace = Path(run.workspace_path)
    bytecode_relative = "src/pkg/__pycache__/module.cpython-312.pyc"
    baseline = manager.diff_digest(run)

    _write_bytes(workspace / bytecode_relative, b"generated")

    raw_untracked = _git(
        workspace, "ls-files", "--others", "--exclude-standard", "--", bytecode_relative
    )
    assert bool(raw_untracked) is not git_ignores_bytecode
    assert manager.changed_files(run) == []
    assert manager.diff_digest(run) == baseline


def test_tracked_regular_bytecode_is_semantically_normalized(
    tmp_path: Path, git_repository: Path
) -> None:
    relative = "src/pkg/__pycache__/module.cpython-312.pyc"
    _write_bytes(git_repository / relative, b"base generated value")
    _git(git_repository, "add", relative)
    _git(git_repository, "commit", "-m", "Record generated bytecode fixture")
    manager, run = _isolated_run(tmp_path, git_repository)
    workspace = Path(run.workspace_path)
    bytecode = workspace / relative
    baseline = manager.diff_digest(run)

    _write_bytes(bytecode, b"updated generated value")
    assert manager.changed_files(run) == []
    assert manager.diff_digest(run) == baseline

    readme = workspace / "README.md"
    readme.write_text("semantic tracked change\n", encoding="utf-8")
    assert manager.changed_files(run) == ["README.md"]
    assert manager.diff_digest(run) != baseline
    readme.write_text("# Product repository\n", encoding="utf-8")

    bytecode.unlink()
    assert manager.changed_files(run) == []
    assert manager.diff_digest(run) == baseline


def test_staged_regular_bytecode_is_semantically_normalized(
    tmp_path: Path, git_repository: Path
) -> None:
    manager, run = _isolated_run(tmp_path, git_repository)
    workspace = Path(run.workspace_path)
    relative = "src/pkg/__pycache__/module.cpython-312.pyc"
    baseline = manager.diff_digest(run)
    _write_bytes(workspace / relative, b"new staged generated value")
    _git(workspace, "add", "--", relative)

    assert manager.changed_files(run) == []
    assert manager.diff_digest(run) == baseline


def test_generated_looking_symlink_fails_closed_as_a_real_change(
    tmp_path: Path, git_repository: Path
) -> None:
    manager, run = _isolated_run(tmp_path, git_repository)
    workspace = Path(run.workspace_path)
    baseline = manager.diff_digest(run)
    target = tmp_path / "symlink-target"
    target.write_bytes(b"not bytecode")
    relative = "src/pkg/__pycache__/module.cpython-312.pyc"
    link = workspace / relative
    link.parent.mkdir(parents=True)
    link.symlink_to(target)

    assert is_generated_artifact(relative)
    assert manager.changed_files(run) == [relative]
    assert manager.diff_digest(run) != baseline


def test_tracked_bytecode_replaced_by_symlink_fails_closed(
    tmp_path: Path, git_repository: Path
) -> None:
    relative = "src/pkg/__pycache__/module.cpython-312.pyc"
    _write_bytes(git_repository / relative, b"base generated value")
    _git(git_repository, "add", relative)
    _git(git_repository, "commit", "-m", "Record generated bytecode fixture")
    manager, run = _isolated_run(tmp_path, git_repository)
    workspace = Path(run.workspace_path)
    bytecode = workspace / relative
    target = tmp_path / "replacement-target"
    target.write_bytes(b"not bytecode")
    bytecode.unlink()
    bytecode.symlink_to(target)

    assert manager.changed_files(run) == [relative]


def test_staged_symlink_typechange_fails_closed_when_worktree_is_regular(
    tmp_path: Path, git_repository: Path
) -> None:
    relative = "src/pkg/__pycache__/module.cpython-312.pyc"
    _write_bytes(git_repository / relative, b"base generated value")
    _git(git_repository, "add", relative)
    _git(git_repository, "commit", "-m", "Record generated bytecode fixture")
    manager, run = _isolated_run(tmp_path, git_repository)
    workspace = Path(run.workspace_path)
    bytecode = workspace / relative
    baseline = manager.diff_digest(run)
    bytecode.unlink()
    bytecode.symlink_to("module.py")
    _git(workspace, "add", "--", relative)
    bytecode.unlink()
    bytecode.write_bytes(b"different regular worktree value")

    assert _git(workspace, "status", "--short", "--", relative).startswith("TT")
    assert manager.changed_files(run) == [relative]
    assert manager.diff_digest(run) != baseline


def test_tracked_generated_looking_symlink_deletion_fails_closed(
    tmp_path: Path, git_repository: Path
) -> None:
    relative = "src/pkg/__pycache__/module.cpython-312.pyc"
    link = git_repository / relative
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to("module.py")
    _git(git_repository, "add", relative)
    _git(git_repository, "commit", "-m", "Record generated-looking symlink fixture")
    manager, run = _isolated_run(tmp_path, git_repository)

    (Path(run.workspace_path) / relative).unlink()

    assert manager.changed_files(run) == [relative]


def test_protected_source_digest_keeps_generated_artifacts_strict(
    tmp_path: Path, git_repository: Path
) -> None:
    manager = WorktreeManager(tmp_path / "isolated-worktrees")
    bytecode = git_repository / "src/pkg/__pycache__/module.cpython-312.pyc"
    baseline = manager.protected_source_digest(git_repository)

    _write_bytes(bytecode, b"generated in protected source")

    assert manager.protected_source_digest(git_repository) != baseline
    bytecode.unlink()
    assert manager.protected_source_digest(git_repository) == baseline


def _isolated_run(
    tmp_path: Path, git_repository: Path, *, run_id: str = "artifact-boundary"
) -> tuple[WorktreeManager, DevelopmentRun]:
    manager = WorktreeManager(tmp_path / "isolated-worktrees")
    repository = manager.inspect_repository(git_repository)
    workspace = manager.create(run_id, repository)
    run = DevelopmentRun(
        schema_version=SCHEMA_VERSION,
        run_id=run_id,
        objective="Exercise the generated artifact boundary",
        repository=str(repository.path),
        base_branch=repository.branch,
        base_sha=workspace.base_sha,
        workspace_path=str(workspace.path),
        workspace_branch=workspace.branch,
        workspace_root=str(manager.workspace_root),
    )
    return manager, run


def _write(path: Path, value: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(value, encoding="utf-8")


def _write_bytes(path: Path, value: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(value)


def _git(repository: Path, *arguments: str) -> str:
    completed = subprocess.run(
        ["git", "-C", str(repository), *arguments],
        check=True,
        capture_output=True,
        text=True,
    )
    return completed.stdout.strip()
