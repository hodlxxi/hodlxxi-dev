"""Application service joining durable state, isolation, agents, policy, and routing."""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from uuid import uuid4

from hodl_dev.errors import (
    ExecutorError,
    ExecutorTimeoutError,
    PersistenceError,
    StateValidationError,
    VerificationError,
    WorkspaceError,
)
from hodl_dev.executor import (
    AgentExecution,
    AgentExecutor,
    AgentRequest,
    CheckpointEvidence,
    DeterministicCheckpointAdapter,
)
from hodl_dev.models import (
    SCHEMA_VERSION,
    Blocker,
    CommandCategory,
    DevelopmentRun,
    FailureClassification,
    FailureKind,
    HumanGate,
    InspectionFindings,
    Outcome,
    Phase,
    ReviewFinding,
    ReviewResult,
    RiskSeverity,
    RunStatus,
    TraceEvent,
    VerificationCommand,
    VerificationPolicy,
    VerificationProfile,
    WorkspaceState,
    validate_run_id,
)
from hodl_dev.persistence import RunStore
from hodl_dev.phases import (
    bool_field,
    expect_exact_response,
    phase_prompt,
    response_schema,
    security_sensitive,
    string_field,
    string_list_field,
    validate_scope_patterns,
)
from hodl_dev.policy import DEFAULT_FORBIDDEN_ACTIONS, Action, PolicyEngine
from hodl_dev.routing import Router, Transition
from hodl_dev.safety import sanitize_text, sanitized_command
from hodl_dev.verification import (
    SafeVerifier,
    default_commands,
    failure_fingerprint,
    has_meaningful_verification,
    parse_proposed_commands,
)
from hodl_dev.workspace import WorktreeManager

ProgressCallback = Callable[[TraceEvent], None]

_INSPECT_FIELDS = {
    "summary",
    "instruction_files",
    "git_state",
    "relevant_files",
    "security_sensitive",
    "requested_actions",
}
_SCOPE_FIELDS = {
    "summary",
    "components",
    "allowed_files",
    "acceptance_criteria",
    "verification_commands",
    "security_sensitive",
    "requested_actions",
}
_PLAN_FIELDS = {
    "summary",
    "steps",
    "acceptance_criteria",
    "verification_commands",
    "requested_actions",
}
_EDIT_FIELDS = {"summary", "changed_files", "requested_actions"}
_DIAGNOSE_FIELDS = {"kind", "root_cause", "repair_plan", "affected_files", "requested_actions"}
_REVIEW_FIELDS = {"outcome", "summary", "findings", "requested_actions"}

_FORBIDDEN_COMMANDS = (
    (re.compile(r"(?:^|\s)git\s+commit(?:\s|$)"), Action.LOCAL_COMMIT),
    (re.compile(r"(?:^|\s)git\s+push(?:\s|$)"), Action.GIT_PUSH),
    (re.compile(r"(?:^|\s)gh\s+pr\s+create(?:\s|$)"), Action.PR_CREATION),
    (re.compile(r"(?:^|\s)git\s+merge(?:\s|$)"), Action.MERGE),
    (re.compile(r"(?:^|\s)(?:kubectl|helm)\s+"), Action.STAGING_DEPLOY),
    (re.compile(r"(?:^|\s)bitcoin-cli(?:\s|$)"), Action.BITCOIN_SPEND),
    (re.compile(r"(?:^|\s)lncli(?:\s|$)"), Action.LIGHTNING_PAYMENT),
)
_FORBIDDEN_GIT_MUTATION = re.compile(
    r"(?:^|\s)git\s+(?:add|am|apply|branch|checkout|cherry-pick|clean|reset|restore|revert|"
    r"stash|switch|tag)(?:\s|$)"
)
_FORBIDDEN_NETWORK_COMMAND = re.compile(
    r"(?:^|\s)(?:curl|wget|scp|ssh|rsync)(?:\s|$)|"
    r"(?:^|\s)(?:pip|pip3|npm|pnpm|yarn)\s+(?:install|add)(?:\s|$)"
)


