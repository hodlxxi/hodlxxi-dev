"""Small application service joining state, persistence, isolation, and routing."""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

from hodl_dev.errors import PersistenceError, StateValidationError
from hodl_dev.executor import CheckpointEvidence, DeterministicCheckpointAdapter
from hodl_dev.models import SCHEMA_VERSION, DevelopmentRun, validate_run_id
from hodl_dev.persistence import RunStore
from hodl_dev.policy import DEFAULT_FORBIDDEN_ACTIONS
from hodl_dev.routing import Router, Transition
from hodl_dev.workspace import WorktreeManager


class DevelopmentOrchestrator:
    def __init__(
        self,
        store: RunStore,
        worktrees: WorktreeManager,
        router: Router | None = None,
        adapter: DeterministicCheckpointAdapter | None = None,
    ) -> None:
        self.store = store
        self.worktrees = worktrees
        self.router = router or Router()
        self.adapter = adapter or DeterministicCheckpointAdapter()

    def create_run(
        self,
        repository: Path,
        objective: str,
        *,
        base_ref: str = "HEAD",
        run_id: str | None = None,
    ) -> DevelopmentRun:
        identifier = run_id or str(uuid4())
        validate_run_id(identifier)
        if not objective.strip():
            raise StateValidationError("objective must not be empty")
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
            forbidden_actions=list(DEFAULT_FORBIDDEN_ACTIONS),
        )
        self.store.create(run)
        return run

    def status(self, run_id: str) -> DevelopmentRun:
        return self.store.load(run_id)

    def resume(
        self,
        run_id: str,
        evidence: CheckpointEvidence | None = None,
    ) -> tuple[DevelopmentRun, Transition]:
        run = self.store.load(run_id)
        self.worktrees.validate_run_workspace(run)
        self.adapter.apply(run, evidence)
        transition = self.router.advance(run)
        self.store.save(run)
        return run, transition
