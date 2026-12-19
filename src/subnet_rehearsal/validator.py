"""Validator probing local HTTP miners via a SubnetAdapter and computing weights."""

from __future__ import annotations

import asyncio
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from subnet_rehearsal.adapter import (
    DEFAULT_HTTP_TIMEOUT_S,
    LATENCY_BUDGET_MS,
    HttpLatencyAdapter,
    Observation,
    SubnetAdapter,
)
from subnet_rehearsal.miners import LocalHttpMiner

SLOW_MINER_DELAY_S = 1.5
U16_MAX = 65535


@dataclass(frozen=True)
class MinerTarget:
    """Target miner endpoint and UID for validator probing."""

    uid: int
    name: str
    endpoint: str


@dataclass(frozen=True)
class ValidationResult:
    """Measured observations and computed weights from one validator round."""

    observations: tuple[Observation, ...]
    weights: dict[int, float]
    latencies_ms: dict[int, float]
    adapter_name: str
    integration_type: str = "custom"


@dataclass(frozen=True)
class WeightsPayload:
    """Validated weights payload ready for ``bt.SetWeights``."""

    uids: tuple[int, ...]
    weights: tuple[float, ...]
    version_key: int = 0
    raw_u16: bool = False
    source: str = "sr_default"


class PayloadValidationError(ValueError):
    """Adapter-provided weights payload violated submission invariants (exit 2)."""


def targets_from_miners(miners: Sequence[LocalHttpMiner]) -> list[MinerTarget]:
    """Build MinerTarget entries from running LocalHttpMiner instances."""
    return [
        MinerTarget(uid=miner.config.uid, name=miner.config.name, endpoint=miner.url)
        for miner in miners
    ]


class Validator:
    """Queries miners using a SubnetAdapter and scores their responses."""

    def __init__(
        self,
        adapter: SubnetAdapter | None = None,
        *,
        min_timeout_s: float = SLOW_MINER_DELAY_S,
    ) -> None:
        self.adapter: SubnetAdapter = adapter or HttpLatencyAdapter(
            timeout_s=DEFAULT_HTTP_TIMEOUT_S,
            latency_budget_ms=LATENCY_BUDGET_MS,
        )
        timeout_s = getattr(self.adapter, "timeout_s", None)
        if timeout_s is not None and float(timeout_s) <= float(min_timeout_s):
            raise ValueError(
                f"Adapter timeout_s ({timeout_s}s) must exceed slow-miner delay ({min_timeout_s}s)"
            )

    async def _query_target(self, target: MinerTarget) -> Observation:
        obs = await self.adapter.query(target.endpoint)
        return replace(obs, uid=target.uid, name=target.name)

    async def evaluate(self, targets: Sequence[MinerTarget]) -> ValidationResult:
        if not targets:
            raise ValueError("At least one MinerTarget is required")
        raw_observations = await asyncio.gather(*(self._query_target(t) for t in targets))
        observations = list(raw_observations)
        weights = dict(self.adapter.score(observations))
        latencies_ms = {obs.uid: obs.latency_ms for obs in observations}
        adapter_name = getattr(self.adapter, "name", type(self.adapter).__name__)
        integration_type = str(getattr(self.adapter, "integration_type", "custom"))
        return ValidationResult(
            observations=tuple(observations),
            weights=weights,
            latencies_ms=latencies_ms,
            adapter_name=adapter_name,
            integration_type=integration_type,
        )


def _invalid(message: str) -> PayloadValidationError:
    return PayloadValidationError(f"INVALID_WEIGHTS_PAYLOAD: {message}")


def _parse_adapter_payload(raw: Any, *, default_raw_u16: bool) -> tuple[Any, Any, Any, bool]:
    if isinstance(raw, Mapping):
        missing = {"uids", "weights"} - set(raw)
        if missing:
            raise _invalid(f"mapping payload missing keys {sorted(missing)}")
        return (
            raw.get("uids"),
            raw.get("weights"),
            raw.get("version_key", 0),
            bool(raw.get("raw_u16", default_raw_u16)),
        )
    if isinstance(raw, (tuple, list)):
        if len(raw) == 3:
            uids, weights, version_key = raw
            return uids, weights, version_key, default_raw_u16
        if len(raw) == 4:
            uids, weights, version_key, raw_u16 = raw
            return uids, weights, version_key, bool(raw_u16)
    raise _invalid(
        "build_weights_payload must return (uids, weights, version_key), "
        "(uids, weights, version_key, raw_u16), or a mapping"
    )