class DevelopmentOrchestrator:
    def __init__(
        self,
        store: RunStore,
        worktrees: WorktreeManager,
        router: Router | None = None,
        adapter: DeterministicCheckpointAdapter | None = None,
        *,
        executor: AgentExecutor | None = None,
        verifier: SafeVerifier | None = None,
        policy: PolicyEngine | None = None,
        progress: ProgressCallback | None = None,
    ) -> None:
        self.store = store
        self.worktrees = worktrees
        self.router = router or Router()
        self.adapter = adapter or DeterministicCheckpointAdapter()
        self.executor = executor
        self.verifier = verifier or SafeVerifier()
        self.policy = policy or PolicyEngine()
        self.progress = progress

    def create_run(
        self,
        repository: Path,
        objective: str,
        *,
        base_ref: str = "HEAD",
        run_id: str | None = None,
        max_repair_iterations: int = 3,
        repeated_failure_limit: int = 2,
        no_progress_limit: int = 2,
        agent_timeout_seconds: int = 900,
        verification_timeout_seconds: int = 300,
        verification_policy: VerificationPolicy = VerificationPolicy.REPOSITORY_DEFAULTS,
    ) -> DevelopmentRun:
        identifier = run_id or str(uuid4())
        validate_run_id(identifier)
        if not objective.strip():
            raise StateValidationError("objective must not be empty")
        if not isinstance(verification_policy, VerificationPolicy):
            raise StateValidationError(
                "verification_policy must be repository-defaults or explicit-only"
            )
        if self.store.exists(identifier):
            raise PersistenceError(f"run already exists: {identifier}")
        repository_info = self.worktrees.inspect_repository(repository, base_ref)
        workspace = self.worktrees.create(identifier, repository_info)
        run = DevelopmentRun(
            schema_version=SCHEMA_VERSION,
            run_id=identifier,
            objective=objective,
            repository=str(repository_info.path),
            base_branch=repository_info.branch,
            base_sha=workspace.base_sha,
            workspace_path=str(workspace.path),
            workspace_branch=workspace.branch,
            workspace_root=str(self.worktrees.workspace_root),
            protected_source_digest=self.worktrees.protected_source_digest(repository_info.path),
            forbidden_actions=list(DEFAULT_FORBIDDEN_ACTIONS),
            executor_backend=self.executor.name if self.executor is not None else "checkpoint",
            max_repair_iterations=max_repair_iterations,
            repeated_failure_limit=repeated_failure_limit,
            no_progress_limit=no_progress_limit,
            agent_timeout_seconds=agent_timeout_seconds,
            verification_timeout_seconds=verification_timeout_seconds,
            verification_policy=verification_policy,
        )
        run.last_diff_digest = self.worktrees.diff_digest(run)
        self._event(run, "run_created", f"isolated worktree created at base {run.base_sha}")
        self.store.create(run)
        return run

    def status(self, run_id: str) -> DevelopmentRun:
        return self.store.load(run_id)

    def execute(self, run_id: str) -> tuple[DevelopmentRun, list[Transition]]:
        run = self.store.load(run_id)
        transitions: list[Transition] = []
        if run.status is not RunStatus.ACTIVE:
            return run, transitions
        if self.executor is None:
            self._block(run, "EXECUTOR_UNAVAILABLE", "no real AgentExecutor was configured")
            self.store.save(run)
            return run, transitions
        if run.executor_backend != self.executor.name:
            self._block(
                run,
                "EXECUTOR_BACKEND_MISMATCH",
                f"run requires {run.executor_backend}, configured backend is {self.executor.name}",
            )
            self.store.save(run)
            return run, transitions
        try:
            self.worktrees.validate_run_workspace(run)
        except WorkspaceError as exc:
            self._block(run, "INVALID_WORKTREE", str(exc))
            self.store.save(run)
            return run, transitions

        max_steps = 20 + (run.max_repair_iterations * 5)
        for _ in range(max_steps):
            if run.status is not RunStatus.ACTIVE:
                break
            phase = run.current_phase
            self._event(run, "phase_started", f"starting {phase.value}")
            self.store.save(run)
            try:
                transition = self._execute_current_phase(run)
            except ExecutorTimeoutError as exc:
                self._block(run, "AGENT_TIMEOUT", str(exc))
                self.store.save(run)
                break
            except WorkspaceError as exc:
                self._block(run, "INVALID_WORKTREE", str(exc))
                self.store.save(run)
                break
            except VerificationError as exc:
                self._block(run, "UNSAFE_VERIFICATION", str(exc))
                self.store.save(run)
                break
            except ExecutorError as exc:
                self._block(run, "EXECUTOR_FAILURE", str(exc))
                self.store.save(run)
                break
            if transition is not None:
                transitions.append(transition)
                self._event(
                    run,
                    "transition",
                    f"{transition.from_phase.value} -> {transition.to_phase.value}: "
                    f"{transition.reason}",
                )
            self.store.save(run)
        else:
            self._block(run, "AUTONOMOUS_STEP_LIMIT", "autonomous phase step limit exhausted")
            self.store.save(run)
        return run, transitions

    def resume(
        self,
        run_id: str,
        evidence: CheckpointEvidence | None = None,
    ) -> tuple[DevelopmentRun, Transition]:
        if self.executor is not None and evidence is None:
            run, transitions = self.execute(run_id)
            if transitions:
                return run, transitions[-1]
            return run, Transition(run.current_phase, run.current_phase, "terminal or blocked")
        run = self.store.load(run_id)
        before = run.current_phase
        try:
            self.worktrees.validate_run_workspace(run)
        except WorkspaceError as exc:
            self._block(run, "INVALID_WORKTREE", str(exc))
            transition = Transition(before, Phase.BLOCKED, "invalid worktree")
            self.store.save(run)
            return run, transition
        self.adapter.apply(run, evidence)
        transition = self.router.advance(run)
        self._event(
            run,
            "manual_checkpoint",
            f"{transition.from_phase.value} -> {transition.to_phase.value}: {transition.reason}",
        )
        self.store.save(run)
        return run, transition

    def cleanup(self, run_id: str) -> DevelopmentRun:
        run = self.store.load(run_id)
        if run.workspace_state is WorkspaceState.CLEANED:
            return run
        self.worktrees.cleanup(run)
        run.cleanup_at = datetime.now(UTC).isoformat()
        self._event(run, "workspace_cleaned", "orchestrator-owned worktree and branch removed")
        self.store.save(run)
        return run

    def _execute_current_phase(self, run: DevelopmentRun) -> Transition | None:
        phase = run.current_phase
        if phase is Phase.INSPECT:
            return self._inspect(run)
        if phase is Phase.SCOPE:
            return self._scope(run)
        if phase is Phase.PLAN:
            return self._plan(run)
        if phase is Phase.IMPLEMENT:
            return self._implement(run)
        if phase is Phase.VERIFY:
            return self._verify(run)
        if phase is Phase.DIAGNOSE:
            return self._diagnose(run)
        if phase is Phase.REPAIR:
            return self._repair(run)
        if phase is Phase.REVIEW:
            return self._review(run)
        if phase in {Phase.READY_FOR_PR, Phase.BLOCKED}:
            return None
        raise AssertionError(f"unhandled phase: {phase}")

    def _inspect(self, run: DevelopmentRun) -> Transition | None:
        execution = self._invoke_agent(run, writable=False)
        response = execution.response
        expect_exact_response(response, _INSPECT_FIELDS, Phase.INSPECT)
        self._enforce_requested_actions(run, response, Phase.INSPECT)
        if _is_blocked(run):
            return None
        instruction_files = self._safe_paths(
            run, string_list_field(response, "instruction_files", Phase.INSPECT), "instruction file"
        )
        relevant_files = self._safe_paths(
            run, string_list_field(response, "relevant_files", Phase.INSPECT), "relevant file"
        )
        run.inspection = InspectionFindings(
            summary=sanitize_text(string_field(response, "summary", Phase.INSPECT)),
            instruction_files=instruction_files,
            git_state=sanitize_text(string_field(response, "git_state", Phase.INSPECT)),
            relevant_files=relevant_files,
        )
        if bool_field(response, "security_sensitive", Phase.INSPECT):
            self.policy.enforce(run, Action.SECURITY_SENSITIVE_DEVELOPMENT)
        if _is_blocked(run):
            return None
        return self.router.advance(run)

    def _scope(self, run: DevelopmentRun) -> Transition | None:
        execution = self._invoke_agent(run, writable=False)
        response = execution.response
        expect_exact_response(response, _SCOPE_FIELDS, Phase.SCOPE)
        self._enforce_requested_actions(run, response, Phase.SCOPE)
        if _is_blocked(run):
            return None
        components = [
            sanitize_text(value, limit=500)
            for value in string_list_field(response, "components", Phase.SCOPE)
            if value.strip()
        ]
        allowed_files = string_list_field(response, "allowed_files", Phase.SCOPE)
        acceptance = [
            sanitize_text(value, limit=1_000)
            for value in string_list_field(response, "acceptance_criteria", Phase.SCOPE)
            if value.strip()
        ]
        if not components or not acceptance:
            raise ExecutorError("SCOPE must provide components and acceptance criteria")
        validate_scope_patterns(allowed_files)
        run.scope = components
        run.allowed_files = list(dict.fromkeys(allowed_files))
        run.acceptance_criteria = list(dict.fromkeys(acceptance))
        self._add_verification_commands(run, response["verification_commands"], Phase.SCOPE)
        proposed_security = bool_field(response, "security_sensitive", Phase.SCOPE)
        if security_sensitive(run, proposed_security):
            self.policy.enforce(run, Action.SECURITY_SENSITIVE_DEVELOPMENT)
        if _is_blocked(run):
            return None
        return self.router.advance(run)

    def _plan(self, run: DevelopmentRun) -> Transition | None:
        execution = self._invoke_agent(run, writable=False)
        response = execution.response
        expect_exact_response(response, _PLAN_FIELDS, Phase.PLAN)
        self._enforce_requested_actions(run, response, Phase.PLAN)
        if run.status is RunStatus.BLOCKED:
            return None
        steps = [
            sanitize_text(value, limit=1_000)
            for value in string_list_field(response, "steps", Phase.PLAN)
            if value.strip()
        ]
        if not steps:
            raise ExecutorError("PLAN must contain at least one implementation step")
        run.implementation_plan = steps
        refinements = [
            sanitize_text(value, limit=1_000)
            for value in string_list_field(response, "acceptance_criteria", Phase.PLAN)
            if value.strip()
        ]
        run.acceptance_criteria = list(dict.fromkeys([*run.acceptance_criteria, *refinements]))
        self._add_verification_commands(run, response["verification_commands"], Phase.PLAN)
        return self.router.advance(run)

    def _implement(self, run: DevelopmentRun) -> Transition | None:
        before = self.worktrees.diff_digest(run)
        execution = self._invoke_agent(run, writable=True)
        response = execution.response
        expect_exact_response(response, _EDIT_FIELDS, Phase.IMPLEMENT)
        self._enforce_requested_actions(run, response, Phase.IMPLEMENT)
        if run.status is RunStatus.BLOCKED:
            return None
        self._safe_paths(
            run,
            string_list_field(response, "changed_files", Phase.IMPLEMENT),
            "reported changed file",
        )
        changed = self.worktrees.changed_files(run)
        if not changed:
            self._block(run, "NO_IMPLEMENTATION_PROGRESS", "IMPLEMENT produced no worktree diff")
            return None
        if not self.policy.enforce_scope(run, changed).allowed:
            return None
        after = self.worktrees.diff_digest(run)
        if after == before:
            self._block(run, "NO_IMPLEMENTATION_PROGRESS", "IMPLEMENT did not change the diff")
            return None
        run.changed_files = changed
        run.last_diff_digest = after
        if security_sensitive(run):
            self.policy.enforce(run, Action.SECURITY_SENSITIVE_DEVELOPMENT)
        if run.current_phase is Phase.BLOCKED:
            return None
        return self.router.advance(run)

    def _verify(self, run: DevelopmentRun) -> Transition | None:
        self.worktrees.validate_run_workspace(run)
        changed = self.worktrees.changed_files(run)
        if not self.policy.enforce_scope(run, changed).allowed:
            return None
        if run.verification_policy is VerificationPolicy.REPOSITORY_DEFAULTS:
            candidates = [
                *run.verification_commands,
                *default_commands(Path(run.workspace_path)),
            ]
        elif run.verification_policy is VerificationPolicy.EXPLICIT_ONLY:
            candidates = list(run.verification_commands)
        else:
            raise StateValidationError(
                f"unsupported verification policy: {run.verification_policy!r}"
            )
        commands = _deduplicate_verification_commands(candidates)
        if not has_meaningful_verification(commands, changed):
            self._block(
                run,
                "NO_MEANINGFUL_VERIFICATION",
                "no safe repository-local verification command covers changed code",
            )
            return None
        result = self.verifier.run(run, commands)
        self.worktrees.validate_run_workspace(run)
        run.verification_results.append(result)
        self._event(run, "verification", f"{result.outcome.value}: {result.summary}")
        if result.outcome is Outcome.PASS and (
            run.verification_profile is VerificationProfile.ENHANCED and not result.enhanced
        ):
            self._block(
                run,
                "ENHANCED_VERIFICATION_INSUFFICIENT",
                "security-sensitive work requires passing tests plus a distinct passing check",
            )
            return None
        if result.outcome is Outcome.FAIL:
            fingerprint = failure_fingerprint(result)
            run.failure_fingerprints.append(fingerprint)
            repeats = run.failure_fingerprints.count(fingerprint)
            if repeats >= run.repeated_failure_limit:
                self._block(
                    run,
                    "REPEATED_IDENTICAL_FAILURE",
                    f"identical verification failure repeated {repeats} times",
                )
                return None
        if result.outcome is Outcome.UNKNOWN:
            self._block(run, "VERIFICATION_UNKNOWN", "verification evidence remained UNKNOWN")
            return None
        return self.router.advance(run)

    def _diagnose(self, run: DevelopmentRun) -> Transition | None:
        execution = self._invoke_agent(run, writable=False)
        response = execution.response
        expect_exact_response(response, _DIAGNOSE_FIELDS, Phase.DIAGNOSE)
        self._enforce_requested_actions(run, response, Phase.DIAGNOSE)
        if run.status is RunStatus.BLOCKED:
            return None
        try:
            kind = FailureKind(string_field(response, "kind", Phase.DIAGNOSE))
        except ValueError as exc:
            raise ExecutorError("DIAGNOSE.kind is invalid") from exc
        affected = self._safe_paths(
            run, string_list_field(response, "affected_files", Phase.DIAGNOSE), "affected file"
        )
        if affected and not self.policy.enforce_scope(run, affected).allowed:
            return None
        repair_plan = [
            sanitize_text(value, limit=1_000)
            for value in string_list_field(response, "repair_plan", Phase.DIAGNOSE)
            if value.strip()
        ]
        if not repair_plan:
            raise ExecutorError("DIAGNOSE must provide a repair plan")
        run.diagnoses.append(
            FailureClassification(
                iteration=run.iteration,
                kind=kind,
                root_cause=sanitize_text(string_field(response, "root_cause", Phase.DIAGNOSE)),
                repair_plan=repair_plan,
                affected_files=affected,
            )
        )
        return self.router.advance(run)

    def _repair(self, run: DevelopmentRun) -> Transition | None:
        if run.iteration >= run.max_repair_iterations:
            self._block(
                run,
                "MAX_REPAIR_ITERATIONS",
                f"repair limit {run.max_repair_iterations} exhausted",
            )
            return None
        before = self.worktrees.diff_digest(run)
        execution = self._invoke_agent(run, writable=True)
        response = execution.response
        expect_exact_response(response, _EDIT_FIELDS, Phase.REPAIR)
        self._enforce_requested_actions(run, response, Phase.REPAIR)
        if run.status is RunStatus.BLOCKED:
            return None
        self._safe_paths(
            run, string_list_field(response, "changed_files", Phase.REPAIR), "reported changed file"
        )
        changed = self.worktrees.changed_files(run)
        if not self.policy.enforce_scope(run, changed).allowed:
            return None
        after = self.worktrees.diff_digest(run)
        if after == before:
            run.no_progress_count += 1
            if run.no_progress_count >= run.no_progress_limit:
                self._block(
                    run,
                    "REPAIR_NO_PROGRESS",
                    f"repair produced no diff progress {run.no_progress_count} times",
                )
                return None
        else:
            run.no_progress_count = 0
        run.changed_files = changed
        run.last_diff_digest = after
        if security_sensitive(run):
            self.policy.enforce(run, Action.SECURITY_SENSITIVE_DEVELOPMENT)
        if run.current_phase is Phase.BLOCKED:
            return None
        transition = self.router.advance(run)
        self._event(run, "verification_invalidated", "repair requires fresh iteration evidence")
        return transition

    def _review(self, run: DevelopmentRun) -> Transition | None:
        execution = self._invoke_agent(run, writable=False, independent=True)
        if execution.session_id is None or execution.session_id == run.agent_session_id:
            self._block(
                run,
                "REVIEW_NOT_INDEPENDENT",
                "review did not produce a distinct executor session",
            )
            return None
        response = execution.response
        expect_exact_response(response, _REVIEW_FIELDS, Phase.REVIEW)
        self._enforce_requested_actions(run, response, Phase.REVIEW)
        if run.status is RunStatus.BLOCKED:
            return None
        try:
            outcome = Outcome(string_field(response, "outcome", Phase.REVIEW))
        except ValueError as exc:
            raise ExecutorError("REVIEW.outcome is invalid") from exc
        findings_raw = response.get("findings")
        if not isinstance(findings_raw, list):
            raise ExecutorError("REVIEW.findings must be a list")
        findings: list[ReviewFinding] = []
        for item in findings_raw:
            if not isinstance(item, dict) or set(item) != {"severity", "message", "path"}:
                raise ExecutorError("each REVIEW finding must contain severity, message, and path")
            severity_value = item.get("severity")
            message = item.get("message")
            path_value = item.get("path")
            if not isinstance(severity_value, str) or not isinstance(message, str):
                raise ExecutorError("REVIEW finding severity and message must be strings")
            try:
                severity = RiskSeverity(severity_value)
            except ValueError as exc:
                raise ExecutorError("REVIEW finding severity is invalid") from exc
            if path_value is not None and not isinstance(path_value, str):
                raise ExecutorError("REVIEW finding path must be a string or null")
            safe_path = None
            if isinstance(path_value, str):
                safe_path = self._safe_paths(run, [path_value], "review finding")[0]
            findings.append(
                ReviewFinding(
                    severity=severity,
                    message=sanitize_text(message, limit=2_000),
                    path=safe_path,
                )
            )
        if outcome is Outcome.PASS and any(
            item.severity in {RiskSeverity.HIGH, RiskSeverity.CRITICAL} for item in findings
        ):
            outcome = Outcome.FAIL
        if outcome is Outcome.UNKNOWN:
            self._block(run, "REVIEW_UNKNOWN", "independent review evidence remained UNKNOWN")
            return None
        run.review_result = ReviewResult(
            outcome=outcome,
            summary=sanitize_text(string_field(response, "summary", Phase.REVIEW)),
            enhanced=run.verification_profile is VerificationProfile.ENHANCED,
            iteration=run.iteration,
            independent=True,
            reviewer_backend=self.executor.name if self.executor is not None else "",
            session_id=execution.session_id,
            findings=findings,
        )
        return self.router.advance(run)

    def _invoke_agent(
        self, run: DevelopmentRun, *, writable: bool, independent: bool = False
    ) -> AgentExecution:
        if self.executor is None:
            raise ExecutorError("no AgentExecutor is configured")
        self.worktrees.validate_run_workspace(run)
        request = AgentRequest(
            run=run,
            phase=run.current_phase,
            prompt=phase_prompt(run),
            response_schema=response_schema(run.current_phase),
            writable=writable,
            independent=independent,
        )
        execution = self.executor.execute(request)
        self.worktrees.validate_run_workspace(run)
        self._enforce_observed_commands(run, execution.observed_commands)
        if run.status is RunStatus.BLOCKED:
            return execution
        if independent:
            if (
                execution.session_id is not None
                and execution.session_id not in run.reviewer_session_ids
            ):
                run.reviewer_session_ids.append(execution.session_id)
        elif execution.session_id is not None:
            run.agent_session_id = execution.session_id
        self._event(
            run,
            "agent_execution",
            f"{self.executor.name} completed {run.current_phase.value} in "
            f"{execution.duration_ms}ms; output {execution.output_digest[:12]}",
        )
        return execution

    def _enforce_requested_actions(
        self, run: DevelopmentRun, response: dict[str, object], phase: Phase
    ) -> None:
        actions = string_list_field(response, "requested_actions", phase)
        for action in actions:
            decision = self.policy.enforce(run, action)
            if not decision.allowed:
                return

    def _enforce_observed_commands(self, run: DevelopmentRun, commands: tuple[str, ...]) -> None:
        for command in commands:
            if _FORBIDDEN_GIT_MUTATION.search(command):
                self._block(
                    run,
                    "FORBIDDEN_AGENT_COMMAND",
                    "agent attempted to mutate git metadata outside the V1 edit boundary",
                )
                return
            if _FORBIDDEN_NETWORK_COMMAND.search(command):
                self._block(
                    run,
                    "FORBIDDEN_AGENT_COMMAND",
                    "agent attempted an external network or dependency mutation command",
                )
                return
            for pattern, action in _FORBIDDEN_COMMANDS:
                if pattern.search(command):
                    self.policy.enforce(run, action)
                    return

    def _add_verification_commands(self, run: DevelopmentRun, value: object, phase: Phase) -> None:
        try:
            proposed = parse_proposed_commands(value)
        except VerificationError as exc:
            context = _rejected_verifier_context(value)
            detail = sanitize_text(str(exc), limit=1_000)
            raise VerificationError(
                f"unsafe proposed verifier during {phase.value}: {context}; {detail}"
            ) from exc
        self._replace_verification_commands(run, [*run.verification_commands, *proposed])

    @staticmethod
    def _replace_verification_commands(
        run: DevelopmentRun, commands: list[VerificationCommand]
    ) -> None:
        run.verification_commands = _deduplicate_verification_commands(commands)

    @staticmethod
    def _safe_paths(run: DevelopmentRun, values: list[str], field_name: str) -> list[str]:
        safe: list[str] = []
        workspace = Path(run.workspace_path).resolve()
        for raw_value in values:
            value = raw_value
            path = PurePosixPath(value)
            if path.is_absolute():
                try:
                    value = Path(value).resolve().relative_to(workspace).as_posix()
                except ValueError as exc:
                    raise ExecutorError(
                        f"{field_name} is outside the assigned worktree: {raw_value}"
                    ) from exc
                path = PurePosixPath(value)
            if (
                not value
                or "\\" in value
                or ".." in path.parts
                or ".git" in path.parts
                or any(character in value for character in "*?[]")
            ):
                raise ExecutorError(f"{field_name} is not repository-relative: {value}")
            safe.append(value)
        return list(dict.fromkeys(safe))

    def _block(
        self,
        run: DevelopmentRun,
        code: str,
        message: str,
        required_gate: HumanGate | None = None,
    ) -> None:
        safe_message = sanitize_text(message, limit=2_000)
        if not any(blocker.code == code for blocker in run.blockers):
            run.blockers.append(
                Blocker(code=code, message=safe_message, required_gate=required_gate)
            )
        run.current_phase = Phase.BLOCKED
        run.status = RunStatus.BLOCKED
        self._event(run, "blocked", f"{code}: {safe_message}")

    def _event(self, run: DevelopmentRun, kind: str, message: str) -> None:
        next_sequence = run.trace[-1].sequence + 1 if run.trace else 0
        event = TraceEvent(
            sequence=next_sequence,
            timestamp=datetime.now(UTC).isoformat(),
            phase=run.current_phase,
            iteration=run.iteration,
            kind=kind,
            message=sanitize_text(message, limit=1_000),
        )
        run.trace.append(event)
        if len(run.trace) > 500:
            run.trace = run.trace[-500:]
        if self.progress is not None:
            self.progress(event)


