"""Typed, strictly versioned state for durable development runs."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path, PurePosixPath
from typing import Final, TypeVar

from hodl_dev.errors import StateValidationError

SCHEMA_VERSION: Final = 3
_RUN_ID_PATTERN: Final = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")
_SHA_PATTERN: Final = re.compile(r"^[0-9a-fA-F]{40,64}$")
_DIGEST_PATTERN: Final = re.compile(r"^[0-9a-f]{64}$")
_SESSION_PATTERN: Final = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,255}$")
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


class VerificationPolicy(StrEnum):
    REPOSITORY_DEFAULTS = "repository-defaults"
    EXPLICIT_ONLY = "explicit-only"


class RiskSeverity(StrEnum):
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"
    CRITICAL = "CRITICAL"


class CommandCategory(StrEnum):
    TEST = "TEST"
    LINT = "LINT"
    TYPE_CHECK = "TYPE_CHECK"
    STATIC_ANALYSIS = "STATIC_ANALYSIS"
    BUILD = "BUILD"
    FORMAT_CHECK = "FORMAT_CHECK"
    SECURITY = "SECURITY"
    DIFF_CHECK = "DIFF_CHECK"


class FailureKind(StrEnum):
    CODE_DEFECT = "CODE_DEFECT"
    TEST_DEFECT = "TEST_DEFECT"
    DEPENDENCY = "DEPENDENCY"
    ENVIRONMENT = "ENVIRONMENT"
    SCOPE = "SCOPE"
    SECURITY = "SECURITY"
    UNKNOWN = "UNKNOWN"


class WorkspaceState(StrEnum):
    ACTIVE = "ACTIVE"
    CLEANED = "CLEANED"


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
class VerificationCommand:
    category: CommandCategory
    argv: list[str]

    def to_dict(self) -> dict[str, object]:
        return {"category": self.category.value, "argv": list(self.argv)}

    @classmethod
    def from_dict(cls, value: object) -> VerificationCommand:
        data = _mapping_with_fields(value, "verification command", {"category", "argv"})
        return cls(
            category=_enum(CommandCategory, data["category"], "verification command.category"),
            argv=_string_list(data["argv"], "verification command.argv"),
        )


@dataclass(slots=True)
class CommandResult:
    category: CommandCategory
    command: str
    return_code: int | None
    duration_ms: int
    outcome: Outcome
    timed_out: bool
    output_digest: str
    output_summary: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "category": self.category.value,
            "command": self.command,
            "return_code": self.return_code,
            "duration_ms": self.duration_ms,
            "outcome": self.outcome.value,
            "timed_out": self.timed_out,
            "output_digest": self.output_digest,
            "output_summary": self.output_summary,
        }

    @classmethod
    def from_dict(cls, value: object) -> CommandResult:
        expected = {
            "category",
            "command",
            "return_code",
            "duration_ms",
            "outcome",
            "timed_out",
            "output_digest",
            "output_summary",
        }
        data = _mapping_with_fields(value, "command result", expected)
        return cls(
            category=_enum(CommandCategory, data["category"], "command result.category"),
            command=_string(data["command"], "command result.command"),
            return_code=_optional_integer(data["return_code"], "command result.return_code"),
            duration_ms=_integer(data["duration_ms"], "command result.duration_ms"),
            outcome=_enum(Outcome, data["outcome"], "command result.outcome"),
            timed_out=_boolean(data["timed_out"], "command result.timed_out"),
            output_digest=_string(data["output_digest"], "command result.output_digest"),
            output_summary=_string(data["output_summary"], "command result.output_summary"),
        )


@dataclass(slots=True)
class VerificationResult:
    name: str
    outcome: Outcome
    iteration: int
    summary: str = ""
    command: str | None = None
    enhanced: bool = False
    command_results: list[CommandResult] = field(default_factory=list)

    def to_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "outcome": self.outcome.value,
            "iteration": self.iteration,
            "summary": self.summary,
            "command": self.command,
            "enhanced": self.enhanced,
            "command_results": [item.to_dict() for item in self.command_results],
        }

    @classmethod
    def from_dict(cls, value: object) -> VerificationResult:
        expected = {
            "name",
            "outcome",
            "iteration",
            "summary",
            "command",
            "enhanced",
            "command_results",
        }
        data = _mapping_with_fields(value, "verification result", expected)
        return cls(
            name=_string(data["name"], "verification result.name"),
            outcome=_enum(Outcome, data["outcome"], "verification result.outcome"),
            iteration=_integer(data["iteration"], "verification result.iteration"),
            summary=_string(data["summary"], "verification result.summary"),
            command=_optional_string(data["command"], "verification result.command"),
            enhanced=_boolean(data["enhanced"], "verification result.enhanced"),
            command_results=[
                CommandResult.from_dict(item)
                for item in _object_list(data["command_results"], "command_results")
            ],
        )


@dataclass(slots=True)
class InspectionFindings:
    summary: str = ""
    instruction_files: list[str] = field(default_factory=list)
    git_state: str = ""
    relevant_files: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, object]:
        return {
            "summary": self.summary,
            "instruction_files": list(self.instruction_files),
            "git_state": self.git_state,
            "relevant_files": list(self.relevant_files),
        }

    @classmethod
    def from_dict(cls, value: object) -> InspectionFindings:
        expected = {"summary", "instruction_files", "git_state", "relevant_files"}
        data = _mapping_with_fields(value, "inspection findings", expected)
        return cls(
            summary=_string(data["summary"], "inspection findings.summary"),
            instruction_files=_string_list(
                data["instruction_files"], "inspection findings.instruction_files"
            ),
            git_state=_string(data["git_state"], "inspection findings.git_state"),
            relevant_files=_string_list(
                data["relevant_files"], "inspection findings.relevant_files"
            ),
        )


@dataclass(slots=True)
class FailureClassification:
    iteration: int
    kind: FailureKind
    root_cause: str
    repair_plan: list[str] = field(default_factory=list)
    affected_files: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, object]:
        return {
            "iteration": self.iteration,
            "kind": self.kind.value,
            "root_cause": self.root_cause,
            "repair_plan": list(self.repair_plan),
            "affected_files": list(self.affected_files),
        }

    @classmethod
    def from_dict(cls, value: object) -> FailureClassification:
        expected = {"iteration", "kind", "root_cause", "repair_plan", "affected_files"}
        data = _mapping_with_fields(value, "failure classification", expected)
        return cls(
            iteration=_integer(data["iteration"], "failure classification.iteration"),
            kind=_enum(FailureKind, data["kind"], "failure classification.kind"),
            root_cause=_string(data["root_cause"], "failure classification.root_cause"),
            repair_plan=_string_list(data["repair_plan"], "failure classification.repair_plan"),
            affected_files=_string_list(
                data["affected_files"], "failure classification.affected_files"
            ),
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
            phase=_enum(Phase, data["phase"], "failure.phase"),
            code=_string(data["code"], "failure.code"),
            message=_string(data["message"], "failure.message"),
            iteration=_integer(data["iteration"], "failure.iteration"),
        )


@dataclass(slots=True)
class Risk:
    code: str
    severity: RiskSeverity
    message: str

    def to_dict(self) -> dict[str, object]:
        return {"code": self.code, "severity": self.severity.value, "message": self.message}

    @classmethod
    def from_dict(cls, value: object) -> Risk:
        data = _mapping_with_fields(value, "risk", {"code", "severity", "message"})
        return cls(
            code=_string(data["code"], "risk.code"),
            severity=_enum(RiskSeverity, data["severity"], "risk.severity"),
            message=_string(data["message"], "risk.message"),
        )


@dataclass(slots=True)
class ReviewFinding:
    severity: RiskSeverity
    message: str
    path: str | None = None

    def to_dict(self) -> dict[str, object]:
        return {"severity": self.severity.value, "message": self.message, "path": self.path}

    @classmethod
    def from_dict(cls, value: object) -> ReviewFinding:
        data = _mapping_with_fields(value, "review finding", {"severity", "message", "path"})
        return cls(
            severity=_enum(RiskSeverity, data["severity"], "review finding.severity"),
            message=_string(data["message"], "review finding.message"),
            path=_optional_string(data["path"], "review finding.path"),
        )


@dataclass(slots=True)
class ReviewResult:
    outcome: Outcome = Outcome.UNKNOWN
    summary: str = ""
    enhanced: bool = False
    iteration: int = 0
    independent: bool = True
    reviewer_backend: str = ""
    session_id: str | None = None
    findings: list[ReviewFinding] = field(default_factory=list)

    def to_dict(self) -> dict[str, object]:
        return {
            "outcome": self.outcome.value,
            "summary": self.summary,
            "enhanced": self.enhanced,
            "iteration": self.iteration,
            "independent": self.independent,
            "reviewer_backend": self.reviewer_backend,
            "session_id": self.session_id,
            "findings": [item.to_dict() for item in self.findings],
        }

    @classmethod
    def from_dict(cls, value: object) -> ReviewResult:
        expected = {
            "outcome",
            "summary",
            "enhanced",
            "iteration",
            "independent",
            "reviewer_backend",
            "session_id",
            "findings",
        }
        data = _mapping_with_fields(value, "review result", expected)
        return cls(
            outcome=_enum(Outcome, data["outcome"], "review result.outcome"),
            summary=_string(data["summary"], "review result.summary"),
            enhanced=_boolean(data["enhanced"], "review result.enhanced"),
            iteration=_integer(data["iteration"], "review result.iteration"),
            independent=_boolean(data["independent"], "review result.independent"),
            reviewer_backend=_string(data["reviewer_backend"], "review result.reviewer_backend"),
            session_id=_optional_string(data["session_id"], "review result.session_id"),
            findings=[
                ReviewFinding.from_dict(item)
                for item in _object_list(data["findings"], "review result.findings")
            ],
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
        gate_value = data["required_gate"]
        gate = None if gate_value is None else _enum(HumanGate, gate_value, "blocker.required_gate")
        return cls(
            code=_string(data["code"], "blocker.code"),
            message=_string(data["message"], "blocker.message"),
            required_gate=gate,
        )


@dataclass(slots=True)
class TraceEvent:
    sequence: int
    timestamp: str
    phase: Phase
    iteration: int
    kind: str
    message: str

    def to_dict(self) -> dict[str, object]:
        return {
            "sequence": self.sequence,
            "timestamp": self.timestamp,
            "phase": self.phase.value,
            "iteration": self.iteration,
            "kind": self.kind,
            "message": self.message,
        }

    @classmethod
    def from_dict(cls, value: object) -> TraceEvent:
        expected = {"sequence", "timestamp", "phase", "iteration", "kind", "message"}
        data = _mapping_with_fields(value, "trace event", expected)
        return cls(
            sequence=_integer(data["sequence"], "trace event.sequence"),
            timestamp=_string(data["timestamp"], "trace event.timestamp"),
            phase=_enum(Phase, data["phase"], "trace event.phase"),
            iteration=_integer(data["iteration"], "trace event.iteration"),
            kind=_string(data["kind"], "trace event.kind"),
            message=_string(data["message"], "trace event.message"),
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
    workspace_root: str = ""
    protected_source_digest: str = ""
    acceptance_criteria: list[str] = field(default_factory=list)
    scope: list[str] = field(default_factory=list)
    allowed_files: list[str] = field(default_factory=list)
    forbidden_actions: list[str] = field(default_factory=list)
    current_phase: Phase = Phase.INSPECT
    iteration: int = 0
    changed_files: list[str] = field(default_factory=list)
    verification_commands: list[VerificationCommand] = field(default_factory=list)
    verification_results: list[VerificationResult] = field(default_factory=list)
    failures: list[Failure] = field(default_factory=list)
    diagnoses: list[FailureClassification] = field(default_factory=list)
    risks: list[Risk] = field(default_factory=list)
    review_result: ReviewResult = field(default_factory=ReviewResult)
    blockers: list[Blocker] = field(default_factory=list)
    status: RunStatus = RunStatus.ACTIVE
    security_sensitive: bool = False
    verification_profile: VerificationProfile = VerificationProfile.STANDARD
    verification_policy: VerificationPolicy = VerificationPolicy.REPOSITORY_DEFAULTS
    executor_backend: str = "checkpoint"
    agent_session_id: str | None = None
    reviewer_session_ids: list[str] = field(default_factory=list)
    inspection: InspectionFindings = field(default_factory=InspectionFindings)
    implementation_plan: list[str] = field(default_factory=list)
    max_repair_iterations: int = 3
    repeated_failure_limit: int = 2
    no_progress_limit: int = 2
    failure_fingerprints: list[str] = field(default_factory=list)
    no_progress_count: int = 0
    last_diff_digest: str = ""
    agent_timeout_seconds: int = 900
    verification_timeout_seconds: int = 300
    trace: list[TraceEvent] = field(default_factory=list)
    workspace_state: WorkspaceState = WorkspaceState.ACTIVE
    cleanup_at: str | None = None

    def validate(self) -> None:
        if self.schema_version != SCHEMA_VERSION:
            raise StateValidationError(
                f"unsupported schema_version {self.schema_version}; expected {SCHEMA_VERSION}"
            )
        if not isinstance(self.verification_policy, VerificationPolicy):
            raise StateValidationError(
                "verification_policy must be repository-defaults or explicit-only"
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
        if self.workspace_root:
            root = Path(self.workspace_root)
            if not root.is_absolute():
                raise StateValidationError("workspace_root must be an absolute path")
            if workspace_path != root.resolve() / self.run_id:
                raise StateValidationError("workspace path is not owned by the recorded root")
        if not self.base_branch:
            raise StateValidationError("base_branch must not be empty")
        if not _SHA_PATTERN.fullmatch(self.base_sha):
            raise StateValidationError("base_sha must be a 40-64 character hexadecimal git SHA")
        if not self.workspace_branch:
            raise StateValidationError("workspace_branch must not be empty")
        if self.protected_source_digest and not _DIGEST_PATTERN.fullmatch(
            self.protected_source_digest
        ):
            raise StateValidationError("protected_source_digest must be a SHA-256 digest")
        if self.last_diff_digest and not _DIGEST_PATTERN.fullmatch(self.last_diff_digest):
            raise StateValidationError("last_diff_digest must be a SHA-256 digest")
        if self.iteration < 0:
            raise StateValidationError("iteration cannot be negative")
        for limit_name, limit in (
            ("max_repair_iterations", self.max_repair_iterations),
            ("repeated_failure_limit", self.repeated_failure_limit),
            ("no_progress_limit", self.no_progress_limit),
            ("agent_timeout_seconds", self.agent_timeout_seconds),
            ("verification_timeout_seconds", self.verification_timeout_seconds),
        ):
            if limit < 1:
                raise StateValidationError(f"{limit_name} must be positive")
        if self.no_progress_count < 0:
            raise StateValidationError("no_progress_count cannot be negative")
        for pattern in self.allowed_files:
            _validate_relative_path(pattern, "allowed_files", allow_glob=True)
        for path_list_name, values in (
            ("changed_files", self.changed_files),
            ("inspection.instruction_files", self.inspection.instruction_files),
            ("inspection.relevant_files", self.inspection.relevant_files),
        ):
            for value in values:
                _validate_relative_path(value, path_list_name, allow_glob=False)
        for command in self.verification_commands:
            if not command.argv or any(not item or "\x00" in item for item in command.argv):
                raise StateValidationError("verification command argv must contain safe strings")
        for result in self.verification_results:
            if result.iteration < 0:
                raise StateValidationError("verification result iteration cannot be negative")
            if not result.name:
                raise StateValidationError("verification result name must not be empty")
            for command_result in result.command_results:
                if command_result.duration_ms < 0:
                    raise StateValidationError("command result duration cannot be negative")
                if not _DIGEST_PATTERN.fullmatch(command_result.output_digest):
                    raise StateValidationError("command output_digest must be a SHA-256 digest")
                if command_result.outcome is Outcome.PASS and (
                    command_result.return_code != 0 or command_result.timed_out
                ):
                    raise StateValidationError("PASS command evidence requires a zero return code")
            if result.command_results:
                expected_outcome = (
                    Outcome.PASS
                    if all(item.outcome is Outcome.PASS for item in result.command_results)
                    else Outcome.FAIL
                )
                if result.outcome is not expected_outcome:
                    raise StateValidationError(
                        "aggregate verification outcome contradicts command evidence"
                    )
        for failure in self.failures:
            if failure.iteration < 0:
                raise StateValidationError("failure iteration cannot be negative")
        for diagnosis in self.diagnoses:
            if diagnosis.iteration < 0:
                raise StateValidationError("diagnosis iteration cannot be negative")
            for path in diagnosis.affected_files:
                _validate_relative_path(path, "diagnosis.affected_files", allow_glob=False)
        for finding in self.review_result.findings:
            if finding.path is not None:
                _validate_relative_path(finding.path, "review finding.path", allow_glob=False)
        if self.review_result.outcome is Outcome.PASS and any(
            finding.severity in {RiskSeverity.HIGH, RiskSeverity.CRITICAL}
            for finding in self.review_result.findings
        ):
            raise StateValidationError("PASS review cannot contain a high-severity finding")
        for session in [self.agent_session_id, *self.reviewer_session_ids]:
            if session is not None and not _SESSION_PATTERN.fullmatch(session):
                raise StateValidationError("executor session id has an invalid format")
        if self.review_result.session_id is not None and not _SESSION_PATTERN.fullmatch(
            self.review_result.session_id
        ):
            raise StateValidationError("review session id has an invalid format")
        for fingerprint in self.failure_fingerprints:
            if not _DIGEST_PATTERN.fullmatch(fingerprint):
                raise StateValidationError("failure fingerprints must be SHA-256 digests")
        previous_sequence = -1
        for event in self.trace:
            if event.sequence <= previous_sequence or event.iteration < 0:
                raise StateValidationError("trace event sequence and iteration are invalid")
            previous_sequence = event.sequence
        if (
            self.security_sensitive
            and self.verification_profile is not VerificationProfile.ENHANCED
        ):
            raise StateValidationError("security-sensitive runs require ENHANCED verification")
        if self.workspace_state is WorkspaceState.CLEANED and self.cleanup_at is None:
            raise StateValidationError("cleaned workspace requires cleanup_at")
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
        if self.review_result.iteration != self.iteration or not self.review_result.independent:
            return Outcome.UNKNOWN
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
            "workspace_root": self.workspace_root,
            "protected_source_digest": self.protected_source_digest,
            "acceptance_criteria": list(self.acceptance_criteria),
            "scope": list(self.scope),
            "allowed_files": list(self.allowed_files),
            "forbidden_actions": list(self.forbidden_actions),
            "current_phase": self.current_phase.value,
            "iteration": self.iteration,
            "changed_files": list(self.changed_files),
            "verification_commands": [item.to_dict() for item in self.verification_commands],
            "verification_results": [item.to_dict() for item in self.verification_results],
            "failures": [item.to_dict() for item in self.failures],
            "diagnoses": [item.to_dict() for item in self.diagnoses],
            "risks": [item.to_dict() for item in self.risks],
            "review_result": self.review_result.to_dict(),
            "blockers": [item.to_dict() for item in self.blockers],
            "status": self.status.value,
            "security_sensitive": self.security_sensitive,
            "verification_profile": self.verification_profile.value,
            "verification_policy": self.verification_policy.value,
            "executor_backend": self.executor_backend,
            "agent_session_id": self.agent_session_id,
            "reviewer_session_ids": list(self.reviewer_session_ids),
            "inspection": self.inspection.to_dict(),
            "implementation_plan": list(self.implementation_plan),
            "max_repair_iterations": self.max_repair_iterations,
            "repeated_failure_limit": self.repeated_failure_limit,
            "no_progress_limit": self.no_progress_limit,
            "failure_fingerprints": list(self.failure_fingerprints),
            "no_progress_count": self.no_progress_count,
            "last_diff_digest": self.last_diff_digest,
            "agent_timeout_seconds": self.agent_timeout_seconds,
            "verification_timeout_seconds": self.verification_timeout_seconds,
            "trace": [item.to_dict() for item in self.trace],
            "workspace_state": self.workspace_state.value,
            "cleanup_at": self.cleanup_at,
        }

    @classmethod
    def from_dict(cls, value: object) -> DevelopmentRun:
        data = _upgrade_state(_mapping(value, "development run"))
        expected = set(cls._field_names())
        _require_exact_fields(data, "development run", expected)
        run = cls(
            schema_version=_integer(data["schema_version"], "schema_version"),
            run_id=_string(data["run_id"], "run_id"),
            objective=_string(data["objective"], "objective"),
            repository=_string(data["repository"], "repository"),
            base_branch=_string(data["base_branch"], "base_branch"),
            base_sha=_string(data["base_sha"], "base_sha"),
            workspace_path=_string(data["workspace_path"], "workspace_path"),
            workspace_branch=_string(data["workspace_branch"], "workspace_branch"),
            workspace_root=_string(data["workspace_root"], "workspace_root"),
            protected_source_digest=_string(
                data["protected_source_digest"], "protected_source_digest"
            ),
            acceptance_criteria=_string_list(data["acceptance_criteria"], "acceptance_criteria"),
            scope=_string_list(data["scope"], "scope"),
            allowed_files=_string_list(data["allowed_files"], "allowed_files"),
            forbidden_actions=_string_list(data["forbidden_actions"], "forbidden_actions"),
            current_phase=_enum(Phase, data["current_phase"], "current_phase"),
            iteration=_integer(data["iteration"], "iteration"),
            changed_files=_string_list(data["changed_files"], "changed_files"),
            verification_commands=[
                VerificationCommand.from_dict(item)
                for item in _object_list(data["verification_commands"], "verification_commands")
            ],
            verification_results=[
                VerificationResult.from_dict(item)
                for item in _object_list(data["verification_results"], "verification_results")
            ],
            failures=[
                Failure.from_dict(item) for item in _object_list(data["failures"], "failures")
            ],
            diagnoses=[
                FailureClassification.from_dict(item)
                for item in _object_list(data["diagnoses"], "diagnoses")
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
            verification_policy=_enum(
                VerificationPolicy, data["verification_policy"], "verification_policy"
            ),
            executor_backend=_string(data["executor_backend"], "executor_backend"),
            agent_session_id=_optional_string(data["agent_session_id"], "agent_session_id"),
            reviewer_session_ids=_string_list(data["reviewer_session_ids"], "reviewer_session_ids"),
            inspection=InspectionFindings.from_dict(data["inspection"]),
            implementation_plan=_string_list(data["implementation_plan"], "implementation_plan"),
            max_repair_iterations=_integer(data["max_repair_iterations"], "max_repair_iterations"),
            repeated_failure_limit=_integer(
                data["repeated_failure_limit"], "repeated_failure_limit"
            ),
            no_progress_limit=_integer(data["no_progress_limit"], "no_progress_limit"),
            failure_fingerprints=_string_list(data["failure_fingerprints"], "failure_fingerprints"),
            no_progress_count=_integer(data["no_progress_count"], "no_progress_count"),
            last_diff_digest=_string(data["last_diff_digest"], "last_diff_digest"),
            agent_timeout_seconds=_integer(data["agent_timeout_seconds"], "agent_timeout_seconds"),
            verification_timeout_seconds=_integer(
                data["verification_timeout_seconds"], "verification_timeout_seconds"
            ),
            trace=[TraceEvent.from_dict(item) for item in _object_list(data["trace"], "trace")],
            workspace_state=_enum(WorkspaceState, data["workspace_state"], "workspace_state"),
            cleanup_at=_optional_string(data["cleanup_at"], "cleanup_at"),
        )
        run.validate()
        return run

    @staticmethod
    def _field_names() -> tuple[str, ...]:
        return (
            "schema_version",
            "run_id",
            "objective",
            "repository",
            "base_branch",
            "base_sha",
            "workspace_path",
            "workspace_branch",
            "workspace_root",
            "protected_source_digest",
            "acceptance_criteria",
            "scope",
            "allowed_files",
            "forbidden_actions",
            "current_phase",
            "iteration",
            "changed_files",
            "verification_commands",
            "verification_results",
            "failures",
            "diagnoses",
            "risks",
            "review_result",
            "blockers",
            "status",
            "security_sensitive",
            "verification_profile",
            "verification_policy",
            "executor_backend",
            "agent_session_id",
            "reviewer_session_ids",
            "inspection",
            "implementation_plan",
            "max_repair_iterations",
            "repeated_failure_limit",
            "no_progress_limit",
            "failure_fingerprints",
            "no_progress_count",
            "last_diff_digest",
            "agent_timeout_seconds",
            "verification_timeout_seconds",
            "trace",
            "workspace_state",
            "cleanup_at",
        )


def validate_run_id(run_id: str) -> None:
    if not _RUN_ID_PATTERN.fullmatch(run_id):
        raise StateValidationError(
            "run_id must be 1-128 letters, digits, underscores, or hyphens "
            "and must start with a letter or digit"
        )


def _upgrade_state(raw: Mapping[str, object]) -> Mapping[str, object]:
    version = _integer(raw.get("schema_version"), "schema_version")
    if version == SCHEMA_VERSION:
        return raw
    if version == 1:
        return _upgrade_v2_to_v3(_upgrade_v1_to_v2(raw))
    if version == 2:
        return _upgrade_v2_to_v3(raw)
    raise StateValidationError(f"unsupported schema_version {version}; expected {SCHEMA_VERSION}")


def _upgrade_v1_to_v2(raw: Mapping[str, object]) -> Mapping[str, object]:
    v1_fields = {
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
    _require_exact_fields(raw, "schema version 1 development run", v1_fields)
    upgraded = dict(raw)
    upgraded["schema_version"] = 2
    upgraded["workspace_root"] = str(Path(_string(raw["workspace_path"], "workspace_path")).parent)
    upgraded["protected_source_digest"] = ""
    upgraded["verification_commands"] = []
    upgraded["diagnoses"] = []
    upgraded["executor_backend"] = "checkpoint"
    upgraded["agent_session_id"] = None
    upgraded["reviewer_session_ids"] = []
    upgraded["inspection"] = InspectionFindings().to_dict()
    upgraded["implementation_plan"] = []
    upgraded["max_repair_iterations"] = 3
    upgraded["repeated_failure_limit"] = 2
    upgraded["no_progress_limit"] = 2
    upgraded["failure_fingerprints"] = []
    upgraded["no_progress_count"] = 0
    upgraded["last_diff_digest"] = ""
    upgraded["agent_timeout_seconds"] = 900
    upgraded["verification_timeout_seconds"] = 300
    upgraded["trace"] = []
    upgraded["workspace_state"] = WorkspaceState.ACTIVE.value
    upgraded["cleanup_at"] = None
    old_results = _object_list(raw["verification_results"], "verification_results")
    upgraded["verification_results"] = [
        {**dict(_mapping(item, "verification result")), "command_results": []}
        for item in old_results
    ]
    old_review = dict(_mapping(raw["review_result"], "review result"))
    old_review.update(
        {
            "iteration": _integer(raw["iteration"], "iteration"),
            "independent": True,
            "reviewer_backend": "checkpoint",
            "session_id": None,
            "findings": [],
        }
    )
    upgraded["review_result"] = old_review
    return upgraded


def _upgrade_v2_to_v3(raw: Mapping[str, object]) -> Mapping[str, object]:
    v2_fields = {
        "schema_version",
        "run_id",
        "objective",
        "repository",
        "base_branch",
        "base_sha",
        "workspace_path",
        "workspace_branch",
        "workspace_root",
        "protected_source_digest",
        "acceptance_criteria",
        "scope",
        "allowed_files",
        "forbidden_actions",
        "current_phase",
        "iteration",
        "changed_files",
        "verification_commands",
        "verification_results",
        "failures",
        "diagnoses",
        "risks",
        "review_result",
        "blockers",
        "status",
        "security_sensitive",
        "verification_profile",
        "executor_backend",
        "agent_session_id",
        "reviewer_session_ids",
        "inspection",
        "implementation_plan",
        "max_repair_iterations",
        "repeated_failure_limit",
        "no_progress_limit",
        "failure_fingerprints",
        "no_progress_count",
        "last_diff_digest",
        "agent_timeout_seconds",
        "verification_timeout_seconds",
        "trace",
        "workspace_state",
        "cleanup_at",
    }
    _require_exact_fields(raw, "schema version 2 development run", v2_fields)
    upgraded = dict(raw)
    upgraded["schema_version"] = SCHEMA_VERSION
    upgraded["verification_policy"] = VerificationPolicy.REPOSITORY_DEFAULTS.value
    return upgraded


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


def _require_exact_fields(data: Mapping[str, object], field_name: str, expected: set[str]) -> None:
    missing = expected.difference(data)
    extra = set(data).difference(expected)
    if missing or extra:
        details = []
        if missing:
            details.append(f"missing fields: {', '.join(sorted(missing))}")
        if extra:
            details.append(f"unknown fields: {', '.join(sorted(extra))}")
        raise StateValidationError(f"invalid {field_name} schema (" + "; ".join(details) + ")")


def _mapping_with_fields(
    value: object, field_name: str, expected: set[str]
) -> Mapping[str, object]:
    data = _mapping(value, field_name)
    _require_exact_fields(data, field_name, expected)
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


def _optional_integer(value: object, field_name: str) -> int | None:
    if value is None:
        return None
    return _integer(value, field_name)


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
