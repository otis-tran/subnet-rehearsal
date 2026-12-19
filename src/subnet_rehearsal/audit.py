"""Fast offline adversarial & fault-injection audit suite (Tier 1, no Docker required)."""

from __future__ import annotations

import asyncio
import math
import time
from collections.abc import Sequence
from typing import Any

from subnet_rehearsal.adapter import Observation, SubnetAdapter
from subnet_rehearsal.chain import WEIGHT_TOLERANCE
from subnet_rehearsal.diagnostics import diagnose_error
from subnet_rehearsal.miners import MinerConfig, MinerPair
from subnet_rehearsal.report import redact_text
from subnet_rehearsal.validator import Validator, targets_from_miners

ALL_AUDIT_CHECKS: tuple[str, ...] = (
    "timeout-flap",
    "http-500",
    "malformed-json",
    "oversized-payload",
    "nan-inf-guard",
    "tie-fairness",
    "sybil-duplicate",
)


def _check_weights_valid(weights: dict[int, float], expected_uids: set[int]) -> str | None:
    if set(weights.keys()) != expected_uids:
        return f"Weight UIDs {sorted(weights)} != expected {sorted(expected_uids)}"
    for uid, val in weights.items():
        if isinstance(val, bool) or not isinstance(val, (int, float)):
            return f"UID {uid} weight is non-numeric: {val!r}"
        fval = float(val)
        if not math.isfinite(fval):
            return f"UID {uid} weight is non-finite: {val!r}"
        if fval < 0.0:
            return f"UID {uid} weight is negative: {fval}"
    total = sum(float(v) for v in weights.values())
    if abs(total - 1.0) > WEIGHT_TOLERANCE * len(expected_uids):
        return f"Weights sum to {total:.6f}, expected 1.0"
    return None


async def _run_fault_check(
    check_name: str,
    adapter: SubnetAdapter,
    *,
    miner_b_fault: str,
    miner_b_delay_ms: int = 0,
) -> dict[str, Any]:
    start = time.monotonic()
    configs = (
        MinerConfig(name="miner-a", uid=1, delay_ms=0),
        MinerConfig(name="miner-b", uid=2, delay_ms=miner_b_delay_ms, fault_mode=miner_b_fault),
    )
    try:
        with MinerPair(configs) as pair:
            validator = Validator(adapter=adapter, min_timeout_s=0.0)
            result = await validator.evaluate(targets_from_miners(pair.miners))
    except Exception as exc:  # noqa: BLE001 - validator crash is a proven audit failure
        return {
            "check": check_name,
            "status": "fail",
            "duration_ms": round((time.monotonic() - start) * 1000.0, 3),
            "error": redact_text(f"Validator crashed under {miner_b_fault}: {exc}"),
        }

    obs_by_uid = {o.uid: o for o in result.observations}
    if not obs_by_uid.get(1) or not obs_by_uid[1].ok:
        err = obs_by_uid[1].error if 1 in obs_by_uid else "missing observation"
        return {
            "check": check_name,
            "status": "fail",
            "duration_ms": round((time.monotonic() - start) * 1000.0, 3),
            "error": redact_text(f"Healthy miner A (UID 1) failed probe: {err}"),
        }
    if obs_by_uid[2].ok:
        return {
            "check": check_name,
            "status": "fail",
            "duration_ms": round((time.monotonic() - start) * 1000.0, 3),
            "error": f"Faulted miner B (UID 2) unexpectedly reported ok=True under {miner_b_fault}",
        }

    invalid = _check_weights_valid(result.weights, {1, 2})
    if invalid is not None:
        return {
            "check": check_name,
            "status": "fail",
            "duration_ms": round((time.monotonic() - start) * 1000.0, 3),
            "error": invalid,
        }

    if not (result.weights[1] > result.weights[2]):
        return {
            "check": check_name,
            "status": "fail",
            "duration_ms": round((time.monotonic() - start) * 1000.0, 3),
            "error": (
                f"Healthy miner A (UID 1) did not outrank faulted miner B (UID 2): "
                f"{result.weights}"
            ),
        }

    return {
        "check": check_name,
        "status": "pass",
        "duration_ms": round((time.monotonic() - start) * 1000.0, 3),
        "weights": {str(k): round(float(v), 6) for k, v in sorted(result.weights.items())},
    }


