# Run lifecycle

## Creation and autonomous execution

`hodl-dev run`:

1. validates the objective and exact local git base;
2. creates a disjoint run branch/worktree under an external recorded root;
3. records the base SHA, source fingerprint, worktree identity, limits, and backend;
4. saves schema-v2 state at `INSPECT`; and
5. executes phases until `READY_FOR_PR` or `BLOCKED`.

```text
INSPECT -> SCOPE -> PLAN -> IMPLEMENT -> VERIFY
                                          | PASS -> REVIEW -- PASS -> READY_FOR_PR
                                          |            |
                                          |            +-- FAIL -> REPAIR
                                          |
                                          +-- FAIL -> DIAGNOSE -> REPAIR
                                                                  |
                                                                  +-> VERIFY
```

Every agent phase has a strict JSON response schema. INSPECT records repository
instructions/git/relevant-file findings. SCOPE sets the initial minimal file-pattern
allowlist and acceptance criteria. PLAN records ordered work. IMPLEMENT and REPAIR
may edit only the worktree. VERIFY is never delegated: the orchestrator classifies
and runs commands itself. DIAGNOSE receives the actual failing command evidence.
REVIEW starts a new read-only session and examines the actual diff and evidence.

## Failure and repair

A nonzero/timeout verifier result deterministically routes to DIAGNOSE. REPAIR may
apply a minimal in-scope edit, then routing increments `iteration`, invalidates stale
effective evidence, and returns to VERIFY. Review failures also route to REPAIR and
therefore require fresh verification.

Limits are durable and configurable. The run blocks on maximum repairs, repeated
identical failure fingerprints, repeated no-diff repairs, unsafe/no meaningful
verification, insufficient enhanced evidence, or an `UNKNOWN` review. Scope never
widens automatically.

## Resume, status, and cleanup

`status` reads durable state and recent trace without contacting an agent. `resume`
continues from the exact persisted phase after full worktree/source revalidation; it
does not require operator PASS/FAIL checkpoints in normal V1 operation.

Manual `--result` injection remains a checkpoint-only debug/recovery path. It cannot
override policy or worktree validation and `UNKNOWN` still does not advance.

`cleanup` is explicit, idempotent after success, and terminal-only. It revalidates
ownership and requires the run branch still equal the base SHA before force-removing
the exact dirty worktree and deleting that branch. It never targets the source
checkout, and it retains the run JSON and structured evidence. No BLOCKED evidence
is deleted automatically.

## Terminal meaning

`READY_FOR_PR` means implementation, actual local verification, and independent
review passed for the current iteration. It does not mean committed, pushed, PR
created, merged, released, or deployed. `BLOCKED` means deterministic code refused
to continue; neither state has an outgoing development edge.
