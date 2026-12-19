"""Unit and adversarial audit tests for real active subnet adapters and offline demo."""

from __future__ import annotations

import asyncio
import math

import pytest

from subnet_rehearsal import audit
from subnet_rehearsal.adapter import Observation, SubnetAdapter, load_adapter
from subnet_rehearsal.miners import MinerConfig, MinerPair
from subnet_rehearsal.real_subnets import ApexChallengeAdapter, ChutesInferenceAdapter
from subnet_rehearsal.validator import Validator, targets_from_miners


def test_load_real_subnet_builtin_aliases():
    chutes = load_adapter("chutes-sn64")
    apex = load_adapter("apex-sn1")
    assert isinstance(chutes, ChutesInferenceAdapter)
    assert isinstance(apex, ApexChallengeAdapter)
    assert isinstance(chutes, SubnetAdapter)
    assert isinstance(apex, SubnetAdapter)


def test_real_subnet_adapter_validation_errors():
    with pytest.raises(ValueError):
        ChutesInferenceAdapter(challenge="")
    with pytest.raises(ValueError):
        ChutesInferenceAdapter(sla_ms=-1.0)
    with pytest.raises(ValueError):
        ChutesInferenceAdapter(decay_ms=0.0)
    with pytest.raises(ValueError):
        ApexChallengeAdapter(quality_weight=1.5)
    with pytest.raises(ValueError):
        ApexChallengeAdapter(temperature=0.0)


def test_chutes_sn64_sla_decay_and_wrong_answer_zeroing():
    adapter = ChutesInferenceAdapter(timeout_s=2.0, sla_ms=100.0, decay_ms=200.0)
    configs = (
        MinerConfig(name="miner-a", uid=1, delay_ms=0, quality_score=1.0),
        MinerConfig(name="miner-b", uid=2, delay_ms=400, quality_score=1.0),
    )
    with MinerPair(configs) as pair:
        validator = Validator(adapter=adapter, min_timeout_s=0.0)
        result = asyncio.run(validator.evaluate(targets_from_miners(pair.miners)))

    assert result.weights[1] > result.weights[2] > 0.0
    assert math.isclose(sum(result.weights.values()), 1.0, abs_tol=1e-6)

    wrong_configs = (
        MinerConfig(name="miner-a", uid=1, delay_ms=0, quality_score=1.0),
        MinerConfig(name="miner-b", uid=2, delay_ms=0, fault_mode="wrong_answer"),
    )
    with MinerPair(wrong_configs) as pair:
        validator = Validator(adapter=adapter, min_timeout_s=0.0)
        wrong_result = asyncio.run(validator.evaluate(targets_from_miners(pair.miners)))

    assert wrong_result.weights[1] == pytest.approx(1.0)
    assert wrong_result.weights[2] == pytest.approx(0.0)


def test_apex_sn1_quality_softmax_and_fault_zeroing():
    adapter = ApexChallengeAdapter(timeout_s=2.0, sla_ms=100.0, max_latency_ms=1000.0)
    configs = (
        MinerConfig(name="miner-a", uid=1, delay_ms=0, quality_score=0.95),
        MinerConfig(name="miner-b", uid=2, delay_ms=0, quality_score=0.50),
    )
    with MinerPair(configs) as pair:
        validator = Validator(adapter=adapter, min_timeout_s=0.0)
        result = asyncio.run(validator.evaluate(targets_from_miners(pair.miners)))

    assert result.weights[1] > result.weights[2] > 0.0
    assert math.isclose(sum(result.weights.values()), 1.0, abs_tol=1e-6)

    wrong_configs = (
        MinerConfig(name="miner-a", uid=1, delay_ms=0, quality_score=1.0),
        MinerConfig(name="miner-b", uid=2, delay_ms=0, fault_mode="wrong_answer"),
    )
    with MinerPair(wrong_configs) as pair:
        validator = Validator(adapter=adapter, min_timeout_s=0.0)
        wrong_result = asyncio.run(validator.evaluate(targets_from_miners(pair.miners)))

    assert wrong_result.weights[1] == pytest.approx(1.0)
    assert wrong_result.weights[2] == pytest.approx(0.0)


def test_real_subnet_adapters_nan_inf_and_empty_guards():
    for adapter in (ChutesInferenceAdapter(), ApexChallengeAdapter()):
        assert adapter.score([]) == {}
        bad_obs = [
            Observation(endpoint="http://127.0.0.1:0", uid=1, ok=True, latency_ms=float("nan"), score_signal=float("inf")),
            Observation(endpoint="http://127.0.0.1:0", uid=2, ok=False, latency_ms=10.0, score_signal=0.0),
        ]
        weights = adapter.score(bad_obs)
        assert set(weights) == {1, 2}
        assert all(math.isfinite(v) and v >= 0.0 for v in weights.values())
        assert math.isclose(sum(weights.values()), 1.0, abs_tol=1e-6)


def test_audit_passes_for_chutes_sn64_and_apex_sn1():
    for alias in ("chutes-sn64", "apex-sn1"):
        adapter = load_adapter(alias)
        # Tighten timeout slightly so timeout-flap completes quickly.
        adapter.timeout_s = 0.5  # type: ignore[attr-defined]
        report = audit.run_audit(adapter)
        assert report["status"] == "pass", f"{alias} audit failed: {report}"
        assert report["exit_code"] == 0
        assert report["failed"] == []
