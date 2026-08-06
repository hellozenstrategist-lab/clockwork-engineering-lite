# Threat model

Clockwork Engineering Lite is a local workflow starter.

## Assets

- case event history;
- evidence files;
- gate ordering and configuration;
- current case projection;
- idempotency records.

## Trusted

- the owning operating-system account;
- the Python process running Clockwork;
- the local filesystem and SQLite runtime during a transaction;
- the person or system assigning author/verifier identifiers.

## Defended against

- accidental gate skipping;
- self-approval on configured dual-control gates;
- duplicate retries with the same idempotency key, including concurrent identical local writers;
- reuse of an idempotency key for different input;
- missing or modified referenced artifacts;
- ordinary event mutation, reordering, and many chain breaks;
- silent reinterpretation after gate-configuration changes;
- malformed identifiers and artifact references.

## Not defended against

- an attacker controlling the owning OS account;
- an attacker who can rewrite the database, artifacts, and configuration consistently;
- malicious Python code running inside the same process;
- rollback or deletion of the entire local state directory or its final unanchored tail;
- false evidence supplied by a trusted worker;
- identity spoofing without an external authentication layer;
- remote source drift, because this starter does not fetch repositories;
- distributed races, replication faults, or Byzantine participants.

## Deployment guidance

- Run untrusted workers in separate processes or containers.
- Give workers a narrow adapter rather than direct database access.
- Back up the full state directory atomically.
- Add an external checkpoint witness before relying on the ledger against local administrator compromise.
- Authenticate author and verifier identities in any network service wrapper.
- Keep schedulers and external side effects outside the core clock.

## No external actions

The package contains no target scanner, network client, telemetry, credential manager, or submission transport. The synthetic demo is local-only.
