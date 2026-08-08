from __future__ import annotations

from collections.abc import Callable

import pytest

from hodl_dev.models import (
    DevelopmentRun,
    Outcome,
    Phase,
    ReviewResult,
    RunStatus,
    VerificationProfile,
    VerificationResult,
)
from hodl_dev.routing import Router


@pytest.fixture
def router() -> Router:
    return Router()


def test_new_objective_starts_at_inspect(
    run_factory: Callable[[], DevelopmentRun],
) -> None:
    run = run_factory()

    assert run.current_phase is Phase.INSPECT
    assert run.status is RunStatus.ACTIVE


def test_objective_pipeline_transitions_are_deterministic(
    run_factory: Callable[[], DevelopmentRun], router: Router
) -> None:
    run = run_factory()

    assert router.advance(run).to_phase is Phase.SCOPE
    assert router.advance(run).to_phase is Phase.PLAN
    assert router.advance(run).to_phase is Phase.IMPLEMENT
    assert router.advance(run).to_phase is Phase.VERIFY


def test_verify_failure_routes_to_diagnose(
    run_factory: Callable[[], DevelopmentRun], router: Router
) -> None:
    run = run_factory()
    run.current_phase = Phase.VERIFY
    _verification(run, Outcome.FAIL)

    transition = router.advance(run)

    assert transition.to_phase is Phase.DIAGNOSE
    assert run.failures[-1].phase is Phase.VERIFY


def test_diagnose_routes_to_repair(
    run_factory: Callable[[], DevelopmentRun], router: Router
) -> None:
    run = run_factory()
    run.current_phase = Phase.DIAGNOSE

    assert router.advance(run).to_phase is Phase.REPAIR


def test_repair_routes_to_verify_and_increments_iteration(
    run_factory: Callable[[], DevelopmentRun], router: Router
) -> None:
    run = run_factory()
    run.current_phase = Phase.REPAIR

    assert router.advance(run).to_phase is Phase.VERIFY
    assert run.iteration == 1


def test_verify_pass_routes_to_review(
    run_factory: Callable[[], DevelopmentRun], router: Router
) -> None:
    run = run_factory()
    run.current_phase = Phase.VERIFY
    _verification(run, Outcome.PASS)

    assert router.advance(run).to_phase is Phase.REVIEW


def test_review_failure_routes_to_repair(
    run_factory: Callable[[], DevelopmentRun], router: Router
) -> None:
    run = _reviewable_run(run_factory)
    run.review_result = ReviewResult(outcome=Outcome.FAIL, summary="A defect remains")

    assert router.advance(run).to_phase is Phase.REPAIR


def test_review_pass_routes_to_ready_for_pr(
    run_factory: Callable[[], DevelopmentRun], router: Router
) -> None:
    run = _reviewable_run(run_factory)
    run.review_result = ReviewResult(outcome=Outcome.PASS)

    assert router.advance(run).to_phase is Phase.READY_FOR_PR
    assert run.status is RunStatus.READY_FOR_PR


@pytest.mark.parametrize("phase", [Phase.VERIFY, Phase.REVIEW])
def test_unknown_cannot_advance_to_ready_for_pr(
    run_factory: Callable[[], DevelopmentRun], router: Router, phase: Phase
) -> None:
    run = run_factory()
    run.current_phase = phase
    if phase is Phase.REVIEW:
        _verification(run, Outcome.PASS)

    transition = router.advance(run)

    assert transition.to_phase is phase
    assert run.status is RunStatus.ACTIVE


def test_review_pass_without_verified_pass_cannot_be_ready(
    run_factory: Callable[[], DevelopmentRun], router: Router
) -> None:
    run = run_factory()
    run.current_phase = Phase.REVIEW
    run.review_result = ReviewResult(outcome=Outcome.PASS)

    assert router.advance(run).to_phase is Phase.REVIEW
    assert run.status is RunStatus.ACTIVE


def test_repair_requires_fresh_verification_for_new_iteration(
    run_factory: Callable[[], DevelopmentRun], router: Router
) -> None:
    run = run_factory()
    run.current_phase = Phase.REPAIR
    _verification(run, Outcome.PASS)

    router.advance(run)

    assert run.iteration == 1
    assert router.advance(run).to_phase is Phase.VERIFY


def test_security_sensitive_run_requires_enhanced_evidence(
    run_factory: Callable[[], DevelopmentRun], router: Router
) -> None:
    run = run_factory()
    run.current_phase = Phase.VERIFY
    run.security_sensitive = True
    run.verification_profile = VerificationProfile.ENHANCED
    _verification(run, Outcome.PASS, enhanced=False)

    assert router.advance(run).to_phase is Phase.VERIFY

    _verification(run, Outcome.PASS, enhanced=True)
    assert router.advance(run).to_phase is Phase.REVIEW
    run.review_result = ReviewResult(outcome=Outcome.PASS, enhanced=False)
    assert router.advance(run).to_phase is Phase.REVIEW
    run.review_result = ReviewResult(outcome=Outcome.PASS, enhanced=True)
    assert router.advance(run).to_phase is Phase.READY_FOR_PR


def test_security_sensitive_failure_routes_without_enhanced_mark(
    run_factory: Callable[[], DevelopmentRun], router: Router
) -> None:
    run = run_factory()
    run.current_phase = Phase.VERIFY
    run.security_sensitive = True
    run.verification_profile = VerificationProfile.ENHANCED
    _verification(run, Outcome.FAIL, enhanced=False)

    assert router.advance(run).to_phase is Phase.DIAGNOSE


def test_review_failure_routes_even_if_verification_evidence_is_missing(
    run_factory: Callable[[], DevelopmentRun], router: Router
) -> None:
    run = run_factory()
    run.current_phase = Phase.REVIEW
    run.review_result = ReviewResult(outcome=Outcome.FAIL)

    assert router.advance(run).to_phase is Phase.REPAIR


def _verification(run: DevelopmentRun, outcome: Outcome, *, enhanced: bool = False) -> None:
    run.verification_results.append(
        VerificationResult(
            name="test suite",
            outcome=outcome,
            iteration=run.iteration,
            enhanced=enhanced,
        )
    )


def _reviewable_run(run_factory: Callable[[], DevelopmentRun]) -> DevelopmentRun:
    run = run_factory()
    run.current_phase = Phase.REVIEW
    _verification(run, Outcome.PASS)
    return run