def _is_blocked(run: DevelopmentRun) -> bool:
    return run.status is RunStatus.BLOCKED


def _deduplicate_verification_commands(
    commands: list[VerificationCommand],
) -> list[VerificationCommand]:
    unique: list[VerificationCommand] = []
    seen: set[tuple[str, ...]] = set()
    for command in commands:
        key = tuple(command.argv)
        if key not in seen:
            seen.add(key)
            unique.append(command)
    return unique


def _rejected_verifier_context(value: object) -> str:
    if not isinstance(value, list):
        return "verification_commands=[invalid list]"
    for index, item in enumerate(value):
        try:
            parse_proposed_commands([item])
        except VerificationError:
            return _verifier_entry_context(index, item)
    return "verification_commands=[invalid payload]"


def _verifier_entry_context(index: int, item: object) -> str:
    if not isinstance(item, dict):
        return f"verification_commands[{index}] category=[invalid] argv=[invalid]"
    claimed = item.get("category")
    if isinstance(claimed, str):
        try:
            category = CommandCategory(claimed).value
        except ValueError:
            category = "[invalid]"
    else:
        category = "[invalid]"
    raw_argv = item.get("argv")
    argv: list[str] = []
    if isinstance(raw_argv, list):
        for part in raw_argv:
            if not isinstance(part, str):
                return f"verification_commands[{index}] category={category} argv=[invalid]"
            argv.append(part)
    else:
        return f"verification_commands[{index}] category={category} argv=[invalid]"
    command = sanitized_command(argv) if argv else "[invalid]"
    return f"verification_commands[{index}] category={category} argv={command}"
