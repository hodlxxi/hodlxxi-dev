from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
from pathlib import Path

import pytest

from hodl_dev.errors import VerificationError
from hodl_dev.models import (
    SCHEMA_VERSION,
    CommandCategory,
    DevelopmentRun,
    Outcome,
    VerificationCommand,
)
from hodl_dev.verification import SafeVerifier, classify_command, default_commands
from hodl_dev.workspace import WorktreeManager

_VERIFICATION_FILE_SIZE_LIMIT = 16 * 1024 * 1024


@pytest.mark.parametrize(
    ("argv", "category"),
    [
        (["node", "--test"], CommandCategory.TEST),
        (["node", "--test", "test/domain.test.js"], CommandCategory.TEST),
        (
            ["node", "--test", "test/domain.test.js", "test/access-test.cjs", "./graph_test.mjs"],
            CommandCategory.TEST,
        ),
        (["node", "--check", "app.js"], CommandCategory.STATIC_ANALYSIS),
        (["node", "--check", "src/app.cjs"], CommandCategory.STATIC_ANALYSIS),
        (["node", "--check", "./src/app.mjs"], CommandCategory.STATIC_ANALYSIS),
    ],
)
def test_native_node_classifier_allows_only_builtin_verification_forms(
    argv: list[str], category: CommandCategory
) -> None:
    assert classify_command(argv) is category


@pytest.mark.parametrize(
    "argv",
    [
        ["node"],
        ["node", "app.js"],
        ["node", "-e", "process.exit(0)"],
        ["node", "--eval", "process.exit(0)"],
        ["node", "--eval=process.exit(0)"],
        ["node", "-p", "process.version"],
        ["node", "--print", "process.version"],
        ["node", "-r", "x"],
        ["node", "--require", "x"],
        ["node", "--require=x"],
        ["node", "--import", "x"],
        ["node", "--import=x"],
        ["node", "--loader", "x"],
        ["node", "--loader=x"],
        ["node", "--experimental-loader", "x"],
        ["node", "--inspect"],
        ["node", "--inspect-brk"],
        ["node", "../test.js"],
        ["node", "/tmp/test.js"],
        ["node", "--test=app.js"],
        ["node", "--test-name-pattern=domain"],
        ["node", "--test-only"],
        ["node", "--test", "--test-only"],
        ["node", "--test", "--test-reporter=spec"],
        ["node", "--test", "--watch"],
        ["node", "--test", "--", "test.js"],
        ["node", "--test", "test.js", "--check", "app.js"],
        ["node", "--test", "test"],
        ["node", "--test", "test/"],
        ["node", "--test", "test/*.js"],
        ["node", "--test", "test/example.ts"],
        ["node", "--test", "../test.js"],
        ["node", "--test", "/tmp/test.js"],
        ["node", "--check"],
        ["node", "--check", "app.js", "other.js"],
        ["node", "--check", "../app.js"],
        ["node", "--check", "/tmp/app.js"],
        ["node", "--check", "app.ts"],
        ["node", "--check", "--test"],
        ["./node", "--test"],
        ["/usr/bin/node", "--test"],
    ],
)
def test_native_node_classifier_denies_raw_unsafe_and_ambiguous_forms(
    argv: list[str],
) -> None:
    with pytest.raises(VerificationError):
        classify_command(argv)


@pytest.mark.parametrize(
    "relative_test_path",
    [
        "test/arbitrary.js",
        "test.js",
        "test-domain.cjs",
        "domain.test.mjs",
        "domain-test.js",
        "domain_test.cjs",
    ],
)
def test_default_commands_discovers_native_node_test_conventions(
    tmp_path: Path, relative_test_path: str
) -> None:
    test_path = tmp_path / relative_test_path
    test_path.parent.mkdir(parents=True, exist_ok=True)
    test_path.write_text("// native Node test\n", encoding="utf-8")

    commands = default_commands(tmp_path)

    assert ["node", "--test"] in [command.argv for command in commands]