def resolve_weights_payload(
    adapter: SubnetAdapter,
    scores: Mapping[int, float],
    metagraph_view: Mapping[str, Any] | None = None,
    *,
    default_version_key: int = 0,
) -> WeightsPayload:
    """Build and validate the weights payload from an optional adapter hook.

    Adapters without ``build_weights_payload`` keep the default ``sr`` flow
    (``payload_source = "sr_default"``). Hooks receive ``scores`` and a
    ``metagraph_view`` mapping with ``uid_to_hotkey``, ``hotkey_to_uid``,
    ``valid_uids`` and ``netuid`` entries read from chain at submit time.
    """
    hook = getattr(adapter, "build_weights_payload", None)
    default_raw_u16 = bool(getattr(adapter, "raw_u16", False))
    if callable(hook):
        raw = hook(dict(scores), dict(metagraph_view or {}))
        uids, weights, version_key, raw_u16 = _parse_adapter_payload(
            raw, default_raw_u16=default_raw_u16
        )
        source = "adapter"
    else:
        uids = sorted(int(uid) for uid in scores)
        weights = [float(scores[uid]) for uid in uids]
        version_key = int(default_version_key)
        raw_u16 = default_raw_u16
        source = "sr_default"

    if not isinstance(uids, Sequence) or isinstance(uids, (str, bytes, bytearray)):
        raise _invalid("uids must be a sequence")
    if not isinstance(weights, Sequence) or isinstance(weights, (str, bytes, bytearray)):
        raise _invalid("weights must be a sequence")
    if len(uids) == 0 or len(uids) != len(weights):
        raise _invalid(
            f"payload length mismatch: {len(uids)} uids vs {len(weights)} weights"
        )
    if scores and len(uids) != len(scores):
        raise _invalid(
            f"payload must cover all {len(scores)} scored UIDs, got {len(uids)}"
        )

    valid_uids: set[int] | None = None
    if isinstance(metagraph_view, Mapping):
        raw_valid = metagraph_view.get("valid_uids")
        if raw_valid is not None:
            try:
                valid_uids = {int(uid) for uid in raw_valid}
            except (TypeError, ValueError):
                valid_uids = None

    normalized_uids: list[int] = []
    normalized_weights: list[float] = []
    for uid, weight in zip(uids, weights, strict=True):
        if isinstance(uid, bool) or not isinstance(uid, int):
            raise _invalid(f"UID {uid!r} is not an integer")
        if uid < 0 or uid > U16_MAX:
            raise _invalid(f"UID {uid} is outside 0..{U16_MAX}")
        if valid_uids is not None and uid not in valid_uids:
            raise _invalid(f"UID {uid} is not registered on the subnet")
        if uid in normalized_uids:
            raise _invalid(f"duplicate UID {uid} in payload")
        if isinstance(weight, bool) or not isinstance(weight, (int, float)):
            raise _invalid(f"weight for UID {uid} is not numeric")
        value = float(weight)
        if not math.isfinite(value) or value < 0:
            raise _invalid(f"weight for UID {uid} must be finite and non-negative")
        if raw_u16:
            if int(value) != value or value > U16_MAX:
                raise _invalid(f"raw_u16 weight for UID {uid} must be an integer in 0..{U16_MAX}")
            normalized_weights.append(float(int(value)))
        else:
            normalized_weights.append(value)
        normalized_uids.append(uid)

    if sum(normalized_weights) <= 0.0:
        raise _invalid("all payload weights are zero")
    if isinstance(version_key, bool) or not isinstance(version_key, int) or version_key < 0:
        raise _invalid(f"version_key {version_key!r} must be a non-negative integer")

    return WeightsPayload(
        uids=tuple(normalized_uids),
        weights=tuple(normalized_weights),
        version_key=version_key,
        raw_u16=raw_u16,
        source=source,
    )