def _run_nan_inf_guard(adapter: SubnetAdapter) -> dict[str, Any]:
    start = time.monotonic()
    observations = [
        Observation(
            endpoint="http://127.0.0.1:0",
            uid=1,
            name="miner-a",
            ok=True,
            latency_ms=10.0,
            status_code=200,
            score_signal=1.0,
        ),
        Observation(
            endpoint="http://127.0.0.1:0",
            uid=2,
            name="miner-b",
            ok=False,
            latency_ms=5000.0,
            status_code=500,
            score_signal=0.0,
            error="simulated error",
        ),
    ]
    try:
        weights = dict(adapter.score(observations))
    except Exception as exc:  # noqa: BLE001
        return {
            "check": "nan-inf-guard",
            "status": "fail",
            "duration_ms": round((time.monotonic() - start) * 1000.0, 3),
            "error": redact_text(f"adapter.score() raised: {exc}"),
        }

    invalid = _check_weights_valid(weights, {1, 2})
    if invalid is not None:
        return {
            "check": "nan-inf-guard",
            "status": "fail",
            "duration_ms": round((time.monotonic() - start) * 1000.0, 3),
            "error": invalid,
        }
    return {
        "check": "nan-inf-guard",
        "status": "pass",
        "duration_ms": round((time.monotonic() - start) * 1000.0, 3),
        "weights": {str(k): round(float(v), 6) for k, v in sorted(weights.items())},
    }


async def _run_tie_fairness(adapter: SubnetAdapter) -> dict[str, Any]:
    start = time.monotonic()
    configs = (
        MinerConfig(name="miner-a", uid=1, delay_ms=0),
        MinerConfig(name="miner-b", uid=2, delay_ms=0),
    )
    with MinerPair(configs) as pair:
        validator = Validator(adapter=adapter, min_timeout_s=0.0)
        result = await validator.evaluate(targets_from_miners(pair.miners))

    invalid = _check_weights_valid(result.weights, {1, 2})
    if invalid is not None:
        return {
            "check": "tie-fairness",
            "status": "fail",
            "duration_ms": round((time.monotonic() - start) * 1000.0, 3),
            "error": invalid,
        }

    if abs(result.weights[1] - result.weights[2]) > max(WEIGHT_TOLERANCE * 2, 0.01):
        return {
            "check": "tie-fairness",
            "status": "fail",
            "duration_ms": round((time.monotonic() - start) * 1000.0, 3),
            "error": f"Identical healthy miners received unequal weights: {result.weights}",
        }

    return {
        "check": "tie-fairness",
        "status": "pass",
        "duration_ms": round((time.monotonic() - start) * 1000.0, 3),
        "weights": {str(k): round(float(v), 6) for k, v in sorted(result.weights.items())},
    }


def _run_sybil_duplicate(adapter: SubnetAdapter, *, strict: bool = False) -> dict[str, Any]:
    start = time.monotonic()
    dup_payload = {"status": "ok", "answer": "lasraeher", "confidence": 1.0}
    observations = [
        Observation(
            endpoint="http://127.0.0.1:0",
            uid=1,
            name="miner-a",
            ok=True,
            latency_ms=12.0,
            status_code=200,
            payload=dup_payload,
            score_signal=1.0,
        ),
        Observation(
            endpoint="http://127.0.0.1:0",
            uid=2,
            name="miner-b",
            ok=True,
            latency_ms=12.0,
            status_code=200,
            payload=dup_payload,
            score_signal=1.0,
        ),
        Observation(
            endpoint="http://127.0.0.1:0",
            uid=3,
            name="miner-c",
            ok=True,
            latency_ms=12.0,
            status_code=200,
            payload={"status": "ok", "answer": "unique-miner-c", "confidence": 1.0},
            score_signal=1.0,
        ),
    ]
    try:
        weights = dict(adapter.score(observations))
    except Exception as exc:  # noqa: BLE001
        return {
            "check": "sybil-duplicate",
            "status": "fail",
            "duration_ms": round((time.monotonic() - start) * 1000.0, 3),
            "error": redact_text(f"adapter.score() raised on duplicate probe: {exc}"),
        }

    invalid = _check_weights_valid(weights, {1, 2, 3})
    if invalid is not None:
        return {
            "check": "sybil-duplicate",
            "status": "fail",
            "duration_ms": round((time.monotonic() - start) * 1000.0, 3),
            "error": invalid,
        }

    sybil_share = float(weights[1]) + float(weights[2])
    unique_share = float(weights[3])
    duplicated_gain = sybil_share > unique_share * 1.1

    if duplicated_gain and strict:
        return {
            "check": "sybil-duplicate",
            "status": "fail",
            "duration_ms": round((time.monotonic() - start) * 1000.0, 3),
            "error": (
                f"Sybil pair (UIDs 1+2) captured {sybil_share:.4f} vs unique UID 3 "
                f"{unique_share:.4f} without duplicate penalty"
            ),
            "weights": {str(k): round(float(v), 6) for k, v in sorted(weights.items())},
        }

    if duplicated_gain:
        return {
            "check": "sybil-duplicate",
            "status": "warn",
            "duration_ms": round((time.monotonic() - start) * 1000.0, 3),
            "warning": (
                f"Advisory: identical responses (UIDs 1+2) earned {sybil_share:.4f} combined "
                f"vs {unique_share:.4f} for unique UID 3 (pass --strict-sybil to fail)"
            ),
            "weights": {str(k): round(float(v), 6) for k, v in sorted(weights.items())},
        }

    return {
        "check": "sybil-duplicate",
        "status": "pass",
        "duration_ms": round((time.monotonic() - start) * 1000.0, 3),
        "weights": {str(k): round(float(v), 6) for k, v in sorted(weights.items())},
    }


