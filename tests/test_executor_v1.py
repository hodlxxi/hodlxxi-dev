from __future__ import annotations

import json
import os
import resource
import signal
import subprocess
import sys
from pathlib import Path

import pytest

from hodl_dev.errors import ExecutorError, ExecutorTimeoutError, WorkspaceError
from hodl_dev.executor import AgentRequest, CodexCliExecutor
from hodl_dev.models import SCHEMA_VERSION, DevelopmentRun, Phase
from hodl_dev.safety import constrained_environment, sanitize_text
from hodl_dev.sandbox import process_preexec
from hodl_dev.workspace import WorktreeManager

_OLD_CODEX_FILE_SIZE_LIMIT = 64 * 1024 * 1024


def test_codex_executor_confines_cwd_environment_and_source(
    tmp_path: Path, git_repository: Path
) -> None:
    run = _isolated_run(tmp_path, git_repository)
    protected_file = git_repository / "README.md"
    outside_file = tmp_path / "outside-executor-boundary.txt"
    capture = Path(run.workspace_path) / "capture.json"
    fake = _fake_codex(
        tmp_path,
        f"""
target = pathlib.Path({str(protected_file)!r})
try:
    target.write_text('MUTATED', encoding='utf-8')
    protected = 'writable'
except OSError:
    protected = 'denied'
outside_target = pathlib.Path({str(outside_file)!r})
try:
    outside_target.write_text('MUTATED', encoding='utf-8')
    outside = 'writable'
except OSError:
    outside = 'denied'
capture = pathlib.Path.cwd() / 'capture.json'
capture.write_text(json.dumps({{
    'cwd': os.getcwd(),
    'environment': dict(os.environ),
    'protected': protected,
    'outside': outside,
}}), encoding='utf-8')
""",
    )
    codex_home = tmp_path / "codex-home"
    codex_home.mkdir()
    parent = {
        "PATH": os.environ.get("PATH", ""),
        "LANG": "C.UTF-8",
        "OPENAI_API_KEY": "sk-must-not-leak-123456789",
        "TOP_SECRET": "must-not-leak",
        "HTTPS_PROXY": "https://user:password@example.invalid",
    }
    executor = CodexCliExecutor(fake, codex_home=codex_home, parent_environment=parent)

    result = executor.execute(_request(run))

    recorded = json.loads(capture.read_text(encoding="utf-8"))
    assert result.session_id == "fake-session-1"
    assert recorded["cwd"] == run.workspace_path
    assert recorded["protected"] == "denied"
    assert recorded["outside"] == "denied"
    assert protected_file.read_text(encoding="utf-8") == "# Product repository\n"
    assert not outside_file.exists()
    assert "OPENAI_API_KEY" not in recorded["environment"]
    assert "TOP_SECRET" not in recorded["environment"]
    assert "HTTPS_PROXY" not in recorded["environment"]
    assert set(recorded["environment"]) == {
        "CODEX_HOME",
        "GIT_TERMINAL_PROMPT",
        "HOME",
        "LANG",
        "LC_ALL",
        "PATH",
        "PIP_DISABLE_PIP_VERSION_CHECK",
        "PIP_NO_INPUT",
        "PYTHONDONTWRITEBYTECODE",
        "PYTEST_ADDOPTS",
        "TMPDIR",
        "TZ",
    }


def test_codex_control_runtime_inherits_parent_file_limit_and_can_grow_past_old_bound(
    tmp_path: Path, git_repository: Path
) -> None:
    run = _isolated_run(tmp_path, git_repository)
    capture = Path(run.workspace_path) / "resource-limit.json"
    codex_home = tmp_path / "codex-home"
    codex_home.mkdir()
    runtime_file = codex_home / "runtime-state.sqlite"
    parent_limit = resource.getrlimit(resource.RLIMIT_FSIZE)
    fake = _fake_codex(
        tmp_path,
        f"""
import resource, signal
signal.signal(signal.SIGXFSZ, signal.SIG_DFL)
runtime_file = pathlib.Path({str(runtime_file)!r})
with runtime_file.open('wb') as handle:
    handle.seek({_OLD_CODEX_FILE_SIZE_LIMIT})
    handle.write(b'x')
pathlib.Path({str(capture)!r}).write_text(json.dumps({{
    'file_size_limit': resource.getrlimit(resource.RLIMIT_FSIZE),
}}), encoding='utf-8')
""",
    )
    executor = CodexCliExecutor(fake, codex_home=codex_home)

    try:
        result = executor.execute(_request(run))
        recorded = json.loads(capture.read_text(encoding="utf-8"))

        assert result.session_id == "fake-session-1"
        assert tuple(recorded["file_size_limit"]) == parent_limit
        assert tuple(recorded["file_size_limit"]) != (
            _OLD_CODEX_FILE_SIZE_LIMIT,
            _OLD_CODEX_FILE_SIZE_LIMIT,
        )
        assert runtime_file.stat().st_size == _OLD_CODEX_FILE_SIZE_LIMIT + 1
    finally:
        runtime_file.unlink(missing_ok=True)


