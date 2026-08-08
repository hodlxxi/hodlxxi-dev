# HODLXXI Development Control Plane

`hodlxxi-dev` is the external development orchestrator for HODLXXI product
repositories. It is not product/runtime code, has no production integration, and
does not hold or pass production credentials.

V1 turns an objective into a durable autonomous development run in an isolated git
worktree:

```text
INSPECT -> SCOPE -> PLAN -> IMPLEMENT -> VERIFY
                                      FAIL -> DIAGNOSE -> REPAIR -> VERIFY
                                      PASS -> REVIEW
                                              FAIL -> REPAIR
                                              PASS -> READY_FOR_PR
```

Deterministic Python code remains authoritative for permissions, scope, routing,
verification evidence, human gates, worktree identity, repair limits, and terminal
status. The coding agent may inspect, reason, and edit only inside the assigned
worktree. V1 never commits, pushes, creates a PR, merges, or deploys.

## Requirements and verification

Python 3.11 or newer, git, and Linux Landlock/user-network-namespace support are
required for real execution. The initial real backend is the locally installed
Codex CLI using documented non-interactive `codex exec`; authenticate it separately
with `codex login`. Codex credentials and arbitrary parent environment variables are
not copied into run state or repository command environments.

```bash
python -m pip install -e '.[dev]'
ruff format --check .
ruff check .
mypy
pytest
pip check
git diff --check
```

## CLI

Create the isolated worktree and run autonomously to `READY_FOR_PR` or `BLOCKED`:

```bash
hodl-dev run \
  --repo /path/to/product-repository \
  --objective "Implement profile MVP"
```

Inspect, continue, or explicitly clean up a terminal run:

```bash
hodl-dev status <run-id>
hodl-dev resume <run-id>
hodl-dev cleanup <run-id>
```

`resume` revalidates the exact source checkout, base branch/SHA, worktree root,
worktree registration, shared git directory, run branch, HEAD, and protected-source
fingerprint before invoking an agent. `cleanup` accepts terminal runs only, removes
the exact recorded orchestrator-owned worktree and unchanged run branch, and keeps
the durable state/evidence document.

Human-readable progress and a concise recent trace are the defaults. Add `--json`
for machine-readable output. Repair limits and subprocess deadlines are configurable
with `--max-repairs`, `--agent-timeout`, and `--verify-timeout`.

The V0 checkpoint path remains available only for deterministic tests and recovery:

```bash
hodl-dev run --executor checkpoint --repo /path/to/repo --objective "Inspect"
hodl-dev resume <run-id> --result PASS --summary "externally observed evidence"
```

Missing/`UNKNOWN` evidence never becomes `READY_FOR_PR`. A normal V1 run does not
accept an agent's prose claim that tests passed: the orchestrator executes allowlisted
argv-form verifier commands without a shell, captures bounded/redacted evidence, and
derives PASS only from actual zero exit codes.

The default state root is `$HODL_DEV_STATE_DIR`, then
`$XDG_STATE_HOME/hodlxxi-dev`, then `~/.local/state/hodlxxi-dev`. State and worktrees
must remain outside the protected source checkout. See [`docs/`](docs/architecture.md)
for the authoritative architecture, schema, gates, and lifecycle.
