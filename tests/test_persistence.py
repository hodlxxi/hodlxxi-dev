from __future__ import annotations

import json
import stat
from collections.abc import Callable
from pathlib import Path

import pytest

from hodl_dev.errors import PersistenceError, StateValidationError
from hodl_dev.models import SCHEMA_VERSION, DevelopmentRun, Phase, VerificationPolicy
from hodl_dev.persistence import RunStore
from hodl_dev.routing import Router


def test_state_survives_save_and_reload(
    tmp_path: Path, run_factory: Callable[[], DevelopmentRun]
) -> None:
    store = RunStore(tmp_path / "runs")
    run = run_factory()
    run.acceptance_criteria = ["A deterministic test passes"]
    run.scope = ["router"]
    run.allowed_files = ["src/hodl_dev/routing.py"]
    run.current_phase = Phase.PLAN

    store.create(run)
    loaded = store.load(run.run_id)

    assert loaded == run
    assert stat.S_IMODE(store.path_for(run.run_id).stat().st_mode) == 0o600


def test_explicit_only_survives_to_dict_from_dict(
    run_factory: Callable[[], DevelopmentRun],
) -> None:
    run = run_factory()
    run.verification_policy = VerificationPolicy.EXPLICIT_ONLY

    restored = DevelopmentRun.from_dict(run.to_dict())

    assert restored.verification_policy is VerificationPolicy.EXPLICIT_ONLY


def test_resumed_state_continues_from_persisted_phase(
    tmp_path: Path, run_factory: Callable[[], DevelopmentRun]
) -> None:
    store = RunStore(tmp_path / "runs")
    run = run_factory()
    run.current_phase = Phase.DIAGNOSE
    store.create(run)

    resumed = store.load(run.run_id)
    transition = Router().advance(resumed)
    store.save(resumed)

    assert transition.from_phase is Phase.DIAGNOSE
    assert store.load(run.run_id).current_phase is Phase.REPAIR


def test_unknown_schema_field_is_rejected(
    tmp_path: Path, run_factory: Callable[[], DevelopmentRun]
) -> None:
    store = RunStore(tmp_path / "runs")
    run = run_factory()
    store.create(run)
    path = store.path_for(run.run_id)
    data = json.loads(path.read_text(encoding="utf-8"))
    data["api_token"] = "must-never-be-stored"
    path.write_text(json.dumps(data), encoding="utf-8")

    with pytest.raises(PersistenceError, match="unknown fields"):
        store.load(run.run_id)


def test_unknown_nested_schema_field_is_rejected(
    tmp_path: Path, run_factory: Callable[[], DevelopmentRun]
) -> None:
    store = RunStore(tmp_path / "runs")
    run = run_factory()
    store.create(run)
    path = store.path_for(run.run_id)
    data = json.loads(path.read_text(encoding="utf-8"))
    data["review_result"]["credential"] = "must-never-be-stored"
    path.write_text(json.dumps(data), encoding="utf-8")

    with pytest.raises(PersistenceError, match="unknown fields"):
        store.load(run.run_id)


def test_run_id_cannot_escape_store(tmp_path: Path) -> None:
    store = RunStore(tmp_path / "runs")

    with pytest.raises(PersistenceError):
        store.load("../../outside")


def test_state_rejects_source_as_workspace(
    run_factory: Callable[[], DevelopmentRun],
) -> None:
    run = run_factory()
    run.workspace_path = run.repository

    with pytest.raises(StateValidationError, match="must be disjoint"):
        run.validate()


def test_schema_v1_has_explicit_strict_migration(
    tmp_path: Path, run_factory: Callable[[], DevelopmentRun]
) -> None:
    store = RunStore(tmp_path / "runs")
    store.root.mkdir(parents=True)
    run = run_factory()
    run.workspace_path = str((tmp_path / run.run_id).resolve())
    raw = run.to_dict()
    raw["schema_version"] = 1
    for field in (
        "workspace_root",
        "protected_source_digest",
        "verification_commands",
        "diagnoses",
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
        "verification_policy",
        "trace",
        "workspace_state",
        "cleanup_at",
    ):
        raw.pop(field)
    raw["review_result"] = {"outcome": "UNKNOWN", "summary": "", "enhanced": False}
    store.path_for("test-run").write_text(json.dumps(raw), encoding="utf-8")

    migrated = store.load("test-run")

    assert migrated.schema_version == SCHEMA_VERSION
    assert migrated.executor_backend == "checkpoint"
    assert migrated.verification_policy is VerificationPolicy.REPOSITORY_DEFAULTS
    assert migrated.workspace_root == str(Path(migrated.workspace_path).parent)


def test_schema_v2_migrates_to_repository_defaults(
    tmp_path: Path, run_factory: Callable[[], DevelopmentRun]
) -> None:
    store = RunStore(tmp_path / "runs")
    store.root.mkdir(parents=True)
    raw = run_factory().to_dict()
    raw["schema_version"] = 2
    raw.pop("verification_policy")
    store.path_for("test-run").write_text(json.dumps(raw), encoding="utf-8")

    migrated = store.load("test-run")

    assert migrated.schema_version == SCHEMA_VERSION
    assert migrated.verification_policy is VerificationPolicy.REPOSITORY_DEFAULTS


def test_schema_v2_migration_rejects_unknown_fields(
    run_factory: Callable[[], DevelopmentRun],
) -> None:
    raw = run_factory().to_dict()
    raw["schema_version"] = 2
    raw.pop("verification_policy")
    raw["agent_verification_policy"] = "explicit-only"

    with pytest.raises(StateValidationError, match="unknown fields"):
        DevelopmentRun.from_dict(raw)