def test_old_codex_file_limit_reproduces_sigxfsz_with_sparse_file(tmp_path: Path) -> None:
    runtime_file = tmp_path / "old-boundary-runtime-state.sqlite"
    script = (
        "import signal, sys\n"
        "signal.signal(signal.SIGXFSZ, signal.SIG_DFL)\n"
        "handle = open(sys.argv[1], 'wb')\n"
        "handle.seek(int(sys.argv[2]))\n"
        "handle.write(b'x')\n"
    )
    preexec = process_preexec(file_size_limit=_OLD_CODEX_FILE_SIZE_LIMIT, nested=None)

    try:
        completed = subprocess.run(
            [sys.executable, "-c", script, str(runtime_file), str(_OLD_CODEX_FILE_SIZE_LIMIT)],
            check=False,
            capture_output=True,
            preexec_fn=preexec,
        )
    finally:
        runtime_file.unlink(missing_ok=True)

    assert completed.returncode == -signal.SIGXFSZ


def test_codex_executor_refuses_source_as_assigned_workspace(
    tmp_path: Path, git_repository: Path
) -> None:
    run = _isolated_run(tmp_path, git_repository)
    run.workspace_path = run.repository
    fake = _fake_codex(tmp_path, "")
    codex_home = tmp_path / "codex-home"
    codex_home.mkdir()
    executor = CodexCliExecutor(fake, codex_home=codex_home)

    with pytest.raises(WorkspaceError, match="must be disjoint"):
        executor.execute(_request(run))


def test_codex_executor_timeout_is_explicit(tmp_path: Path, git_repository: Path) -> None:
    run = _isolated_run(tmp_path, git_repository)
    run.agent_timeout_seconds = 1
    fake = _fake_codex(tmp_path, "time.sleep(5)")
    codex_home = tmp_path / "codex-home"
    codex_home.mkdir()
    executor = CodexCliExecutor(fake, codex_home=codex_home)

    with pytest.raises(ExecutorTimeoutError, match="timed out"):
        executor.execute(_request(run))


def test_codex_executor_nonzero_is_failure(tmp_path: Path, git_repository: Path) -> None:
    run = _isolated_run(tmp_path, git_repository)
    fake = _fake_codex(tmp_path, "raise SystemExit(7)", write_response=False)
    codex_home = tmp_path / "codex-home"
    codex_home.mkdir()
    executor = CodexCliExecutor(fake, codex_home=codex_home)

    with pytest.raises(ExecutorError, match="status 7"):
        executor.execute(_request(run))


def test_codex_executor_classifies_sigxfsz_termination(
    tmp_path: Path, git_repository: Path
) -> None:
    run = _isolated_run(tmp_path, git_repository)
    fake = _fake_codex(
        tmp_path,
        "import signal\nsignal.signal(signal.SIGXFSZ, signal.SIG_DFL)\n"
        "os.kill(os.getpid(), signal.SIGXFSZ)",
        write_response=False,
    )
    codex_home = tmp_path / "codex-home"
    codex_home.mkdir()
    executor = CodexCliExecutor(fake, codex_home=codex_home)

    with pytest.raises(ExecutorError) as raised:
        executor.execute(_request(run))

    assert str(raised.value) == (
        f"Codex INSPECT terminated by SIGXFSZ (signal {signal.SIGXFSZ.value}): "
        "no bounded diagnostic output"
    )


def test_environment_allowlist_and_redaction(tmp_path: Path) -> None:
    environment = constrained_environment(
        {"LANG": "C", "PASSWORD": "leak", "RANDOM_SETTING": "leak"},
        home=tmp_path,
        temp=tmp_path,
    )

    assert "PASSWORD" not in environment
    assert "RANDOM_SETTING" not in environment
    assert sanitize_text("token=abc password:xyz Bearer opaque") == (
        "token=[REDACTED] password:[REDACTED] Bearer [REDACTED]"
    )


def _isolated_run(tmp_path: Path, repository: Path) -> DevelopmentRun:
    manager = WorktreeManager(tmp_path / "worktrees")
    info = manager.inspect_repository(repository)
    workspace = manager.create("executor-test", info)
    return DevelopmentRun(
        schema_version=SCHEMA_VERSION,
        run_id="executor-test",
        objective="Inspect safely",
        repository=str(repository.resolve()),
        base_branch=info.branch,
        base_sha=info.sha,
        workspace_path=str(workspace.path),
        workspace_branch=workspace.branch,
        workspace_root=str(manager.workspace_root),
        protected_source_digest=manager.protected_source_digest(repository),
        executor_backend="codex-cli",
    )


def _request(run: DevelopmentRun) -> AgentRequest:
    return AgentRequest(
        run=run,
        phase=Phase.INSPECT,
        prompt="inspect",
        response_schema={
            "type": "object",
            "properties": {"ok": {"type": "boolean"}},
            "required": ["ok"],
            "additionalProperties": False,
        },
        writable=False,
    )


def _fake_codex(tmp_path: Path, body: str, *, write_response: bool = True) -> Path:
    path = tmp_path / f"fake-codex-{len(list(tmp_path.glob('fake-codex-*')))}"
    response = (
        """
last = pathlib.Path(sys.argv[sys.argv.index('--output-last-message') + 1])
last.write_text(json.dumps({'ok': True}), encoding='utf-8')
print(json.dumps({'type': 'thread.started', 'thread_id': 'fake-session-1'}))
"""
        if write_response
        else ""
    )
    path.write_text(
        "#!/usr/bin/python3\nimport json, os, pathlib, sys, time\n" + body + "\n" + response,
        encoding="utf-8",
    )
    path.chmod(0o700)
    return path
