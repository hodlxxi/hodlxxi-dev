# Roadmap

The roadmap is descriptive; each version preserves deterministic default-deny
policy and keeps the Release Graph separate from development execution.

## V1 — real coding execution (implemented)

- Replaceable agent protocol with deterministic mock/checkpoint and Codex CLI backend
- Constrained non-interactive environment, Landlock worktree boundary, bounded output
- Full worktree identity, stale/tamper detection, resume, terminal-only cleanup
- Autonomous inspect/scope/plan/implement/verify/diagnose/repair/review loop
- Return-code-backed verification, bounded repair/repeat/no-progress controls
- Fresh independent review and `READY_FOR_PR` terminal state

## V2 — pull requests and CI

- Local commit, push, and PR creation
- GitHub CI watch
- CI diagnosis and repair loops

V2 must consume V1's already-passed diff/evidence without granting merge authority
to the coding executor.

## V3 — specialist assurance

- Independent specialist review
- HODLXXI read-only MCP and public-contract verification

## V4 — separate Release Graph

- A graph separate from development runs
- Explicit staging and production approval interrupts
- Merge and release authority that never leaks into the development executor

## V5 — improvement loop

- Trace analysis and evaluation suites
- Orchestrator improvement proposals for operator review

There is still no production Release Graph, credential store, deployment path, or
product runtime dependency in this package.
