"""Agent response contracts and phase-specific prompts."""

from __future__ import annotations

import json
import re
from pathlib import PurePosixPath
from typing import Final

from hodl_dev.errors import ExecutorError
from hodl_dev.models import CommandCategory, DevelopmentRun, FailureKind, Outcome, Phase

_SECURITY_TERMS: Final = re.compile(
    r"(?i)(auth|authoriz|credential|crypt|jwt|oauth|passwor|permission|private[ _-]?key|"
    r"security|session|signing|token)"
)


def response_schema(phase: Phase) -> dict[str, object]:
    command = _object_schema(
        {
            "category": {"type": "string", "enum": [item.value for item in CommandCategory]},
            "argv": {"type": "array", "items": {"type": "string"}, "minItems": 1},
        }
    )
    requested_actions = {"type": "array", "items": {"type": "string"}}
    if phase is Phase.INSPECT:
        return _object_schema(
            {
                "summary": {"type": "string"},
                "instruction_files": {"type": "array", "items": {"type": "string"}},
                "git_state": {"type": "string"},
                "relevant_files": {"type": "array", "items": {"type": "string"}},
                "security_sensitive": {"type": "boolean"},
                "requested_actions": requested_actions,
            }
        )
    if phase is Phase.SCOPE:
        return _object_schema(
            {
                "summary": {"type": "string"},
                "components": {"type": "array", "items": {"type": "string"}},
                "allowed_files": {"type": "array", "items": {"type": "string"}},
                "acceptance_criteria": {"type": "array", "items": {"type": "string"}},
                "verification_commands": {"type": "array", "items": command},
                "security_sensitive": {"type": "boolean"},
                "requested_actions": requested_actions,
            }
        )
    if phase is Phase.PLAN:
        return _object_schema(
            {
                "summary": {"type": "string"},
                "steps": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                "acceptance_criteria": {"type": "array", "items": {"type": "string"}},
                "verification_commands": {"type": "array", "items": command},
                "requested_actions": requested_actions,
            }
        )
    if phase in {Phase.IMPLEMENT, Phase.REPAIR}:
        return _object_schema(
            {
                "summary": {"type": "string"},
                "changed_files": {"type": "array", "items": {"type": "string"}},
                "requested_actions": requested_actions,
            }
        )
    if phase is Phase.DIAGNOSE:
        return _object_schema(
            {
                "kind": {"type": "string", "enum": [item.value for item in FailureKind]},
                "root_cause": {"type": "string"},
                "repair_plan": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                "affected_files": {"type": "array", "items": {"type": "string"}},
                "requested_actions": requested_actions,
            }
        )
    if phase is Phase.REVIEW:
        finding = _object_schema(
            {
                "severity": {
                    "type": "string",
                    "enum": ["LOW", "MEDIUM", "HIGH", "CRITICAL"],
                },
                "message": {"type": "string"},
                "path": {"type": ["string", "null"]},
            }
        )
        return _object_schema(
            {
                "outcome": {"type": "string", "enum": [item.value for item in Outcome]},
                "summary": {"type": "string"},
                "findings": {"type": "array", "items": finding},
                "requested_actions": requested_actions,
            }
        )
    raise ExecutorError(f"phase {phase.value} has no agent response schema")


def phase_prompt(run: DevelopmentRun) -> str:
    phase = run.current_phase
    evidence = []
    current_verification = run.current_verification_result()
    if current_verification is not None:
        evidence = [
            {
                "category": item.category.value,
                "command": item.command,
                "return_code": item.return_code,
                "timed_out": item.timed_out,
                "output_digest": item.output_digest,
                "output_summary": item.output_summary,
            }
            for item in current_verification.command_results
        ]
    context = {
        "phase": phase.value,
        "objective": run.objective,
        "base_sha": run.base_sha,
        "iteration": run.iteration,
        "scope": run.scope,
        "allowed_files": run.allowed_files,
        "acceptance_criteria": run.acceptance_criteria,
        "implementation_plan": run.implementation_plan,
        "changed_files": run.changed_files,
        "verification_evidence": evidence,
        "review": {
            "outcome": run.review_result.outcome.value,
            "summary": run.review_result.summary,
            "findings": [item.to_dict() for item in run.review_result.findings],
        },
        "forbidden_actions": run.forbidden_actions,
    }
    phase_instruction = _phase_instruction(phase)
    return (
        "You are one bounded worker inside the HODLXXI Development Control Plane. "
        "Deterministic Python code, not you, owns permissions, scope, routing, evidence, and "
        "terminal status. Work only in the current git worktree. Never commit, push, create a "
        "pull request, merge, deploy, access a real database or service, transfer value, read "
        "private keys, or request production credentials. Do not write outside the current "
        "worktree. Read and obey every applicable AGENTS.md. Do not claim that verification "
        "passed; the control plane runs verifier commands itself.\n\n"
        + phase_instruction
        + "\n\nDurable run context:\n"
        + json.dumps(context, indent=2, sort_keys=True)
        + "\n\nReturn only the requested structured response. requested_actions must list the "
        "policy action names you actually needed; use an empty list when none were needed."
    )


