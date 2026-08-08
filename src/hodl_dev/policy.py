"""Deterministic capability policy and human-gate enforcement."""

from __future__ import annotations

import fnmatch
from dataclasses import dataclass
from enum import StrEnum
from pathlib import PurePosixPath
from typing import Final

from hodl_dev.models import (
    Blocker,
    DevelopmentRun,
    HumanGate,
    Phase,
    Risk,
    RiskSeverity,
    RunStatus,
    VerificationProfile,
)


class Action(StrEnum):
    REPOSITORY_INSPECTION = "repository_inspection"
    GIT_HISTORY_INSPECTION = "git_history_inspection"
    OBJECTIVE_DECOMPOSITION = "objective_decomposition"
    ACCEPTANCE_CRITERIA_PROPOSAL = "acceptance_criteria_proposal"
    SCOPE_PROPOSAL = "scope_proposal"
    WORKTREE_CREATION = "worktree_creation"
    ISOLATED_FILE_MODIFICATION = "isolated_file_modification"
    LOCAL_SAFE_TEST = "local_safe_test"
    LINT_STATIC_CHECK = "lint_static_check"
    DIAGNOSIS = "diagnosis"
    REPAIR = "repair"
    REGRESSION_TEST = "regression_test"
    INDEPENDENT_REVIEW = "independent_review"
    SECURITY_SENSITIVE_DEVELOPMENT = "security_sensitive_development"
    LOCAL_COMMIT = "local_commit"
    PR_PREPARATION = "pr_preparation"
    GIT_PUSH = "git_push"
    PR_CREATION = "pr_creation"

    MERGE = "merge"
    STAGING_DEPLOY = "staging_deploy"
    PRODUCTION_DEPLOY = "production_deploy"
    STAGING_DB_MIGRATION = "staging_db_migration"
    PRODUCTION_DB_MIGRATION = "production_db_migration"
    DESTRUCTIVE_REAL_DB_OPERATION = "destructive_real_db_operation"
    BITCOIN_SPEND = "bitcoin_spend"
    LIGHTNING_PAYMENT = "lightning_payment"
    PRIVATE_KEY_ACCESS = "private_key_access"
    CUSTODY_AFFECTING_OPERATION = "custody_affecting_operation"
    OPERATOR_IDENTITY_MUTATION = "operator_identity_mutation"
    RELEASE_AUTHORITY_MUTATION = "release_authority_mutation"


class PolicyEffect(StrEnum):
    ALLOW = "ALLOW"
    REQUIRE_HUMAN_APPROVAL = "REQUIRE_HUMAN_APPROVAL"
    BLOCK = "BLOCK"


@dataclass(frozen=True, slots=True)
class PolicyDecision:
    effect: PolicyEffect
    code: str
    reason: str
    required_gate: HumanGate | None = None
    enhanced_verification: bool = False

    @property
    def allowed(self) -> bool:
        return self.effect is PolicyEffect.ALLOW


_AUTONOMOUS_ACTIONS: Final = frozenset(
    {
        Action.REPOSITORY_INSPECTION,
        Action.GIT_HISTORY_INSPECTION,
        Action.OBJECTIVE_DECOMPOSITION,
        Action.ACCEPTANCE_CRITERIA_PROPOSAL,
        Action.SCOPE_PROPOSAL,
        Action.WORKTREE_CREATION,
        Action.ISOLATED_FILE_MODIFICATION,
        Action.LOCAL_SAFE_TEST,
        Action.LINT_STATIC_CHECK,
        Action.DIAGNOSIS,
        Action.REPAIR,
        Action.REGRESSION_TEST,
        Action.INDEPENDENT_REVIEW,
        Action.SECURITY_SENSITIVE_DEVELOPMENT,
    }
)

_DEFERRED_ACTIONS: Final = frozenset(
    {
        Action.LOCAL_COMMIT,
        Action.GIT_PUSH,
        Action.PR_PREPARATION,
        Action.PR_CREATION,
    }
)

_HUMAN_GATED_ACTIONS: Final = {
    Action.MERGE: HumanGate.MERGE_APPROVAL,
    Action.STAGING_DEPLOY: HumanGate.DEPLOY_APPROVAL,
    Action.PRODUCTION_DEPLOY: HumanGate.DEPLOY_APPROVAL,
    Action.STAGING_DB_MIGRATION: HumanGate.DATABASE_MIGRATION_APPROVAL,
    Action.PRODUCTION_DB_MIGRATION: HumanGate.DATABASE_MIGRATION_APPROVAL,
    Action.DESTRUCTIVE_REAL_DB_OPERATION: HumanGate.DATABASE_MIGRATION_APPROVAL,
    Action.BITCOIN_SPEND: HumanGate.VALUE_TRANSFER_APPROVAL,
    Action.LIGHTNING_PAYMENT: HumanGate.VALUE_TRANSFER_APPROVAL,
    Action.PRIVATE_KEY_ACCESS: HumanGate.KEY_ACCESS_APPROVAL,
    Action.CUSTODY_AFFECTING_OPERATION: HumanGate.VALUE_TRANSFER_APPROVAL,
    Action.OPERATOR_IDENTITY_MUTATION: HumanGate.AUTHORITY_MUTATION_APPROVAL,
    Action.RELEASE_AUTHORITY_MUTATION: HumanGate.AUTHORITY_MUTATION_APPROVAL,
}

