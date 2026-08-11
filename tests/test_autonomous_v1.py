from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from hodl_dev.errors import VerificationError, WorkspaceError
from hodl_dev.executor import DeterministicMockExecutor, MockStep
from hodl_dev.models import (
    CommandCategory,
    InspectionFindings,
    Outcome,
    Phase,
    RunStatus,
    VerificationCommand,
    VerificationPolicy,
    VerificationProfile,
    WorkspaceState,
)
from hodl_dev.orchestrator import DevelopmentOrchestrator
from hodl_dev.persistence import RunStore
from hodl_dev.phases import response_schema
from hodl_dev.verification import SafeVerifier
from hodl_dev.workspace import WorktreeManager

_VERIFY_COMMAND = {
    "category": "TEST",
    "argv": ["python3", "-m", "unittest", "discover", "-p", "test_calc.py"],
}
_SCOPED_VERIFY_COMMAND = {
    "category": "TEST",
    "argv": ["python3", "-m", "unittest", "discover", "-s", "tests", "-p", "test_x.py"],
}


def test_inspect_git_discovery_is_advisory_and_scope_owns_verifier_authority(
    tmp_path: Path, git_repository: Path
) -> None:
    inspect = MockStep(
        Phase.INSPECT,
        {
            "summary": (
                "Read-only discovery considered git status --short, git ls-files, and "
                "git diff --name-only."
            ),
            "instruction_files": [],
            "git_state": "git status --short reported a clean worktree",
            "relevant_files": ["README.md"],
            "security_sensitive": False,
            "requested_actions": [],
        },
        observed_commands=("git status --short", "git ls-files", "git diff --name-only"),
    )
    scope = MockStep(
        Phase.SCOPE,
        {
            "summary": "Native Node source and test",
            "components": ["node calculator"],
            "allowed_files": ["app.js", "test/add.test.js"],
            "acceptance_criteria": ["node test proves addition"],
            "verification_commands": [
                {"category": "DIFF_CHECK", "argv": ["git", "diff", "--check"]},
                {"category": "TEST", "argv": ["node", "--test"]},
            ],
            "security_sensitive": False,
            "requested_actions": [],
        },
    )
    plan = MockStep(
        Phase.PLAN,
        {
            "summary": "Implement the module and native test",
            "steps": ["Add the module", "Add its native Node test"],
            "acceptance_criteria": [],
            "verification_commands": [],
            "requested_actions": [],
        },
    )
    implement = MockStep(
        Phase.IMPLEMENT,
        _edit_response(["app.js", "test/add.test.js"]),
        _write_node_change,
    )
    orchestrator = _orchestrator(tmp_path, [inspect, scope, plan, implement, _pass_review()])
    run = orchestrator.create_run(
        git_repository,
        "Add a dependency-free Node addition helper and test",
        run_id="inspect-discovery-advisory",
    )

    completed, transitions = orchestrator.execute(run.run_id)

    assert completed.status is RunStatus.READY_FOR_PR
    assert [transition.to_phase for transition in transitions[:4]] == [
        Phase.SCOPE,
        Phase.PLAN,
        Phase.IMPLEMENT,
        Phase.VERIFY,
    ]
    assert [command.argv for command in completed.verification_commands] == [
        ["git", "diff", "--check"],
        ["node", "--test"],
    ]
    assert "git status --short" in completed.inspection.summary
    assert not any(
        command.argv
        in (
            ["git", "status", "--short"],
            ["git", "ls-files"],
            ["git", "diff", "--name-only"],
        )
        for command in completed.verification_commands
    )


def test_inspect_schema_rejects_verification_command_smuggling(
    tmp_path: Path, git_repository: Path
) -> None:
    schema = response_schema(Phase.INSPECT)
    properties = schema["properties"]
    assert isinstance(properties, dict)
    assert "verification_commands" not in properties
    response = dict(_inspect().response)
    response["verification_commands"] = [
        {"category": "DIFF_CHECK", "argv": ["git", "diff", "--check"]}
    ]
    orchestrator = _orchestrator(tmp_path, [MockStep(Phase.INSPECT, response)])
    run = orchestrator.create_run(
        git_repository, "Attempt INSPECT verifier smuggling", run_id="inspect-smuggle"
    )

    completed, transitions = orchestrator.execute(run.run_id)

    assert transitions == []
    assert completed.status is RunStatus.BLOCKED
    assert completed.blockers[-1].code == "EXECUTOR_FAILURE"
    assert completed.blockers[-1].message == (
        "invalid INSPECT response: unknown verification_commands"
    )
    assert completed.verification_commands == []


