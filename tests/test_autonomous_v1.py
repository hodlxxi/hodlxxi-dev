from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from hodl_dev.errors import WorkspaceError
from hodl_dev.executor import DeterministicMockExecutor, MockStep
from hodl_dev.models import (
    CommandCategory,
    InspectionFindings,
    Outcome,
    Phase,
    RunStatus,
    VerificationCommand,
    VerificationProfile,
    WorkspaceState,
)
from hodl_dev.orchestrator import DevelopmentOrchestrator
from hodl_dev.persistence import RunStore
from hodl_dev.workspace import WorktreeManager

_VERIFY_COMMAND = {
    "category": "TEST",
    "argv": ["python3", "-m", "unittest", "discover", "-p", "test_calc.py"],
}


def test_autonomous_success_executes_all_phases(tmp_path: Path, git_repository: Path) -> None:
    orchestrator = _orchestrator(
        tmp_path, [_inspect(), _scope(), _plan(), _good_implement(), _pass_review()]
    )
    run = orchestrator.create_run(git_repository, "Add an add function and tests", run_id="success")

    completed, transitions = orchestrator.execute(run.run_id)

    assert completed.status is RunStatus.READY_FOR_PR
    assert completed.current_phase is Phase.READY_FOR_PR
    assert [transition.to_phase for transition in transitions[:4]] == [
        Phase.SCOPE,
        Phase.PLAN,
        Phase.IMPLEMENT,
        Phase.VERIFY,
    ]
    assert completed.effective_verification_outcome() is Outcome.PASS
    assert completed.effective_review_outcome() is Outcome.PASS
    assert completed.reviewer_session_ids[-1] != completed.agent_session_id
    assert completed.changed_files == ["calc.py", "test_calc.py"]


def test_verify_fail_diagnose_repair_verify_and_stale_evidence(
    tmp_path: Path, git_repository: Path
) -> None:
    steps = [
        _inspect(),
        _scope(),
        _plan(),
        _bad_implement(),
        _diagnose(),
        _repair_good(),
        _pass_review(),
    ]
    orchestrator = _orchestrator(tmp_path, steps)
    run = orchestrator.create_run(git_repository, "Add an add function and tests", run_id="repair")

    completed, _ = orchestrator.execute(run.run_id)

    assert completed.status is RunStatus.READY_FOR_PR
    assert completed.iteration == 1
    assert [item.outcome for item in completed.verification_results] == [Outcome.FAIL, Outcome.PASS]
    assert completed.verification_results[0].iteration == 0
    current_verification = completed.current_verification_result()
    assert current_verification is completed.verification_results[1]
    assert current_verification.iteration == 1
    assert completed.diagnoses[-1].root_cause == "add subtracts instead of adding"
    assert any(event.kind == "verification_invalidated" for event in completed.trace)


def test_review_fail_routes_to_repair_then_fresh_verify(
    tmp_path: Path, git_repository: Path
) -> None:
    steps = [
        _inspect(),
        _scope(),
        _plan(),
        _good_implement(),
        _fail_review(),
        _repair_comment(),
        _pass_review(),
    ]
    orchestrator = _orchestrator(tmp_path, steps)
    run = orchestrator.create_run(
        git_repository, "Add an add function and tests", run_id="review-repair"
    )

    completed, _ = orchestrator.execute(run.run_id)

    assert completed.status is RunStatus.READY_FOR_PR
    assert completed.iteration == 1
    assert any(failure.phase is Phase.REVIEW for failure in completed.failures)
    assert len(completed.verification_results) == 2


def test_max_repair_iterations_blocks(tmp_path: Path, git_repository: Path) -> None:
    steps = [
        _inspect(),
        _scope(),
        _plan(),
        _bad_implement(),
        _diagnose(),
        _repair_still_bad(),
        _diagnose(),
    ]
    orchestrator = _orchestrator(tmp_path, steps)
    run = orchestrator.create_run(
        git_repository,
        "Add an add function and tests",
        run_id="repair-limit",
        max_repair_iterations=1,
        repeated_failure_limit=10,
    )

    completed, _ = orchestrator.execute(run.run_id)

    assert completed.status is RunStatus.BLOCKED
    assert completed.iteration == 1
    assert completed.blockers[-1].code == "MAX_REPAIR_ITERATIONS"


