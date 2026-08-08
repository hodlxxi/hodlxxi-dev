# State model

`DevelopmentRun` in `src/hodl_dev/models.py` is the authoritative schema. The current
`schema_version` is `1`; loaders reject missing, unknown, or incompatible fields.

## Durable fields

| Group | Fields |
| --- | --- |
| Identity | `schema_version`, `run_id`, `objective` |
| Source boundary | `repository`, `base_branch`, `base_sha` |
| Workspace boundary | `workspace_path`, `workspace_branch` |
| Approved work | `acceptance_criteria`, `scope`, `allowed_files`, `forbidden_actions` |
| Routing | `current_phase`, `iteration`, `status` |
| Evidence | `changed_files`, `verification_results`, `failures`, `risks`, `review_result` |
| Gates | `blockers` |
| Assurance | `security_sensitive`, `verification_profile` |

Phases and statuses are string enums. Verification and review use the three-valued
`PASS`, `FAIL`, and `UNKNOWN` outcome enum. A security-sensitive run changes its
verification profile to `ENHANCED`; only evidence explicitly marked enhanced is
effective.

Verification evidence belongs to an iteration. After `REPAIR`, the iteration
increments, so stale evidence from an earlier iteration cannot pass the next
`VERIFY` gate.

## Persistence

`RunStore` keeps one JSON file per run and supports create, checkpoint save, load, and
resume. Run IDs are restricted before path construction to prevent traversal. Writes
are atomic on the local filesystem and files are created with owner-only permissions.

The schema contains no credential, token, key, or arbitrary metadata field. Strict
unknown-field rejection limits accidental state expansion. Objectives, evidence
summaries, and commands are persisted verbatim, so callers must keep those inputs
secret-free; the CLI never asks for a secret.

Schema changes require a new version and an explicit migration or compatibility
decision. Silently accepting a newer schema is forbidden.
