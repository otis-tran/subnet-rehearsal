"""Scenario definitions, independent assertions (without calling score()), and negative test fixture."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from subnet_rehearsal.adapter import (
    FAST_MINER_WEIGHT,
    LATENCY_BUDGET_MS,
    SLOW_MINER_WEIGHT,
    Observation,
)
from subnet_rehearsal.chain import WEIGHT_TOLERANCE
from subnet_rehearsal.miners import MinerConfig, MinerPair
from subnet_rehearsal.validator import ValidationResult, Validator, targets_from_miners

SLOW_MINER_DELAY_MS = 1500


class ScenarioAssertionError(Exception):
    """Independent scenario invariant failure (maps to exit code 1)."""


class MinerInfrastructureError(RuntimeError):
    """Local miner infrastructure failure (maps to exit code 2)."""


@dataclass(frozen=True)
class ScenarioMinerSpec:
    """Configured role and delay for a miner in a scenario."""

    name: str
    delay_ms: int
    expected_ok: bool = True
    fault_mode: str = "none"
    quality_score: float = 1.0


@dataclass(frozen=True)
class ScenarioSpec:
    """Definition of a rehearsal scenario and its independent expectations."""

    name: str
    miner_a: ScenarioMinerSpec
    miner_b: ScenarioMinerSpec
    latency_budget_ms: float = LATENCY_BUDGET_MS
    check_latency: bool = True
    expected_weights_override: Mapping[int, float] | None = None
    miner_a_weight: float | None = None
    miner_b_weight: float | None = None
    stale_version: bool = False
    set_weights_version: int | None = None
    submitted_version_key: int = 0
    commit_reveal_enabled: bool | None = None
    uid_reuse: bool = False
    swap_hotkey_trap: bool = False

    def build_miner_configs(self, *, uid_a: int = 1, uid_b: int = 2) -> tuple[MinerConfig, MinerConfig]:
        if uid_a == uid_b:
            raise ValueError("Miner UIDs must be distinct")
        return (
            MinerConfig(
                name=self.miner_a.name,
                uid=uid_a,
                delay_ms=self.miner_a.delay_ms,
                quality_score=self.miner_a.quality_score,
            ),
            MinerConfig(
                name=self.miner_b.name,
                uid=uid_b,
                delay_ms=self.miner_b.delay_ms,
                quality_score=self.miner_b.quality_score,
            ),
        )

    def expected_weights(self, *, uid_a: int = 1, uid_b: int = 2) -> dict[int, float]:
        """Compute expected weights independently from scenario config (not from adapter.score)."""
        if self.expected_weights_override is not None:
            return dict(self.expected_weights_override)
        if self.miner_a_weight is not None and self.miner_b_weight is not None:
            return {uid_a: self.miner_a_weight, uid_b: self.miner_b_weight}
        a_slow = self.miner_a.delay_ms > self.latency_budget_ms
        b_slow = self.miner_b.delay_ms > self.latency_budget_ms
        if a_slow == b_slow:
            return {uid_a: 0.5, uid_b: 0.5}
        if a_slow:
            return {uid_a: SLOW_MINER_WEIGHT, uid_b: FAST_MINER_WEIGHT}
        return {uid_a: FAST_MINER_WEIGHT, uid_b: SLOW_MINER_WEIGHT}


SCENARIOS: dict[str, ScenarioSpec] = {
    "healthy": ScenarioSpec(
        name="healthy",
        miner_a=ScenarioMinerSpec(name="miner-a", delay_ms=0),
        miner_b=ScenarioMinerSpec(name="miner-b", delay_ms=0),
    ),
    "slow-miner": ScenarioSpec(
        name="slow-miner",
        miner_a=ScenarioMinerSpec(name="miner-a", delay_ms=0),
        miner_b=ScenarioMinerSpec(name="miner-b", delay_ms=SLOW_MINER_DELAY_MS),
    ),
    "role-swap": ScenarioSpec(
        name="role-swap",
        miner_a=ScenarioMinerSpec(name="miner-a", delay_ms=SLOW_MINER_DELAY_MS),
        miner_b=ScenarioMinerSpec(name="miner-b", delay_ms=0),
    ),
    "stale-version": ScenarioSpec(
        name="stale-version",
        miner_a=ScenarioMinerSpec(name="miner-a", delay_ms=0),
        miner_b=ScenarioMinerSpec(name="miner-b", delay_ms=SLOW_MINER_DELAY_MS),
        stale_version=True,
        set_weights_version=5,
        submitted_version_key=0,
    ),
    "uid-reuse": ScenarioSpec(
        name="uid-reuse",
        miner_a=ScenarioMinerSpec(name="miner-a", delay_ms=0),
        miner_b=ScenarioMinerSpec(name="miner-b", delay_ms=SLOW_MINER_DELAY_MS),
        uid_reuse=True,
    ),
    "swap-hotkey-trap": ScenarioSpec(
        name="swap-hotkey-trap",
        miner_a=ScenarioMinerSpec(name="miner-a", delay_ms=0),
        miner_b=ScenarioMinerSpec(name="miner-b", delay_ms=0),
        swap_hotkey_trap=True,
    ),
}


def get_scenario(name: str) -> ScenarioSpec:
    """Return a registered ScenarioSpec by name."""
    try:
        return SCENARIOS[name]
    except KeyError as exc:
        raise ValueError(f"Unknown scenario {name!r}; expected one of {sorted(SCENARIOS)}") from exc


def verify_scenario_outcome(
    scenario: ScenarioSpec,
    observations: Sequence[Observation],
    weights: Mapping[int, float],
    *,
    uid_a: int = 1,
    uid_b: int = 2,
    tolerance: float = WEIGHT_TOLERANCE,
) -> dict[str, Any]:
    """Independently verify observations and weights without calling adapter.score()."""
    expected_uids = {uid_a, uid_b}
    obs_by_uid = {obs.uid: obs for obs in observations}
    if set(obs_by_uid.keys()) != expected_uids:
        raise ScenarioAssertionError(
            f"Observation UIDs {sorted(obs_by_uid)} do not match expected {sorted(expected_uids)}"
        )
    expected = scenario.expected_weights(uid_a=uid_a, uid_b=uid_b)
    extra_uids = set(weights.keys()) - expected_uids
    if extra_uids:
        raise ScenarioAssertionError(
            f"Weight UIDs {sorted(weights)} do not match expected {sorted(expected_uids)}"
        )
    missing_nonzero = [
        uid for uid in expected_uids if uid not in weights and float(expected[uid]) > tolerance
    ]
    if missing_nonzero:
        raise ScenarioAssertionError(
            f"Weight UIDs {sorted(weights)} do not match expected {sorted(expected_uids)}"
        )
    normalized_weights = {uid: float(weights.get(uid, 0.0)) for uid in expected_uids}

    spec_by_uid = {uid_a: scenario.miner_a, uid_b: scenario.miner_b}
    for uid, spec in spec_by_uid.items():
        obs = obs_by_uid[uid]
        if spec.expected_ok and not obs.ok:
            raise MinerInfrastructureError(
                f"Miner {spec.name} (UID {uid}) failed health probe: {obs.error}"
            )
        if not spec.expected_ok and obs.ok:
            raise ScenarioAssertionError(
                f"Miner {spec.name} (UID {uid}) unexpectedly succeeded in fault scenario"
            )
        if not scenario.check_latency:
            continue
        if spec.delay_ms <= scenario.latency_budget_ms:
            if obs.latency_ms > scenario.latency_budget_ms:
                raise ScenarioAssertionError(
                    f"Fast miner {spec.name} (UID {uid}) exceeded latency budget: "
                    f"{obs.latency_ms}ms > {scenario.latency_budget_ms}ms"
                )
        else:
            min_observed_ms = spec.delay_ms * 0.85
            if obs.latency_ms <= scenario.latency_budget_ms or obs.latency_ms < min_observed_ms:
                raise ScenarioAssertionError(
                    f"Slow miner {spec.name} (UID {uid}) did not exhibit expected delay "
                    f"(observed={obs.latency_ms}ms, configured={spec.delay_ms}ms)"
                )

    total_weight = sum(normalized_weights.values())
    if any(w < 0.0 for w in normalized_weights.values()):
        raise ScenarioAssertionError(f"Negative weight observed: {dict(weights)}")
    if abs(total_weight - 1.0) > tolerance * len(expected_uids):
        raise ScenarioAssertionError(f"Weights sum to {total_weight}, expected 1.0")

    if expected[uid_a] > expected[uid_b] and not (normalized_weights[uid_a] > normalized_weights[uid_b]):
        raise ScenarioAssertionError(
            f"Expected UID {uid_a} to outrank UID {uid_b}, got {dict(weights)}"
        )
    if expected[uid_b] > expected[uid_a] and not (normalized_weights[uid_b] > normalized_weights[uid_a]):
        raise ScenarioAssertionError(
            f"Expected UID {uid_b} to outrank UID {uid_a}, got {dict(weights)}"
        )

    deltas: dict[int, float] = {}
    for uid, exp_val in expected.items():
        obs_val = normalized_weights[uid]
        delta = abs(obs_val - exp_val)
        deltas[uid] = delta
        if delta > tolerance:
            raise ScenarioAssertionError(
                f"Weight mismatch for UID {uid}: observed={obs_val}, expected={exp_val}, "
                f"delta={delta} > tolerance={tolerance}"
            )

    return {
        "ok": True,
        "scenario": scenario.name,
        "expected_weights": expected,
        "observed_weights": {uid: normalized_weights[uid] for uid in sorted(expected_uids)},
        "max_delta": max(deltas.values(), default=0.0),
    }


def verify_hotkey_weights(
    expected_by_hotkey: Mapping[str, float],
    observed_by_hotkey: Mapping[str, float],
    *,
    tolerance: float = WEIGHT_TOLERANCE,
) -> dict[str, Any]:
    """Verify finalized weights keyed by hotkey (catches UID reuse / hotkey drift)."""
    expected = {str(k): float(v) for k, v in expected_by_hotkey.items()}
    observed = {str(k): float(v) for k, v in observed_by_hotkey.items()}
    deltas: dict[str, float] = {}
    mismatches: list[str] = []
    for hotkey, exp_val in expected.items():
        obs_val = observed.get(hotkey, 0.0)
        delta = abs(obs_val - exp_val)
        deltas[hotkey] = delta
        if delta > tolerance:
            mismatches.append(f"{hotkey}: observed={obs_val}, expected={exp_val}")
    for hotkey, obs_val in observed.items():
        if hotkey not in expected and obs_val > tolerance:
            mismatches.append(f"{hotkey}: observed={obs_val}, expected=0.0")
    if mismatches:
        raise ScenarioAssertionError(
            "UID_HOTKEY_DRIFT: finalized weights diverged from hotkey-keyed expectations — "
            + "; ".join(mismatches)
        )
    return {
        "ok": True,
        "expected_by_hotkey": expected,
        "observed_by_hotkey": observed,
        "max_delta": max(deltas.values(), default=0.0),
    }


def build_uid_reuse_drift(
    *,
    score_uid_to_hotkey: Mapping[int, str],
    finalized_uid_to_hotkey: Mapping[int, str],
    expected_by_hotkey: Mapping[str, float],
    observed_by_uid: Mapping[int, float],
    tolerance: float = WEIGHT_TOLERANCE,
) -> list[dict[str, Any]]:
    """Build a UID -> hotkey drift table comparing score-time and finalized mappings."""
    observed_by_hotkey: dict[str, float] = {}
    for uid, weight in observed_by_uid.items():
        hotkey = finalized_uid_to_hotkey.get(int(uid))
        key = hotkey or f"unregistered-uid-{uid}"
        observed_by_hotkey[key] = observed_by_hotkey.get(key, 0.0) + float(weight)

    hotkey_at_score_by_uid: dict[str, str] = {}
    for uid, hotkey in score_uid_to_hotkey.items():
        hotkey_at_score_by_uid[str(uid)] = str(hotkey)

    rows: list[dict[str, Any]] = []
    all_uids = sorted(
        {int(uid) for uid in score_uid_to_hotkey}
        | {int(uid) for uid in finalized_uid_to_hotkey}
        | {int(uid) for uid in observed_by_uid}
    )
    for uid in all_uids:
        score_hotkey = score_uid_to_hotkey.get(uid)
        final_hotkey = finalized_uid_to_hotkey.get(uid)
        if final_hotkey is not None:
            expected_weight = float(expected_by_hotkey.get(final_hotkey, 0.0))
        elif score_hotkey is not None:
            expected_weight = float(expected_by_hotkey.get(score_hotkey, 0.0))
        else:
            expected_weight = 0.0
        observed_weight = float(observed_by_uid.get(uid, 0.0))
        misassigned = (
            observed_weight
            if abs(observed_weight - expected_weight) > tolerance
            else 0.0
        )
        rows.append(
            {
                "uid": uid,
                "hotkey_at_score": score_hotkey,
                "hotkey_at_finalized": final_hotkey,
                "expected_hotkey_weight": round(expected_weight, 6),
                "observed_weight": round(observed_weight, 6),
                "misassigned_weight": round(misassigned, 6),
            }
        )
    return rows


async def run_scenario_verification(
    scenario_name: str,
    *,
    validator: Validator | None = None,
    uid_a: int = 1,
    uid_b: int = 2,
    tolerance: float = WEIGHT_TOLERANCE,
) -> tuple[int, ValidationResult | None, dict[str, Any]]:
    """Run local HTTP miners + validator for a scenario and return (exit_code, result, details)."""
    try:
        scenario = get_scenario(scenario_name)
        configs = scenario.build_miner_configs(uid_a=uid_a, uid_b=uid_b)
        active_validator = validator or Validator()
    except Exception as exc:  # noqa: BLE001 - operational setup failure maps to exit 2
        return 2, None, {"error": str(exc)}

    result: ValidationResult | None = None
    try:
        with MinerPair(configs) as pair:
            targets = targets_from_miners(pair.miners)
            result = await active_validator.evaluate(targets)
    except Exception as exc:  # noqa: BLE001 - HTTP/server operational failure maps to exit 2
        return 2, result, {"error": str(exc)}

    try:
        details = verify_scenario_outcome(
            scenario,
            result.observations,
            result.weights,
            uid_a=uid_a,
            uid_b=uid_b,
            tolerance=tolerance,
        )
        return 0, result, details
    except ScenarioAssertionError as exc:
        return 1, result, {"error": str(exc)}


class BuggedLatencyValidator(Validator):
    """Negative-test-only validator fixture that rewards the slow miner instead of the fast one.

    Never expose this fixture in production CLI flags.
    """

    async def evaluate(self, targets):  # type: ignore[override]
        result = await super().evaluate(targets)
        if len(result.weights) == 2:
            uids = list(result.weights.keys())
            w0, w1 = result.weights[uids[0]], result.weights[uids[1]]
            inverted = {uids[0]: w1, uids[1]: w0}
            return ValidationResult(
                observations=result.observations,
                weights=inverted,
                latencies_ms=result.latencies_ms,
                adapter_name=f"{result.adapter_name}-bugged",
            )
        return result


LIFECYCLE_ROUNDS: tuple[ScenarioSpec, ...] = (
    ScenarioSpec(
        name="round-1-healthy",
        miner_a=ScenarioMinerSpec(name="miner-a", delay_ms=0),
        miner_b=ScenarioMinerSpec(name="miner-b", delay_ms=0),
    ),
    ScenarioSpec(
        name="round-2-degraded",
        miner_a=ScenarioMinerSpec(name="miner-a", delay_ms=0),
        miner_b=ScenarioMinerSpec(name="miner-b", delay_ms=SLOW_MINER_DELAY_MS),
    ),
    ScenarioSpec(
        name="round-3-recovered",
        miner_a=ScenarioMinerSpec(name="miner-a", delay_ms=0),
        miner_b=ScenarioMinerSpec(name="miner-b", delay_ms=0),
    ),
)


async def run_lifecycle_verification(
    *,
    validator: Validator | None = None,
    uid_a: int = 1,
    uid_b: int = 2,
    tolerance: float = WEIGHT_TOLERANCE,
    rounds: Sequence[ScenarioSpec] = LIFECYCLE_ROUNDS,
) -> dict[str, Any]:
    """Run a multi-round healthy -> degraded -> recovered sequence on local HTTP miners.

    Verifies both penalty when a miner degrades and weight recovery once it heals.
    """
    active_validator = validator or Validator()
    round_reports: list[dict[str, Any]] = []
    failed_rounds: list[str] = []

    for spec in rounds:
        configs = spec.build_miner_configs(uid_a=uid_a, uid_b=uid_b)
        try:
            with MinerPair(configs) as pair:
                result = await active_validator.evaluate(targets_from_miners(pair.miners))
            details = verify_scenario_outcome(
                spec,
                result.observations,
                result.weights,
                uid_a=uid_a,
                uid_b=uid_b,
                tolerance=tolerance,
            )
            round_reports.append(
                {
                    "round": spec.name,
                    "status": "pass",
                    "expected_weights": {str(k): v for k, v in details["expected_weights"].items()},
                    "observed_weights": {str(k): v for k, v in details["observed_weights"].items()},
                    "latencies_ms": {str(k): v for k, v in result.latencies_ms.items()},
                }
            )
        except (ScenarioAssertionError, MinerInfrastructureError) as exc:
            failed_rounds.append(spec.name)
            round_reports.append(
                {
                    "round": spec.name,
                    "status": "fail",
                    "error": str(exc),
                }
            )

    exit_code = 1 if failed_rounds else 0
    return {
        "status": "fail" if failed_rounds else "pass",
        "exit_code": exit_code,
        "adapter": getattr(active_validator.adapter, "name", type(active_validator.adapter).__name__),
        "rounds": round_reports,
        "failed_rounds": failed_rounds,
    }