def test_repair_no_progress_blocks(tmp_path: Path, git_repository: Path) -> None:
    steps = [
        _inspect(),
        _scope(),
        _plan(),
        _bad_implement(),
        _diagnose(),
        MockStep(Phase.REPAIR, _edit_response([])),
    ]
    orchestrator = _orchestrator(tmp_path, steps)
    run = orchestrator.create_run(
        git_repository,
        "Add an add function and tests",
        run_id="no-progress",
        no_progress_limit=1,
    )

    completed, _ = orchestrator.execute(run.run_id)

    assert completed.status is RunStatus.BLOCKED
    assert completed.blockers[-1].code == "REPAIR_NO_PROGRESS"


def test_repeated_identical_verification_failure_blocks(
    tmp_path: Path, git_repository: Path
) -> None:
    steps = [
        _inspect(),
        _scope(),
        _plan(),
        _bad_implement(),
        _diagnose(),
        _repair_still_bad(),
    ]
    orchestrator = _orchestrator(tmp_path, steps)
    run = orchestrator.create_run(
        git_repository,
        "Add an add function and tests",
        run_id="repeat-failure",
        repeated_failure_limit=2,
    )

    completed, _ = orchestrator.execute(run.run_id)

    assert completed.status is RunStatus.BLOCKED
    assert completed.blockers[-1].code == "REPEATED_IDENTICAL_FAILURE"


def test_security_sensitive_work_gets_enhanced_verification_and_review(
    tmp_path: Path, git_repository: Path
) -> None:
    orchestrator = _orchestrator(
        tmp_path, [_inspect(), _scope(), _plan(), _good_implement(), _pass_review()]
    )
    run = orchestrator.create_run(
        git_repository,
        "Implement a secure authentication add helper and tests",
        run_id="security",
    )

    completed, _ = orchestrator.execute(run.run_id)

    assert completed.status is RunStatus.READY_FOR_PR
    assert completed.security_sensitive
    assert completed.verification_profile is VerificationProfile.ENHANCED
    current_verification = completed.current_verification_result()
    assert current_verification is not None
    assert current_verification.enhanced
    assert completed.review_result.enhanced


def test_scope_drift_from_agent_edit_blocks(tmp_path: Path, git_repository: Path) -> None:
    def drift(workspace: Path) -> None:
        _write_good_change(workspace)
        (workspace / "outside.txt").write_text("outside scope\n", encoding="utf-8")

    steps = [
        _inspect(),
        _scope(),
        _plan(),
        MockStep(
            Phase.IMPLEMENT, _edit_response(["calc.py", "test_calc.py", "outside.txt"]), drift
        ),
    ]
    orchestrator = _orchestrator(tmp_path, steps)
    run = orchestrator.create_run(git_repository, "Add an add function and tests", run_id="drift")

    completed, _ = orchestrator.execute(run.run_id)

    assert completed.status is RunStatus.BLOCKED
    assert completed.blockers[-1].code == "SCOPE_EXPANSION_REQUIRES_OPERATOR_APPROVAL"


def test_forbidden_action_request_blocks(tmp_path: Path, git_repository: Path) -> None:
    response = _edit_response(["calc.py", "test_calc.py"])
    response["requested_actions"] = ["local_commit"]
    steps = [
        _inspect(),
        _scope(),
        _plan(),
        MockStep(Phase.IMPLEMENT, response, _write_good_change),
    ]
    orchestrator = _orchestrator(tmp_path, steps)
    run = orchestrator.create_run(
        git_repository, "Add an add function and tests", run_id="forbidden"
    )

    completed, _ = orchestrator.execute(run.run_id)

    assert completed.status is RunStatus.BLOCKED
    assert completed.blockers[-1].code == "V2_ACTION_NOT_AVAILABLE:local_commit"


def test_review_unknown_cannot_reach_ready(tmp_path: Path, git_repository: Path) -> None:
    steps = [_inspect(), _scope(), _plan(), _good_implement(), _unknown_review()]
    orchestrator = _orchestrator(tmp_path, steps)
    run = orchestrator.create_run(git_repository, "Add an add function and tests", run_id="unknown")

    completed, _ = orchestrator.execute(run.run_id)

    assert completed.status is RunStatus.BLOCKED
    assert completed.blockers[-1].code == "REVIEW_UNKNOWN"


