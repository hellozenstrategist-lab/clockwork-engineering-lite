# Contributing

Contributions are welcome.

## Setup

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e .
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

## Design constraints

- Keep the public interface small.
- Preserve strict next-gate ordering.
- Keep external actions outside the core clock.
- Add behavior tests before changing a transition rule.
- Document new guarantees and limitations together.
- Never commit credentials, private paths, real campaign data, or sensitive evidence.

## Pull requests

Include:

1. the behavior being changed;
2. the test that proves it;
3. compatibility or migration notes;
4. any threat-model change.