@pytest.mark.parametrize(
    "phase",
    [
        Phase.INSPECT,
        Phase.SCOPE,
        Phase.PLAN,
        Phase.IMPLEMENT,
        Phase.DIAGNOSE,
        Phase.REPAIR,
        Phase.REVIEW,
    ],
)
def test_agent_response_schemas_cannot_edit_verification_policy(phase: Phase) -> None:
    properties = response_schema(phase)["properties"]

    assert isinstance(properties, dict)
    assert "verification_policy" not in properties


@pytest.mark.parametrize(
    "argv",
    [
        ["git", "status", "--short"],
        ["git", "diff", "--name-only"],
        ["git", "log"],
    ],
    ids=["status", "diff-name-only", "log"],
)
def test_scope_rejects_unsafe_git_verification_commands(
    tmp_path: Path, git_repository: Path, argv: list[str]
) -> None:
    scope = MockStep(
        Phase.SCOPE,
        {
            "summary": "Unsafe Git verifier proposal",
            "components": ["calculator"],
            "allowed_files": ["calc.py", "test_calc.py"],
            "acceptance_criteria": ["tests pass"],
            "verification_commands": [{"category": "DIFF_CHECK", "argv": argv}],
            "security_sensitive": False,
            "requested_actions": [],
        },
    )
    orchestrator = _orchestrator(tmp_path, [_inspect(), scope])
    run = orchestrator.create_run(
        git_repository,
        "Reject unsafe Git verifier",
        run_id="unsafe-scope-git",
        verification_policy=VerificationPolicy.EXPLICIT_ONLY,
    )

    completed, transitions = orchestrator.execute(run.run_id)

    assert [transition.to_phase for transition in transitions] == [Phase.SCOPE]
    assert completed.status is RunStatus.BLOCKED
    assert completed.blockers[-1].code == "UNSAFE_VERIFICATION"
    assert "unsafe proposed verifier during SCOPE" in completed.blockers[-1].message
    assert "category=DIFF_CHECK" in completed.blockers[-1].message
    assert f"argv={' '.join(argv)}" in completed.blockers[-1].message
    assert completed.verification_commands == []


def test_scope_rejection_diagnostic_redacts_command_secrets(
    tmp_path: Path, git_repository: Path
) -> None:
    secret = "scope-secret-value"
    scope = MockStep(
        Phase.SCOPE,
        {
            "summary": "Unsafe verifier proposal containing a credential-shaped argument",
            "components": ["calculator"],
            "allowed_files": ["calc.py", "test_calc.py"],
            "acceptance_criteria": ["tests pass"],
            "verification_commands": [
                {
                    "category": "DIFF_CHECK",
                    "argv": ["git", "status", "--short", f"token={secret}"],
                }
            ],
            "security_sensitive": False,
            "requested_actions": [],
        },
    )
    orchestrator = _orchestrator(tmp_path, [_inspect(), scope])
    run = orchestrator.create_run(
        git_repository, "Redact unsafe verifier diagnostics", run_id="redacted-scope-git"
    )

    completed, _ = orchestrator.execute(run.run_id)

    assert completed.blockers[-1].code == "UNSAFE_VERIFICATION"
    assert secret not in completed.blockers[-1].message
    assert "token=[REDACTED]" in completed.blockers[-1].message


@pytest.mark.parametrize(
    "argv",
    [
        ["git", "status", "--short"],
        ["git", "diff", "--name-only"],
        ["git", "log"],
    ],
    ids=["status", "diff-name-only", "log"],
)
def test_safe_verifier_rejects_persisted_unsafe_git_commands(
    tmp_path: Path, git_repository: Path, argv: list[str]
) -> None:
    orchestrator = _orchestrator(tmp_path, [])
    run = orchestrator.create_run(
        git_repository, "Reject persisted unsafe Git verifier", run_id="persisted-unsafe-git"
    )
    command = VerificationCommand(category=CommandCategory.DIFF_CHECK, argv=argv)

    with pytest.raises(
        VerificationError,
        match="only `git diff --check` is an autonomous verifier command",
    ):
        SafeVerifier().run(run, [command])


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
    assert completed.verification_policy is VerificationPolicy.REPOSITORY_DEFAULTS
    assert completed.reviewer_session_ids[-1] != completed.agent_session_id
    assert completed.changed_files == ["calc.py", "test_calc.py"]
    assert [command.argv for command in completed.verification_commands] == [
        _VERIFY_COMMAND["argv"]
    ]
    current_verification = completed.current_verification_result()
    assert current_verification is not None
    assert [item.command for item in current_verification.command_results] == [
        "python3 -m unittest discover -p test_calc.py",
        "git diff --check",
        "python3 -m pytest",
    ]


