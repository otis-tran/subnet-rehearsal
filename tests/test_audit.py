"""Unit tests for adapter loading, response safety cap, config, and sr audit."""

from __future__ import annotations

import asyncio
import json
import math
from pathlib import Path

import pytest

from subnet_rehearsal import audit, config
from subnet_rehearsal.adapter import (
    MAX_RESPONSE_BYTES,
    ChallengeQualityAdapter,
    HttpLatencyAdapter,
    Observation,
    SubnetAdapter,
    load_adapter,
)
from subnet_rehearsal.cli import main
from subnet_rehearsal.miners import MinerConfig, MinerPair
from subnet_rehearsal.validator import Validator, targets_from_miners


def test_load_builtin_adapters():
    assert isinstance(load_adapter("http-latency"), HttpLatencyAdapter)
    assert isinstance(load_adapter("challenge-quality"), ChallengeQualityAdapter)


def test_load_external_file_adapter(tmp_path: Path):
    adapter_file = tmp_path / "custom_adapter.py"
    adapter_file.write_text(
        """
from subnet_rehearsal.adapter import Observation

class CustomAdapter:
    name = "custom"
    timeout_s = 1.0
    async def query(self, endpoint: str) -> Observation:
        return Observation(endpoint=endpoint, ok=True, latency_ms=1.0)
    def score(self, observations):
        equal = 1.0 / len(observations)
        return {obs.uid: equal for obs in observations}
""",
        encoding="utf-8",
    )
    loaded = load_adapter(f"{adapter_file}:CustomAdapter")
    assert isinstance(loaded, SubnetAdapter)
    assert loaded.name == "custom"


def test_load_adapter_rejects_invalid_specs():
    with pytest.raises(ValueError):
        load_adapter("")
    with pytest.raises(ValueError):
        load_adapter("nonexistent-alias")
    with pytest.raises(ValueError):
        load_adapter("missing_file.py:Nope")


def test_oversized_response_cap_returns_failed_observation():
    adapter = HttpLatencyAdapter(timeout_s=2.0)
    configs = (
        MinerConfig(name="miner-a", uid=1),
        MinerConfig(name="miner-b", uid=2, fault_mode="oversized"),
    )
    with MinerPair(configs) as pair:
        validator = Validator(adapter=adapter, min_timeout_s=0.0)
        result = asyncio.run(validator.evaluate(targets_from_miners(pair.miners)))

    by_uid = {o.uid: o for o in result.observations}
    assert by_uid[1].ok is True
    assert by_uid[2].ok is False
    assert str(MAX_RESPONSE_BYTES) in (by_uid[2].error or "")
    assert result.weights[1] > result.weights[2]


def test_audit_passes_for_http_latency_adapter():
    adapter = HttpLatencyAdapter(timeout_s=0.5)
    result = audit.run_audit(adapter)
    assert result["status"] == "pass"
    assert result["exit_code"] == 0
    assert result["failed"] == []
    assert "sybil-duplicate" in result["warnings"]


def test_audit_passes_for_challenge_quality_adapter():
    adapter = ChallengeQualityAdapter(timeout_s=0.5)
    result = audit.run_audit(adapter)
    assert result["status"] == "pass"
    assert result["exit_code"] == 0
    assert result["failed"] == []


def test_audit_catches_nan_weights():
    class NanAdapter:
        name = "nan-bug"
        timeout_s = 0.5

        async def query(self, endpoint: str) -> Observation:
            return Observation(endpoint=endpoint, ok=True, latency_ms=1.0)

        def score(self, observations):
            return {obs.uid: math.nan for obs in observations}

    result = audit.run_audit(NanAdapter(), checks=["nan-inf-guard"])
    assert result["status"] == "fail"
    assert result["exit_code"] == 1
    assert result["failed"] == ["nan-inf-guard"]


def test_audit_strict_sybil_fails_unpenalized_duplicates():
    adapter = HttpLatencyAdapter(timeout_s=0.5)
    result = audit.run_audit(adapter, checks=["sybil-duplicate"], strict_sybil=True)
    assert result["status"] == "fail"
    assert result["exit_code"] == 1
    assert result["failed"] == ["sybil-duplicate"]


def test_config_loader_parses_rehearsal_toml(tmp_path: Path):
    cfg_file = tmp_path / "rehearsal.toml"
    cfg_file.write_text(
        """
[rehearsal]
adapter = "challenge-quality"
latency_budget_ms = 750
audit_checks = ["nan-inf-guard", "tie-fairness"]
max_weight_drift = 0.03
strict_sybil = true
""",
        encoding="utf-8",
    )
    loaded = config.load_config(cfg_file)
    assert loaded.adapter == "challenge-quality"
    assert loaded.latency_budget_ms == 750.0
    assert loaded.audit_checks == ("nan-inf-guard", "tie-fairness")
    assert loaded.max_weight_drift == 0.03
    assert loaded.strict_sybil is True


def test_cli_audit_emits_single_json(capsys):
    rc = main(["audit", "--checks", "nan-inf-guard,tie-fairness", "--json"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "pass"
    assert payload["exit_code"] == 0
