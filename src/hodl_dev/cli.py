"""Command-line interface for autonomous HODLXXI development runs."""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Sequence
from pathlib import Path

from hodl_dev.errors import ExecutorError, HodlDevError
from hodl_dev.executor import (
    AgentExecutor,
    CheckpointEvidence,
    CodexCliExecutor,
    UnavailableAgentExecutor,
)
from hodl_dev.models import DevelopmentRun, Outcome, RunStatus, TraceEvent, VerificationPolicy
from hodl_dev.orchestrator import DevelopmentOrchestrator
from hodl_dev.persistence import RunStore
from hodl_dev.workspace import WorktreeManager


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="hodl-dev", description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    run_parser = subparsers.add_parser("run", help="create and autonomously execute a run")
    run_parser.add_argument("--repo", required=True, type=Path, help="protected source repository")
    run_parser.add_argument("--objective", required=True, help="desired development outcome")
    run_parser.add_argument("--base-ref", default="HEAD", help="git commit-ish to isolate")
    run_parser.add_argument("--run-id", help="explicit safe run id (primarily for automation)")
    run_parser.add_argument("--max-repairs", type=_positive_int, default=3)
    run_parser.add_argument("--repeated-failure-limit", type=_positive_int, default=2)
    run_parser.add_argument("--no-progress-limit", type=_positive_int, default=2)
    run_parser.add_argument("--agent-timeout", type=_positive_int, default=900)
    run_parser.add_argument("--verify-timeout", type=_positive_int, default=300)
    run_parser.add_argument(
        "--verification-policy",
        type=VerificationPolicy,
        choices=tuple(VerificationPolicy),
        default=VerificationPolicy.REPOSITORY_DEFAULTS,
        help="repository-derived defaults plus proposals, or persisted proposals only",
    )
    _add_executor_arguments(run_parser, default="codex")
    _add_storage_arguments(run_parser, include_workspace=True)
    _add_output_arguments(run_parser)

    status_parser = subparsers.add_parser("status", help="print durable run status and trace")
    status_parser.add_argument("run_id")
    _add_storage_arguments(status_parser)
    _add_output_arguments(status_parser, include_quiet=False)

    resume_parser = subparsers.add_parser("resume", help="continue from the persisted real phase")
    resume_parser.add_argument("run_id")
    resume_parser.add_argument(
        "--result",
        type=_outcome,
        help="debug/recovery checkpoint evidence: PASS, FAIL, or UNKNOWN",
    )
    resume_parser.add_argument("--summary", default="", help="debug checkpoint summary")
    resume_parser.add_argument("--name", default="operator-checkpoint", help="checkpoint name")
    resume_parser.add_argument("--command", dest="verification_command")
    resume_parser.add_argument("--enhanced", action="store_true")
    _add_executor_arguments(resume_parser, default=None)
    _add_storage_arguments(resume_parser, include_workspace=True)
    _add_output_arguments(resume_parser)

    cleanup_parser = subparsers.add_parser(
        "cleanup", help="remove only the terminal run's orchestrator-owned worktree"
    )
    cleanup_parser.add_argument("run_id")
    _add_storage_arguments(cleanup_parser, include_workspace=True)
    _add_output_arguments(cleanup_parser, include_quiet=False)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    arguments = parser.parse_args(argv)
    state_dir = arguments.state_dir.expanduser().resolve()
    store = RunStore(state_dir / "runs")
    workspace_root = getattr(arguments, "workspace_root", None) or state_dir / "workspaces"

    try:
        if arguments.command == "status":
            run = store.load(arguments.run_id)
            _print_run(run, as_json=arguments.json)
            return 0

        if arguments.command == "cleanup":
            orchestrator = DevelopmentOrchestrator(
                store=store, worktrees=WorktreeManager(workspace_root)
            )
            run = orchestrator.cleanup(arguments.run_id)
            _print_run(run, as_json=arguments.json)
            return 0

        if arguments.command == "run":
            executor = _executor_from_arguments(arguments)
            orchestrator = DevelopmentOrchestrator(
                store=store,
                worktrees=WorktreeManager(workspace_root),
                executor=executor,
                progress=None if arguments.quiet else _print_progress,
            )
            run = orchestrator.create_run(
                arguments.repo,
                arguments.objective,
                base_ref=arguments.base_ref,
                run_id=arguments.run_id,
                max_repair_iterations=arguments.max_repairs,
                repeated_failure_limit=arguments.repeated_failure_limit,
                no_progress_limit=arguments.no_progress_limit,
                agent_timeout_seconds=arguments.agent_timeout,
                verification_timeout_seconds=arguments.verify_timeout,
                verification_policy=arguments.verification_policy,
            )
            if executor is not None:
                run, _ = orchestrator.execute(run.run_id)
            _print_run(run, as_json=arguments.json)
            return _run_exit_code(run)

        if arguments.command == "resume":
            saved = store.load(arguments.run_id)
            backend = arguments.executor
            if backend is None:
                backend = "codex" if saved.executor_backend == "codex-cli" else "checkpoint"
            executor = _executor_from_arguments(arguments, selected=backend)
            orchestrator = DevelopmentOrchestrator(
                store=store,
                worktrees=WorktreeManager(workspace_root),
                executor=executor,
                progress=None if arguments.quiet else _print_progress,
            )
            evidence = None
            if arguments.result is not None:
                evidence = CheckpointEvidence(
                    outcome=arguments.result,
                    summary=arguments.summary,
                    name=arguments.name,
                    command=arguments.verification_command,
                    enhanced=arguments.enhanced,
                )
                orchestrator.executor = None
            run, transition = orchestrator.resume(arguments.run_id, evidence)
            if arguments.json:
                _print_json(
                    {
                        "run": run.to_dict(),
                        "transition": {
                            "from": transition.from_phase.value,
                            "to": transition.to_phase.value,
                            "reason": transition.reason,
                        },
                    }
                )
            else:
                _print_run(run, as_json=False)
            return _run_exit_code(run)
    except HodlDevError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    parser.error(f"unknown command: {arguments.command}")
    return 2


