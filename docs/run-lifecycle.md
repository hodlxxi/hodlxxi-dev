# Run lifecycle

## Creation

`hodl-dev run` performs only deterministic setup:

1. Validate the objective and inspect the local git repository.
2. Capture the protected source path, base branch, and exact base SHA.
3. Create a disjoint run branch and git worktree.
4. Save schema-versioned JSON state at `INSPECT` with status `ACTIVE`.

The run then follows this graph, one checkpoint per resume:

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

At `VERIFY` and `REVIEW`, absent or `UNKNOWN` evidence leaves the run in place.
`REPAIR -> VERIFY` increments `iteration` and invalidates earlier verification for
routing purposes. Any blocker routes to terminal `BLOCKED`.

## V0 checkpoint semantics

`resume` advances exactly one edge. Preparatory checkpoints (`INSPECT`, `SCOPE`,
`PLAN`, `IMPLEMENT`, `DIAGNOSE`, and `REPAIR`) are deterministic acknowledgements in
V0. A future executor will perform and record the associated work before asking the
router to advance.

At evidence gates, use structured input:

```bash
hodl-dev resume <run-id> --result FAIL --summary "pytest: one regression"
hodl-dev resume <run-id>                         # DIAGNOSE -> REPAIR
hodl-dev resume <run-id>                         # REPAIR -> VERIFY, iteration + 1
hodl-dev resume <run-id> --result PASS --summary "pytest: all passed"
```

For an enhanced run, add `--enhanced` only when the evidence actually satisfies the
enhanced verification/review procedure.

## Terminal meaning

`READY_FOR_PR` means local development evidence and review passed. It does not mean
committed, pushed, merged, released, or deployed. `BLOCKED` means code refused to
continue without a new operator-controlled workflow. Neither terminal has an
outgoing V0 edge.
