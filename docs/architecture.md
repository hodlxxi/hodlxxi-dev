# Architecture

## Purpose and boundary

`hodlxxi-dev` is a development control plane outside HODLXXI product/runtime
repositories. Product repositories own their `AGENTS.md`, tests, architecture
contracts, and local invariants. This repository owns cross-repository run state,
isolation, policy, routing, and checkpoints.

V0 has no production or staging connector, credential field, merge operation,
deployment node, release graph, or product runtime dependency.

## Components

| Component | Authority |
| --- | --- |
| `models.py` | Versioned typed run schema and validation |
| `persistence.py` | Atomic local JSON create/save/load |
| `policy.py` | Allowlist, default deny, enhanced security checks, human gates |
| `workspace.py` | Protected-source inspection and isolated git worktree creation |
| `routing.py` | One-edge deterministic state transitions |
| `executor.py` | V0 structured checkpoint evidence; no LLM or command execution |
| `orchestrator.py` | Small application service joining the components |
| `cli.py` | `run`, `status`, and `resume` operations |

The dependency direction is inward: CLI and orchestration call deterministic domain
modules. Domain modules do not call an agent. Model output can never choose a
permission, bypass a gate, or declare a terminal state.

## Isolation

`hodl-dev run` reads the source repository's top level, branch, and base commit, then
creates a run-owned branch and git worktree under the external control-plane state
root. Source and workspace paths must be disjoint: the source itself, its ancestors,
and its descendants are rejected as run workspaces. Resume validates the worktree
root and branch before routing.

Git necessarily records the worktree and local branch in repository metadata. No
tracked file in the protected source checkout is written. V0 does not remove a
worktree automatically; automatic cleanup is deferred until lifecycle recovery is
designed.

## Execution adapter decision

V0 uses `DeterministicCheckpointAdapter`. It records explicit typed evidence only and
cannot run shell commands or make model calls. This keeps state, policy, routing, and
isolation testable before agent autonomy is introduced.

The current official options reviewed for V1 are:

- The [Codex SDK](https://learn.chatgpt.com/docs/codex-sdk) supports local Codex
  threads, resume, and filesystem sandbox presets. Its Python SDK is currently beta.
- [Agents SDK sandbox agents](https://developers.openai.com/api/docs/guides/agents/sandboxes)
  provide filesystem, commands, snapshots, and resumable sandbox state, but are also
  currently beta. Their harness/compute separation matches this architecture.
- The [Responses API shell tool](https://developers.openai.com/api/docs/guides/tools-shell)
  supports hosted or application-owned shell execution, with explicit guidance to
  sandbox and audit arbitrary commands.

None is a V0 dependency. V1 should place a pinned, replaceable adapter behind the
same policy and state boundaries, evaluate it against representative repositories,
and keep run state and approvals in the trusted harness rather than an agent
workspace.

## Failure model

- Invalid or unknown persisted schema is rejected.
- JSON checkpoints are written to a mode-`0600` temporary file, fsynced, and atomically
  replaced.
- Missing verification or review evidence is `UNKNOWN` and does not advance.
- Unknown actions and out-of-scope files block the run.
- Missing, relocated, or branch-mismatched worktrees stop resume before routing.
- `BLOCKED` and `READY_FOR_PR` are terminal in V0.
