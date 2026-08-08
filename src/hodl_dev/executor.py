"""Replaceable deterministic and real coding-agent executor adapters."""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from hodl_dev.errors import ExecutorError, ExecutorTimeoutError, RoutingError
from hodl_dev.models import DevelopmentRun, Outcome, Phase, ReviewResult, VerificationResult
from hodl_dev.safety import constrained_environment, sanitize_text, sha256_bytes, sha256_file
from hodl_dev.sandbox import landlock_preexec, process_preexec
from hodl_dev.workspace import assert_isolated_workspace


@dataclass(frozen=True, slots=True)
class CheckpointEvidence:
    outcome: Outcome
    summary: str = ""
    name: str = "operator-checkpoint"
    command: str | None = None
    enhanced: bool = False


class DeterministicCheckpointAdapter:
    """Records explicit structured evidence and never manufactures PASS."""

    def apply(self, run: DevelopmentRun, evidence: CheckpointEvidence | None) -> None:
        if evidence is None:
            return
        if run.current_phase is Phase.VERIFY:
            run.verification_results.append(
                VerificationResult(
                    name=evidence.name,
                    outcome=evidence.outcome,
                    iteration=run.iteration,
                    summary=evidence.summary,
                    command=evidence.command,
                    enhanced=evidence.enhanced,
                )
            )
            return
        if run.current_phase is Phase.REVIEW:
            run.review_result = ReviewResult(
                outcome=evidence.outcome,
                summary=evidence.summary,
                enhanced=evidence.enhanced,
                iteration=run.iteration,
                independent=True,
                reviewer_backend="operator-checkpoint",
            )
            return
        raise RoutingError(
            f"structured outcome evidence is not accepted during {run.current_phase.value}"
        )


@dataclass(frozen=True, slots=True)
class AgentRequest:
    run: DevelopmentRun
    phase: Phase
    prompt: str
    response_schema: dict[str, object]
    writable: bool
    independent: bool = False


@dataclass(frozen=True, slots=True)
class AgentExecution:
    response: dict[str, object]
    session_id: str | None
    duration_ms: int
    output_digest: str
    stderr_summary: str
    observed_commands: tuple[str, ...] = ()


class AgentExecutor(Protocol):
    """Narrow replaceable interface; executors never route a DevelopmentRun."""

    @property
    def name(self) -> str: ...

    def execute(self, request: AgentRequest) -> AgentExecution: ...


class UnavailableAgentExecutor:
    """Fail-closed backend placeholder so unavailable real runs remain durable."""

    def __init__(self, reason: str, *, name: str = "codex-cli") -> None:
        self._reason = sanitize_text(reason, limit=2_000)
        self._name = name

    @property
    def name(self) -> str:
        return self._name

    def execute(self, request: AgentRequest) -> AgentExecution:
        raise ExecutorError(self._reason)


@dataclass(frozen=True, slots=True)
class MockStep:
    phase: Phase
    response: dict[str, object]
    mutation: Callable[[Path], None] | None = None
    observed_commands: tuple[str, ...] = ()


class DeterministicMockExecutor:
    """Scripted executor for deterministic orchestration and recovery tests."""

    def __init__(self, steps: Sequence[MockStep]) -> None:
        self._steps = list(steps)
        self._invocations = 0

    @property
    def name(self) -> str:
        return "deterministic-mock"

    def execute(self, request: AgentRequest) -> AgentExecution:
        if not self._steps:
            raise ExecutorError(f"mock executor has no response for {request.phase.value}")
        step = self._steps.pop(0)
        if step.phase is not request.phase:
            raise ExecutorError(
                f"mock executor expected {step.phase.value}, received {request.phase.value}"
            )
        if step.mutation is not None:
            step.mutation(Path(request.run.workspace_path))
        self._invocations += 1
        session_id = f"mock-session-{self._invocations}"
        payload = json.dumps(step.response, sort_keys=True).encode()
        return AgentExecution(
            response=dict(step.response),
            session_id=session_id,
            duration_ms=0,
            output_digest=sha256_bytes(payload),
            stderr_summary="",
            observed_commands=step.observed_commands,
        )


