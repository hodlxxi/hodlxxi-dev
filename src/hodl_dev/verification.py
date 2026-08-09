"""Deterministic safe-command selection and return-code-backed verification."""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path, PurePosixPath
from typing import Final

from hodl_dev.errors import VerificationError
from hodl_dev.models import (
    CommandCategory,
    CommandResult,
    DevelopmentRun,
    Outcome,
    VerificationCommand,
    VerificationResult,
)
from hodl_dev.safety import (
    constrained_environment,
    sanitize_text,
    sanitized_command,
    sha256_bytes,
    sha256_file,
)
from hodl_dev.sandbox import network_namespace_prefix, process_preexec

_SHELL_METACHARACTERS: Final = frozenset({"|", "||", "&&", ";", ">", ">>", "<", "`"})
_ALLOWED_NPM_SCRIPTS: Final = frozenset(
    {"test", "tests", "lint", "typecheck", "type-check", "check", "verify", "build"}
)
_NODE_SOURCE_SUFFIXES: Final = frozenset({".cjs", ".js", ".mjs"})
_NODE_PATH_COMPONENT: Final = re.compile(r"[A-Za-z0-9_@+.-]+")
_NODE_GLOB_CHARACTERS: Final = frozenset({"*", "?", "[", "]", "{", "}"})
_PYTEST_DISCOVERY_IGNORED_DIRECTORIES: Final = frozenset(
    {".git", ".nox", ".tox", ".venv", "__pycache__", "node_modules", "venv"}
)
_CODE_SUFFIXES: Final = frozenset(
    {
        ".c",
        ".cc",
        ".cpp",
        ".cs",
        ".go",
        ".java",
        ".js",
        ".jsx",
        ".kt",
        ".php",
        ".py",
        ".rb",
        ".rs",
        ".scala",
        ".sh",
        ".swift",
        ".ts",
        ".tsx",
    }
)
_VERIFICATION_FILE_SIZE_LIMIT: Final = 16 * 1024 * 1024
_RUNTIME_UNAVAILABLE_RETURN_CODE: Final = 127


def parse_proposed_commands(value: object) -> list[VerificationCommand]:
    if not isinstance(value, list):
        raise VerificationError("verification_commands must be a list")
    commands: list[VerificationCommand] = []
    for index, item in enumerate(value):
        if not isinstance(item, dict) or set(item) != {"category", "argv"}:
            raise VerificationError(
                f"verification_commands[{index}] must contain exactly category and argv"
            )
        claimed = item["category"]
        argv = item["argv"]
        if not isinstance(claimed, str):
            raise VerificationError(f"verification_commands[{index}].category must be a string")
        try:
            CommandCategory(claimed)
        except ValueError as exc:
            raise VerificationError(
                f"verification_commands[{index}] has an unknown category"
            ) from exc
        if not isinstance(argv, list) or not all(isinstance(part, str) for part in argv):
            raise VerificationError(f"verification_commands[{index}].argv must be strings")
        category = classify_command(argv)
        commands.append(VerificationCommand(category=category, argv=list(argv)))
    return _deduplicate(commands)


