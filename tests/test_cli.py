from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]


class ClockworkCliTests(unittest.TestCase):
    def test_demo_runs_end_to_end_and_verifies(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "state"
            environment = {**os.environ, "PYTHONPATH": str(PROJECT / "src")}
            result = subprocess.run(
                [sys.executable, "-m", "clockwork_lite", "--root", str(root), "demo"],
                cwd=PROJECT,
                env=environment,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            payload = json.loads(result.stdout)
            self.assertEqual(payload["case"]["current_gate"], "release")
            self.assertTrue(payload["case"]["complete"])
            self.assertTrue(payload["verification"]["ok"])
            self.assertFalse(payload["network_action_performed"])

            artifact = next((root / "artifacts" / "sha256").iterdir())
            reference = f"sha256:{artifact.name}"
            rewound = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "clockwork_lite",
                    "--root",
                    str(root),
                    "rewind",
                    "--case",
                    "DEMO-CASE",
                    "--to-gate",
                    "impact",
                    "--evidence",
                    reference,
                    "--author",
                    "reviewer",
                    "--verifier",
                    "operator",
                    "--reason",
                    "synthetic correction",
                    "--idempotency",
                    "demo-rewind-impact",
                ],
                cwd=PROJECT,
                env=environment,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(rewound.returncode, 0, rewound.stderr)
            self.assertEqual(json.loads(rewound.stdout)["current_gate"], "impact")

            artifact.write_text("tampered\n", encoding="utf-8")
            failed = subprocess.run(
                [sys.executable, "-m", "clockwork_lite", "--root", str(root), "verify"],
                cwd=PROJECT,
                env=environment,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(failed.returncode, 1, failed.stderr)
            self.assertFalse(json.loads(failed.stdout)["ok"])


if __name__ == "__main__":
    unittest.main()