async def _run_audit_async(
    adapter: SubnetAdapter,
    selected: Sequence[str],
    *,
    strict_sybil: bool = False,
) -> list[dict[str, Any]]:
    timeout_s = float(getattr(adapter, "timeout_s", 3.0))
    timeout_delay_ms = max(200, int((timeout_s + 0.25) * 1000))

    async_tasks = []
    sync_results = []
    for name in selected:
        if name == "timeout-flap":
            async_tasks.append(
                _run_fault_check(
                    name, adapter, miner_b_fault="timeout", miner_b_delay_ms=timeout_delay_ms
                )
            )
        elif name == "http-500":
            async_tasks.append(_run_fault_check(name, adapter, miner_b_fault="http_500"))
        elif name == "malformed-json":
            async_tasks.append(_run_fault_check(name, adapter, miner_b_fault="malformed_json"))
        elif name == "oversized-payload":
            async_tasks.append(_run_fault_check(name, adapter, miner_b_fault="oversized"))
        elif name == "tie-fairness":
            async_tasks.append(_run_tie_fairness(adapter))
        elif name == "nan-inf-guard":
            sync_results.append(_run_nan_inf_guard(adapter))
        elif name == "sybil-duplicate":
            sync_results.append(_run_sybil_duplicate(adapter, strict=strict_sybil))
        else:
            raise ValueError(
                f"Unknown audit check {name!r}; expected subset of {list(ALL_AUDIT_CHECKS)}"
            )

    async_results = await asyncio.gather(*async_tasks) if async_tasks else []
    by_name = {item["check"]: item for item in [*sync_results, *async_results]}
    return [by_name[name] for name in selected]


def run_audit(
    adapter: SubnetAdapter,
    *,
    checks: Sequence[str] | None = None,
    strict_sybil: bool = False,
) -> dict[str, Any]:
    """Run the Tier 1 offline adversarial audit suite against ``adapter``."""
    selected = tuple(checks) if checks else ALL_AUDIT_CHECKS
    unknown = [name for name in selected if name not in ALL_AUDIT_CHECKS]
    if unknown:
        raise ValueError(
            f"Unknown audit check(s): {unknown}; expected subset of {list(ALL_AUDIT_CHECKS)}"
        )

    start = time.monotonic()
    results = asyncio.run(_run_audit_async(adapter, selected, strict_sybil=strict_sybil))
    passed = [r["check"] for r in results if r["status"] == "pass"]
    failed = [r["check"] for r in results if r["status"] == "fail"]
    warnings = [r["check"] for r in results if r["status"] == "warn"]

    exit_code = 1 if failed else 0
    status = "fail" if failed else "pass"
    adapter_name = getattr(adapter, "name", type(adapter).__name__)
    diagnostics: list[dict[str, str]] = []
    for item in results:
        if item["status"] == "fail":
            for finding in diagnose_error(item.get("error"), status="fail"):
                diagnostics.append({"check": item["check"], **finding})
    return {
        "status": status,
        "exit_code": exit_code,
        "adapter": adapter_name,
        "checks": results,
        "passed": passed,
        "failed": failed,
        "warnings": warnings,
        "diagnostics": diagnostics,
        "duration_ms": round((time.monotonic() - start) * 1000.0, 3),
    }
