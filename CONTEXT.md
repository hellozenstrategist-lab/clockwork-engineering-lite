# Domain and test seams

Clockwork Engineering Lite separates two ideas:

- A **loop** repeats work.
- An **evidence clock** advances a case only when the next ordered gate has evidence and review.

Public interfaces under test:

1. `Clockwork.initialize()` / `Clockwork(...)`
2. `create_case()`
3. `add_evidence()`
4. `tick()`
5. `rewind()`
6. `show()` / `verify()`
7. the `clockwork-lite` command-line interface

The SQLite schema, artifact layout, event hashing, and projections are implementation details behind those seams.
