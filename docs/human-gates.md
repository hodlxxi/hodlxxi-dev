# Human gates

Human gates identify authority that the development graph does not possess. They are
durable blockers, not prompts that an agent can approve for itself.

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

On a required gate, V0 appends a typed blocker and atomically sets both phase and
status to `BLOCKED`. There is no `approve`, `merge`, or `deploy` CLI command and no
production connector. Approval interrupts belong to the separate Release Graph
planned for V4. Development scope approval may be added earlier as an explicit,
audited state revision, but it must never silently clear a blocker.
