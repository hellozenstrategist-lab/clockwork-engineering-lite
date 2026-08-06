from __future__ import annotations

import tempfile
import unittest
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from clockwork_lite import Clockwork


def _retry_same_tick(arguments: tuple[str, str]) -> tuple[str, int | str]:
    root, ref = arguments
    try:
        with Clockwork(root) as clock:
            case = clock.tick(
                case_id="RACE",
                gate="scope",
                evidence_refs=(ref,),
                author="worker",
                verifier="reviewer",
                note="same concurrent retry",
                idempotency_key="race-tick",
            )
        return "ok", case["event_count"]
    except Exception as error:  # noqa: BLE001 - returned for a useful parent assertion
        return type(error).__name__, str(error)


class ClockworkConcurrencyTests(unittest.TestCase):
    def test_concurrent_identical_ticks_collapse_to_one_event(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            root = base / "state"
            evidence = base / "evidence.txt"
            evidence.write_text("concurrent evidence\n", encoding="utf-8")
            with Clockwork.initialize(root) as clock:
                clock.create_case(
                    case_id="RACE",
                    source_ref="git:race",
                    actor="operator",
                    idempotency_key="race-create",
                )
                ref = clock.add_evidence(
                    case_id="RACE",
                    file=evidence,
                    note="concurrent evidence",
                    actor="worker",
                    idempotency_key="race-evidence",
                )["ref"]

            with ProcessPoolExecutor(max_workers=8) as pool:
                results = list(pool.map(_retry_same_tick, [(str(root), ref)] * 16))

            self.assertEqual(results, [("ok", 3)] * 16)
            with Clockwork(root) as clock:
                self.assertEqual(clock.show("RACE")["event_count"], 3)
                self.assertTrue(clock.verify()["ok"])


if __name__ == "__main__":
    unittest.main()
