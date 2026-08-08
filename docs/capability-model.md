# Capability model

`PolicyEngine` is an explicit allowlist with default deny. A decision is `ALLOW`,
`REQUIRE_HUMAN_APPROVAL`, or `BLOCK`. Anything code cannot classify as allowed is
blocked; uncertainty is never approval.

## Autonomous development capabilities

The following are allowed only within the isolated development boundary:

- repository and git-history inspection
- objective decomposition and acceptance-criteria/scope proposals
- isolated worktree creation and in-scope file modification
- local safe tests, lint, static checks, diagnosis, repair, and regression tests
- independent development review
- security-sensitive development with enhanced verification and review
- local commits and PR preparation as policy capabilities reserved for future versions

V0 does not implement commit, push, or PR operations even though those local/future
capabilities are classified. Classifying an action does not create an execution node.

## Human-gated capabilities

Merge; staging or production deployment; real staging or production migrations;
destructive real database operations; Bitcoin spending; Lightning payments;
private-key access; custody-affecting operations; operator-identity mutation; and
release-authority mutation are outside autonomous authority.

V0 returns the corresponding human gate and moves the development run to `BLOCKED`.
It has no approval-consumption or execution path for these actions. See
[`human-gates.md`](human-gates.md).

## Scope enforcement

`allowed_files` is the approved repository-relative glob allowlist. Before a write,
the executor must submit the complete requested file set to `enforce_scope`.
Absolute paths, parent traversal, and any unmatched material file produce a blocker:

```text
SCOPE_EXPANSION_REQUIRES_OPERATOR_APPROVAL
```

Scope is not broadened automatically. A later operator workflow must create a new
approved checkpoint; V0 intentionally provides no unblock shortcut.

## Security-sensitive work

Auth and security-sensitive development is allowed in the worktree. Enforcing the
`security_sensitive_development` capability records a high risk and changes the run
to `ENHANCED`. Standard evidence then has an effective outcome of `UNKNOWN`.
Development continues only when enhanced verification and enhanced review both pass.
