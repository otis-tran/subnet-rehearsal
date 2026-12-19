"""Real active Bittensor subnet validator adapters (SN64 Chutes & SN1 Apex patterns)."""

from __future__ import annotations

import asyncio
import json
import math
import time
from collections.abc import Sequence
from urllib.error import HTTPError, URLError

from subnet_rehearsal.adapter import (
    DEFAULT_HTTP_TIMEOUT_S,
    Observation,
    _http_request_sync,
)


def _probe_evaluate_sync(
    endpoint: str,
    *,
    challenge: str,
    timeout_s: float,
) -> Observation:
    """Probe a miner's ``POST /evaluate`` endpoint and validate the JSON response schema."""
    url = f"{endpoint.rstrip('/')}/evaluate"
    expected_answer = challenge[::-1]
    body = json.dumps({"challenge": challenge}).encode("utf-8")
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    start = time.monotonic()
    try:
        status_code, elapsed_ms, payload = _http_request_sync(
            url,
            method="POST",
            body=body,
            headers=headers,
            timeout_s=timeout_s,
        )
        answer = payload.get("answer")
        raw_conf = payload.get("confidence")
        if (
            status_code != 200
            or not isinstance(answer, str)
            or isinstance(raw_conf, bool)
            or not isinstance(raw_conf, (int, float))
            or not math.isfinite(float(raw_conf))
        ):
            return Observation(
                endpoint=endpoint,
                ok=False,
                latency_ms=round(elapsed_ms, 3),
                status_code=status_code,
                payload=payload,
                score_signal=0.0,
                error="Invalid /evaluate response schema",
            )
        confidence = max(0.0, min(1.0, float(raw_conf)))
        exact_match = 1.0 if answer == expected_answer else 0.0
        return Observation(
            endpoint=endpoint,
            ok=True,
            latency_ms=round(elapsed_ms, 3),
            status_code=status_code,
            payload=payload,
            score_signal=exact_match * confidence,
        )
    except HTTPError as exc:
        elapsed_ms = (time.monotonic() - start) * 1000.0
        return Observation(
            endpoint=endpoint,
            ok=False,
            latency_ms=round(elapsed_ms, 3),
            status_code=int(exc.code),
            score_signal=0.0,
            error=f"HTTP {exc.code}: {exc.reason}",
        )
    except (URLError, OSError, ValueError, TypeError, TimeoutError) as exc:
        elapsed_ms = (time.monotonic() - start) * 1000.0
        return Observation(
            endpoint=endpoint,
            ok=False,
            latency_ms=round(elapsed_ms, 3),
            score_signal=0.0,
            error=str(exc),
        )


class ChutesInferenceAdapter:
    """SN64 (Chutes) style inference SLA validator: exact verification + exponential latency decay."""

    name = "chutes-sn64"
    integration_type = "reference_rewrite"

    def __init__(
        self,
        *,
        challenge: str = "sn64-chutes-inference",
        timeout_s: float = DEFAULT_HTTP_TIMEOUT_S,
        sla_ms: float = 250.0,
        decay_ms: float = 500.0,
    ) -> None:
        if not challenge:
            raise ValueError("challenge must be non-empty")
        if timeout_s <= 0:
            raise ValueError("timeout_s must be positive")
        if sla_ms < 0:
            raise ValueError("sla_ms must be non-negative")
        if decay_ms <= 0:
            raise ValueError("decay_ms must be positive")
        self.challenge = challenge
        self.timeout_s = float(timeout_s)
        self.sla_ms = float(sla_ms)
        self.decay_ms = float(decay_ms)

    async def query(self, endpoint: str) -> Observation:
        return await asyncio.to_thread(
            _probe_evaluate_sync,
            endpoint,
            challenge=self.challenge,
            timeout_s=self.timeout_s,
        )

    def _raw_score(self, obs: Observation) -> float:
        if not obs.ok or obs.score_signal is None:
            return 0.0
        signal = float(obs.score_signal)
        if not math.isfinite(signal) or signal <= 0.0:
            return 0.0
        latency = float(obs.latency_ms) if math.isfinite(float(obs.latency_ms)) else self.sla_ms + self.decay_ms * 10.0
        excess_ms = max(0.0, latency - self.sla_ms)
        sla_factor = math.exp(-excess_ms / self.decay_ms)
        return signal * sla_factor

    def score(self, observations: Sequence[Observation]) -> dict[int, float]:
        if not observations:
            return {}
        raw = {obs.uid: self._raw_score(obs) for obs in observations}
        total = sum(raw.values())
        if total <= 0.0 or not math.isfinite(total):
            equal = 1.0 / len(observations)
            return {obs.uid: equal for obs in observations}
        return {uid: val / total for uid, val in raw.items()}


class ApexChallengeAdapter:
    """SN1 (Apex) style validator: quality + latency blend with numerically stable softmax."""

    name = "apex-sn1"
    integration_type = "reference_rewrite"

    def __init__(
        self,
        *,
        challenge: str = "sn1-apex-reasoning",
        timeout_s: float = DEFAULT_HTTP_TIMEOUT_S,
        sla_ms: float = 250.0,
        max_latency_ms: float = 2000.0,
        quality_weight: float = 0.8,
        temperature: float = 0.25,
    ) -> None:
        if not challenge:
            raise ValueError("challenge must be non-empty")
        if timeout_s <= 0:
            raise ValueError("timeout_s must be positive")
        if sla_ms < 0:
            raise ValueError("sla_ms must be non-negative")
        if max_latency_ms <= 0:
            raise ValueError("max_latency_ms must be positive")
        if not (0.0 <= quality_weight <= 1.0):
            raise ValueError("quality_weight must be in [0.0, 1.0]")
        if temperature <= 0:
            raise ValueError("temperature must be positive")
        self.challenge = challenge
        self.timeout_s = float(timeout_s)
        self.sla_ms = float(sla_ms)
        self.max_latency_ms = float(max_latency_ms)
        self.quality_weight = float(quality_weight)
        self.temperature = float(temperature)

    async def query(self, endpoint: str) -> Observation:
        return await asyncio.to_thread(
            _probe_evaluate_sync,
            endpoint,
            challenge=self.challenge,
            timeout_s=self.timeout_s,
        )

    def _blended_signal(self, obs: Observation) -> float:
        if not obs.ok or obs.score_signal is None:
            return 0.0
        quality = float(obs.score_signal)
        if not math.isfinite(quality) or quality <= 0.0:
            return 0.0
        latency = float(obs.latency_ms) if math.isfinite(float(obs.latency_ms)) else self.max_latency_ms
        if latency <= self.sla_ms:
            latency_score = 1.0
        else:
            latency_score = max(0.0, 1.0 - (latency - self.sla_ms) / self.max_latency_ms)
        return self.quality_weight * quality + (1.0 - self.quality_weight) * latency_score

    def score(self, observations: Sequence[Observation]) -> dict[int, float]:
        if not observations:
            return {}
        signals = {obs.uid: self._blended_signal(obs) for obs in observations}
        active = {uid: sig for uid, sig in signals.items() if sig > 0.0}
        if not active:
            equal = 1.0 / len(observations)
            return {obs.uid: equal for obs in observations}

        max_sig = max(active.values())
        exp_scores = {
            uid: math.exp((sig - max_sig) / self.temperature)
            for uid, sig in active.items()
        }
        total = sum(exp_scores.values())
        return {
            obs.uid: (exp_scores[obs.uid] / total if obs.uid in exp_scores else 0.0)
            for obs in observations
        }
