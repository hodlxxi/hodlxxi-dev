from __future__ import annotations

import signal
import subprocess
from pathlib import Path

from hodl_dev.models import (
    SCHEMA_VERSION,
    CommandCategory,
    DevelopmentRun,
    Outcome,
    VerificationCommand,
)
from hodl_dev.verification import SafeVerifier
from hodl_dev.workspace import WorktreeManager

_VERIFICATION_FILE_SIZE_LIMIT = 16 * 1024 * 1024


def test_actual_zero_exit_verifier_can_pass(tmp_path: Path, git_repository: Path) -> None:
    _commit_test(
        git_repository,
        "test_example.py",
        "import unittest\n\n"
        "class ExampleTest(unittest.TestCase):\n"
        "    def test_true(self):\n"
        "        self.assertTrue(True)\n",
    )
    run = _run(tmp_path, git_repository)

    result = SafeVerifier().run(run, [_unittest_command("test_example.py")])

    assert result.outcome is Outcome.PASS
    assert result.command_results[0].return_code == 0
    assert not result.command_results[0].timed_out


def test_nonzero_verifier_cannot_become_pass(tmp_path: Path, git_repository: Path) -> None:
    _commit_test(
        git_repository,
        "test_failure.py",
        "import unittest\n\n"
        "class FailureTest(unittest.TestCase):\n"
        "    def test_failure(self):\n"
        "        self.assertEqual(1, 2)\n",
    )
    run = _run(tmp_path, git_repository)

    result = SafeVerifier().run(run, [_unittest_command("test_failure.py")])

    assert result.outcome is Outcome.FAIL
    assert result.command_results[0].return_code not in {None, 0}


def test_verification_process_receives_file_size_limit(
    tmp_path: Path, git_repository: Path
) -> None:
    _commit_test(
        git_repository,
        "test_resource_limit.py",
        "import resource\nimport unittest\n\n"
        "class ResourceLimitTest(unittest.TestCase):\n"
        "    def test_file_size_limit(self):\n"
        "        self.assertEqual(\n"
        "            resource.getrlimit(resource.RLIMIT_FSIZE),\n"
        f"            ({_VERIFICATION_FILE_SIZE_LIMIT}, {_VERIFICATION_FILE_SIZE_LIMIT}),\n"
        "        )\n",
    )
    run = _run(tmp_path, git_repository)

    result = SafeVerifier().run(run, [_unittest_command("test_resource_limit.py")])

    assert result.outcome is Outcome.PASS
    assert result.command_results[0].return_code == 0


def test_verification_file_growth_past_limit_fails_closed(
    tmp_path: Path, git_repository: Path
) -> None:
    artifact_name = "oversized-verifier-output.bin"
    _commit_test(
        git_repository,
        "test_file_growth.py",
        "import pathlib\nimport signal\nimport unittest\n\n"
        "class FileGrowthTest(unittest.TestCase):\n"
        "    def test_file_growth(self):\n"
        "        signal.signal(signal.SIGXFSZ, signal.SIG_DFL)\n"
        f"        target = pathlib.Path({artifact_name!r})\n"
        "        with target.open('wb') as handle:\n"
        f"            handle.seek({_VERIFICATION_FILE_SIZE_LIMIT})\n"
        "            handle.write(b'x')\n",
    )
    run = _run(tmp_path, git_repository)
    artifact = Path(run.workspace_path) / artifact_name

    try:
        result = SafeVerifier().run(run, [_unittest_command("test_file_growth.py")])

        assert result.outcome is Outcome.FAIL
        assert result.command_results[0].return_code == -signal.SIGXFSZ
        if artifact.exists():
            assert artifact.stat().st_size <= _VERIFICATION_FILE_SIZE_LIMIT
    finally:
        artifact.unlink(missing_ok=True)


def test_verifier_timeout_is_fail_evidence(tmp_path: Path, git_repository: Path) -> None:
    _commit_test(
        git_repository,
        "test_slow.py",
        "import time\nimport unittest\n\n"
        "class SlowTest(unittest.TestCase):\n"
        "    def test_slow(self):\n"
        "        time.sleep(5)\n",
    )
    run = _run(tmp_path, git_repository)
    run.verification_timeout_seconds = 1

    result = SafeVerifier().run(run, [_unittest_command("test_slow.py")])

    assert result.outcome is Outcome.FAIL
    assert result.command_results[0].return_code is None
    assert result.command_results[0].timed_out


def test_verifier_cannot_mutate_protected_checkout(tmp_path: Path, git_repository: Path) -> None:
    protected = git_repository / "README.md"
    _commit_test(
        git_repository,
        "test_sandbox.py",
        "import pathlib\nimport unittest\n\n"
        "class SandboxTest(unittest.TestCase):\n"
        "    def test_source_is_read_only(self):\n"
        f"        target = pathlib.Path({str(protected)!r})\n"
        "        with self.assertRaises(OSError):\n"
        "            target.write_text('MUTATED', encoding='utf-8')\n",
    )
    run = _run(tmp_path, git_repository)

    result = SafeVerifier().run(run, [_unittest_command("test_sandbox.py")])

    assert result.outcome is Outcome.PASS
    assert protected.read_text(encoding="utf-8") == "# Product repository\n"


def _unittest_command(pattern: str) -> VerificationCommand:
    return VerificationCommand(
        category=CommandCategory.TEST,
        argv=["python3", "-m", "unittest", "discover", "-p", pattern],
    )


def _run(tmp_path: Path, repository: Path) -> DevelopmentRun:
    manager = WorktreeManager(tmp_path / "worktrees")
    info = manager.inspect_repository(repository)
    workspace = manager.create("verify-test", info)
    return DevelopmentRun(
        schema_version=SCHEMA_VERSION,
        run_id="verify-test",
        objective="Verify actual commands",
        repository=str(repository.resolve()),
        base_branch=info.branch,
        base_sha=info.sha,
        workspace_path=str(workspace.path),
        workspace_branch=workspace.branch,
        workspace_root=str(manager.workspace_root),
        protected_source_digest=manager.protected_source_digest(repository),
    )


def _commit_test(repository: Path, name: str, content: str) -> None:
    (repository / name).write_text(content, encoding="utf-8")
    subprocess.run(["git", "-C", str(repository), "add", name], check=True)
    subprocess.run(
        ["git", "-C", str(repository), "commit", "-m", f"Add {name}"],
        check=True,
        capture_output=True,
    )