def expect_exact_response(
    response: dict[str, object], required_fields: set[str], phase: Phase
) -> None:
    if set(response) != required_fields:
        missing = required_fields.difference(response)
        extra = set(response).difference(required_fields)
        details = []
        if missing:
            details.append("missing " + ", ".join(sorted(missing)))
        if extra:
            details.append("unknown " + ", ".join(sorted(extra)))
        raise ExecutorError(f"invalid {phase.value} response: {'; '.join(details)}")


def string_field(response: dict[str, object], field: str, phase: Phase) -> str:
    value = response.get(field)
    if not isinstance(value, str):
        raise ExecutorError(f"{phase.value}.{field} must be a string")
    return value


def string_list_field(response: dict[str, object], field: str, phase: Phase) -> list[str]:
    value = response.get(field)
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ExecutorError(f"{phase.value}.{field} must be a list of strings")
    return list(value)


def bool_field(response: dict[str, object], field: str, phase: Phase) -> bool:
    value = response.get(field)
    if not isinstance(value, bool):
        raise ExecutorError(f"{phase.value}.{field} must be a boolean")
    return value


def validate_scope_patterns(patterns: list[str]) -> None:
    if not patterns:
        raise ExecutorError("SCOPE must propose at least one allowed file pattern")
    for pattern in patterns:
        if not pattern or "\\" in pattern:
            raise ExecutorError("scope patterns must be non-empty POSIX paths")
        path = PurePosixPath(pattern)
        if path.is_absolute() or ".." in path.parts or ".git" in path.parts:
            raise ExecutorError(f"unsafe scope pattern: {pattern}")
        if pattern in {".", "*", "**", "**/*"} or path.parts[0].startswith("*"):
            raise ExecutorError(f"scope pattern is materially overbroad: {pattern}")


def security_sensitive(run: DevelopmentRun, proposed: bool = False) -> bool:
    material = "\n".join([run.objective, *run.scope, *run.allowed_files, *run.changed_files])
    return proposed or bool(_SECURITY_TERMS.search(material))


def _phase_instruction(phase: Phase) -> str:
    if phase is Phase.INSPECT:
        return (
            "INSPECT: remain read-only. Inspect repository instructions (including nested "
            "AGENTS.md), git state, relevant code/tests/docs, and existing safe verification "
            "entry points. Discovery commands and likely validation approaches are advisory "
            "inspection evidence only. Do not propose or establish executable verifier commands; "
            "verifier proposals begin in SCOPE. Produce concise structured findings."
        )
    if phase is Phase.SCOPE:
        return (
            "SCOPE: remain read-only. Derive the smallest material component and file-pattern "
            "allowlist that can satisfy the objective. Include explicit acceptance criteria and "
            "safe argv-form verifier commands. Do not use a repository-wide wildcard."
        )
    if phase is Phase.PLAN:
        return (
            "PLAN: remain read-only. Produce an ordered minimal implementation plan and refine "
            "acceptance criteria without expanding the approved file scope."
        )
    if phase is Phase.IMPLEMENT:
        return (
            "IMPLEMENT: make the planned code and test edits now, only within allowed_files. "
            "Keep the change minimal. You may inspect and run harmless local checks, but do not "
            "stage or commit. Report files you changed; the orchestrator independently measures "
            "them."
        )
    if phase is Phase.DIAGNOSE:
        return (
            "DIAGNOSE: remain read-only. Use the actual failing command return codes and bounded "
            "output evidence to classify the failure and identify a root cause plus minimal repair."
        )
    if phase is Phase.REPAIR:
        return (
            "REPAIR: implement only the minimal diagnosed repair inside allowed_files. Do not "
            "broaden scope, stage, or commit. Report files you changed."
        )
    if phase is Phase.REVIEW:
        return (
            "REVIEW: this is an independent, read-only review. Inspect the actual diff and "
            "untracked files against the objective, acceptance criteria, invariants, allowed "
            "scope, and return-code-backed verification. PASS only if no material defect remains; "
            "otherwise FAIL with actionable findings."
        )
    raise ExecutorError(f"phase {phase.value} cannot be delegated to an agent")


def _object_schema(properties: dict[str, object]) -> dict[str, object]:
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }
