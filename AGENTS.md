# HODLXXI Development Control Plane

This repository owns cross-repository development orchestration only. Never move
general orchestration into a product repository or add product/runtime dependencies.

Authoritative locations:

- Architecture and boundaries: `docs/architecture.md`
- Durable schema: `src/hodl_dev/models.py` and `docs/state-model.md`
- Capabilities and gates: `src/hodl_dev/policy.py`, `docs/capability-model.md`, and
  `docs/human-gates.md`
- Routing: `src/hodl_dev/routing.py` and `docs/run-lifecycle.md`
- Isolation: `src/hodl_dev/workspace.py`
- Roadmap and deferred features: `docs/roadmap.md`

Required checks:

```bash
ruff format --check .
ruff check .
mypy
pytest
```

Preserve default-deny policy, strict schema versioning, worktree isolation, and
`UNKNOWN != PASS`. Do not add merge, deployment, production access, credential
storage, or a release graph to V0.
