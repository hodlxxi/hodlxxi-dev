# State model

`DevelopmentRun` in `src/hodl_dev/models.py` is authoritative. V1 uses
`schema_version = 2`; loaders reject missing, unknown, or unsupported fields. There
is one exact schema-v1-to-v2 migration with fail-closed unknown-field checks. A v1
run establishes its previously absent protected-source fingerprint at the first
successful workspace revalidation.

## Durable fields

| Group | Fields |
| --- | --- |
| Identity | `schema_version`, `run_id`, `objective` |
| Source | `repository`, `base_branch`, `base_sha`, `protected_source_digest` |
| Workspace | `workspace_root`, `workspace_path`, `workspace_branch`, `workspace_state`, `cleanup_at` |
| Approved work | `acceptance_criteria`, `scope`, `allowed_files`, `forbidden_actions`, `implementation_plan` |
| Routing | `current_phase`, `iteration`, `status` |
| Agent | `executor_backend`, opaque primary/reviewer session IDs, `inspection` |
| Verification | validated argv commands, aggregate results, per-command evidence |
| Failure/repair | failures, diagnoses, fingerprints, progress counters, repair limits |
| Review | outcome, iteration, independent backend/session, structured findings |
| Assurance | risks, `security_sensitive`, `verification_profile` |
| Observability | bounded, sequenced `trace` events |

Per-command evidence contains a category, sanitized command representation, return
code or timeout, duration, PASS/FAIL, SHA-256 output digest, and bounded redacted
summary. PASS command evidence is structurally invalid unless the return code is
zero and it did not time out.

`verification_commands` retains only validated SCOPE/PLAN proposals. Repository-derived
defaults are recomputed for each VERIFY iteration, combined with those persisted proposals,
and recorded as per-command result evidence without being promoted to persisted authority.

Verification evidence belongs to an iteration. `REPAIR -> VERIFY` increments the
iteration and resets review, so earlier verification remains historical but is not
effective. A review is effective only for the current iteration and only when marked
independent. Enhanced runs require both enhanced verifier evidence and enhanced
independent review.

## Persistence and secrets

`RunStore` keeps one JSON document per run. Run IDs are restricted before path
construction. Writes are owner-only and atomic on the local filesystem.

The schema has no credential, token, key, environment dump, arbitrary metadata, raw
agent transcript, or unbounded command-output field. Codex session IDs are opaque
identifiers, not credentials. Agent/executor summaries are redacted and bounded
before persistence. Operator-provided objectives and manual recovery summaries are
still persisted, so operators must keep those inputs secret-free.

Schema changes require a new version and an explicit migration/compatibility
decision. Silently accepting a newer schema remains forbidden.
