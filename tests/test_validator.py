import asyncio

import pytest

from subnet_rehearsal.adapter import (
    ChallengeQualityAdapter,
    HttpLatencyAdapter,
    SubnetAdapter,
)
from subnet_rehearsal.chain import WEIGHT_TOLERANCE
from subnet_rehearsal.miners import MinerConfig, MinerPair
from subnet_rehearsal.scenarios import (
    SLOW_MINER_DELAY_MS,
    BuggedLatencyValidator,
    ScenarioAssertionError,
    get_scenario,
    run_scenario_verification,
    verify_scenario_outcome,
)
from subnet_rehearsal.validator import Validator, targets_from_miners


def test_healthy():
    exit_code, result, details = asyncio.run(run_scenario_verification("healthy"))
    assert exit_code == 0
    assert details["ok"] is True
    assert result is not None
    assert len(result.observations) == 2
    assert all(obs.ok for obs in result.observations)
    assert all(obs.latency_ms < 1000.0 for obs in result.observations)
    assert abs(result.weights[1] - 0.5) <= WEIGHT_TOLERANCE
    assert abs(result.weights[2] - 0.5) <= WEIGHT_TOLERANCE


def test_slow_miner():
    exit_code, result, details = asyncio.run(run_scenario_verification("slow-miner"))
    assert exit_code == 0
    assert details["ok"] is True
    assert result is not None
    obs_by_uid = {obs.uid: obs for obs in result.observations}
    assert obs_by_uid[1].ok is True
    assert obs_by_uid[2].ok is True
    assert obs_by_uid[1].latency_ms < 1000.0
    assert obs_by_uid[2].latency_ms >= SLOW_MINER_DELAY_MS * 0.85
    assert abs(result.weights[1] - 0.9) <= WEIGHT_TOLERANCE
    assert abs(result.weights[2] - 0.1) <= WEIGHT_TOLERANCE


def test_role_swap():
    exit_code, result, details = asyncio.run(run_scenario_verification("role-swap"))
    assert exit_code == 0
    assert details["ok"] is True
    assert result is not None
    obs_by_uid = {obs.uid: obs for obs in result.observations}
    assert obs_by_uid[1].ok is True
    assert obs_by_uid[2].ok is True
    assert obs_by_uid[1].latency_ms >= SLOW_MINER_DELAY_MS * 0.85
    assert obs_by_uid[2].latency_ms < 1000.0
    assert abs(result.weights[1] - 0.1) <= WEIGHT_TOLERANCE
    assert abs(result.weights[2] - 0.9) <= WEIGHT_TOLERANCE


def test_bugged_validator():
    bugged = BuggedLatencyValidator()
    exit_code, result, details = asyncio.run(
        run_scenario_verification("slow-miner", validator=bugged)
    )
    assert exit_code == 1
    assert result is not None
    assert result.weights[2] > result.weights[1]
    assert "error" in details

    scenario = get_scenario("slow-miner")
    with pytest.raises(ScenarioAssertionError):
        verify_scenario_outcome(scenario, result.observations, result.weights)


def test_second_distinct_adapter_challenge_quality():
    adapter = ChallengeQualityAdapter(challenge="subtensor", timeout_s=3.0)
    assert isinstance(adapter, SubnetAdapter)
    assert isinstance(HttpLatencyAdapter(), SubnetAdapter)

    configs = (
        MinerConfig(name="miner-a", uid=10, delay_ms=0, quality_score=0.9),
        MinerConfig(name="miner-b", uid=20, delay_ms=0, quality_score=0.1),
    )
    with MinerPair(configs) as pair:
        validator = Validator(adapter=adapter)
        result = asyncio.run(validator.evaluate(targets_from_miners(pair.miners)))

    assert result.adapter_name == "challenge-quality"
    assert all(obs.ok for obs in result.observations)
    assert abs(result.weights[10] - 0.9) <= 1e-6
    assert abs(result.weights[20] - 0.1) <= 1e-6


def test_miner_pair_robust_shutdown_and_loopback_guard():
    with pytest.raises(ValueError, match="loopback"):
        MinerConfig(name="bad", uid=1, host="0.0.0.0")

    with pytest.raises(ValueError, match="exceed slow-miner delay"):
        Validator(adapter=HttpLatencyAdapter(timeout_s=1.0))

    configs = (
        MinerConfig(name="miner-a", uid=1, delay_ms=0),
        MinerConfig(name="miner-b", uid=2, delay_ms=0),
    )
    pair = MinerPair(configs)
    with pytest.raises(RuntimeError, match="simulated failure"), pair:
        assert all(m.is_running for m in pair.miners)
        raise RuntimeError("simulated failure")

    assert all(not m.is_running for m in pair.miners)


def test_verify_scenario_outcome_dropped_zero_and_infra_failure():
    from dataclasses import replace

    from subnet_rehearsal.adapter import Observation
    from subnet_rehearsal.scenarios import MinerInfrastructureError, ScenarioMinerSpec

    base = get_scenario("slow-miner")
    zero_scenario = replace(base, latency_budget_ms=1000.0)
    # Monkeypatch expected_weights via subclass-like behavior: use ScenarioSpec where one miner is 0.0
    class ZeroScenario(type(zero_scenario)):
        def expected_weights(self, *, uid_a: int = 1, uid_b: int = 2) -> dict[int, float]:
            return {uid_a: 1.0, uid_b: 0.0}

    zs = ZeroScenario(
        name="zero-test",
        miner_a=ScenarioMinerSpec(name="miner-a", delay_ms=0),
        miner_b=ScenarioMinerSpec(name="miner-b", delay_ms=1500),
    )
    obs = [
        Observation(uid=1, name="miner-a", endpoint="http://127.0.0.1:8001", ok=True, latency_ms=2.0, status_code=200),
        Observation(uid=2, name="miner-b", endpoint="http://127.0.0.1:8002", ok=True, latency_ms=1505.0, status_code=200),
    ]
    res = verify_scenario_outcome(zs, obs, {1: 1.0})
    assert res["ok"] is True
    assert res["observed_weights"] == {1: 1.0, 2: 0.0}

    with pytest.raises(ScenarioAssertionError):
        verify_scenario_outcome(zs, obs, {1: 1.0, 3: 0.0})

    with pytest.raises(ScenarioAssertionError):
        verify_scenario_outcome(base, obs, {1: 0.9})

    bad_obs = [
        Observation(uid=1, name="miner-a", endpoint="http://127.0.0.1:8001", ok=False, latency_ms=1.0, status_code=500, error="HTTP 500"),
        Observation(uid=2, name="miner-b", endpoint="http://127.0.0.1:8002", ok=True, latency_ms=1505.0, status_code=200),
    ]
    with pytest.raises(MinerInfrastructureError, match="failed health probe"):
        verify_scenario_outcome(zs, bad_obs, {1: 1.0})