def default_state_dir() -> Path:
    configured = os.environ.get("HODL_DEV_STATE_DIR")
    if configured:
        return Path(configured)
    xdg_state = os.environ.get("XDG_STATE_HOME")
    if xdg_state:
        return Path(xdg_state) / "hodlxxi-dev"
    return Path.home() / ".local" / "state" / "hodlxxi-dev"


def _executor_from_arguments(
    arguments: argparse.Namespace, *, selected: str | None = None
) -> AgentExecutor | None:
    backend = selected or arguments.executor
    if backend == "checkpoint":
        return None
    try:
        return CodexCliExecutor(
            arguments.codex_bin,
            codex_home=arguments.codex_home,
        )
    except ExecutorError as exc:
        return UnavailableAgentExecutor(str(exc))


def _add_executor_arguments(parser: argparse.ArgumentParser, *, default: str | None) -> None:
    parser.add_argument(
        "--executor",
        choices=("codex", "checkpoint"),
        default=default,
        help="real Codex CLI backend, or checkpoint for debug/recovery",
    )
    parser.add_argument("--codex-bin", default="codex", help="Codex CLI executable")
    parser.add_argument("--codex-home", type=Path, help="Codex auth/session home (not persisted)")


def _add_storage_arguments(
    parser: argparse.ArgumentParser, *, include_workspace: bool = False
) -> None:
    parser.add_argument(
        "--state-dir",
        type=Path,
        default=default_state_dir(),
        help="external control-plane state directory",
    )
    if include_workspace:
        parser.add_argument(
            "--workspace-root",
            type=Path,
            help="directory for isolated git worktrees (recorded durably on creation)",
        )


def _add_output_arguments(parser: argparse.ArgumentParser, *, include_quiet: bool = True) -> None:
    parser.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    if include_quiet:
        parser.add_argument("--quiet", action="store_true", help="suppress live phase progress")


def _outcome(raw: str) -> Outcome:
    try:
        return Outcome(raw.upper())
    except ValueError as exc:
        raise argparse.ArgumentTypeError("result must be PASS, FAIL, or UNKNOWN") from exc


def _positive_int(raw: str) -> int:
    try:
        value = int(raw)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("value must be a positive integer") from exc
    if value < 1:
        raise argparse.ArgumentTypeError("value must be a positive integer")
    return value


def _run_exit_code(run: DevelopmentRun) -> int:
    return 3 if run.status is RunStatus.BLOCKED else 0


def _print_progress(event: TraceEvent) -> None:
    print(
        f"[{event.timestamp}] {event.phase.value} iteration={event.iteration} "
        f"{event.kind}: {event.message}",
        file=sys.stderr,
        flush=True,
    )


def _print_run(run: DevelopmentRun, *, as_json: bool) -> None:
    if as_json:
        _print_json(run.to_dict())
        return
    verification = run.current_verification_result()
    diagnosis = run.diagnoses[-1].root_cause if run.diagnoses else "none"
    changed = ", ".join(run.changed_files) if run.changed_files else "none"
    blockers = "; ".join(f"{item.code}: {item.message}" for item in run.blockers) or "none"
    last_verification = verification.outcome.value if verification is not None else "UNKNOWN"
    print(f"HODLXXI DEV RUN {run.run_id}")
    print()
    print(f"objective: {run.objective}")
    print(f"status: {run.status.value}")
    print(f"phase: {run.current_phase.value}")
    print(f"iteration: {run.iteration}/{run.max_repair_iterations}")
    print(f"executor: {run.executor_backend}")
    print(f"worktree: {run.workspace_path} ({run.workspace_state.value})")
    print(f"base: {run.base_branch} @ {run.base_sha}")
    print(f"changed files: {changed}")
    print(f"last verification: {last_verification}")
    print(f"current repair: {diagnosis}")
    print(f"blockers: {blockers}")
    if run.trace:
        print("trace:")
        for event in run.trace[-8:]:
            print(
                f"  {event.sequence}: {event.phase.value} i={event.iteration} "
                f"{event.kind} — {event.message}"
            )


def _print_json(value: object) -> None:
    print(json.dumps(value, indent=2, sort_keys=True))


if __name__ == "__main__":
    raise SystemExit(main())
