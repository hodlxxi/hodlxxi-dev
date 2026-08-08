from __future__ import annotations

from collections.abc import Callable

import pytest

from hodl_dev.models import DevelopmentRun, HumanGate, Phase, RunStatus, VerificationProfile
from hodl_dev.policy import Action, PolicyEffect, PolicyEngine


@pytest.fixture
def policy() -> PolicyEngine:
    return PolicyEngine()


@pytest.mark.parametrize(
    ("action", "gate"),
    [
        (Action.PRODUCTION_DEPLOY, HumanGate.DEPLOY_APPROVAL),
        (Action.STAGING_DEPLOY, HumanGate.DEPLOY_APPROVAL),
        (Action.PRODUCTION_DB_MIGRATION, HumanGate.DATABASE_MIGRATION_APPROVAL),
        (Action.STAGING_DB_MIGRATION, HumanGate.DATABASE_MIGRATION_APPROVAL),
        (Action.BITCOIN_SPEND, HumanGate.VALUE_TRANSFER_APPROVAL),
        (Action.LIGHTNING_PAYMENT, HumanGate.VALUE_TRANSFER_APPROVAL),
        (Action.PRIVATE_KEY_ACCESS, HumanGate.KEY_ACCESS_APPROVAL),
        (Action.DESTRUCTIVE_REAL_DB_OPERATION, HumanGate.DATABASE_MIGRATION_APPROVAL),
        (Action.CUSTODY_AFFECTING_OPERATION, HumanGate.VALUE_TRANSFER_APPROVAL),
        (Action.OPERATOR_IDENTITY_MUTATION, HumanGate.AUTHORITY_MUTATION_APPROVAL),
        (Action.RELEASE_AUTHORITY_MUTATION, HumanGate.AUTHORITY_MUTATION_APPROVAL),
    ],
)
def test_dangerous_actions_are_denied_pending_human_gate(
    policy: PolicyEngine, action: Action, gate: HumanGate
) -> None:
    decision = policy.evaluate(action)

    assert decision.effect is PolicyEffect.REQUIRE_HUMAN_APPROVAL
    assert not decision.allowed
    assert decision.required_gate is gate


@pytest.mark.parametrize(
    "action",
    [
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
    ],
)
def test_safe_isolated_development_actions_are_allowed(
    policy: PolicyEngine, action: Action
) -> None:
    assert policy.evaluate(action).allowed


def test_unknown_action_is_blocked(policy: PolicyEngine) -> None:
    decision = policy.evaluate("unclassified_external_mutation")

    assert decision.effect is PolicyEffect.BLOCK
    assert not decision.allowed


@pytest.mark.parametrize(
    "action",
    [Action.LOCAL_COMMIT, Action.GIT_PUSH, Action.PR_PREPARATION, Action.PR_CREATION],
)
def test_v2_authority_actions_remain_blocked(policy: PolicyEngine, action: Action) -> None:
    decision = policy.evaluate(action)

    assert decision.effect is PolicyEffect.BLOCK
    assert decision.code.startswith("V2_ACTION_NOT_AVAILABLE:")


def test_mandatory_human_gate_blocks_run(
    run_factory: Callable[[], DevelopmentRun], policy: PolicyEngine
) -> None:
    run = run_factory()

    policy.enforce(run, Action.MERGE)

    assert run.current_phase is Phase.BLOCKED
    assert run.status is RunStatus.BLOCKED
    assert run.blockers[-1].required_gate is HumanGate.MERGE_APPROVAL


def test_scope_expansion_blocks_run(
    run_factory: Callable[[], DevelopmentRun], policy: PolicyEngine
) -> None:
    run = run_factory()
    run.allowed_files = ["src/profile/**", "tests/profile/**"]

    decision = policy.enforce_scope(run, ["src/profile/model.py", "infra/production.tf"])

    assert decision.code == "SCOPE_EXPANSION_REQUIRES_OPERATOR_APPROVAL"
    assert run.status is RunStatus.BLOCKED
    assert run.blockers[-1].required_gate is HumanGate.SCOPE_EXPANSION_APPROVAL


def test_files_inside_approved_scope_are_allowed(
    run_factory: Callable[[], DevelopmentRun], policy: PolicyEngine
) -> None:
    run = run_factory()
    run.allowed_files = ["src/profile/**", "tests/profile/**"]

    assert policy.evaluate_scope(run, ["src/profile/model.py"]).allowed
    assert run.status is RunStatus.ACTIVE


def test_security_sensitive_development_is_allowed_with_enhanced_requirements(
    run_factory: Callable[[], DevelopmentRun], policy: PolicyEngine
) -> None:
    run = run_factory()

    decision = policy.enforce(run, Action.SECURITY_SENSITIVE_DEVELOPMENT)

    assert decision.allowed
    assert run.security_sensitive
    assert run.verification_profile is VerificationProfile.ENHANCED
    assert any(risk.code == "SECURITY_SENSITIVE_CHANGE" for risk in run.risks)