def test_default_commands_native_node_only_avoids_inapplicable_python_and_unavailable_npm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _make_runtime_unavailable(monkeypatch, "npm")
    test_path = tmp_path / "tests" / "domain.test.mjs"
    test_path.parent.mkdir()
    test_path.write_text("// native Node test\n", encoding="utf-8")
    (tmp_path / "package.json").write_text(
        json.dumps({"scripts": {"test": "node --test"}}), encoding="utf-8"
    )

    arguments = [command.argv for command in default_commands(tmp_path)]

    assert arguments == [["git", "diff", "--check"], ["node", "--test"]]


def test_default_commands_discovers_python_pytest_surface(tmp_path: Path) -> None:
    test_path = tmp_path / "tests" / "test_domain.py"
    test_path.parent.mkdir()
    test_path.write_text("def test_domain():\n    assert True\n", encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text("[project]\nname = 'example'\n", encoding="utf-8")

    arguments = [command.argv for command in default_commands(tmp_path)]

    assert arguments == [["git", "diff", "--check"], ["python3", "-m", "pytest"]]


def test_default_commands_discovers_mixed_python_and_native_node_surfaces(
    tmp_path: Path,
) -> None:
    python_test = tmp_path / "tests" / "test_domain.py"
    python_test.parent.mkdir()
    python_test.write_text("def test_domain():\n    assert True\n", encoding="utf-8")
    node_test = tmp_path / "test" / "domain.test.mjs"
    node_test.parent.mkdir()
    node_test.write_text("// native Node test\n", encoding="utf-8")

    arguments = [command.argv for command in default_commands(tmp_path)]

    assert arguments == [
        ["git", "diff", "--check"],
        ["python3", "-m", "pytest"],
        ["node", "--test"],
    ]


def test_default_commands_uses_native_node_without_package_test_script(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _make_all_runtimes_available(monkeypatch)
    test_path = tmp_path / "test" / "domain.js"
    test_path.parent.mkdir()
    test_path.write_text("// native Node test\n", encoding="utf-8")
    (tmp_path / "package.json").write_text(
        json.dumps({"scripts": {"lint": "node --check app.js"}}), encoding="utf-8"
    )

    commands = default_commands(tmp_path)
    arguments = [command.argv for command in commands]

    assert ["node", "--test"] in arguments
    assert ["npm", "run", "lint"] in arguments


def test_default_commands_keeps_available_package_test_script_semantics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _make_all_runtimes_available(monkeypatch)
    test_path = tmp_path / "test" / "domain.js"
    test_path.parent.mkdir()
    test_path.write_text("// native Node test\n", encoding="utf-8")
    (tmp_path / "package.json").write_text(
        json.dumps({"scripts": {"test": "node --test"}}), encoding="utf-8"
    )

    arguments = [command.argv for command in default_commands(tmp_path)]

    assert ["npm", "test"] in arguments
    assert ["node", "--test"] not in arguments


def test_default_commands_retains_unavailable_package_test_without_native_alternative(
    tmp_path: Path, git_repository: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _make_runtime_unavailable(monkeypatch, "npm")
    _commit_test(
        git_repository,
        "package.json",
        json.dumps({"scripts": {"test": "framework-tests"}}) + "\n",
    )
    run = _run(tmp_path, git_repository, run_id="default-npm-unavailable")
    commands = default_commands(Path(run.workspace_path))
    npm_command = next(command for command in commands if command.argv == ["npm", "test"])

    result = SafeVerifier().run(run, [npm_command])

    assert result.outcome is Outcome.FAIL
    assert result.command_results[0].return_code == 127
    assert not result.command_results[0].timed_out
    assert result.command_results[0].output_summary == (
        "verification runtime unavailable in controlled environment: npm"
    )


def test_explicit_persisted_unavailable_npm_is_never_silently_skipped(
    tmp_path: Path, git_repository: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _make_runtime_unavailable(monkeypatch, "npm")
    _commit_test(
        git_repository,
        "package.json",
        json.dumps({"scripts": {"test": "node --test"}}) + "\n",
    )
    run = _run(tmp_path, git_repository, run_id="explicit-npm-unavailable")
    run.verification_commands = [
        VerificationCommand(category=CommandCategory.TEST, argv=["npm", "test"])
    ]
    run.validate()

    result = SafeVerifier().run(run, run.verification_commands)

    assert result.outcome is Outcome.FAIL
    assert [item.command for item in result.command_results] == ["npm test"]
    assert result.command_results[0].return_code == 127
    assert result.command_results[0].output_summary == (
        "verification runtime unavailable in controlled environment: npm"
    )


def test_package_json_without_test_script_does_not_invent_npm_test(tmp_path: Path) -> None:
    (tmp_path / "package.json").write_text(
        json.dumps({"scripts": {"start": "node app.js", "test": ""}}), encoding="utf-8"
    )

    arguments = [command.argv for command in default_commands(tmp_path)]

    assert ["npm", "test"] not in arguments


def test_git_diff_check_is_the_only_autonomous_git_default(tmp_path: Path) -> None:
    arguments = [command.argv for command in default_commands(tmp_path)]

    assert arguments == [["git", "diff", "--check"]]


def test_default_commands_ignores_non_tests_and_node_modules(tmp_path: Path) -> None:
    (tmp_path / "app.js").write_text("// application module\n", encoding="utf-8")
    dependency_test = tmp_path / "node_modules" / "dependency.test.js"
    dependency_test.parent.mkdir()
    dependency_test.write_text("// dependency test\n", encoding="utf-8")

    arguments = [command.argv for command in default_commands(tmp_path)]

    assert ["node", "--test"] not in arguments


@pytest.mark.parametrize(
    ("argv", "category"),
    [
        (["npm", "test"], CommandCategory.TEST),
        (["npm", "run", "lint"], CommandCategory.LINT),
        (["pnpm", "test"], CommandCategory.TEST),
        (["pnpm", "run", "typecheck"], CommandCategory.TYPE_CHECK),
        (["yarn", "test"], CommandCategory.TEST),
        (["yarn", "lint"], CommandCategory.LINT),
    ],
)
def test_package_script_classifier_semantics_are_unchanged(
    argv: list[str], category: CommandCategory
) -> None:
    assert classify_command(argv) is category


def test_native_node_fixture_passes_fails_closed_and_observes_confinement(
    tmp_path: Path, git_repository: Path
) -> None:
    _require_node()
    protected = git_repository / "README.md"
    outside = tmp_path / "outside-node-verifier.txt"
    parent_network_namespace = os.readlink("/proc/self/ns/net")
    _commit_test(
        git_repository,
        "app.js",
        '"use strict";\n\nmodule.exports = { add: (left, right) => left + right };\n',
    )
    passing_test = (
        '"use strict";\n\n'
        'const assert = require("node:assert/strict");\n'
        'const fs = require("node:fs");\n'
        'const test = require("node:test");\n'
        'const { add } = require("../app.js");\n\n'
        f"const protectedSource = {json.dumps(str(protected))};\n"
        f"const outsideSandbox = {json.dumps(str(outside))};\n"
        f"const parentNetworkNamespace = {json.dumps(parent_network_namespace)};\n\n"
        'test("dependency-free module behavior", () => {\n'
        "  assert.equal(add(2, 3), 5);\n"
        "});\n\n"
        'test("SafeVerifier confinement", () => {\n'
        '  assert.notEqual(fs.readlinkSync("/proc/self/ns/net"), parentNetworkNamespace);\n'
        '  const limits = fs.readFileSync("/proc/self/limits", "utf8");\n'
        "  assert.match(limits, /^Max file size\\s+16777216\\s+16777216\\s+bytes[ \\t]*$/m);\n"
        "  assert.equal(process.env.TOP_SECRET, undefined);\n"
        "  assert.equal(process.env.NODE_OPTIONS, undefined);\n"
        '  assert.notEqual(process.env.HOME, "/parent-home");\n'
        '  assert.throws(() => fs.writeFileSync(protectedSource, "MUTATED"));\n'
        '  assert.throws(() => fs.writeFileSync(outsideSandbox, "MUTATED"));\n'
        "});\n"
    )
    _commit_test(git_repository, "test/domain.test.js", passing_test)
    verifier = SafeVerifier(
        parent_environment={
            "HOME": "/parent-home",
            "NODE_OPTIONS": "--require=unsafe-preload.js",
            "TOP_SECRET": "must-not-leak",
        }
    )
    passing_run = _run(tmp_path, git_repository, run_id="node-pass")

    passing_result = verifier.run(passing_run, [_node_test_command()])
    selected_result = verifier.run(passing_run, [_node_test_command("test/domain.test.js")])
    check_result = verifier.run(passing_run, [_node_check_command("app.js")])

    assert passing_result.outcome is Outcome.PASS, passing_result.command_results[0].output_summary
    assert passing_result.command_results[0].return_code == 0
    assert selected_result.outcome is Outcome.PASS
    assert selected_result.command_results[0].return_code == 0
    assert check_result.outcome is Outcome.PASS
    assert check_result.command_results[0].return_code == 0
    assert protected.read_text(encoding="utf-8") == "# Product repository\n"
    assert not outside.exists()

    failing_test = passing_test.replace(
        "assert.equal(add(2, 3), 5);", "assert.equal(add(2, 3), 99);"
    )
    _commit_test(git_repository, "test/domain.test.js", failing_test)
    failing_run = _run(tmp_path, git_repository, run_id="node-fail")

    failing_result = verifier.run(failing_run, [_node_test_command()])

    assert failing_result.outcome is Outcome.FAIL
    assert failing_result.command_results[0].return_code not in {None, 0}


def test_native_node_timeout_remains_fail_evidence(tmp_path: Path, git_repository: Path) -> None:
    _require_node()
    _commit_test(
        git_repository,
        "test/slow.test.js",
        '"use strict";\n\n'
        'const test = require("node:test");\n\n'
        'test("slow", async () => {\n'
        "  await new Promise((resolve) => setTimeout(resolve, 5000));\n"
        "});\n",
    )
    run = _run(tmp_path, git_repository, run_id="node-timeout")
    run.verification_timeout_seconds = 1

    result = SafeVerifier().run(run, [_node_test_command()])

    assert result.outcome is Outcome.FAIL
    assert result.command_results[0].return_code is None
    assert result.command_results[0].timed_out


def test_no_verification_commands_remain_unknown(tmp_path: Path, git_repository: Path) -> None:
    run = _run(tmp_path, git_repository)

    result = SafeVerifier().run(run, [])

    assert result.outcome is Outcome.UNKNOWN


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


def _node_test_command(*selections: str) -> VerificationCommand:
    return VerificationCommand(
        category=CommandCategory.TEST,
        argv=["node", "--test", *selections],
    )


def _node_check_command(path: str) -> VerificationCommand:
    return VerificationCommand(
        category=CommandCategory.STATIC_ANALYSIS,
        argv=["node", "--check", path],
    )


def _require_node() -> None:
    assert shutil.which("node") is not None, "Node.js is required for native verifier tests"


def _make_runtime_unavailable(monkeypatch: pytest.MonkeyPatch, unavailable_executable: str) -> None:
    def available(executable: str, workspace: Path) -> bool:
        del workspace
        return executable != unavailable_executable

    monkeypatch.setattr("hodl_dev.verification._runtime_available", available)


def _make_all_runtimes_available(monkeypatch: pytest.MonkeyPatch) -> None:
    def available(executable: str, workspace: Path) -> bool:
        del executable, workspace
        return True

    monkeypatch.setattr("hodl_dev.verification._runtime_available", available)


def _run(tmp_path: Path, repository: Path, *, run_id: str = "verify-test") -> DevelopmentRun:
    manager = WorktreeManager(tmp_path / "worktrees")
    info = manager.inspect_repository(repository)
    workspace = manager.create(run_id, info)
    return DevelopmentRun(
        schema_version=SCHEMA_VERSION,
        run_id=run_id,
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
    path = repository / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    subprocess.run(["git", "-C", str(repository), "add", name], check=True)
    subprocess.run(
        ["git", "-C", str(repository), "commit", "-m", f"Add {name}"],
        check=True,
        capture_output=True,
    )
