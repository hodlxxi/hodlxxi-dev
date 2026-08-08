# Architecture

## Purpose and boundary

`hodlxxi-dev` is a development control plane outside HODLXXI product/runtime
repositories. Product repositories own their `AGENTS.md`, tests, architecture
contracts, and local invariants. This repository owns cross-repository run state,
isolation, policy, deterministic routing, agent execution, and evidence.

V1 has no production or staging connector, credential field, commit/push/PR
operation, merge operation, deployment node, release graph, or product runtime
dependency.

## Components and authority

| Component | Authority |
| --- | --- |
| `models.py` | Strict schema-v2 state, v1 migration, and validation |
| `persistence.py` | Atomic local JSON create/save/load |
| `policy.py` | Allowlist, default deny, enhanced assurance, human gates |
| `workspace.py` | Worktree creation, identity/fingerprint checks, diff evidence, cleanup |
| `routing.py` | One-edge deterministic state transitions |
| `executor.py` | Replaceable protocol, deterministic mock/checkpoint, Codex CLI adapter |
| `sandbox.py` | Landlock write confinement and network-namespace capability checks |
| `verification.py` | Safe command classification and return-code-backed evidence |
| `phases.py` | Strict agent response schemas and bounded phase prompts |
| `orchestrator.py` | Autonomous phase handlers and bounded repair/review loop |
| `cli.py` | `run`, `status`, `resume`, and `cleanup` operations |

The dependency direction remains inward. Model output cannot choose a permission,
broaden scope, route a phase, manufacture verifier evidence, bypass a gate, or set a
terminal status.

## Real executor decision

The initial backend wraps the locally available Codex CLI, not a beta SDK. Official
OpenAI documentation defines [`codex exec` non-interactive mode](https://learn.chatgpt.com/docs/non-interactive-mode)
with explicit sandbox, JSONL, output-schema, and resume support. The
[Codex SDK](https://learn.chatgpt.com/docs/codex-sdk) is replaceable behind the same
protocol, but the Python package is beta and was not installed on the implementation
host. The CLI adapter adds no runtime dependency and does not invent an unsupported
API.

Each invocation:

- uses argv execution without a shell and `cwd` equal to the assigned worktree;
- revalidates branch, base SHA, worktree identity, and protected source before/after;
- uses Codex `read-only` or `workspace-write`, never full access;
- disables interactive approvals, user config, and exec-policy rules for a controlled
  automation stack while still requiring repository `AGENTS.md` instructions;
- gives model-generated commands a fixed environment with `inherit = "none"`;
- passes saved Codex authentication only to the Codex parent process through
  `CODEX_HOME`, never into the generated shell environment or run state;
- recognizes only the managed Codex runtime under `CODEX_HOME` as the trusted
  sandbox launcher, allowing its own bubblewrap-based `read-only`/`workspace-write`
  sandbox to initialize; custom/test executables remain outer-Landlock-confined;
- captures stdout/stderr in bounded files, persists only redacted summaries/digests,
  enforces a timeout, and kills the process group on expiry; and
- persists only an opaque session ID. Review forces a fresh, distinct session.

## Worktree and verifier isolation

Creation binds `run_id -> workspace root -> worktree -> run branch -> base SHA`.
Resume additionally verifies the protected source top level and fingerprint, shared
git common directory, git worktree registration, unchanged base ref, exact branch,
and unchanged worktree HEAD. Uncommitted worktree edits are expected; a commit or
branch mutation is tampering and blocks the run.

Managed Codex agent commands run in the CLI's explicit `read-only` or
`workspace-write` sandbox. Only that trusted runtime may launch without the outer
Landlock layer because Landlock would prevent bubblewrap's UID-map setup; exact
worktree/source validation still runs before and after every turn. Custom executable
adapters remain outer-Landlock-confined.

Deterministic verifier commands enter a new user/network namespace first, then a
trusted shim applies Landlock before repository code starts. They receive no
inherited secrets, no general network namespace, no shell, and write access only to
the worktree and a dedicated temporary directory. This permits local build/test
caches while protecting the source checkout and control-plane state.

## Failure model

- Invalid or unknown schema fields are rejected; schema v1 has one explicit migration.
- Checkpoints are mode `0600`, fsynced, and atomically replaced.
- Missing, nonzero, timed-out, insufficient-enhanced, or `UNKNOWN` evidence is not PASS.
- Unknown/deferred actions, dangerous commands, and out-of-scope files block the run.
- Missing, relocated, stale-base, source-changed, committed, or branch-mismatched
  worktrees become durable `INVALID_WORKTREE` blockers on resume.
- Identical failures, no-progress repairs, maximum repair iterations, agent timeouts,
  and executor failures become structured blockers.
- `BLOCKED` and `READY_FOR_PR` are terminal. Cleanup is explicit and terminal-only.
