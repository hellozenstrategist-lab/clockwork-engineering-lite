# Architecture

## The problem

Automation loops optimize repetition. They do not, by themselves, establish that a result is correct, reproducible, independently reviewed, or ready to ship.

Clockwork Engineering Lite adds a separate logical clock:

- the **loop** decides when to run work again;
- the **clock** decides what evidence must exist before confidence advances.

A loop may execute one hundred times while the clock remains at the first gate. Activity is not maturity.

## Public module

The core is intentionally one deep module:

```python
Clockwork.initialize(root, config=...)
Clockwork(root)
clock.create_case(...)
clock.add_evidence(...)
clock.tick(...)
clock.rewind(...)
clock.show(...)
clock.verify()
```

Callers do not need to know the SQLite schema, artifact layout, event hashing, or projection logic.

## Structures

### Case

A case binds:

- a safe case identifier;
- a source reference supplied by the user;
- the hash of the gate configuration active at creation;
- the current gate projection.

### Event ledger

Writes append one of four public event shapes:

- `case_created`
- `evidence_added`
- `gate_passed`
- `clock_rewound`

Each event contains the previous event hash for its case. Current status is a projection checked against the event history.

### Artifact store

Evidence bytes are copied to:

```text
<root>/artifacts/sha256/<digest>
```

Receipts refer to `sha256:<digest>`. Clock advancement fails when referenced evidence is absent or altered.

### Gate configuration

The default clock is:

```text
scope -> reachability -> proof -> falsification -> impact -> release
```

Gate names and dual-control requirements are configurable under schema version 1. Unknown root or gate fields fail closed. Existing cases remain bound to the configuration hash they started with.

## Transition invariants

A tick is accepted only when:

1. the case exists;
2. its gate configuration is still current;
3. the requested gate is exactly the next gate;
4. at least one referenced artifact exists and matches its digest;
5. the receipt has an author, verifier, note, and idempotency key;
6. dual-control gates use different author and verifier identifiers;
7. the idempotency key is unused or represents the exact same request.

A rewind is evidence-backed and dual-controlled. It appends a correction event, moves only to an earlier gate, and preserves every prior receipt. The reserved `START` target invalidates the first gate and returns the projection to its pre-gate state.

## Data flow

```mermaid
flowchart TD
    L[Worker loop] --> F[Evidence file]
    F --> A[Content-addressed artifact]
    A --> E[Append evidence event]
    E --> T[Submit gate receipt]
    T --> O{Exactly next gate?}
    O -- No --> R[Reject]
    O -- Yes --> D{Dual control satisfied?}
    D -- No --> R
    D -- Yes --> G[Append gate event]
    G --> P[Advance projection one step]
    P --> V[Verify event chain and artifacts]
```

## Storage layout

```text
<root>/
├── config.json
├── clockwork.db
└── artifacts/
    └── sha256/
        └── <digest>
```

The whole directory is one backup and recovery set.

## Extension seams

Useful extensions can sit outside the core interface:

- schedulers that run loops;
- repository adapters that produce source references;
- CI adapters that write evidence files;
- dashboards built from `show()` output;
- remote or hardware-backed checkpoint witnesses;
- authenticated services that isolate untrusted workers from the local database.

Do not add network side effects to `tick()`. Evidence progression and external execution should remain separate.

## Design rules

1. Events are truth; summaries are rebuildable views.
2. The clock advances one gate at a time.
3. Evidence is content-addressed before it is referenced.
4. Cases are bound to source and workflow configuration.
5. Critical review can require two identities.
6. Idempotency protects retries from duplicate writes.
7. External side effects remain outside the clock.
8. Local verification is useful, but local hashes are not distributed trust.
9. Corrections rewind projections; they never delete evidence history.