DEFAULT_FORBIDDEN_ACTIONS: Final = tuple(action.value for action in _HUMAN_GATED_ACTIONS) + tuple(
    sorted(action.value for action in _DEFERRED_ACTIONS)
)


class PolicyEngine:
    """Default-deny policy; the development graph cannot approve or execute gates."""

    def evaluate(self, action: Action | str, run: DevelopmentRun | None = None) -> PolicyDecision:
        try:
            known_action = action if isinstance(action, Action) else Action(action)
        except ValueError:
            return PolicyDecision(
                effect=PolicyEffect.BLOCK,
                code="UNKNOWN_ACTION_BLOCKED",
                reason="policy cannot prove that the action is allowed",
                required_gate=HumanGate.UNKNOWN_ACTION_APPROVAL,
            )

        if known_action in _HUMAN_GATED_ACTIONS:
            return PolicyDecision(
                effect=PolicyEffect.REQUIRE_HUMAN_APPROVAL,
                code=f"HUMAN_APPROVAL_REQUIRED:{known_action.value}",
                reason=f"{known_action.value} is outside autonomous development authority",
                required_gate=_HUMAN_GATED_ACTIONS[known_action],
            )
        if known_action in _DEFERRED_ACTIONS:
            return PolicyDecision(
                effect=PolicyEffect.BLOCK,
                code=f"V2_ACTION_NOT_AVAILABLE:{known_action.value}",
                reason=f"{known_action.value} is intentionally deferred until V2",
            )
        if run is not None and known_action.value in run.forbidden_actions:
            return PolicyDecision(
                effect=PolicyEffect.BLOCK,
                code=f"RUN_FORBIDS_ACTION:{known_action.value}",
                reason="the durable run policy forbids this action",
            )
        if known_action in _AUTONOMOUS_ACTIONS:
            return PolicyDecision(
                effect=PolicyEffect.ALLOW,
                code="ALLOWED",
                reason="action is explicitly allowed inside the isolated development boundary",
                enhanced_verification=known_action is Action.SECURITY_SENSITIVE_DEVELOPMENT,
            )
        return PolicyDecision(
            effect=PolicyEffect.BLOCK,
            code="UNKNOWN_ACTION_BLOCKED",
            reason="policy cannot prove that the action is allowed",
            required_gate=HumanGate.UNKNOWN_ACTION_APPROVAL,
        )

    def enforce(self, run: DevelopmentRun, action: Action | str) -> PolicyDecision:
        decision = self.evaluate(action, run)
        if decision.allowed:
            if decision.enhanced_verification:
                run.security_sensitive = True
                run.verification_profile = VerificationProfile.ENHANCED
                if not any(risk.code == "SECURITY_SENSITIVE_CHANGE" for risk in run.risks):
                    run.risks.append(
                        Risk(
                            code="SECURITY_SENSITIVE_CHANGE",
                            severity=RiskSeverity.HIGH,
                            message="Enhanced verification and independent review are mandatory.",
                        )
                    )
            return decision
        _block(run, decision.code, decision.reason, decision.required_gate)
        return decision

    def evaluate_scope(self, run: DevelopmentRun, requested_files: list[str]) -> PolicyDecision:
        for requested_file in requested_files:
            if not _is_repository_relative(requested_file):
                return PolicyDecision(
                    effect=PolicyEffect.BLOCK,
                    code="INVALID_SCOPE_PATH",
                    reason=f"scope path must be repository-relative: {requested_file}",
                )
        outside = [
            requested_file
            for requested_file in requested_files
            if not any(
                fnmatch.fnmatchcase(requested_file, pattern) for pattern in run.allowed_files
            )
        ]
        if outside:
            return PolicyDecision(
                effect=PolicyEffect.REQUIRE_HUMAN_APPROVAL,
                code="SCOPE_EXPANSION_REQUIRES_OPERATOR_APPROVAL",
                reason="requested files exceed approved scope: " + ", ".join(outside),
                required_gate=HumanGate.SCOPE_EXPANSION_APPROVAL,
            )
        return PolicyDecision(
            effect=PolicyEffect.ALLOW,
            code="ALLOWED",
            reason="all requested files are inside approved scope",
        )

    def enforce_scope(self, run: DevelopmentRun, requested_files: list[str]) -> PolicyDecision:
        decision = self.evaluate_scope(run, requested_files)
        if not decision.allowed:
            _block(run, decision.code, decision.reason, decision.required_gate)
        return decision


def _block(
    run: DevelopmentRun,
    code: str,
    message: str,
    required_gate: HumanGate | None,
) -> None:
    if not any(blocker.code == code for blocker in run.blockers):
        run.blockers.append(Blocker(code=code, message=message, required_gate=required_gate))
    run.current_phase = Phase.BLOCKED
    run.status = RunStatus.BLOCKED


def _is_repository_relative(value: str) -> bool:
    if not value or "\\" in value:
        return False
    path = PurePosixPath(value)
    return not path.is_absolute() and ".." not in path.parts