def test_explicit_only_executes_proposed_verifier_without_repository_defaults(
    tmp_path: Path, git_repository: Path
) -> None:
    orchestrator = _orchestrator(
        tmp_path, [_inspect(), _scope(), _plan(), _good_implement(), _pass_review()]
    )
    run = orchestrator.create_run(
        git_repository,
        "Add an add function and tests",
        run_id="explicit-only",
        verification_policy=VerificationPolicy.EXPLICIT_ONLY,
    )

    completed, _ = orchestrator.execute(run.run_id)

    assert completed.status is RunStatus.READY_FOR_PR
    assert completed.verification_policy is VerificationPolicy.EXPLICIT_ONLY
    current_verification = completed.current_verification_result()
    assert current_verification is not None
    executed = [item.command for item in current_verification.command_results]
    assert executed == ["python3 -m unittest discover -p test_calc.py"]
    assert "python3 -m pytest" not in executed
    assert "git diff --check" not in executed


def test_explicit_only_does_not_execute_repository_make_test(
    tmp_path: Path, git_repository: Path
) -> None:
    scope_response = dict(_scope().response)
    scope_response["allowed_files"] = ["calc.py", "test_calc.py", "Makefile"]
    implement = MockStep(
        Phase.IMPLEMENT,
        _edit_response(["calc.py", "test_calc.py", "Makefile"]),
        _write_good_change_with_failing_make_test,
    )
    orchestrator = _orchestrator(
        tmp_path,
        [
            _inspect(),
            MockStep(Phase.SCOPE, scope_response),
            _plan(),
            implement,
            _pass_review(),
        ],
    )
    run = orchestrator.create_run(
        git_repository,
        "Add code without running repository-derived Make targets",
        run_id="explicit-no-make",
        verification_policy=VerificationPolicy.EXPLICIT_ONLY,
    )

    completed, _ = orchestrator.execute(run.run_id)

    assert completed.status is RunStatus.READY_FOR_PR
    current_verification = completed.current_verification_result()
    assert current_verification is not None
    assert all(item.command != "make test" for item in current_verification.command_results)


def test_explicit_only_blocks_changed_code_without_meaningful_verification(
    tmp_path: Path, git_repository: Path
) -> None:
    scope_response = dict(_scope().response)
    scope_response["verification_commands"] = [
        {"category": "DIFF_CHECK", "argv": ["git", "diff", "--check"]}
    ]
    plan_response = dict(_plan().response)
    plan_response["verification_commands"] = []
    orchestrator = _orchestrator(
        tmp_path,
        [
            _inspect(),
            MockStep(Phase.SCOPE, scope_response),
            MockStep(Phase.PLAN, plan_response),
            _good_implement(),
        ],
    )
    run = orchestrator.create_run(
        git_repository,
        "Block changed code without a meaningful non-diff verifier",
        run_id="explicit-no-verifier",
        verification_policy=VerificationPolicy.EXPLICIT_ONLY,
    )

    completed, _ = orchestrator.execute(run.run_id)

    assert completed.status is RunStatus.BLOCKED
    assert completed.blockers[-1].code == "NO_MEANINGFUL_VERIFICATION"
    assert [command.argv for command in completed.verification_commands] == [
        ["git", "diff", "--check"]
    ]
    assert completed.verification_results == []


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
    assert [command.argv for command in completed.verification_commands] == [
        _VERIFY_COMMAND["argv"]
    ]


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


def test_generated_artifacts_do_not_count_as_implementation_progress(
    tmp_path: Path, git_repository: Path
) -> None:
    steps = [
        _scoped_inspect(),
        _scoped_scope(),
        _scoped_plan(),
        MockStep(
            Phase.IMPLEMENT,
            _edit_response(
                [
                    "src/pkg/__pycache__/module.cpython-312.pyc",
                    "tests/__pycache__/test_x.cpython-312.pyc",
                ]
            ),
            _write_generated_artifacts,
        ),
    ]
    orchestrator = _orchestrator(tmp_path, steps)
    run = orchestrator.create_run(
        git_repository, "Ignore generated bytecode as progress", run_id="artifact-only"
    )

    completed, _ = orchestrator.execute(run.run_id)

    assert completed.status is RunStatus.BLOCKED
    assert completed.blockers[-1].code == "NO_IMPLEMENTATION_PROGRESS"
    assert orchestrator.worktrees.changed_files(completed) == []


