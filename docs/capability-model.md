# Capability model

`PolicyEngine` is an explicit allowlist with default deny. A decision is `ALLOW`,
`REQUIRE_HUMAN_APPROVAL`, or `BLOCK`. Anything deterministic code cannot classify as
allowed is blocked; uncertainty is never approval.

## Autonomous V1 development capabilities

The following are allowed only inside the validated isolated worktree:

- repository and git-history inspection;
- objective decomposition and acceptance-criteria/scope proposals;
- in-scope file modification;
- local safe tests, lint, type/static checks, diagnosis, repair, and regression tests;
- independent read-only development review; and
- security-sensitive development with enhanced verification and review.

The policy classification alone never executes an action. Agent structured
`requested_actions` and observed command events are checked before routing. Git
metadata mutations, external download commands, unknown actions, and V2 actions are
blocked.

## Deferred and human-gated authority

Local commit, push, PR preparation, and PR creation are explicit
`V2_ACTION_NOT_AVAILABLE` blockers in V1.

Merge; staging/production deployment; real staging/production migrations;
destructive real database operations; Bitcoin spending; Lightning payments;
private-key access; custody-affecting operations; operator-identity mutation; and
release-authority mutation require their deterministic human gate and block this
development run. V1 has no approval-consumption or execution path for them.

## Scope enforcement

SCOPE establishes `allowed_files` once from repository-relative paths/globs. Empty,
absolute, parent-traversing, `.git`, leading-wildcard, and repository-wide patterns
are rejected. After every edit and before every verification, git-derived actual
changed files are checked with `enforce_scope`; model-reported changed files are
never authoritative.

Any material file outside the allowlist creates:

```text
SCOPE_EXPANSION_REQUIRES_OPERATOR_APPROVAL
```

The run becomes terminal `BLOCKED`; V1 has no silent expansion or unblock shortcut.

## Security-sensitive work

Auth/security development is allowed in isolation. Deterministic keyword/path
detection and an agent's upward-only security flag can enforce the
`security_sensitive_development` capability. It records a high risk and changes the
profile to `ENHANCED`.

Enhanced verification requires actual passing tests plus a distinct passing check
(the orchestrator always includes `git diff --check`). Review uses a fresh read-only
session and is marked enhanced by the orchestrator, not by model prose. Standard
evidence has effective outcome `UNKNOWN` for an enhanced run.