def classify_command(argv: list[str]) -> CommandCategory:
    _validate_tokens(argv)
    program = Path(argv[0]).name
    arguments = argv[1:]
    if program in {"python", "python3"}:
        if len(arguments) < 2 or arguments[0] != "-m":
            raise VerificationError("Python verification must use an allowlisted `python -m` tool")
        module = arguments[1]
        return _python_module_category(module, arguments[2:])
    if program in {"pytest", "py.test"}:
        return CommandCategory.TEST
    if program == "ruff":
        if arguments and arguments[0] == "format":
            if "--check" not in arguments:
                raise VerificationError("ruff format is allowed only with --check")
            return CommandCategory.FORMAT_CHECK
        return CommandCategory.LINT
    if program in {"mypy", "pyright", "tsc"}:
        return CommandCategory.TYPE_CHECK
    if program == "git":
        if arguments != ["diff", "--check"]:
            raise VerificationError("only `git diff --check` is an autonomous verifier command")
        return CommandCategory.DIFF_CHECK
    if program == "node":
        if argv[0] != "node":
            raise VerificationError("native Node verification must use PATH-resolved `node`")
        return _node_category(arguments)
    if program in {"npm", "pnpm", "yarn"}:
        return _javascript_category(program, arguments)
    if program == "cargo":
        if not arguments or arguments[0] not in {"test", "check", "clippy", "build"}:
            raise VerificationError("cargo verifier must be test, check, clippy, or build")
        return CommandCategory.TEST if arguments[0] == "test" else CommandCategory.STATIC_ANALYSIS
    if program == "go":
        if not arguments or arguments[0] not in {"test", "vet"}:
            raise VerificationError("go verifier must be test or vet")
        return CommandCategory.TEST if arguments[0] == "test" else CommandCategory.STATIC_ANALYSIS
    if program in {"make", "gmake"}:
        if not arguments or any(target not in _ALLOWED_NPM_SCRIPTS for target in arguments):
            raise VerificationError("make targets are limited to test/lint/check/typecheck/build")
        return _script_category(arguments[0])
    if program in {"mvn", "mvnw"} or argv[0] == "./mvnw":
        if not arguments or arguments[0] not in {"test", "verify"}:
            raise VerificationError("Maven verifier must be test or verify")
        return CommandCategory.TEST
    if program in {"gradle", "gradlew"} or argv[0] == "./gradlew":
        if not arguments or any(arg not in {"test", "check", "build"} for arg in arguments):
            raise VerificationError("Gradle verifier must be test, check, or build")
        return CommandCategory.TEST if "test" in arguments else CommandCategory.BUILD
    raise VerificationError(f"verification executable is not allowlisted: {argv[0]}")