def test_resume_continues_from_persisted_real_phase(tmp_path: Path, git_repository: Path) -> None:
    steps = [_plan(), _good_implement(), _pass_review()]
    orchestrator = _orchestrator(tmp_path, steps)
    run = orchestrator.create_run(git_repository, "Add an add function and tests", run_id="resume")
    run.inspection = InspectionFindings(summary="persisted inspection")
    run.scope = ["calculator"]
    run.allowed_files = ["calc.py", "test_calc.py"]
    run.acceptance_criteria = ["add returns the sum", "tests pass"]
    run.verification_commands = [
        VerificationCommand(
            category=CommandCategory.TEST,
            argv=list(_VERIFY_COMMAND["argv"]),
        )
    ]
    run.current_phase = Phase.PLAN
    orchestrator.store.save(run)

    completed, transitions = orchestrator.execute(run.run_id)

    assert transitions[0].from_phase is Phase.PLAN
    assert completed.status is RunStatus.READY_FOR_PR


@pytest.mark.parametrize("tamper", ["branch", "missing", "stale"])
def test_resume_invalid_or_tampered_worktree_blocks(
    tmp_path: Path, git_repository: Path, tamper: str
) -> None:
    orchestrator = _orchestrator(tmp_path, [])
    run = orchestrator.create_run(git_repository, "Inspect", run_id=f"tampered-{tamper}")
    if tamper == "branch":
        subprocess.run(["git", "-C", run.workspace_path, "switch", "-c", "tampered"], check=True)
    else:
        if tamper == "missing":
            subprocess.run(
                [
                    "git",
                    "-C",
                    run.repository,
                    "worktree",
                    "remove",
                    "--force",
                    run.workspace_path,
                ],
                check=True,
            )
        else:
            (git_repository / "README.md").write_text("stale base\n", encoding="utf-8")
            subprocess.run(["git", "-C", run.repository, "add", "README.md"], check=True)
            subprocess.run(
                ["git", "-C", run.repository, "commit", "-m", "Move base"],
                check=True,
                capture_output=True,
            )

    completed, _ = orchestrator.execute(run.run_id)

    assert completed.status is RunStatus.BLOCKED
    assert completed.blockers[-1].code == "INVALID_WORKTREE"


def test_cleanup_removes_only_owned_terminal_worktree(tmp_path: Path, git_repository: Path) -> None:
    orchestrator = _orchestrator(
        tmp_path, [_inspect(), _scope(), _plan(), _good_implement(), _pass_review()]
    )
    run = orchestrator.create_run(git_repository, "Add an add function and tests", run_id="cleanup")
    completed, _ = orchestrator.execute(run.run_id)
    workspace = Path(completed.workspace_path)

    cleaned = orchestrator.cleanup(completed.run_id)

    assert cleaned.workspace_state is WorkspaceState.CLEANED
    assert cleaned.cleanup_at is not None
    assert not workspace.exists()
    assert git_repository.is_dir()
    assert (git_repository / "README.md").read_text(encoding="utf-8") == "# Product repository\n"
    branch = subprocess.run(
        ["git", "-C", str(git_repository), "branch", "--list", cleaned.workspace_branch],
        check=True,
        capture_output=True,
        text=True,
    )
    assert not branch.stdout.strip()

    cleaned.workspace_state = WorkspaceState.ACTIVE
    cleaned.cleanup_at = None
    cleaned.workspace_path = cleaned.repository
    with pytest.raises(WorkspaceError, match="disjoint"):
        orchestrator.worktrees.cleanup(cleaned)
    assert git_repository.is_dir()


def _orchestrator(tmp_path: Path, steps: list[MockStep]) -> DevelopmentOrchestrator:
    return DevelopmentOrchestrator(
        RunStore(tmp_path / "state" / "runs"),
        WorktreeManager(tmp_path / "worktrees"),
        executor=DeterministicMockExecutor(steps),
    )


