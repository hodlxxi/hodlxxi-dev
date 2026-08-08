# Human gates

Human gates identify authority the development graph does not possess. They are
durable blockers, never prompts that an agent can approve for itself.

| Gate | Examples |
| --- | --- |
| `MERGE_APPROVAL` | Merge a PR or branch |
| `DEPLOY_APPROVAL` | Staging or production deployment |
| `DATABASE_MIGRATION_APPROVAL` | Real staging/production migration or destructive DB action |
| `VALUE_TRANSFER_APPROVAL` | Bitcoin spend, Lightning payment, custody-affecting operation |
| `KEY_ACCESS_APPROVAL` | Private-key access |
| `AUTHORITY_MUTATION_APPROVAL` | Operator identity or release authority changes |
| `SCOPE_EXPANSION_APPROVAL` | Material files/components outside approved scope |
| `UNKNOWN_ACTION_APPROVAL` | Action absent from the allowlist |

On a required gate, V1 appends a typed blocker and atomically sets phase/status to
`BLOCKED`. There is no `approve`, `commit`, `push`, `pr`, `merge`, or `deploy` CLI
command and no production connector.

Security-sensitive implementation is not a human gate: it proceeds autonomously in
the worktree with enhanced verifier evidence and independent review. Scope approval
may later become an explicit audited state revision, but must never silently clear a
blocker. Release authority remains in the separate future Release Graph.
