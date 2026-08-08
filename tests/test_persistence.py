from __future__ import annotations

import json
import stat
from collections.abc import Callable
from pathlib import Path

import pytest

from hodl_dev.errors import PersistenceError, StateValidationError
from hodl_dev.models import DevelopmentRun, Phase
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
