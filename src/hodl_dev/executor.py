"""V0 deterministic checkpoint adapter; it performs no model or shell execution."""

from __future__ import annotations

from dataclasses import dataclass

from hodl_dev.errors import RoutingError
from hodl_dev.models import DevelopmentRun, Outcome, Phase, ReviewResult, VerificationResult


@dataclass(frozen=True, slots=True)
class CheckpointEvidence:
    outcome: Outcome
    summary: str = ""
    name: str = "operator-checkpoint"
    command: str | None = None
    enhanced: bool = False


class DeterministicCheckpointAdapter:
    """Records explicit structured evidence and never manufactures PASS."""

    def apply(self, run: DevelopmentRun, evidence: CheckpointEvidence | None) -> None:
        if evidence is None:
            return
        if run.current_phase is Phase.VERIFY:
            run.verification_results.append(
                VerificationResult(
                    name=evidence.name,
                    outcome=evidence.outcome,
                    iteration=run.iteration,
                    summary=evidence.summary,
                    command=evidence.command,
                    enhanced=evidence.enhanced,
                )
            )
            return
        if run.current_phase is Phase.REVIEW:
            run.review_result = ReviewResult(
                outcome=evidence.outcome,
                summary=evidence.summary,
                enhanced=evidence.enhanced,
            )
            return
        raise RoutingError(
            f"structured outcome evidence is not accepted during {run.current_phase.value}"
        )
