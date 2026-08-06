from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from .core import Clockwork, ClockworkError


def _print(value: Any, *, stream: Any = sys.stdout) -> None:
    print(json.dumps(value, indent=2, sort_keys=True), file=stream)


def parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(
        prog="clockwork-lite",
        description="Local evidence clock for repeatable engineering loops",
    )
    top.add_argument(
        "--root",
        default=os.environ.get("CLOCKWORK_LITE_ROOT", ".clockwork"),
        help="local state directory (default: .clockwork)",
    )
    commands = top.add_subparsers(dest="command", required=True)

    init = commands.add_parser("init", help="initialize a local Clockwork state directory")
    init.add_argument("--config", help="optional JSON gate configuration")

    create = commands.add_parser("case-create", help="create a source-pinned case")
    create.add_argument("--case", required=True)
    create.add_argument("--source", required=True)
    create.add_argument("--actor", default="operator")
    create.add_argument("--idempotency", required=True)

    evidence = commands.add_parser("evidence-add", help="copy a file into the evidence store")
    evidence.add_argument("--case", required=True)
    evidence.add_argument("--file", required=True)
    evidence.add_argument("--note", required=True)
    evidence.add_argument("--actor", default="worker")
    evidence.add_argument("--idempotency", required=True)

    tick = commands.add_parser("tick", help="advance exactly the next evidence gate")
    tick.add_argument("--case", required=True)
    tick.add_argument("--gate", required=True)
    tick.add_argument("--evidence", action="append", required=True)
    tick.add_argument("--author", required=True)
    tick.add_argument("--verifier", required=True)
    tick.add_argument("--note", required=True)
    tick.add_argument("--idempotency", required=True)

    rewind = commands.add_parser("rewind", help="append a correction and move to an earlier gate")
    rewind.add_argument("--case", required=True)
    rewind.add_argument("--to-gate", required=True)
    rewind.add_argument("--evidence", action="append", required=True)
    rewind.add_argument("--author", required=True)
    rewind.add_argument("--verifier", required=True)
    rewind.add_argument("--reason", required=True)
    rewind.add_argument("--idempotency", required=True)

    show = commands.add_parser("show", help="show a case projection")
    show.add_argument("--case", required=True)

    commands.add_parser("verify", help="verify event chains, artifacts, and projections")
    commands.add_parser("demo", help="run a synthetic local end-to-end demonstration")
    return top


def _load_config(path: str | None) -> dict[str, Any] | None:
    if path is None:
        return None
    value = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise TypeError("config root must be an object")
    return value


def _demo(root: Path) -> dict[str, Any]:
    observation = root / "demo-observation.txt"
    observation.parent.mkdir(parents=True, exist_ok=True)
    if not observation.exists():
        observation.write_text("synthetic local observation\n", encoding="utf-8")
    with Clockwork.initialize(root) as clock:
        clock.create_case(
            case_id="DEMO-CASE",
            source_ref="synthetic:local-demo",
            actor="operator",
            idempotency_key="demo-create",
        )
        artifact = clock.add_evidence(
            case_id="DEMO-CASE",
            file=observation,
            note="synthetic demonstration evidence",
            actor="worker",
            idempotency_key="demo-evidence",
        )
        for gate in clock.gates:
            name = str(gate["name"])
            clock.tick(
                case_id="DEMO-CASE",
                gate=name,
                evidence_refs=(artifact["ref"],),
                author="worker",
                verifier="reviewer",
                note=f"synthetic {name} receipt",
                idempotency_key=f"demo-tick-{name}",
            )
        return {
            "case": clock.show("DEMO-CASE"),
            "verification": clock.verify(),
            "network_action_performed": False,
            "submission_performed": False,
        }


def run(arguments: argparse.Namespace) -> dict[str, Any]:
    root = Path(arguments.root).expanduser()
    if arguments.command == "init":
        with Clockwork.initialize(root, config=_load_config(arguments.config)) as clock:
            return {"ok": True, "root": str(clock.root), "gates": list(clock.gates)}
    if arguments.command == "demo":
        return _demo(root)
    with Clockwork(root) as clock:
        if arguments.command == "case-create":
            return clock.create_case(
                case_id=arguments.case,
                source_ref=arguments.source,
                actor=arguments.actor,
                idempotency_key=arguments.idempotency,
            )
        if arguments.command == "evidence-add":
            return clock.add_evidence(
                case_id=arguments.case,
                file=arguments.file,
                note=arguments.note,
                actor=arguments.actor,
                idempotency_key=arguments.idempotency,
            )
        if arguments.command == "tick":
            return clock.tick(
                case_id=arguments.case,
                gate=arguments.gate,
                evidence_refs=tuple(arguments.evidence),
                author=arguments.author,
                verifier=arguments.verifier,
                note=arguments.note,
                idempotency_key=arguments.idempotency,
            )
        if arguments.command == "rewind":
            return clock.rewind(
                case_id=arguments.case,
                to_gate=arguments.to_gate,
                evidence_refs=tuple(arguments.evidence),
                author=arguments.author,
                verifier=arguments.verifier,
                reason=arguments.reason,
                idempotency_key=arguments.idempotency,
            )
        if arguments.command == "show":
            return clock.show(arguments.case)
        if arguments.command == "verify":
            return clock.verify()
    raise ValueError(f"unsupported command: {arguments.command}")


def main(argv: list[str] | None = None) -> int:
    try:
        result = run(parser().parse_args(argv))
        _print(result)
        return 1 if result.get("ok") is False else 0
    except (ClockworkError, FileNotFoundError, KeyError, TypeError, ValueError, json.JSONDecodeError) as error:
        _print({"ok": False, "error": type(error).__name__, "detail": str(error)}, stream=sys.stderr)
        return 2
