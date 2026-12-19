"""Live localnet end-to-end tests (explicitly gated by SR_RUN_E2E=1)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.skipif(
        os.environ.get("SR_RUN_E2E") != "1",
        reason="Live E2E tests are gated by SR_RUN_E2E=1",
    ),
]


def _run_sr(*args: str) -> tuple[int, dict]:
    proc = subprocess.run(
        [sys.executable, "-m", "subnet_rehearsal.cli", *args],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    lines = [line for line in proc.stdout.strip().splitlines() if line]
    assert len(lines) == 1, f"Expected single JSON line, got stdout={proc.stdout!r} stderr={proc.stderr!r}"
    return proc.returncode, json.loads(lines[0])


def test_e2e_doctor_scenarios_and_reset():
    rc, doctor_out = _run_sr("doctor", "--json")
    assert rc == 0, doctor_out
    assert doctor_out["status"] == "pass"

    try:
        for scenario in ("healthy", "slow-miner", "role-swap"):
            rc, out = _run_sr("run", scenario, "--json")
            assert rc == 0, out
            assert out["status"] == "pass"
            assert out["exit_code"] == 0
            assert out["report"] == "report.json"

            report = json.loads((REPO_ROOT / "report.json").read_text(encoding="utf-8"))
            assert report["run_id"] == out["run_id"]
            assert report["scenario"] == scenario
            assert report["status"] == "pass"
            assert report["exit_code"] == 0
            assert report["extrinsic_id"]
            assert isinstance(report["tx_block"], int)
            assert isinstance(report["finalized_block"], int)
            assert report["finalized_block"] >= report["tx_block"]
            assert len(report["observed_weights"]) == 2
    finally:
        rc_reset, reset_out = _run_sr("reset", "--json")
        assert rc_reset == 0, reset_out
        assert not (REPO_ROOT / "report.json").exists()
