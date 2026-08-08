"""Atomic local JSON persistence for development runs."""

from __future__ import annotations

import json
import os
from pathlib import Path

from hodl_dev.errors import PersistenceError, StateValidationError
from hodl_dev.models import DevelopmentRun, validate_run_id


class RunStore:
    """Stores one schema-versioned JSON document per run."""

    def __init__(self, root: Path) -> None:
        self.root = root.expanduser().resolve()

    def create(self, run: DevelopmentRun) -> None:
        path = self.path_for(run.run_id)
        if path.exists():
            raise PersistenceError(f"run already exists: {run.run_id}")
        self.save(run)

    def save(self, run: DevelopmentRun) -> None:
        run.validate()
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        path = self.path_for(run.run_id)
        temporary = self.root / f".{run.run_id}.{os.getpid()}.tmp"
        try:
            descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                json.dump(run.to_dict(), handle, indent=2, sort_keys=True)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, path)
            directory_descriptor = os.open(self.root, os.O_RDONLY)
            try:
                os.fsync(directory_descriptor)
            finally:
                os.close(directory_descriptor)
        except OSError as exc:
            raise PersistenceError(f"could not save run {run.run_id}: {exc}") from exc
        finally:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass

    def load(self, run_id: str) -> DevelopmentRun:
        path = self.path_for(run_id)
        try:
            with path.open(encoding="utf-8") as handle:
                raw: object = json.load(handle)
        except FileNotFoundError as exc:
            raise PersistenceError(f"run not found: {run_id}") from exc
        except (OSError, json.JSONDecodeError) as exc:
            raise PersistenceError(f"could not load run {run_id}: {exc}") from exc
        try:
            run = DevelopmentRun.from_dict(raw)
        except StateValidationError as exc:
            raise PersistenceError(f"invalid state for run {run_id}: {exc}") from exc
        if run.run_id != run_id:
            raise PersistenceError(
                f"run id mismatch: requested {run_id}, state contains {run.run_id}"
            )
        return run

    def exists(self, run_id: str) -> bool:
        return self.path_for(run_id).exists()

    def path_for(self, run_id: str) -> Path:
        try:
            validate_run_id(run_id)
        except StateValidationError as exc:
            raise PersistenceError(str(exc)) from exc
        return self.root / f"{run_id}.json"