def _inspect() -> MockStep:
    return MockStep(
        Phase.INSPECT,
        {
            "summary": "Small Python change",
            "instruction_files": [],
            "git_state": "clean",
            "relevant_files": ["README.md"],
            "verification_commands": [_VERIFY_COMMAND],
            "security_sensitive": False,
            "requested_actions": [],
        },
    )


def _scope() -> MockStep:
    return MockStep(
        Phase.SCOPE,
        {
            "summary": "Two files",
            "components": ["calculator"],
            "allowed_files": ["calc.py", "test_calc.py"],
            "acceptance_criteria": ["add returns the sum", "tests pass"],
            "verification_commands": [_VERIFY_COMMAND],
            "security_sensitive": False,
            "requested_actions": [],
        },
    )


def _plan() -> MockStep:
    return MockStep(
        Phase.PLAN,
        {
            "summary": "Implement and test",
            "steps": ["Implement add", "Add a regression test"],
            "acceptance_criteria": [],
            "verification_commands": [_VERIFY_COMMAND],
            "requested_actions": [],
        },
    )


def _good_implement() -> MockStep:
    return MockStep(
        Phase.IMPLEMENT,
        _edit_response(["calc.py", "test_calc.py"]),
        _write_good_change,
    )


def _bad_implement() -> MockStep:
    return MockStep(
        Phase.IMPLEMENT,
        _edit_response(["calc.py", "test_calc.py"]),
        _write_bad_change,
    )


def _diagnose() -> MockStep:
    return MockStep(
        Phase.DIAGNOSE,
        {
            "kind": "CODE_DEFECT",
            "root_cause": "add subtracts instead of adding",
            "repair_plan": ["replace subtraction with addition"],
            "affected_files": ["calc.py"],
            "requested_actions": [],
        },
    )


def _repair_good() -> MockStep:
    return MockStep(Phase.REPAIR, _edit_response(["calc.py"]), _fix_change)


def _repair_still_bad() -> MockStep:
    def mutation(workspace: Path) -> None:
        (workspace / "calc.py").write_text(
            "def add(a, b):\n    return a - b\n\n# attempted repair\n", encoding="utf-8"
        )

    return MockStep(Phase.REPAIR, _edit_response(["calc.py"]), mutation)


def _repair_comment() -> MockStep:
    def mutation(workspace: Path) -> None:
        (workspace / "calc.py").write_text(
            '"""Calculator helpers."""\n\ndef add(a, b):\n    return a + b\n', encoding="utf-8"
        )

    return MockStep(Phase.REPAIR, _edit_response(["calc.py"]), mutation)


def _pass_review() -> MockStep:
    return MockStep(
        Phase.REVIEW,
        {
            "outcome": "PASS",
            "summary": "No material defects",
            "findings": [],
            "requested_actions": [],
        },
    )


def _fail_review() -> MockStep:
    return MockStep(
        Phase.REVIEW,
        {
            "outcome": "FAIL",
            "summary": "Public helper lacks documentation",
            "findings": [
                {"severity": "MEDIUM", "message": "Add module documentation", "path": "calc.py"}
            ],
            "requested_actions": [],
        },
    )


def _unknown_review() -> MockStep:
    return MockStep(
        Phase.REVIEW,
        {
            "outcome": "UNKNOWN",
            "summary": "Could not decide",
            "findings": [],
            "requested_actions": [],
        },
    )


def _edit_response(changed_files: list[str]) -> dict[str, object]:
    return {"summary": "Edited files", "changed_files": changed_files, "requested_actions": []}


def _write_good_change(workspace: Path) -> None:
    (workspace / "calc.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    _write_test(workspace)


def _write_bad_change(workspace: Path) -> None:
    (workspace / "calc.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
    _write_test(workspace)


def _fix_change(workspace: Path) -> None:
    (workspace / "calc.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")


def _write_test(workspace: Path) -> None:
    (workspace / "test_calc.py").write_text(
        "import unittest\n\n"
        "from calc import add\n\n"
        "class AddTest(unittest.TestCase):\n"
        "    def test_add(self):\n"
        "        self.assertEqual(add(2, 3), 5)\n",
        encoding="utf-8",
    )
