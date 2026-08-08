# HODLXXI Development Control Plane

This repository is the external development orchestrator for HODLXXI product
repositories. It is not product/runtime code, has no production integration, and
does not hold production credentials.

V0 turns an objective into a durable, isolated development run with deterministic
routing and explicit policy gates. It deliberately uses a structured checkpoint
adapter rather than a coding agent. Code owns permissions, transitions, and terminal
states; future agents may only supply structured evidence.

## Install and verify

Python 3.11 or newer is required.

```bash
python -m pip install -e '.[dev]'
ruff format --check .
ruff check .
mypy
pytest
```

## CLI

Create a run and an isolated git worktree. The durable run begins at `INSPECT`.

```bash
hodl-dev run \
  --repo /path/to/Universal-Bitcoin-Identity-Layer \
  --objective "Implement profile MVP"
```

Inspect or advance a saved run:

```bash
hodl-dev status <run-id>
hodl-dev resume <run-id>
```

Each resume advances at most one deterministic edge. At `VERIFY` or `REVIEW`,
explicit evidence is required:

```bash
hodl-dev resume <run-id> --result PASS --summary "Local suite passed"
```

`UNKNOWN` and missing evidence never become `READY_FOR_PR`. The default state root
is `$HODL_DEV_STATE_DIR`, then `$XDG_STATE_HOME/hodlxxi-dev`, then
`~/.local/state/hodlxxi-dev`. The state root and worktrees must remain outside the
protected source checkout.

The architecture, state contract, policy gates, lifecycle, and deferred roadmap are
authoritative in [`docs/`](docs/architecture.md).