def test_generated_artifacts_do_not_reset_repair_no_progress(
    tmp_path: Path, git_repository: Path
) -> None:
    steps = [
        _inspect(),
        _scope(),
        _plan(),
        _bad_implement(),
        _diagnose(),
        MockStep(
            Phase.REPAIR,
            _edit_response(["__pycache__/repair.cpython-312.pyc"]),
            _write_repair_bytecode,
        ),
    ]
    orchestrator = _orchestrator(tmp_path, steps)
    run = orchestrator.create_run(
        git_repository,
        "Add an add function and tests",
        run_id="artifact-repair-no-progress",
        no_progress_limit=1,
    )

    completed, _ = orchestrator.execute(run.run_id)

    assert completed.status is RunStatus.BLOCKED
    assert completed.blockers[-1].code == "REPAIR_NO_PROGRESS"
    assert completed.no_progress_count == 1


def test_repeated_identical_verification_failure_blocks(
    tmp_path: Path, git_repository: Path
) -> None:
    scope_response = dict(_scope().response)
    scope_response["allowed_files"] = ["calc.py", "Makefile"]
    scope_response["verification_commands"] = [{"category": "TEST", "argv": ["make", "test"]}]
    plan_response = dict(_plan().response)
    plan_response["verification_commands"] = [{"category": "TEST", "argv": ["make", "test"]}]
    steps = [
        _inspect(),
        MockStep(Phase.SCOPE, scope_response),
        MockStep(Phase.PLAN, plan_response),
        MockStep(
            Phase.IMPLEMENT,
            _edit_response(["calc.py", "Makefile"]),
            _write_bad_change_with_failing_make_test,
        ),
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


def test_explicit_only_preserves_enhanced_verification_requirement(
    tmp_path: Path, git_repository: Path
) -> None:
    orchestrator = _orchestrator(tmp_path, [_inspect(), _scope(), _plan(), _good_implement()])
    run = orchestrator.create_run(
        git_repository,
        "Implement a secure authentication add helper and tests",
        run_id="security-explicit-only",
        verification_policy=VerificationPolicy.EXPLICIT_ONLY,
    )

    completed, _ = orchestrator.execute(run.run_id)

    assert completed.verification_profile is VerificationProfile.ENHANCED
    assert completed.status is RunStatus.BLOCKED
    assert completed.blockers[-1].code == "ENHANCED_VERIFICATION_INSUFFICIENT"
    current_verification = completed.current_verification_result()
    assert current_verification is not None
    assert current_verification.outcome is Outcome.PASS
    assert not current_verification.enhanced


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


def test_generated_artifacts_do_not_cause_false_scope_expansion(
    tmp_path: Path, git_repository: Path
) -> None:
    steps = [
        _scoped_inspect(),
        _scoped_scope(),
        _scoped_plan(),
        MockStep(
            Phase.IMPLEMENT,
            _edit_response(["src/pkg/module.py", "tests/test_x.py"]),
            _write_scoped_change_with_bytecode,
        ),
        _pass_review(),
    ]
    orchestrator = _orchestrator(tmp_path, steps)
    run = orchestrator.create_run(
        git_repository,
        "Add a scoped module while ignoring bytecode",
        run_id="generated-scope",
    )

    completed, _ = orchestrator.execute(run.run_id)

    assert completed.status is RunStatus.READY_FOR_PR
    assert completed.changed_files == ["src/pkg/module.py", "tests/test_x.py"]
    assert not any(
        blocker.code == "SCOPE_EXPANSION_REQUIRES_OPERATOR_APPROVAL"
        for blocker in completed.blockers
    )


def test_real_scope_expansion_still_blocks_with_generated_artifacts_present(
    tmp_path: Path, git_repository: Path
) -> None:
    def mutation(workspace: Path) -> None:
        _write_scoped_change_with_bytecode(workspace)
        (workspace / "outside_scope.py").write_text("OUTSIDE = True\n", encoding="utf-8")

    steps = [
        _inspect(),
        _scoped_scope(),
        _plan(),
        MockStep(
            Phase.IMPLEMENT,
            _edit_response(["src/pkg/module.py", "tests/test_x.py", "outside_scope.py"]),
            mutation,
        ),
    ]
    orchestrator = _orchestrator(tmp_path, steps)
    run = orchestrator.create_run(
        git_repository,
        "Keep real scope expansion fail-closed",
        run_id="real-scope-expansion",
    )

    completed, _ = orchestrator.execute(run.run_id)

    assert completed.status is RunStatus.BLOCKED
    assert completed.blockers[-1].code == "SCOPE_EXPANSION_REQUIRES_OPERATOR_APPROVAL"
    assert "outside_scope.py" in completed.blockers[-1].message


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
    run = orchestrator.create_run(
        git_repository,
        "Add an add function and tests",
        run_id="resume",
        verification_policy=VerificationPolicy.EXPLICIT_ONLY,
    )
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
    assert completed.verification_policy is VerificationPolicy.EXPLICIT_ONLY
    current_verification = completed.current_verification_result()
    assert current_verification is not None
    assert [item.command for item in current_verification.command_results] == [
        "python3 -m unittest discover -p test_calc.py"
    ]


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
            "security_sensitive": False,
            "requested_actions": [],
        },
    )


