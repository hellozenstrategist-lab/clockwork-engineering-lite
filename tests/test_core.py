from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from clockwork_lite import Clockwork, IdempotencyConflict, InvalidTransition


class ClockworkPublicInterfaceTests(unittest.TestCase):
    def test_user_can_create_and_read_a_source_pinned_case(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "state"
            with Clockwork.initialize(root) as clock:
                created = clock.create_case(
                    case_id="CASE-1",
                    source_ref="git:abc123",
                    actor="operator",
                    idempotency_key="create-case-1",
                )
                case = clock.show("CASE-1")

            self.assertEqual(created["case_id"], "CASE-1")
            self.assertEqual(case["source_ref"], "git:abc123")
            self.assertEqual(case["current_gate"], None)
            self.assertEqual(case["next_gate"], "scope")
            self.assertEqual(case["event_count"], 1)

    def test_evidence_advances_only_the_next_gate(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            evidence_file = base / "observation.txt"
            evidence_file.write_text("reproducible observation\n", encoding="utf-8")
            with Clockwork.initialize(base / "state") as clock:
                clock.create_case(
                    case_id="CASE-2",
                    source_ref="git:def456",
                    actor="operator",
                    idempotency_key="create-case-2",
                )
                artifact = clock.add_evidence(
                    case_id="CASE-2",
                    file=evidence_file,
                    note="source observation",
                    actor="worker",
                    idempotency_key="evidence-case-2",
                )
                case = clock.tick(
                    case_id="CASE-2",
                    gate="scope",
                    evidence_refs=(artifact["ref"],),
                    author="worker",
                    verifier="reviewer",
                    note="scope is bound to the source reference",
                    idempotency_key="tick-case-2-scope",
                )

            self.assertTrue(artifact["ref"].startswith("sha256:"))
            self.assertEqual(case["current_gate"], "scope")
            self.assertEqual(case["next_gate"], "reachability")
            self.assertEqual(case["event_count"], 3)

    def test_clock_rejects_skips_and_requires_dual_control_where_configured(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            evidence_file = base / "evidence.txt"
            evidence_file.write_text("bounded result\n", encoding="utf-8")
            with Clockwork.initialize(base / "state") as clock:
                clock.create_case(
                    case_id="CASE-3",
                    source_ref="git:789abc",
                    actor="operator",
                    idempotency_key="create-case-3",
                )
                ref = clock.add_evidence(
                    case_id="CASE-3",
                    file=evidence_file,
                    note="bounded result",
                    actor="worker",
                    idempotency_key="evidence-case-3",
                )["ref"]
                with self.assertRaisesRegex(InvalidTransition, "next gate is scope"):
                    clock.tick(
                        case_id="CASE-3",
                        gate="proof",
                        evidence_refs=(ref,),
                        author="worker",
                        verifier="worker",
                        note="cannot skip",
                        idempotency_key="skip-case-3",
                    )
                for gate in ("scope", "reachability"):
                    clock.tick(
                        case_id="CASE-3",
                        gate=gate,
                        evidence_refs=(ref,),
                        author="worker",
                        verifier="worker",
                        note=f"pass {gate}",
                        idempotency_key=f"tick-case-3-{gate}",
                    )
                with self.assertRaisesRegex(InvalidTransition, "different author and verifier"):
                    clock.tick(
                        case_id="CASE-3",
                        gate="proof",
                        evidence_refs=(ref,),
                        author="worker",
                        verifier="worker",
                        note="self approval",
                        idempotency_key="tick-case-3-proof-self",
                    )

    def test_idempotency_and_verification_detect_tampering(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            root = base / "state"
            evidence_file = base / "evidence.txt"
            evidence_file.write_text("stable evidence\n", encoding="utf-8")
            with Clockwork.initialize(root) as clock:
                clock.create_case(
                    case_id="CASE-4",
                    source_ref="git:feedface",
                    actor="operator",
                    idempotency_key="create-case-4",
                )
                first = clock.add_evidence(
                    case_id="CASE-4",
                    file=evidence_file,
                    note="stable evidence",
                    actor="worker",
                    idempotency_key="evidence-case-4",
                )
                retry = clock.add_evidence(
                    case_id="CASE-4",
                    file=evidence_file,
                    note="stable evidence",
                    actor="worker",
                    idempotency_key="evidence-case-4",
                )
                self.assertEqual(first, retry)
                self.assertEqual(clock.show("CASE-4")["event_count"], 2)
                with self.assertRaises(IdempotencyConflict):
                    clock.add_evidence(
                        case_id="CASE-4",
                        file=evidence_file,
                        note="different request",
                        actor="worker",
                        idempotency_key="evidence-case-4",
                    )
                self.assertTrue(clock.verify()["ok"])

            database = sqlite3.connect(root / "clockwork.db")
            database.execute(
                "UPDATE events SET actor='tampered' WHERE event_type='evidence_added'"
            )
            database.commit()
            database.close()

            with Clockwork(root) as clock:
                result = clock.verify()
            self.assertFalse(result["ok"])
            self.assertTrue(any("event hash mismatch" in item for item in result["failures"]))

    def test_verifier_detects_missing_case_projection_and_request_hash_mutation(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "state"
            with Clockwork.initialize(root) as clock:
                clock.create_case(
                    case_id="INTEGRITY",
                    source_ref="git:integrity",
                    actor="operator",
                    idempotency_key="integrity-create",
                )
            database = sqlite3.connect(root / "clockwork.db")
            database.execute("UPDATE events SET request_hash=?", ("0" * 64,))
            database.commit()
            database.close()
            with Clockwork(root) as clock:
                request_result = clock.verify()
            self.assertFalse(request_result["ok"])
            self.assertTrue(any("request hash mismatch" in item for item in request_result["failures"]))

            database = sqlite3.connect(root / "clockwork.db")
            database.execute("DELETE FROM cases")
            database.commit()
            database.close()
            with Clockwork(root) as clock:
                projection_result = clock.verify()
            self.assertFalse(projection_result["ok"])
            self.assertTrue(any("missing case projection" in item for item in projection_result["failures"]))

    def test_verifier_fails_closed_on_non_object_event_payload(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "state"
            with Clockwork.initialize(root) as clock:
                clock.create_case(
                    case_id="MALFORMED",
                    source_ref="git:badpayload",
                    actor="operator",
                    idempotency_key="malformed-create",
                )
            database = sqlite3.connect(root / "clockwork.db")
            database.execute("UPDATE events SET payload_json='[]'")
            database.commit()
            database.close()

            with Clockwork(root) as clock:
                result = clock.verify()
            self.assertFalse(result["ok"])
            self.assertTrue(any("payload must be an object" in item for item in result["failures"]))

    def test_configuration_schema_rejects_unknown_or_unsupported_fields(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            valid_gate = {"name": "review", "dual_control": True}
            with self.assertRaisesRegex(ValueError, "config fields"):
                Clockwork.initialize(
                    base / "unknown-root-field",
                    config={"schema_version": 1, "gates": [valid_gate], "surprise": True},
                )
            with self.assertRaisesRegex(ValueError, "schema_version"):
                Clockwork.initialize(
                    base / "unsupported-version",
                    config={"schema_version": 2, "gates": [valid_gate]},
                )
            with self.assertRaisesRegex(ValueError, "gate fields"):
                Clockwork.initialize(
                    base / "unknown-gate-field",
                    config={
                        "schema_version": 1,
                        "gates": [{"name": "review", "dual_control": True, "surprise": True}],
                    },
                )

    def test_case_refuses_to_advance_after_gate_configuration_changes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            root = base / "state"
            evidence_file = base / "evidence.txt"
            evidence_file.write_text("configuration-bound evidence\n", encoding="utf-8")
            with Clockwork.initialize(root) as clock:
                clock.create_case(
                    case_id="CASE-5",
                    source_ref="git:cafebabe",
                    actor="operator",
                    idempotency_key="create-case-5",
                )
                ref = clock.add_evidence(
                    case_id="CASE-5",
                    file=evidence_file,
                    note="configuration-bound evidence",
                    actor="worker",
                    idempotency_key="evidence-case-5",
                )["ref"]
                for gate in ("scope", "reachability"):
                    clock.tick(
                        case_id="CASE-5",
                        gate=gate,
                        evidence_refs=(ref,),
                        author="worker",
                        verifier="reviewer",
                        note=f"pass {gate}",
                        idempotency_key=f"tick-case-5-{gate}",
                    )
            config_path = root / "config.json"
            config = json.loads(config_path.read_text(encoding="utf-8"))
            config["gates"] = config["gates"][:1]
            config_path.write_text(json.dumps(config), encoding="utf-8")

            with Clockwork(root) as clock:
                shown = clock.show("CASE-5")
                self.assertFalse(shown["config_current"])
                self.assertEqual(shown["current_gate"], "reachability")
                self.assertIsNone(shown["next_gate"])
                self.assertFalse(clock.verify()["ok"])
                with self.assertRaisesRegex(InvalidTransition, "gate configuration changed"):
                    clock.tick(
                        case_id="CASE-5",
                        gate="extra",
                        evidence_refs=(ref,),
                        author="worker",
                        verifier="reviewer",
                        note="must not reinterpret",
                        idempotency_key="post-drift-tick-case-5",
                    )

    def test_first_gate_can_be_invalidated_by_rewinding_to_start(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            root = base / "state"
            evidence_file = base / "evidence.txt"
            evidence_file.write_text("invalidate scope\n", encoding="utf-8")
            with Clockwork.initialize(root) as clock:
                clock.create_case(
                    case_id="START-REWIND",
                    source_ref="git:start",
                    actor="operator",
                    idempotency_key="start-create",
                )
                ref = clock.add_evidence(
                    case_id="START-REWIND",
                    file=evidence_file,
                    note="scope invalidation",
                    actor="worker",
                    idempotency_key="start-evidence",
                )["ref"]
                clock.tick(
                    case_id="START-REWIND",
                    gate="scope",
                    evidence_refs=(ref,),
                    author="worker",
                    verifier="reviewer",
                    note="initial scope",
                    idempotency_key="start-scope",
                )
                case = clock.rewind(
                    case_id="START-REWIND",
                    to_gate="START",
                    evidence_refs=(ref,),
                    author="reviewer",
                    verifier="operator",
                    reason="scope premise invalidated",
                    idempotency_key="start-rewind",
                )
                verification = clock.verify()
            self.assertIsNone(case["current_gate"])
            self.assertEqual(case["next_gate"], "scope")
            self.assertEqual(case["event_count"], 4)
            self.assertTrue(verification["ok"], verification["failures"])

    def test_rewind_is_append_only_and_preserves_prior_receipts(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            root = base / "state"
            evidence_file = base / "evidence.txt"
            evidence_file.write_text("correction evidence\n", encoding="utf-8")
            with Clockwork.initialize(root) as clock:
                clock.create_case(
                    case_id="CASE-6",
                    source_ref="git:decafbad",
                    actor="operator",
                    idempotency_key="create-case-6",
                )
                ref = clock.add_evidence(
                    case_id="CASE-6",
                    file=evidence_file,
                    note="correction evidence",
                    actor="worker",
                    idempotency_key="evidence-case-6",
                )["ref"]
                for gate in ("scope", "reachability"):
                    clock.tick(
                        case_id="CASE-6",
                        gate=gate,
                        evidence_refs=(ref,),
                        author="worker",
                        verifier="reviewer",
                        note=f"pass {gate}",
                        idempotency_key=f"tick-case-6-{gate}",
                    )
                case = clock.rewind(
                    case_id="CASE-6",
                    to_gate="scope",
                    evidence_refs=(ref,),
                    author="reviewer",
                    verifier="operator",
                    reason="reachability assumption changed",
                    idempotency_key="rewind-case-6-scope",
                )
                retried = clock.rewind(
                    case_id="CASE-6",
                    to_gate="scope",
                    evidence_refs=(ref,),
                    author="reviewer",
                    verifier="operator",
                    reason="reachability assumption changed",
                    idempotency_key="rewind-case-6-scope",
                )
                verification = clock.verify()

            self.assertEqual(case, retried)
            self.assertEqual(case["current_gate"], "scope")
            self.assertEqual(case["next_gate"], "reachability")
            self.assertEqual(case["event_count"], 5)
            self.assertTrue(verification["ok"], verification["failures"])


if __name__ == "__main__":
    unittest.main()
