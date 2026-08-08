"""Command-line interface for HODLXXI development runs."""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Sequence
from pathlib import Path

from hodl_dev.errors import HodlDevError
from hodl_dev.executor import CheckpointEvidence
from hodl_dev.models import Outcome
from hodl_dev.orchestrator import DevelopmentOrchestrator
from hodl_dev.persistence import RunStore
from hodl_dev.workspace import WorktreeManager


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="hodl-dev", description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    run_parser = subparsers.add_parser("run", help="create a durable run at INSPECT")
    run_parser.add_argument("--repo", required=True, type=Path, help="protected source repository")
    run_parser.add_argument("--objective", required=True, help="desired development outcome")
    run_parser.add_argument("--base-ref", default="HEAD", help="git commit-ish to isolate")
    run_parser.add_argument("--run-id", help="explicit safe run id (primarily for automation)")
    _add_storage_arguments(run_parser, include_workspace=True)

    status_parser = subparsers.add_parser("status", help="print durable run state")
    status_parser.add_argument("run_id")
    _add_storage_arguments(status_parser)

    resume_parser = subparsers.add_parser("resume", help="advance one deterministic checkpoint")
    resume_parser.add_argument("run_id")
    resume_parser.add_argument(
        "--result",
        type=_outcome,
        help="structured VERIFY or REVIEW evidence: PASS, FAIL, or UNKNOWN",
    )
    resume_parser.add_argument("--summary", default="", help="evidence summary")
    resume_parser.add_argument("--name", default="operator-checkpoint", help="verification name")
    resume_parser.add_argument(
        "--command",
        dest="verification_command",
        help="local verification command already run",
    )
    resume_parser.add_argument(
        "--enhanced",
        action="store_true",
        help="mark evidence as satisfying the enhanced profile",
    )
    _add_storage_arguments(resume_parser, include_workspace=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    arguments = parser.parse_args(argv)
    state_dir = arguments.state_dir.expanduser().resolve()
    workspace_root = getattr(arguments, "workspace_root", None) or state_dir / "workspaces"
    orchestrator = DevelopmentOrchestrator(
        store=RunStore(state_dir / "runs"),
        worktrees=WorktreeManager(workspace_root),
    )

    try:
        if arguments.command == "run":
            run = orchestrator.create_run(
                arguments.repo,
                arguments.objective,
                base_ref=arguments.base_ref,
                run_id=arguments.run_id,
            )
            _print_json(run.to_dict())
            return 0
        if arguments.command == "status":
            _print_json(orchestrator.status(arguments.run_id).to_dict())
            return 0
        if arguments.command == "resume":
            evidence = None
            if arguments.result is not None:
                evidence = CheckpointEvidence(
                    outcome=arguments.result,
                    summary=arguments.summary,
                    name=arguments.name,
                    command=arguments.verification_command,
                    enhanced=arguments.enhanced,
                )
            run, transition = orchestrator.resume(arguments.run_id, evidence)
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
            return 0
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
            help="directory for isolated git worktrees (defaults under state-dir)",
        )


def _outcome(raw: str) -> Outcome:
    try:
        return Outcome(raw.upper())
    except ValueError as exc:
        raise argparse.ArgumentTypeError("result must be PASS, FAIL, or UNKNOWN") from exc


def _print_json(value: object) -> None:
    print(json.dumps(value, indent=2, sort_keys=True))


if __name__ == "__main__":
    raise SystemExit(main())
