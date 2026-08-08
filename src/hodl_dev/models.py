"""Typed, versioned state for durable development runs."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path, PurePosixPath
from typing import Final, TypeVar

from hodl_dev.errors import StateValidationError

SCHEMA_VERSION: Final = 1
_RUN_ID_PATTERN: Final = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")
_SHA_PATTERN: Final = re.compile(r"^[0-9a-fA-F]{40,64}$")
_EnumT = TypeVar("_EnumT", bound=StrEnum)


class Phase(StrEnum):
    """Deterministic development graph nodes."""

    INSPECT = "INSPECT"
    SCOPE = "SCOPE"
    PLAN = "PLAN"
    IMPLEMENT = "IMPLEMENT"
    VERIFY = "VERIFY"
    DIAGNOSE = "DIAGNOSE"
    REPAIR = "REPAIR"
    REVIEW = "REVIEW"
    READY_FOR_PR = "READY_FOR_PR"
    BLOCKED = "BLOCKED"


class RunStatus(StrEnum):
    """Lifecycle status independent of the current graph node."""

    ACTIVE = "ACTIVE"
    READY_FOR_PR = "READY_FOR_PR"
    BLOCKED = "BLOCKED"


class Outcome(StrEnum):
    """Evidence outcome. UNKNOWN is intentionally not truthy success."""

    UNKNOWN = "UNKNOWN"
    PASS = "PASS"
    FAIL = "FAIL"


class VerificationProfile(StrEnum):
    STANDARD = "STANDARD"
    ENHANCED = "ENHANCED"


class RiskSeverity(StrEnum):
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"
    CRITICAL = "CRITICAL"


class HumanGate(StrEnum):
    MERGE_APPROVAL = "MERGE_APPROVAL"
    DEPLOY_APPROVAL = "DEPLOY_APPROVAL"
    DATABASE_MIGRATION_APPROVAL = "DATABASE_MIGRATION_APPROVAL"
    VALUE_TRANSFER_APPROVAL = "VALUE_TRANSFER_APPROVAL"
    KEY_ACCESS_APPROVAL = "KEY_ACCESS_APPROVAL"
    AUTHORITY_MUTATION_APPROVAL = "AUTHORITY_MUTATION_APPROVAL"
    SCOPE_EXPANSION_APPROVAL = "SCOPE_EXPANSION_APPROVAL"
    UNKNOWN_ACTION_APPROVAL = "UNKNOWN_ACTION_APPROVAL"


@dataclass(slots=True)
class VerificationResult:
    name: str
    outcome: Outcome
    iteration: int
    summary: str = ""
    command: str | None = None
    enhanced: bool = False

    def to_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "outcome": self.outcome.value,
            "iteration": self.iteration,
            "summary": self.summary,
            "command": self.command,
            "enhanced": self.enhanced,
        }

    @classmethod
    def from_dict(cls, value: object) -> VerificationResult:
        data = _mapping_with_fields(
            value,
            "verification result",
            {"name", "outcome", "iteration", "summary", "command", "enhanced"},
        )
        return cls(
            name=_string(data.get("name"), "verification result.name"),
            outcome=_enum(Outcome, data.get("outcome"), "verification result.outcome"),
            iteration=_integer(data.get("iteration"), "verification result.iteration"),
            summary=_string(data.get("summary"), "verification result.summary"),
            command=_optional_string(data.get("command"), "verification result.command"),
            enhanced=_boolean(data.get("enhanced"), "verification result.enhanced"),
        )


@dataclass(slots=True)
class Failure:
    phase: Phase
    code: str
    message: str
    iteration: int

    def to_dict(self) -> dict[str, object]:
        return {
            "phase": self.phase.value,
            "code": self.code,
            "message": self.message,
            "iteration": self.iteration,
        }

    @classmethod
    def from_dict(cls, value: object) -> Failure:
        data = _mapping_with_fields(value, "failure", {"phase", "code", "message", "iteration"})
        return cls(
            phase=_enum(Phase, data.get("phase"), "failure.phase"),
            code=_string(data.get("code"), "failure.code"),
            message=_string(data.get("message"), "failure.message"),
            iteration=_integer(data.get("iteration"), "failure.iteration"),
        )


@dataclass(slots=True)
class Risk:
    code: str
    severity: RiskSeverity
    message: str

    def to_dict(self) -> dict[str, object]:
        return {
            "code": self.code,
            "severity": self.severity.value,
            "message": self.message,
        }

    @classmethod
    def from_dict(cls, value: object) -> Risk:
        data = _mapping_with_fields(value, "risk", {"code", "severity", "message"})
        return cls(
            code=_string(data.get("code"), "risk.code"),
            severity=_enum(RiskSeverity, data.get("severity"), "risk.severity"),
            message=_string(data.get("message"), "risk.message"),
        )


@dataclass(slots=True)
class ReviewResult:
    outcome: Outcome = Outcome.UNKNOWN
    summary: str = ""
    enhanced: bool = False

    def to_dict(self) -> dict[str, object]:
        return {
            "outcome": self.outcome.value,
            "summary": self.summary,
            "enhanced": self.enhanced,
        }

    @classmethod
    def from_dict(cls, value: object) -> ReviewResult:
        data = _mapping_with_fields(value, "review result", {"outcome", "summary", "enhanced"})
        return cls(
            outcome=_enum(Outcome, data.get("outcome"), "review result.outcome"),
            summary=_string(data.get("summary"), "review result.summary"),
            enhanced=_boolean(data.get("enhanced"), "review result.enhanced"),
        )


@dataclass(slots=True)
class Blocker:
    code: str
    message: str
    required_gate: HumanGate | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "code": self.code,
            "message": self.message,
            "required_gate": self.required_gate.value if self.required_gate else None,
        }

    @classmethod
    def from_dict(cls, value: object) -> Blocker:
        data = _mapping_with_fields(value, "blocker", {"code", "message", "required_gate"})
        gate_value = data.get("required_gate")
        gate = None if gate_value is None else _enum(HumanGate, gate_value, "blocker.required_gate")
        return cls(
            code=_string(data.get("code"), "blocker.code"),
            message=_string(data.get("message"), "blocker.message"),
            required_gate=gate,
        )


@dataclass(slots=True)
class DevelopmentRun:
    """All durable control-plane state needed to resume deterministic routing."""

    schema_version: int
    run_id: str
    objective: str
    repository: str
    base_branch: str
    base_sha: str
    workspace_path: str
    workspace_branch: str
    acceptance_criteria: list[str] = field(default_factory=list)
    scope: list[str] = field(default_factory=list)
    allowed_files: list[str] = field(default_factory=list)
    forbidden_actions: list[str] = field(default_factory=list)
    current_phase: Phase = Phase.INSPECT
    iteration: int = 0
    changed_files: list[str] = field(default_factory=list)
    verification_results: list[VerificationResult] = field(default_factory=list)
    failures: list[Failure] = field(default_factory=list)
    risks: list[Risk] = field(default_factory=list)
    review_result: ReviewResult = field(default_factory=ReviewResult)
    blockers: list[Blocker] = field(default_factory=list)
    status: RunStatus = RunStatus.ACTIVE
    security_sensitive: bool = False
    verification_profile: VerificationProfile = VerificationProfile.STANDARD

    def validate(self) -> None:
        if self.schema_version != SCHEMA_VERSION:
            raise StateValidationError(
                f"unsupported schema_version {self.schema_version}; expected {SCHEMA_VERSION}"
            )
        validate_run_id(self.run_id)
        if not self.objective.strip():
            raise StateValidationError("objective must not be empty")
        for field_name, path_value in (
            ("repository", self.repository),
            ("workspace_path", self.workspace_path),
        ):
            if not path_value or not Path(path_value).is_absolute():
                raise StateValidationError(f"{field_name} must be an absolute path")
        repository_path = Path(self.repository).resolve()
        workspace_path = Path(self.workspace_path).resolve()
        if (
            repository_path == workspace_path
            or repository_path in workspace_path.parents
            or workspace_path in repository_path.parents
        ):
            raise StateValidationError(
                "protected source checkout and writable run workspace must be disjoint"
            )
        if not self.base_branch:
            raise StateValidationError("base_branch must not be empty")
        if not _SHA_PATTERN.fullmatch(self.base_sha):
            raise StateValidationError("base_sha must be a 40-64 character hexadecimal git SHA")
        if not self.workspace_branch:
            raise StateValidationError("workspace_branch must not be empty")
        if self.iteration < 0:
            raise StateValidationError("iteration cannot be negative")
        for pattern in self.allowed_files:
            _validate_relative_path(pattern, "allowed_files", allow_glob=True)
        for changed_file in self.changed_files:
            _validate_relative_path(changed_file, "changed_files", allow_glob=False)
        for result in self.verification_results:
            if result.iteration < 0:
                raise StateValidationError("verification result iteration cannot be negative")
            if not result.name:
                raise StateValidationError("verification result name must not be empty")
        for failure in self.failures:
            if failure.iteration < 0:
                raise StateValidationError("failure iteration cannot be negative")
        if (
            self.security_sensitive
            and self.verification_profile is not VerificationProfile.ENHANCED
        ):
            raise StateValidationError("security-sensitive runs require ENHANCED verification")
        if self.current_phase is Phase.READY_FOR_PR and self.status is not RunStatus.READY_FOR_PR:
            raise StateValidationError("READY_FOR_PR phase requires READY_FOR_PR status")
        if self.status is RunStatus.READY_FOR_PR and self.current_phase is not Phase.READY_FOR_PR:
            raise StateValidationError("READY_FOR_PR status requires READY_FOR_PR phase")
        if self.current_phase is Phase.BLOCKED and self.status is not RunStatus.BLOCKED:
            raise StateValidationError("BLOCKED phase requires BLOCKED status")
        if self.status is RunStatus.BLOCKED and self.current_phase is not Phase.BLOCKED:
            raise StateValidationError("BLOCKED status requires BLOCKED phase")

    def current_verification_result(self) -> VerificationResult | None:
        for result in reversed(self.verification_results):
            if result.iteration == self.iteration:
                return result
        return None

    def effective_verification_outcome(self) -> Outcome:
        result = self.current_verification_result()
        if result is None:
            return Outcome.UNKNOWN
        if result.outcome is Outcome.FAIL:
            return Outcome.FAIL
        if self.verification_profile is VerificationProfile.ENHANCED and not result.enhanced:
            return Outcome.UNKNOWN
        return result.outcome

    def effective_review_outcome(self) -> Outcome:
        if self.review_result.outcome is Outcome.FAIL:
            return Outcome.FAIL
        if (
            self.verification_profile is VerificationProfile.ENHANCED
            and not self.review_result.enhanced
        ):
            return Outcome.UNKNOWN
        return self.review_result.outcome

    def to_dict(self) -> dict[str, object]:
        self.validate()
        return {
            "schema_version": self.schema_version,
            "run_id": self.run_id,
            "objective": self.objective,
            "repository": self.repository,
            "base_branch": self.base_branch,
            "base_sha": self.base_sha,
            "workspace_path": self.workspace_path,
            "workspace_branch": self.workspace_branch,
            "acceptance_criteria": list(self.acceptance_criteria),
            "scope": list(self.scope),
            "allowed_files": list(self.allowed_files),
            "forbidden_actions": list(self.forbidden_actions),
            "current_phase": self.current_phase.value,
            "iteration": self.iteration,
            "changed_files": list(self.changed_files),
            "verification_results": [item.to_dict() for item in self.verification_results],
            "failures": [item.to_dict() for item in self.failures],
            "risks": [item.to_dict() for item in self.risks],
            "review_result": self.review_result.to_dict(),
            "blockers": [item.to_dict() for item in self.blockers],
            "status": self.status.value,
            "security_sensitive": self.security_sensitive,
            "verification_profile": self.verification_profile.value,
        }

    @classmethod
    def from_dict(cls, value: object) -> DevelopmentRun:
        data = _mapping(value, "development run")
        expected = {
            "schema_version",
            "run_id",
            "objective",
            "repository",
            "base_branch",
            "base_sha",
            "workspace_path",
            "workspace_branch",
            "acceptance_criteria",
            "scope",
            "allowed_files",
            "forbidden_actions",
            "current_phase",
            "iteration",
            "changed_files",
            "verification_results",
            "failures",
            "risks",
            "review_result",
            "blockers",
            "status",
            "security_sensitive",
            "verification_profile",
        }
        missing = expected.difference(data)
        extra = set(data).difference(expected)
        if missing or extra:
            details = []
            if missing:
                details.append(f"missing fields: {', '.join(sorted(missing))}")
            if extra:
                details.append(f"unknown fields: {', '.join(sorted(extra))}")
            raise StateValidationError(
                "invalid development run schema (" + "; ".join(details) + ")"
            )

        run = cls(
            schema_version=_integer(data["schema_version"], "schema_version"),
            run_id=_string(data["run_id"], "run_id"),
            objective=_string(data["objective"], "objective"),
            repository=_string(data["repository"], "repository"),
            base_branch=_string(data["base_branch"], "base_branch"),
            base_sha=_string(data["base_sha"], "base_sha"),
            workspace_path=_string(data["workspace_path"], "workspace_path"),
            workspace_branch=_string(data["workspace_branch"], "workspace_branch"),
            acceptance_criteria=_string_list(data["acceptance_criteria"], "acceptance_criteria"),
            scope=_string_list(data["scope"], "scope"),
            allowed_files=_string_list(data["allowed_files"], "allowed_files"),
            forbidden_actions=_string_list(data["forbidden_actions"], "forbidden_actions"),
            current_phase=_enum(Phase, data["current_phase"], "current_phase"),
            iteration=_integer(data["iteration"], "iteration"),
            changed_files=_string_list(data["changed_files"], "changed_files"),
            verification_results=[
                VerificationResult.from_dict(item)
                for item in _object_list(data["verification_results"], "verification_results")
            ],
            failures=[
                Failure.from_dict(item) for item in _object_list(data["failures"], "failures")
            ],
            risks=[Risk.from_dict(item) for item in _object_list(data["risks"], "risks")],
            review_result=ReviewResult.from_dict(data["review_result"]),
            blockers=[
                Blocker.from_dict(item) for item in _object_list(data["blockers"], "blockers")
            ],
            status=_enum(RunStatus, data["status"], "status"),
            security_sensitive=_boolean(data["security_sensitive"], "security_sensitive"),
            verification_profile=_enum(
                VerificationProfile, data["verification_profile"], "verification_profile"
            ),
        )
        run.validate()
        return run


def validate_run_id(run_id: str) -> None:
    if not _RUN_ID_PATTERN.fullmatch(run_id):
        raise StateValidationError(
            "run_id must be 1-128 letters, digits, underscores, or hyphens "
            "and must start with a letter or digit"
        )


def _validate_relative_path(value: str, field_name: str, *, allow_glob: bool) -> None:
    if not value or "\\" in value:
        raise StateValidationError(f"{field_name} entries must be non-empty POSIX paths")
    path = PurePosixPath(value)
    if path.is_absolute() or ".." in path.parts:
        raise StateValidationError(f"{field_name} entries must be repository-relative")
    if not allow_glob and any(character in value for character in "*?[]"):
        raise StateValidationError(f"{field_name} entries cannot contain glob characters")


def _mapping(value: object, field_name: str) -> Mapping[str, object]:
    if not isinstance(value, dict) or not all(isinstance(key, str) for key in value):
        raise StateValidationError(f"{field_name} must be an object")
    return value


def _mapping_with_fields(
    value: object, field_name: str, expected: set[str]
) -> Mapping[str, object]:
    data = _mapping(value, field_name)
    missing = expected.difference(data)
    extra = set(data).difference(expected)
    if missing or extra:
        details = []
        if missing:
            details.append(f"missing fields: {', '.join(sorted(missing))}")
        if extra:
            details.append(f"unknown fields: {', '.join(sorted(extra))}")
        raise StateValidationError(f"invalid {field_name} schema (" + "; ".join(details) + ")")
    return data


def _string(value: object, field_name: str) -> str:
    if not isinstance(value, str):
        raise StateValidationError(f"{field_name} must be a string")
    return value


def _optional_string(value: object, field_name: str) -> str | None:
    if value is None:
        return None
    return _string(value, field_name)


def _integer(value: object, field_name: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise StateValidationError(f"{field_name} must be an integer")
    return value


def _boolean(value: object, field_name: str) -> bool:
    if not isinstance(value, bool):
        raise StateValidationError(f"{field_name} must be a boolean")
    return value


def _string_list(value: object, field_name: str) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise StateValidationError(f"{field_name} must be a list of strings")
    return list(value)


def _object_list(value: object, field_name: str) -> list[object]:
    if not isinstance(value, list):
        raise StateValidationError(f"{field_name} must be a list")
    return list(value)


def _enum(enum_type: type[_EnumT], value: object, field_name: str) -> _EnumT:
    if not isinstance(value, str):
        raise StateValidationError(f"{field_name} must be a string")
    try:
        return enum_type(value)
    except ValueError as exc:
        raise StateValidationError(f"invalid {field_name}: {value}") from exc