class CodexCliExecutor:
    """Non-interactive Codex CLI adapter with a constrained cwd, env, and filesystem."""

    def __init__(
        self,
        executable: str | Path = "codex",
        *,
        codex_home: Path | None = None,
        parent_environment: Mapping[str, str] | None = None,
    ) -> None:
        self._parent_environment = dict(parent_environment or os.environ)
        self._executable = _resolve_executable(executable, self._parent_environment)
        configured_home = codex_home
        if configured_home is None:
            configured = self._parent_environment.get("CODEX_HOME")
            configured_home = Path(configured) if configured else Path.home() / ".codex"
        self._codex_home = configured_home.expanduser().resolve()
        self._use_outer_landlock = not _is_managed_codex_binary(self._executable, self._codex_home)

    @property
    def name(self) -> str:
        return "codex-cli"

    def execute(self, request: AgentRequest) -> AgentExecution:
        workspace = _validate_executor_boundary(request.run)
        source = Path(request.run.repository).resolve()
        if not self._codex_home.is_dir():
            raise ExecutorError(
                f"Codex authentication home is unavailable: {self._codex_home}; "
                "run `codex login` or configure CODEX_HOME"
            )
        assert_isolated_workspace(source, self._codex_home)
        assert_isolated_workspace(workspace, self._codex_home)
        started = time.monotonic()
        with tempfile.TemporaryDirectory(prefix="hodl-dev-agent-") as temporary_name:
            temporary = Path(temporary_name).resolve()
            agent_home = temporary / "home"
            agent_temp = temporary / "tmp"
            agent_home.mkdir(mode=0o700)
            agent_temp.mkdir(mode=0o700)
            schema_path = temporary / "response-schema.json"
            last_message_path = temporary / "last-message.json"
            stdout_path = temporary / "stdout.jsonl"
            stderr_path = temporary / "stderr.log"
            schema_path.write_text(
                json.dumps(request.response_schema, sort_keys=True), encoding="utf-8"
            )
            environment = constrained_environment(
                self._parent_environment,
                home=agent_home,
                temp=agent_temp,
                codex_home=self._codex_home,
            )
            command = self._command(
                request,
                workspace=workspace,
                schema_path=schema_path,
                last_message_path=last_message_path,
                shell_environment=environment,
            )
            writable_roots = (workspace, temporary, self._codex_home)
            outer_landlock = (
                landlock_preexec(writable_roots, deny_tcp_network=False)
                if self._use_outer_landlock
                else None
            )
            preexec = process_preexec(file_size_limit=None, nested=outer_landlock)
            try:
                with (
                    stdout_path.open("wb") as stdout_handle,
                    stderr_path.open("wb") as stderr_handle,
                ):
                    process = subprocess.Popen(
                        command,
                        cwd=workspace,
                        env=environment,
                        stdin=subprocess.DEVNULL,
                        stdout=stdout_handle,
                        stderr=stderr_handle,
                        start_new_session=True,
                        preexec_fn=preexec,
                    )
                    try:
                        return_code = process.wait(timeout=request.run.agent_timeout_seconds)
                    except subprocess.TimeoutExpired as exc:
                        _kill_process_group(process)
                        process.wait()
                        duration_ms = int((time.monotonic() - started) * 1000)
                        raise ExecutorTimeoutError(
                            f"Codex {request.phase.value} timed out after "
                            f"{request.run.agent_timeout_seconds}s ({duration_ms}ms elapsed)"
                        ) from exc
            except ExecutorTimeoutError:
                raise
            except (OSError, subprocess.SubprocessError) as exc:
                raise ExecutorError(f"could not start confined Codex executor: {exc}") from exc

            stderr_bytes = _read_bounded(stderr_path, limit=128_000, keep_tail=True)
            redacted_stderr = sanitize_text(
                stderr_bytes.decode("utf-8", errors="replace"),
                limit=4_000,
                redact_paths=(self._codex_home, temporary),
                keep_tail=True,
            )
            if return_code != 0:
                detail = redacted_stderr or "no bounded diagnostic output"
                raise ExecutorError(
                    f"Codex {request.phase.value} {_return_code_description(return_code)}: {detail}"
                )
            response = _load_response(last_message_path)
            session_id, observed_commands = _parse_jsonl(stdout_path)
            duration_ms = int((time.monotonic() - started) * 1000)
            return AgentExecution(
                response=response,
                session_id=session_id,
                duration_ms=duration_ms,
                output_digest=sha256_bytes(
                    sha256_file(stdout_path).encode(), sha256_file(stderr_path).encode()
                ),
                stderr_summary=redacted_stderr,
                observed_commands=tuple(observed_commands),
            )

    def _command(
        self,
        request: AgentRequest,
        *,
        workspace: Path,
        schema_path: Path,
        last_message_path: Path,
        shell_environment: Mapping[str, str],
    ) -> list[str]:
        sandbox = "workspace-write" if request.writable else "read-only"
        shell_table = _toml_inline_table(
            {
                key: value
                for key, value in shell_environment.items()
                if key
                in {
                    "PATH",
                    "HOME",
                    "TMPDIR",
                    "LANG",
                    "LC_ALL",
                    "TZ",
                    "GIT_TERMINAL_PROMPT",
                    "PIP_DISABLE_PIP_VERSION_CHECK",
                    "PIP_NO_INPUT",
                    "PYTHONDONTWRITEBYTECODE",
                    "PYTEST_ADDOPTS",
                }
            }
        )
        config = [
            "-c",
            'approval_policy="never"',
            "-c",
            f'sandbox_mode="{sandbox}"',
            "-c",
            'shell_environment_policy.inherit="none"',
            "-c",
            f"shell_environment_policy.set={shell_table}",
        ]
        common = [
            "--json",
            "--ignore-user-config",
            "--ignore-rules",
            "--strict-config",
            "--output-schema",
            str(schema_path),
            "--output-last-message",
            str(last_message_path),
            *config,
        ]
        resume_session = (
            request.run.agent_session_id
            if request.run.agent_session_id is not None and not request.independent
            else None
        )
        if resume_session is not None:
            return [
                str(self._executable),
                "exec",
                "resume",
                *common,
                resume_session,
                request.prompt,
            ]
        return [
            str(self._executable),
            "exec",
            *common,
            "--color",
            "never",
            "--cd",
            str(workspace),
            "--sandbox",
            sandbox,
            request.prompt,
        ]


def _resolve_executable(executable: str | Path, parent_environment: Mapping[str, str]) -> Path:
    raw = str(executable)
    if Path(raw).is_absolute():
        resolved = Path(raw).resolve()
    else:
        found = shutil.which(raw, path=parent_environment.get("PATH"))
        if found is None:
            raise ExecutorError(f"Codex CLI executable not found: {raw}")
        resolved = Path(found).resolve()
    if not resolved.is_file() or not os.access(resolved, os.X_OK):
        raise ExecutorError(f"Codex CLI executable is not runnable: {resolved}")
    return resolved


def _is_managed_codex_binary(executable: Path, codex_home: Path) -> bool:
    """Trust only the Codex runtime installed inside its credential/session home."""

    try:
        relative = executable.relative_to(codex_home)
    except ValueError:
        return False
    return executable.name == "codex" and "packages" in relative.parts and "bin" in relative.parts


def _validate_executor_boundary(run: DevelopmentRun) -> Path:
    source = Path(run.repository).resolve()
    workspace = Path(run.workspace_path).resolve()
    assert_isolated_workspace(source, workspace)
    if not workspace.is_dir():
        raise ExecutorError(f"assigned worktree does not exist: {workspace}")
    top_level = _git(workspace, "rev-parse", "--show-toplevel")
    if Path(top_level).resolve() != workspace:
        raise ExecutorError("executor cwd is not the assigned worktree root")
    if _git(workspace, "branch", "--show-current") != run.workspace_branch:
        raise ExecutorError("executor worktree branch does not match durable run state")
    if _git(workspace, "rev-parse", "HEAD") != run.base_sha:
        raise ExecutorError("executor worktree HEAD differs from the recorded base SHA")
    return workspace


def _git(repository: Path, *arguments: str) -> str:
    try:
        result = subprocess.run(
            ["git", "-C", str(repository), *arguments],
            check=True,
            capture_output=True,
            text=True,
            env={"PATH": "/usr/bin:/bin", "LANG": "C", "LC_ALL": "C"},
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ExecutorError(f"could not validate executor worktree: {exc}") from exc
    return result.stdout.strip()


def _kill_process_group(process: subprocess.Popen[bytes]) -> None:
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        return


def _return_code_description(return_code: int) -> str:
    if return_code >= 0:
        return f"exited with status {return_code}"
    signal_number = -return_code
    try:
        signal_name = signal.Signals(signal_number).name
    except ValueError:
        return f"terminated by signal {signal_number}"
    return f"terminated by {signal_name} (signal {signal_number})"


def _read_bounded(path: Path, *, limit: int, keep_tail: bool) -> bytes:
    size = path.stat().st_size
    with path.open("rb") as handle:
        if size <= limit:
            return handle.read()
        if keep_tail:
            handle.seek(-limit, os.SEEK_END)
            return handle.read(limit)
        return handle.read(limit)


def _load_response(path: Path) -> dict[str, object]:
    try:
        if path.stat().st_size > 256_000:
            raise ExecutorError("Codex structured response exceeded 256000 bytes")
        raw: object = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ExecutorError("Codex did not produce a structured final response") from exc
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ExecutorError(f"Codex structured response is invalid: {exc}") from exc
    if not isinstance(raw, dict) or not all(isinstance(key, str) for key in raw):
        raise ExecutorError("Codex structured response must be a JSON object")
    return raw


def _parse_jsonl(path: Path) -> tuple[str | None, list[str]]:
    session_id: str | None = None
    commands: list[str] = []
    try:
        with path.open("rb") as handle:
            for raw_line in handle:
                if len(raw_line) > 1_000_000:
                    raise ExecutorError("Codex JSONL event exceeded the safe bound")
                try:
                    event: object = json.loads(raw_line)
                except (UnicodeError, json.JSONDecodeError):
                    continue
                if not isinstance(event, dict):
                    continue
                if event.get("type") == "thread.started" and isinstance(
                    event.get("thread_id"), str
                ):
                    session_id = event["thread_id"]
                if event.get("type") not in {"item.started", "item.completed"}:
                    continue
                item = event.get("item")
                if not isinstance(item, dict) or item.get("type") != "command_execution":
                    continue
                command = item.get("command")
                if isinstance(command, str):
                    commands.append(sanitize_text(command, limit=2_000))
                elif isinstance(command, list) and all(isinstance(part, str) for part in command):
                    commands.append(sanitize_text(" ".join(command), limit=2_000))
    except OSError as exc:
        raise ExecutorError(f"could not inspect Codex JSONL output: {exc}") from exc
    return session_id, list(dict.fromkeys(commands))


def _toml_inline_table(values: Mapping[str, str]) -> str:
    pairs = [f"{key} = {json.dumps(value)}" for key, value in sorted(values.items())]
    return "{ " + ", ".join(pairs) + " }"
