from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Self

DEFAULT_GATES = (
    {"name": "scope", "dual_control": False},
    {"name": "reachability", "dual_control": False},
    {"name": "proof", "dual_control": True},
    {"name": "falsification", "dual_control": True},
    {"name": "impact", "dual_control": True},
    {"name": "release", "dual_control": True},
)
_SAFE_ID = re.compile(r"^[A-Za-z0-9._-]{1,80}$")


class ClockworkError(RuntimeError):
    pass


class InvalidTransition(ClockworkError):
    pass


class IdempotencyConflict(ClockworkError):
    pass


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _utc_now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _safe_id(value: str, label: str) -> str:
    if not _SAFE_ID.fullmatch(value):
        raise ValueError(f"unsafe {label}: {value!r}")
    return value


class Clockwork:
    """Small public interface over an evidence-clock event ledger."""

    def __init__(self, root: str | Path):
        self.root = Path(root).expanduser().resolve()
        config_path = self.root / "config.json"
        if not config_path.is_file():
            raise FileNotFoundError(f"Clockwork is not initialized: {self.root}")
        config = json.loads(config_path.read_text(encoding="utf-8"))
        if not isinstance(config, dict) or set(config) != {"schema_version", "gates"}:
            raise ValueError("config fields must be exactly schema_version and gates")
        if type(config["schema_version"]) is not int or config["schema_version"] != 1:
            raise ValueError("unsupported config schema_version")
        gates = config.get("gates")
        if not isinstance(gates, list) or not gates:
            raise ValueError("config requires a non-empty gates array")
        if any(not isinstance(gate, dict) or set(gate) != {"name", "dual_control"} for gate in gates):
            raise ValueError("gate fields must be exactly name and dual_control")
        self.gates = tuple(dict(gate) for gate in gates)
        names = [str(gate.get("name", "")) for gate in self.gates]
        if any(not _SAFE_ID.fullmatch(name) for name in names) or len(set(names)) != len(names):
            raise ValueError("gate names must be unique safe identifiers")
        if "START" in names:
            raise ValueError("START is reserved for rewind-to-start")
        if any(type(gate.get("dual_control")) is not bool for gate in self.gates):
            raise ValueError("each gate requires a boolean dual_control field")
        self.config_hash = hashlib.sha256(
            _canonical({"schema_version": 1, "gates": self.gates}).encode()
        ).hexdigest()
        self._db = sqlite3.connect(self.root / "clockwork.db", timeout=30.0)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA foreign_keys=ON")
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA busy_timeout=30000")
        self._create_schema()

    @classmethod
    def initialize(cls, root: str | Path, *, config: dict[str, Any] | None = None) -> Clockwork:
        resolved = Path(root).expanduser().resolve()
        resolved.mkdir(parents=True, exist_ok=True)
        (resolved / "artifacts" / "sha256").mkdir(parents=True, exist_ok=True)
        config_path = resolved / "config.json"
        chosen = config if config is not None else {"schema_version": 1, "gates": list(DEFAULT_GATES)}
        if not config_path.exists():
            config_path.write_text(json.dumps(chosen, indent=2) + "\n", encoding="utf-8")
        return cls(resolved)

    def __enter__(self) -> Self:
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.close()

    def close(self) -> None:
        self._db.close()

    def _create_schema(self) -> None:
        self._db.executescript(
            """
            CREATE TABLE IF NOT EXISTS cases (
                case_id TEXT PRIMARY KEY,
                source_ref TEXT NOT NULL,
                config_hash TEXT NOT NULL,
                current_gate_index INTEGER NOT NULL DEFAULT -1,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS events (
                global_seq INTEGER PRIMARY KEY AUTOINCREMENT,
                event_id TEXT NOT NULL UNIQUE,
                case_id TEXT NOT NULL REFERENCES cases(case_id),
                event_type TEXT NOT NULL,
                actor TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                idempotency_key TEXT NOT NULL UNIQUE,
                request_hash TEXT NOT NULL,
                previous_hash TEXT NOT NULL,
                event_hash TEXT NOT NULL UNIQUE,
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS events_case_seq ON events(case_id, global_seq);
            """
        )
        self._db.commit()

    def create_case(
        self,
        *,
        case_id: str,
        source_ref: str,
        actor: str,
        idempotency_key: str,
    ) -> dict[str, Any]:
        _safe_id(case_id, "case_id")
        _safe_id(actor, "actor")
        _safe_id(idempotency_key, "idempotency_key")
        if not source_ref or len(source_ref) > 300:
            raise ValueError("source_ref must be 1..300 characters")
        request = {
            "operation": "create_case",
            "case_id": case_id,
            "source_ref": source_ref,
            "config_hash": self.config_hash,
            "actor": actor,
        }
        request_hash = hashlib.sha256(_canonical(request).encode()).hexdigest()
        existing = self._existing_event(idempotency_key, request_hash)
        if existing:
            return self.show(case_id)
        self._db.execute("BEGIN IMMEDIATE")
        try:
            existing = self._existing_event(idempotency_key, request_hash)
            if existing:
                self._db.commit()
                return self.show(case_id)
            if self._db.execute("SELECT 1 FROM cases WHERE case_id=?", (case_id,)).fetchone():
                raise InvalidTransition(f"case already exists: {case_id}")
            created_at = _utc_now()
            payload = {"source_ref": source_ref, "config_hash": self.config_hash}
            event_material = {
                "case_id": case_id,
                "event_type": "case_created",
                "actor": actor,
                "payload": payload,
                "idempotency_key": idempotency_key,
                "request_hash": request_hash,
                "previous_hash": "0" * 64,
                "created_at": created_at,
            }
            event_hash = hashlib.sha256(_canonical(event_material).encode()).hexdigest()
            event_id = "evt_" + event_hash[:24]
            self._db.execute(
                "INSERT INTO cases(case_id, source_ref, config_hash, created_at) VALUES(?,?,?,?)",
                (case_id, source_ref, self.config_hash, created_at),
            )
            self._db.execute(
                "INSERT INTO events(event_id,case_id,event_type,actor,payload_json,idempotency_key,request_hash,previous_hash,event_hash,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (
                    event_id,
                    case_id,
                    "case_created",
                    actor,
                    _canonical(payload),
                    idempotency_key,
                    request_hash,
                    "0" * 64,
                    event_hash,
                    created_at,
                ),
            )
            self._db.commit()
        except BaseException:
            self._db.rollback()
            raise
        return self.show(case_id)

    def show(self, case_id: str) -> dict[str, Any]:
        _safe_id(case_id, "case_id")
        case = self._db.execute("SELECT * FROM cases WHERE case_id=?", (case_id,)).fetchone()
        if not case:
            raise KeyError(case_id)
        index = int(case["current_gate_index"])
        count = self._db.execute("SELECT COUNT(*) FROM events WHERE case_id=?", (case_id,)).fetchone()[0]
        config_current = case["config_hash"] == self.config_hash
        if config_current:
            if index < -1 or index >= len(self.gates):
                raise ClockworkError(f"invalid stored gate index for {case_id}")
            current_gate = self.gates[index]["name"] if index >= 0 else None
            next_gate = self.gates[index + 1]["name"] if index + 1 < len(self.gates) else None
            complete = index == len(self.gates) - 1
        else:
            last_transition = self._db.execute(
                "SELECT event_type,payload_json FROM events WHERE case_id=? AND event_type IN ('gate_passed','clock_rewound') ORDER BY global_seq DESC LIMIT 1",
                (case_id,),
            ).fetchone()
            current_gate = None
            if last_transition:
                try:
                    payload = json.loads(last_transition["payload_json"])
                except json.JSONDecodeError:
                    payload = {}
                if isinstance(payload, dict):
                    if last_transition["event_type"] == "gate_passed":
                        current_gate = payload.get("gate") if isinstance(payload.get("gate"), str) else None
                    elif payload.get("target_gate") != "START":
                        current_gate = payload.get("target_gate") if isinstance(payload.get("target_gate"), str) else None
            next_gate = None
            complete = False
        return {
            "case_id": case_id,
            "source_ref": case["source_ref"],
            "config_hash": case["config_hash"],
            "config_current": config_current,
            "current_gate": current_gate,
            "next_gate": next_gate,
            "complete": complete,
            "event_count": int(count),
        }

    def _existing_event(self, idempotency_key: str, request_hash: str) -> sqlite3.Row | None:
        existing = self._db.execute(
            "SELECT * FROM events WHERE idempotency_key=?",
            (idempotency_key,),
        ).fetchone()
        if existing and existing["request_hash"] != request_hash:
            raise IdempotencyConflict("idempotency key was already used for different input")
        return existing

    def _insert_event(
        self,
        *,
        case_id: str,
        event_type: str,
        actor: str,
        payload: dict[str, Any],
        idempotency_key: str,
        request_hash: str,
    ) -> str:
        previous = self._db.execute(
            "SELECT event_hash FROM events WHERE case_id=? ORDER BY global_seq DESC LIMIT 1",
            (case_id,),
        ).fetchone()
        previous_hash = previous["event_hash"] if previous else "0" * 64
        created_at = _utc_now()
        material = {
            "case_id": case_id,
            "event_type": event_type,
            "actor": actor,
            "payload": payload,
            "idempotency_key": idempotency_key,
            "request_hash": request_hash,
            "previous_hash": previous_hash,
            "created_at": created_at,
        }
        event_hash = hashlib.sha256(_canonical(material).encode()).hexdigest()
        event_id = "evt_" + event_hash[:24]
        self._db.execute(
            "INSERT INTO events(event_id,case_id,event_type,actor,payload_json,idempotency_key,request_hash,previous_hash,event_hash,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                event_id,
                case_id,
                event_type,
                actor,
                _canonical(payload),
                idempotency_key,
                request_hash,
                previous_hash,
                event_hash,
                created_at,
            ),
        )
        return event_id

    def _artifact_path(self, ref: str) -> Path:
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", ref):
            raise ValueError(f"invalid artifact reference: {ref!r}")
        return self.root / "artifacts" / "sha256" / ref.removeprefix("sha256:")

    def add_evidence(
        self,
        *,
        case_id: str,
        file: str | Path,
        note: str,
        actor: str,
        idempotency_key: str,
    ) -> dict[str, str]:
        _safe_id(case_id, "case_id")
        _safe_id(actor, "actor")
        _safe_id(idempotency_key, "idempotency_key")
        if not note or len(note) > 500:
            raise ValueError("note must be 1..500 characters")
        source = Path(file).expanduser()
        if source.is_symlink() or not source.is_file():
            raise ValueError("evidence must be a regular non-symlink file")
        if source.stat().st_size > 64 * 1024 * 1024:
            raise ValueError("evidence exceeds the 64 MiB starter limit")
        content = source.read_bytes()
        digest = hashlib.sha256(content).hexdigest()
        ref = f"sha256:{digest}"
        request = {
            "operation": "add_evidence",
            "case_id": case_id,
            "ref": ref,
            "note": note,
            "actor": actor,
        }
        request_hash = hashlib.sha256(_canonical(request).encode()).hexdigest()
        existing = self._existing_event(idempotency_key, request_hash)
        if existing:
            return {"ref": ref, "event_id": existing["event_id"]}
        if not self._db.execute("SELECT 1 FROM cases WHERE case_id=?", (case_id,)).fetchone():
            raise KeyError(case_id)
        target = self._artifact_path(ref)
        try:
            with target.open("xb") as handle:
                handle.write(content)
        except FileExistsError:
            if target.read_bytes() != content:
                raise ClockworkError("artifact path contains different bytes")
        self._db.execute("BEGIN IMMEDIATE")
        try:
            existing = self._existing_event(idempotency_key, request_hash)
            if existing:
                self._db.commit()
                return {"ref": ref, "event_id": existing["event_id"]}
            if not self._db.execute("SELECT 1 FROM cases WHERE case_id=?", (case_id,)).fetchone():
                raise KeyError(case_id)
            event_id = self._insert_event(
                case_id=case_id,
                event_type="evidence_added",
                actor=actor,
                payload={"ref": ref, "note": note},
                idempotency_key=idempotency_key,
                request_hash=request_hash,
            )
            self._db.commit()
        except BaseException:
            self._db.rollback()
            raise
        return {"ref": ref, "event_id": event_id}

    def tick(
        self,
        *,
        case_id: str,
        gate: str,
        evidence_refs: tuple[str, ...],
        author: str,
        verifier: str,
        note: str,
        idempotency_key: str,
    ) -> dict[str, Any]:
        for value, label in (
            (case_id, "case_id"),
            (gate, "gate"),
            (author, "author"),
            (verifier, "verifier"),
            (idempotency_key, "idempotency_key"),
        ):
            _safe_id(value, label)
        refs = tuple(dict.fromkeys(evidence_refs))
        if not refs:
            raise InvalidTransition("a gate requires at least one evidence reference")
        if not note or len(note) > 500:
            raise ValueError("note must be 1..500 characters")
        for ref in refs:
            artifact = self._artifact_path(ref)
            if not artifact.is_file() or hashlib.sha256(artifact.read_bytes()).hexdigest() != ref.removeprefix("sha256:"):
                raise InvalidTransition(f"missing or altered artifact: {ref}")
        request = {
            "operation": "tick",
            "case_id": case_id,
            "gate": gate,
            "evidence_refs": refs,
            "author": author,
            "verifier": verifier,
            "note": note,
        }
        request_hash = hashlib.sha256(_canonical(request).encode()).hexdigest()
        existing = self._existing_event(idempotency_key, request_hash)
        if existing:
            return self.show(case_id)
        self._db.execute("BEGIN IMMEDIATE")
        try:
            existing = self._existing_event(idempotency_key, request_hash)
            if existing:
                self._db.commit()
                return self.show(case_id)
            case = self._db.execute(
                "SELECT current_gate_index, config_hash FROM cases WHERE case_id=?",
                (case_id,),
            ).fetchone()
            if not case:
                raise KeyError(case_id)
            if case["config_hash"] != self.config_hash:
                raise InvalidTransition("gate configuration changed after case creation")
            next_index = int(case["current_gate_index"]) + 1
            if next_index >= len(self.gates):
                raise InvalidTransition("the evidence clock is already complete")
            expected = self.gates[next_index]
            if gate != expected["name"]:
                raise InvalidTransition(f"next gate is {expected['name']}, not {gate}")
            if expected.get("dual_control") and author == verifier:
                raise InvalidTransition(f"{gate} requires different author and verifier")
            self._insert_event(
                case_id=case_id,
                event_type="gate_passed",
                actor=author,
                payload={
                    "gate": gate,
                    "gate_index": next_index,
                    "evidence_refs": refs,
                    "verifier": verifier,
                    "note": note,
                },
                idempotency_key=idempotency_key,
                request_hash=request_hash,
            )
            self._db.execute(
                "UPDATE cases SET current_gate_index=? WHERE case_id=?",
                (next_index, case_id),
            )
            self._db.commit()
        except BaseException:
            self._db.rollback()
            raise
        return self.show(case_id)

    def rewind(
        self,
        *,
        case_id: str,
        to_gate: str,
        evidence_refs: tuple[str, ...],
        author: str,
        verifier: str,
        reason: str,
        idempotency_key: str,
    ) -> dict[str, Any]:
        for value, label in (
            (case_id, "case_id"),
            (to_gate, "to_gate"),
            (author, "author"),
            (verifier, "verifier"),
            (idempotency_key, "idempotency_key"),
        ):
            _safe_id(value, label)
        if author == verifier:
            raise InvalidTransition("rewind requires different author and verifier")
        if not reason or len(reason) > 500:
            raise ValueError("reason must be 1..500 characters")
        gate_names = [str(gate["name"]) for gate in self.gates]
        if to_gate == "START":
            target_index = -1
        elif to_gate in gate_names:
            target_index = gate_names.index(to_gate)
        else:
            raise ValueError(f"unknown gate: {to_gate}")
        refs = tuple(dict.fromkeys(evidence_refs))
        if not refs:
            raise InvalidTransition("rewind requires at least one evidence reference")
        for ref in refs:
            artifact = self._artifact_path(ref)
            if not artifact.is_file() or hashlib.sha256(artifact.read_bytes()).hexdigest() != ref.removeprefix("sha256:"):
                raise InvalidTransition(f"missing or altered artifact: {ref}")
        request = {
            "operation": "rewind",
            "case_id": case_id,
            "target_gate": to_gate,
            "target_gate_index": target_index,
            "evidence_refs": refs,
            "author": author,
            "verifier": verifier,
            "reason": reason,
        }
        request_hash = hashlib.sha256(_canonical(request).encode()).hexdigest()
        existing = self._existing_event(idempotency_key, request_hash)
        if existing:
            return self.show(case_id)
        self._db.execute("BEGIN IMMEDIATE")
        try:
            existing = self._existing_event(idempotency_key, request_hash)
            if existing:
                self._db.commit()
                return self.show(case_id)
            case = self._db.execute(
                "SELECT current_gate_index, config_hash FROM cases WHERE case_id=?",
                (case_id,),
            ).fetchone()
            if not case:
                raise KeyError(case_id)
            if case["config_hash"] != self.config_hash:
                raise InvalidTransition("gate configuration changed after case creation")
            current_index = int(case["current_gate_index"])
            if target_index >= current_index:
                raise InvalidTransition("rewind target must be earlier than the current gate")
            self._insert_event(
                case_id=case_id,
                event_type="clock_rewound",
                actor=author,
                payload={
                    "target_gate": to_gate,
                    "target_gate_index": target_index,
                    "evidence_refs": refs,
                    "verifier": verifier,
                    "reason": reason,
                },
                idempotency_key=idempotency_key,
                request_hash=request_hash,
            )
            self._db.execute(
                "UPDATE cases SET current_gate_index=? WHERE case_id=?",
                (target_index, case_id),
            )
            self._db.commit()
        except BaseException:
            self._db.rollback()
            raise
        return self.show(case_id)

    def verify(self) -> dict[str, Any]:
        failures: list[str] = []
        quick_check = self._db.execute("PRAGMA quick_check").fetchone()[0]
        if quick_check != "ok":
            failures.append(f"sqlite quick_check failed: {quick_check}")
        expected_previous: dict[str, str] = {}
        projected_gate: dict[str, int] = {}
        case_identity: dict[str, dict[str, Any]] = {}
        artifact_refs: set[str] = set()
        events = self._db.execute("SELECT * FROM events ORDER BY global_seq").fetchall()

        def valid_refs(value: Any) -> bool:
            return (
                isinstance(value, list)
                and bool(value)
                and all(isinstance(ref, str) and re.fullmatch(r"sha256:[0-9a-f]{64}", ref) for ref in value)
            )

        def expected_request_hash(event_type: str, case_id: str, actor: str, payload: dict[str, Any]) -> str | None:
            if event_type == "case_created":
                request = {
                    "operation": "create_case",
                    "case_id": case_id,
                    "source_ref": payload.get("source_ref"),
                    "config_hash": payload.get("config_hash"),
                    "actor": actor,
                }
            elif event_type == "evidence_added":
                request = {
                    "operation": "add_evidence",
                    "case_id": case_id,
                    "ref": payload.get("ref"),
                    "note": payload.get("note"),
                    "actor": actor,
                }
            elif event_type == "gate_passed":
                request = {
                    "operation": "tick",
                    "case_id": case_id,
                    "gate": payload.get("gate"),
                    "evidence_refs": payload.get("evidence_refs"),
                    "author": actor,
                    "verifier": payload.get("verifier"),
                    "note": payload.get("note"),
                }
            elif event_type == "clock_rewound":
                request = {
                    "operation": "rewind",
                    "case_id": case_id,
                    "target_gate": payload.get("target_gate"),
                    "target_gate_index": payload.get("target_gate_index"),
                    "evidence_refs": payload.get("evidence_refs"),
                    "author": actor,
                    "verifier": payload.get("verifier"),
                    "reason": payload.get("reason"),
                }
            else:
                return None
            return hashlib.sha256(_canonical(request).encode()).hexdigest()

        for row in events:
            case_id = row["case_id"]
            previous_hash = expected_previous.get(case_id, "0" * 64)
            if row["previous_hash"] != previous_hash:
                failures.append(f"event chain mismatch: {row['event_id']}")
            try:
                decoded_payload = json.loads(row["payload_json"])
            except json.JSONDecodeError:
                failures.append(f"invalid event payload JSON: {row['event_id']}")
                payload: dict[str, Any] = {}
            else:
                if not isinstance(decoded_payload, dict):
                    failures.append(f"event payload must be an object: {row['event_id']}")
                    payload = {}
                else:
                    payload = decoded_payload
            material = {
                "case_id": case_id,
                "event_type": row["event_type"],
                "actor": row["actor"],
                "payload": payload,
                "idempotency_key": row["idempotency_key"],
                "request_hash": row["request_hash"],
                "previous_hash": row["previous_hash"],
                "created_at": row["created_at"],
            }
            event_hash = hashlib.sha256(_canonical(material).encode()).hexdigest()
            if event_hash != row["event_hash"] or row["event_id"] != "evt_" + event_hash[:24]:
                failures.append(f"event hash mismatch: {row['event_id']}")
            if not isinstance(row["actor"], str) or not _SAFE_ID.fullmatch(row["actor"]):
                failures.append(f"invalid event actor: {row['event_id']}")
            if not isinstance(row["idempotency_key"], str) or not _SAFE_ID.fullmatch(row["idempotency_key"]):
                failures.append(f"invalid event idempotency key: {row['event_id']}")
            expected_request = expected_request_hash(row["event_type"], case_id, row["actor"], payload)
            if (
                expected_request is None
                or not isinstance(row["request_hash"], str)
                or not re.fullmatch(r"[0-9a-f]{64}", row["request_hash"])
                or row["request_hash"] != expected_request
            ):
                failures.append(f"request hash mismatch: {row['event_id']}")
            expected_previous[case_id] = row["event_hash"]
            if row["event_type"] not in {"case_created", "evidence_added", "gate_passed", "clock_rewound"}:
                failures.append(f"unknown event type: {row['event_id']}")
            if row["event_type"] == "case_created":
                if not isinstance(payload.get("source_ref"), str) or not payload.get("source_ref"):
                    failures.append(f"invalid case creation payload: {row['event_id']}")
                if not isinstance(payload.get("config_hash"), str) or not re.fullmatch(r"[0-9a-f]{64}", payload["config_hash"]):
                    failures.append(f"invalid case configuration hash: {row['event_id']}")
                if case_id in case_identity:
                    failures.append(f"duplicate case creation: {row['event_id']}")
                case_identity[case_id] = payload
                projected_gate.setdefault(case_id, -1)
            elif row["event_type"] == "evidence_added":
                ref = payload.get("ref")
                if not isinstance(ref, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", ref):
                    failures.append(f"invalid evidence payload: {row['event_id']}")
                else:
                    artifact_refs.add(ref)
                if not isinstance(payload.get("note"), str) or not payload.get("note"):
                    failures.append(f"invalid evidence note: {row['event_id']}")
            elif row["event_type"] == "gate_passed":
                next_index = projected_gate.get(case_id, -1) + 1
                if (
                    type(payload.get("gate_index")) is not int
                    or payload.get("gate_index") != next_index
                    or next_index >= len(self.gates)
                    or payload.get("gate") != self.gates[next_index]["name"]
                ):
                    failures.append(f"gate progression mismatch: {row['event_id']}")
                else:
                    projected_gate[case_id] = next_index
                refs = payload.get("evidence_refs")
                if not valid_refs(refs):
                    failures.append(f"invalid gate evidence references: {row['event_id']}")
                if isinstance(refs, list):
                    artifact_refs.update(ref for ref in refs if isinstance(ref, str))
                verifier = payload.get("verifier")
                if not isinstance(verifier, str) or not _SAFE_ID.fullmatch(verifier):
                    failures.append(f"invalid gate verifier: {row['event_id']}")
                elif next_index < len(self.gates) and self.gates[next_index].get("dual_control") and verifier == row["actor"]:
                    failures.append(f"gate separation-of-duties mismatch: {row['event_id']}")
                if not isinstance(payload.get("note"), str) or not payload.get("note"):
                    failures.append(f"invalid gate note: {row['event_id']}")
            elif row["event_type"] == "clock_rewound":
                target_index = payload.get("target_gate_index")
                current_index = projected_gate.get(case_id, -1)
                valid_rewind = False
                if type(target_index) is int:
                    if target_index == -1:
                        valid_rewind = current_index >= 0 and payload.get("target_gate") == "START"
                    elif 0 <= target_index < current_index and target_index < len(self.gates):
                        valid_rewind = payload.get("target_gate") == self.gates[target_index]["name"]
                if not valid_rewind or type(target_index) is not int:
                    failures.append(f"rewind progression mismatch: {row['event_id']}")
                else:
                    projected_gate[case_id] = target_index
                refs = payload.get("evidence_refs")
                if not valid_refs(refs):
                    failures.append(f"invalid rewind evidence references: {row['event_id']}")
                if isinstance(refs, list):
                    artifact_refs.update(ref for ref in refs if isinstance(ref, str))
                verifier = payload.get("verifier")
                if not isinstance(verifier, str) or not _SAFE_ID.fullmatch(verifier) or verifier == row["actor"]:
                    failures.append(f"rewind separation-of-duties mismatch: {row['event_id']}")
                if not isinstance(payload.get("reason"), str) or not payload.get("reason"):
                    failures.append(f"invalid rewind reason: {row['event_id']}")
        cases = self._db.execute("SELECT * FROM cases ORDER BY case_id").fetchall()
        stored_case_ids = {case["case_id"] for case in cases}
        for missing_case in sorted(set(expected_previous) - stored_case_ids):
            failures.append(f"missing case projection: {missing_case}")
        for case in cases:
            identity = case_identity.get(case["case_id"])
            if identity is None:
                failures.append(f"missing case creation event: {case['case_id']}")
            elif identity.get("source_ref") != case["source_ref"] or identity.get("config_hash") != case["config_hash"]:
                failures.append(f"case identity mismatch: {case['case_id']}")
            expected = projected_gate.get(case["case_id"], -1)
            if int(case["current_gate_index"]) != expected:
                failures.append(f"case projection mismatch: {case['case_id']}")
            if case["config_hash"] != self.config_hash:
                failures.append(f"case gate configuration mismatch: {case['case_id']}")
        for ref in sorted(artifact_refs):
            try:
                path = self._artifact_path(ref)
                digest = hashlib.sha256(path.read_bytes()).hexdigest()
            except (FileNotFoundError, ValueError):
                failures.append(f"missing artifact: {ref}")
                continue
            if digest != ref.removeprefix("sha256:"):
                failures.append(f"artifact hash mismatch: {ref}")
        return {
            "ok": not failures,
            "failures": failures,
            "event_count": len(events),
            "case_count": self._db.execute("SELECT COUNT(*) FROM cases").fetchone()[0],
            "artifact_count": len(artifact_refs),
        }