def default_commands(workspace: Path) -> list[VerificationCommand]:
    commands = [
        VerificationCommand(category=CommandCategory.DIFF_CHECK, argv=["git", "diff", "--check"])
    ]
    if _has_pytest_tests(workspace):
        commands.append(
            VerificationCommand(category=CommandCategory.TEST, argv=["python3", "-m", "pytest"])
        )
    native_node_tests = _has_native_node_tests(workspace)
    package_path = workspace / "package.json"
    package_test_command: VerificationCommand | None = None
    package_check_commands: list[VerificationCommand] = []
    if package_path.is_file():
        try:
            package: object = json.loads(package_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            package = None
        if isinstance(package, dict) and isinstance(package.get("scripts"), dict):
            scripts = package["scripts"]
            if _is_package_script(scripts.get("test")):
                package_test_command = VerificationCommand(
                    category=CommandCategory.TEST, argv=["npm", "test"]
                )
            for script in ("lint", "typecheck", "check"):
                if _is_package_script(scripts.get(script)):
                    package_check_commands.append(
                        VerificationCommand(
                            category=_script_category(script), argv=["npm", "run", script]
                        )
                    )
    package_runtime_available = package_test_command is not None and _runtime_available(
        "npm", workspace
    )
    if package_test_command is not None and (package_runtime_available or not native_node_tests):
        commands.append(package_test_command)
    commands.extend(package_check_commands)
    if native_node_tests and (package_test_command is None or not package_runtime_available):
        commands.append(VerificationCommand(category=CommandCategory.TEST, argv=["node", "--test"]))
    if (workspace / "Cargo.toml").is_file():
        commands.append(VerificationCommand(category=CommandCategory.TEST, argv=["cargo", "test"]))
    if (workspace / "go.mod").is_file():
        commands.append(
            VerificationCommand(category=CommandCategory.TEST, argv=["go", "test", "./..."])
        )
    makefile = workspace / "Makefile"
    if makefile.is_file():
        try:
            content = makefile.read_text(encoding="utf-8", errors="replace")
        except OSError:
            content = ""
        if re.search(r"(?m)^test\s*:", content):
            commands.append(
                VerificationCommand(category=CommandCategory.TEST, argv=["make", "test"])
            )
    return _deduplicate(commands)


def has_meaningful_verification(
    commands: list[VerificationCommand], changed_files: list[str]
) -> bool:
    non_diff = [
        command for command in commands if command.category is not CommandCategory.DIFF_CHECK
    ]
    if non_diff:
        return True
    return bool(changed_files) and all(
        Path(path).suffix.lower() not in _CODE_SUFFIXES for path in changed_files
    )


class SafeVerifier:
    """Executes allowlisted argv without a shell and derives outcomes from exit status."""

    def __init__(self, parent_environment: dict[str, str] | None = None) -> None:
        self._parent_environment = dict(parent_environment or os.environ)

    def run(self, run: DevelopmentRun, commands: list[VerificationCommand]) -> VerificationResult:
        results = [self._run_one(run, command) for command in _deduplicate(commands)]
        if not results:
            return VerificationResult(
                name="autonomous-verification",
                outcome=Outcome.UNKNOWN,
                iteration=run.iteration,
                summary="no safe verification commands were selected",
            )
        outcome = (
            Outcome.PASS if all(item.outcome is Outcome.PASS for item in results) else Outcome.FAIL
        )
        enhanced = outcome is Outcome.PASS and _enhanced_evidence(results)
        passed = sum(item.outcome is Outcome.PASS for item in results)
        summary = f"{passed}/{len(results)} verification commands passed"
        command_summary = " && ".join(item.command for item in results)
        return VerificationResult(
            name="autonomous-verification",
            outcome=outcome,
            iteration=run.iteration,
            summary=summary,
            command=command_summary,
            enhanced=enhanced,
            command_results=results,
        )

    def _run_one(self, run: DevelopmentRun, command: VerificationCommand) -> CommandResult:
        category = classify_command(command.argv)
        if category is not command.category:
            raise VerificationError("persisted verification category does not match command")
        workspace = Path(run.workspace_path).resolve()
        started = time.monotonic()
        if not _runtime_available(command.argv[0], workspace):
            summary = (
                "verification runtime unavailable in controlled environment: "
                f"{sanitized_command([command.argv[0]])}"
            )
            return CommandResult(
                category=category,
                command=sanitized_command(command.argv),
                return_code=_RUNTIME_UNAVAILABLE_RETURN_CODE,
                duration_ms=int((time.monotonic() - started) * 1000),
                outcome=Outcome.FAIL,
                timed_out=False,
                output_digest=sha256_bytes(summary.encode()),
                output_summary=summary,
            )
        with tempfile.TemporaryDirectory(prefix="hodl-dev-verify-") as temporary_name:
            temporary = Path(temporary_name).resolve()
            home = temporary / "home"
            process_temp = temporary / "tmp"
            home.mkdir(mode=0o700)
            process_temp.mkdir(mode=0o700)
            stdout_path = temporary / "stdout.log"
            stderr_path = temporary / "stderr.log"
            environment = constrained_environment(
                self._parent_environment, home=home, temp=process_temp
            )
            runner = Path(__file__).with_name("sandbox_runner.py").resolve()
            argv = [
                *network_namespace_prefix(),
                sys.executable,
                str(runner),
                "--writable-root",
                str(workspace),
                "--writable-root",
                str(temporary),
                "--",
                *command.argv,
            ]
            try:
                with (
                    stdout_path.open("wb") as stdout_handle,
                    stderr_path.open("wb") as stderr_handle,
                ):
                    process = subprocess.Popen(
                        argv,
                        cwd=workspace,
                        env=environment,
                        stdin=subprocess.DEVNULL,
                        stdout=stdout_handle,
                        stderr=stderr_handle,
                        start_new_session=True,
                        preexec_fn=process_preexec(
                            file_size_limit=_VERIFICATION_FILE_SIZE_LIMIT,
                            nested=None,
                        ),
                    )
                    try:
                        return_code: int | None = process.wait(
                            timeout=run.verification_timeout_seconds
                        )
                        timed_out = False
                    except subprocess.TimeoutExpired:
                        _kill_process_group(process)
                        process.wait()
                        return_code = None
                        timed_out = True
            except (OSError, subprocess.SubprocessError) as exc:
                raise VerificationError(
                    f"could not run confined verifier {sanitized_command(command.argv)}: {exc}"
                ) from exc
            duration_ms = int((time.monotonic() - started) * 1000)
            stdout_bytes = _read_bounded(stdout_path, 128_000)
            stderr_bytes = _read_bounded(stderr_path, 128_000)
            combined = (
                stdout_bytes + (b"\n" if stdout_bytes and stderr_bytes else b"") + stderr_bytes
            )
            summary = sanitize_text(
                combined.decode("utf-8", errors="replace"),
                limit=4_000,
                redact_paths=(temporary,),
                keep_tail=True,
            )
            outcome = Outcome.PASS if return_code == 0 and not timed_out else Outcome.FAIL
            return CommandResult(
                category=category,
                command=sanitized_command(command.argv),
                return_code=return_code,
                duration_ms=duration_ms,
                outcome=outcome,
                timed_out=timed_out,
                output_digest=sha256_bytes(
                    sha256_file(stdout_path).encode(), sha256_file(stderr_path).encode()
                ),
                output_summary=summary,
            )


def failure_fingerprint(result: VerificationResult) -> str:
    failed = [item for item in result.command_results if item.outcome is Outcome.FAIL]
    material = "\n".join(
        f"{item.category.value}:{item.command}:{item.return_code}:{item.timed_out}:"
        f"{item.output_digest}"
        for item in failed
    ).encode()
    return sha256_bytes(material)


def _python_module_category(module: str, arguments: list[str]) -> CommandCategory:
    if module in {"pytest", "unittest"}:
        return CommandCategory.TEST
    if module == "ruff":
        if arguments and arguments[0] == "format":
            if "--check" not in arguments:
                raise VerificationError("ruff format is allowed only with --check")
            return CommandCategory.FORMAT_CHECK
        return CommandCategory.LINT
    if module in {"mypy", "pyright"}:
        return CommandCategory.TYPE_CHECK
    if module == "compileall":
        return CommandCategory.STATIC_ANALYSIS
    raise VerificationError(f"Python module is not an allowlisted verifier: {module}")


def _node_category(arguments: list[str]) -> CommandCategory:
    if arguments and arguments[0] == "--test":
        selections = arguments[1:]
        if all(_is_repository_relative_node_file(selection) for selection in selections):
            return CommandCategory.TEST
        raise VerificationError(
            "node --test selections must be repository-relative .js, .cjs, or .mjs files"
        )
    if (
        len(arguments) == 2
        and arguments[0] == "--check"
        and _is_repository_relative_node_file(arguments[1])
    ):
        return CommandCategory.STATIC_ANALYSIS
    raise VerificationError(
        "native Node verification is limited to `node --test [files...]` or `node --check <file>`"
    )


def _is_repository_relative_node_file(argument: str) -> bool:
    if argument.startswith("-") or "\\" in argument:
        return False
    if any(character in argument for character in _NODE_GLOB_CHARACTERS):
        return False
    relative = argument[2:] if argument.startswith("./") else argument
    components = relative.split("/")
    if any(
        component in {"", ".", ".."} or _NODE_PATH_COMPONENT.fullmatch(component) is None
        for component in components
    ):
        return False
    path = PurePosixPath(relative)
    return not path.is_absolute() and path.suffix in _NODE_SOURCE_SUFFIXES


def _has_native_node_tests(workspace: Path) -> bool:
    for root, directory_names, filenames in os.walk(workspace, followlinks=False):
        directory_names[:] = sorted(
            name for name in directory_names if name not in {".git", "node_modules"}
        )
        relative_root = Path(root).relative_to(workspace)
        inside_test_directory = "test" in relative_root.parts
        for filename in sorted(filenames):
            path = PurePosixPath(filename)
            if path.suffix not in _NODE_SOURCE_SUFFIXES:
                continue
            stem = path.stem
            if (
                inside_test_directory
                or stem == "test"
                or (stem.startswith("test-") and len(stem) > len("test-"))
                or re.fullmatch(r".+[._-]test", stem) is not None
            ):
                return True
    return False


def _has_pytest_tests(workspace: Path) -> bool:
    for _, directory_names, filenames in os.walk(workspace, followlinks=False):
        directory_names[:] = sorted(
            name for name in directory_names if name not in _PYTEST_DISCOVERY_IGNORED_DIRECTORIES
        )
        for filename in sorted(filenames):
            if filename.endswith(".py") and (
                filename.startswith("test_") or filename.endswith("_test.py")
            ):
                return True
    return False


def _is_package_script(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _runtime_available(executable: str, workspace: Path) -> bool:
    environment = constrained_environment({}, home=workspace, temp=workspace)
    if "/" not in executable:
        return shutil.which(executable, path=environment["PATH"]) is not None
    candidate = Path(executable)
    if not candidate.is_absolute():
        candidate = workspace / candidate
    return candidate.is_file() and os.access(candidate, os.X_OK)


def _javascript_category(program: str, arguments: list[str]) -> CommandCategory:
    if not arguments:
        raise VerificationError(f"{program} verifier is missing a script")
    if arguments[0] == "test":
        return CommandCategory.TEST
    if arguments[0] == "run" and len(arguments) >= 2 and arguments[1] in _ALLOWED_NPM_SCRIPTS:
        return _script_category(arguments[1])
    if program == "yarn" and arguments[0] in _ALLOWED_NPM_SCRIPTS:
        return _script_category(arguments[0])
    raise VerificationError(f"{program} script is not allowlisted")


def _script_category(script: str) -> CommandCategory:
    if script in {"test", "tests"}:
        return CommandCategory.TEST
    if script == "lint":
        return CommandCategory.LINT
    if script in {"typecheck", "type-check"}:
        return CommandCategory.TYPE_CHECK
    if script == "build":
        return CommandCategory.BUILD
    return CommandCategory.STATIC_ANALYSIS


def _validate_tokens(argv: list[str]) -> None:
    if not argv or len(argv) > 128:
        raise VerificationError("verification argv must contain 1-128 tokens")
    for index, token in enumerate(argv):
        if not token or len(token) > 4_096 or "\x00" in token or "\n" in token or "\r" in token:
            raise VerificationError("verification argv contains an invalid token")
        if token in _SHELL_METACHARACTERS or "://" in token:
            raise VerificationError("verification argv contains shell or network syntax")
        if index > 0:
            path = PurePosixPath(token)
            if path.is_absolute() or ".." in path.parts:
                raise VerificationError("verification arguments must remain repository-relative")
        if re.search(r"(?i)(token|password|secret|api[_-]?key)=", token):
            raise VerificationError("verification argv must not contain credentials")


def _deduplicate(commands: list[VerificationCommand]) -> list[VerificationCommand]:
    unique: list[VerificationCommand] = []
    seen: set[tuple[str, ...]] = set()
    for command in commands:
        key = tuple(command.argv)
        if key not in seen:
            seen.add(key)
            unique.append(command)
    return unique


def _enhanced_evidence(results: list[CommandResult]) -> bool:
    categories = {item.category for item in results if item.outcome is Outcome.PASS}
    return CommandCategory.TEST in categories and len(categories) >= 2


def _read_bounded(path: Path, limit: int) -> bytes:
    size = path.stat().st_size
    with path.open("rb") as handle:
        if size > limit:
            handle.seek(-limit, os.SEEK_END)
        return handle.read(limit)


def _kill_process_group(process: subprocess.Popen[bytes]) -> None:
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        return