def _scoped_inspect() -> MockStep:
    return MockStep(
        Phase.INSPECT,
        {
            "summary": "Small scoped Python change",
            "instruction_files": [],
            "git_state": "clean",
            "relevant_files": ["README.md"],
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


def _scoped_scope() -> MockStep:
    return MockStep(
        Phase.SCOPE,
        {
            "summary": "Scoped source and tests",
            "components": ["scoped module"],
            "allowed_files": ["src/pkg/**", "tests/**"],
            "acceptance_criteria": ["module behavior is tested", "generated files are noise"],
            "verification_commands": [_SCOPED_VERIFY_COMMAND],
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


def _scoped_plan() -> MockStep:
    return MockStep(
        Phase.PLAN,
        {
            "summary": "Implement a scoped module and test",
            "steps": ["Implement the module", "Add a regression test"],
            "acceptance_criteria": [],
            "verification_commands": [_SCOPED_VERIFY_COMMAND],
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


def _write_good_change_with_failing_make_test(workspace: Path) -> None:
    _write_good_change(workspace)
    (workspace / "Makefile").write_text("test:\n\t@false\n", encoding="utf-8")


def _write_bad_change_with_failing_make_test(workspace: Path) -> None:
    (workspace / "calc.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
    (workspace / "Makefile").write_text("test:\n\t@false\n", encoding="utf-8")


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


def _write_node_change(workspace: Path) -> None:
    (workspace / "app.js").write_text(
        '"use strict";\n\nmodule.exports = { add: (left, right) => left + right };\n',
        encoding="utf-8",
    )
    test_directory = workspace / "test"
    test_directory.mkdir()
    (test_directory / "add.test.js").write_text(
        '"use strict";\n\n'
        'const assert = require("node:assert/strict");\n'
        'const test = require("node:test");\n'
        'const { add } = require("../app.js");\n\n'
        'test("adds two values", () => {\n'
        "  assert.equal(add(2, 3), 5);\n"
        "});\n",
        encoding="utf-8",
    )


def _write_scoped_change_with_bytecode(workspace: Path) -> None:
    module = workspace / "src/pkg/module.py"
    module.parent.mkdir(parents=True, exist_ok=True)
    module.write_text("def value():\n    return 1\n", encoding="utf-8")
    test = workspace / "tests/test_x.py"
    test.parent.mkdir(parents=True, exist_ok=True)
    test.write_text(
        "import sys\n"
        "import unittest\n\n"
        'sys.path.insert(0, "src")\n\n'
        "from pkg.module import value\n\n"
        "class ValueTest(unittest.TestCase):\n"
        "    def test_value(self):\n"
        "        self.assertEqual(value(), 1)\n",
        encoding="utf-8",
    )
    _write_generated_artifacts(workspace)


def _write_generated_artifacts(workspace: Path) -> None:
    artifacts = {
        "__pycache__/bootstrap.cpython-312.pyc": b"generated bootstrap bytecode",
        "src/pkg/__pycache__/module.cpython-312.pyc": b"generated module bytecode",
        "tests/__pycache__/test_x.cpython-312.pyc": b"generated test bytecode",
    }
    for relative, content in artifacts.items():
        path = workspace / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)


def _write_repair_bytecode(workspace: Path) -> None:
    path = workspace / "__pycache__/repair.cpython-312.pyc"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"generated repair bytecode")
