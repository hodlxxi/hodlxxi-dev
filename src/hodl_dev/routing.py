"""Purely deterministic development-run routing."""

from __future__ import annotations

from dataclasses import dataclass

from hodl_dev.models import (
    DevelopmentRun,
    Failure,
    Outcome,
    Phase,
    ReviewResult,
    RunStatus,
)


@dataclass(frozen=True, slots=True)
class Transition:
    from_phase: Phase
    to_phase: Phase
    reason: str


class Router:
    """Advances exactly one graph edge and never interprets free-form text."""

    def advance(self, run: DevelopmentRun) -> Transition:
        before = run.current_phase

        if run.blockers and run.status is not RunStatus.BLOCKED:
            run.current_phase = Phase.BLOCKED
            run.status = RunStatus.BLOCKED
            return Transition(before, Phase.BLOCKED, "durable blocker present")
        if run.status is RunStatus.BLOCKED or before is Phase.BLOCKED:
            return Transition(before, Phase.BLOCKED, "run is blocked")
        if run.status is RunStatus.READY_FOR_PR or before is Phase.READY_FOR_PR:
            return Transition(before, Phase.READY_FOR_PR, "terminal state")

        if before is Phase.INSPECT:
            return self._move(run, Phase.SCOPE, "inspection checkpoint complete")
        if before is Phase.SCOPE:
            return self._move(run, Phase.PLAN, "scope checkpoint complete")
        if before is Phase.PLAN:
            return self._move(run, Phase.IMPLEMENT, "plan checkpoint complete")
        if before is Phase.IMPLEMENT:
            return self._move(run, Phase.VERIFY, "implementation checkpoint complete")
        if before is Phase.VERIFY:
            return self._route_verification(run)
        if before is Phase.DIAGNOSE:
            return self._move(run, Phase.REPAIR, "diagnosis routes to repair")
        if before is Phase.REPAIR:
            run.iteration += 1
            run.review_result = ReviewResult()
            return self._move(run, Phase.VERIFY, "repair routes back to verification")
        if before is Phase.REVIEW:
            return self._route_review(run)
        raise AssertionError(f"unhandled phase: {before}")

    def _route_verification(self, run: DevelopmentRun) -> Transition:
        outcome = run.effective_verification_outcome()
        if outcome is Outcome.PASS:
            run.review_result = ReviewResult()
            return self._move(run, Phase.REVIEW, "verification passed")
        if outcome is Outcome.FAIL:
            code = f"VERIFY_FAILED_ITERATION_{run.iteration}"
            if not any(failure.code == code for failure in run.failures):
                result = run.current_verification_result()
                message = result.summary if result and result.summary else "verification failed"
                run.failures.append(
                    Failure(
                        phase=Phase.VERIFY,
                        code=code,
                        message=message,
                        iteration=run.iteration,
                    )
                )
            return self._move(run, Phase.DIAGNOSE, "verification failed")
        return Transition(Phase.VERIFY, Phase.VERIFY, "verification evidence is UNKNOWN")

    def _route_review(self, run: DevelopmentRun) -> Transition:
        outcome = run.effective_review_outcome()
        if outcome is Outcome.FAIL:
            code = f"REVIEW_FAILED_ITERATION_{run.iteration}"
            if not any(failure.code == code for failure in run.failures):
                run.failures.append(
                    Failure(
                        phase=Phase.REVIEW,
                        code=code,
                        message=run.review_result.summary or "review failed",
                        iteration=run.iteration,
                    )
                )
            return self._move(run, Phase.REPAIR, "review failed")
        if outcome is Outcome.PASS:
            if run.effective_verification_outcome() is not Outcome.PASS:
                return Transition(Phase.REVIEW, Phase.REVIEW, "verified PASS evidence is required")
            run.current_phase = Phase.READY_FOR_PR
            run.status = RunStatus.READY_FOR_PR
            return Transition(Phase.REVIEW, Phase.READY_FOR_PR, "review passed")
        return Transition(Phase.REVIEW, Phase.REVIEW, "review evidence is UNKNOWN")

    @staticmethod
    def _move(run: DevelopmentRun, target: Phase, reason: str) -> Transition:
        source = run.current_phase
        run.current_phase = target
        return Transition(source, target, reason)
