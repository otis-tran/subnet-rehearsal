"""Subnet adapter protocol, default HTTP latency adapter, and a distinct JSON challenge adapter."""

from __future__ import annotations

import asyncio
import importlib
import importlib.util
import json
import math
import sys
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol, runtime_checkable
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener

LATENCY_BUDGET_MS = 1000.0
DEFAULT_HTTP_TIMEOUT_S = 3.0
MAX_RESPONSE_BYTES = 1_048_576  # 1 MiB safety cap against oversized miner payloads
FAST_MINER_WEIGHT = 0.9
SLOW_MINER_WEIGHT = 0.1
MAX_RESPONSE_BYTES = 1024 * 1024

_NO_PROXY_OPENER = build_opener(ProxyHandler({}))


@dataclass(frozen=True)
class Observation:
    """Single miner probe observation produced by a SubnetAdapter."""

    endpoint: str
    uid: int = 0
    name: str = ""
    ok: bool = False
    latency_ms: float = 0.0
    status_code: int | None = None
    payload: Mapping[str, Any] = field(default_factory=dict)
    score_signal: float | None = None
    error: str | None = None


@runtime_checkable
class SubnetAdapter(Protocol):
    """Contract separating subnet-specific probing/scoring from chain lifecycle.

    Optional extensions:
      - ``integration_type``: ``builtin``, ``reference_rewrite``, ``production_import``,
        or ``custom`` (reported in JSON/HTML/Markdown).
      - ``build_weights_payload(scores, metagraph_view)``: return
        ``(uids, weights, version_key)`` (or a 4-tuple/mapping with ``raw_u16``)
        to make ``sr`` submit the subnet's own payload builder.
    """

    async def query(self, endpoint: str) -> Observation: ...

    def score(self, observations: list[Observation]) -> dict[int, float]: ...


def _http_request_sync(
    url: str,
    *,
    method: str = "GET",
    body: bytes | None = None,
    headers: Mapping[str, str] | None = None,
    timeout_s: float = DEFAULT_HTTP_TIMEOUT_S,
    max_bytes: int = MAX_RESPONSE_BYTES,
) -> tuple[int, float, dict[str, Any]]:
    parsed_url = urlsplit(url)
    if parsed_url.scheme not in {"http", "https"}:
        raise ValueError(f"Unsupported URL scheme {parsed_url.scheme!r}; expected http or https")
    req = Request(url, data=body, method=method, headers=dict(headers or {}))
    start = time.monotonic()
    with _NO_PROXY_OPENER.open(req, timeout=timeout_s) as response:
        raw_bytes = response.read(max_bytes + 1)
        if len(raw_bytes) > max_bytes:
            raise ValueError(f"Response exceeded {max_bytes} bytes limit")
        raw = raw_bytes.decode("utf-8")
        elapsed_ms = (time.monotonic() - start) * 1000.0
        parsed = json.loads(raw) if raw else {}
        if not isinstance(parsed, dict):
            raise TypeError(f"Expected JSON object response, got {type(parsed).__name__}")
        return int(response.status), elapsed_ms, parsed


class HttpLatencyAdapter:
    """Default adapter: GET /health against local HTTP miners and score by latency budget."""

    name = "http-latency"
    integration_type = "builtin"

    def __init__(
        self,
        *,
        timeout_s: float = DEFAULT_HTTP_TIMEOUT_S,
        latency_budget_ms: float = LATENCY_BUDGET_MS,
        fast_weight: float = FAST_MINER_WEIGHT,
        slow_weight: float = SLOW_MINER_WEIGHT,
    ) -> None:
        if timeout_s <= 0:
            raise ValueError("timeout_s must be positive")
        if latency_budget_ms <= 0:
            raise ValueError("latency_budget_ms must be positive")
        if isinstance(fast_weight, bool) or not math.isfinite(float(fast_weight)) or float(fast_weight) < 0:
            raise ValueError("fast_weight must be non-negative and finite")
        if isinstance(slow_weight, bool) or not math.isfinite(float(slow_weight)) or float(slow_weight) < 0:
            raise ValueError("slow_weight must be non-negative and finite")
        self.timeout_s = float(timeout_s)
        self.latency_budget_ms = float(latency_budget_ms)
        self.fast_weight = float(fast_weight)
        self.slow_weight = float(slow_weight)

    async def query(self, endpoint: str) -> Observation:
        url = f"{endpoint.rstrip('/')}/health"
        start = time.monotonic()
        try:
            status_code, elapsed_ms, payload = await asyncio.to_thread(
                _http_request_sync,
                url,
                method="GET",
                timeout_s=self.timeout_s,
            )
            ok = status_code == 200 and payload.get("status") == "ok"
            return Observation(
                endpoint=endpoint,
                ok=ok,
                latency_ms=round(elapsed_ms, 3),
                status_code=status_code,
                payload=payload,
                error=None if ok else f"Unexpected health status: {payload.get('status')!r}",
            )
        except HTTPError as exc:
            elapsed_ms = (time.monotonic() - start) * 1000.0
            return Observation(
                endpoint=endpoint,
                ok=False,
                latency_ms=round(elapsed_ms, 3),
                status_code=int(exc.code),
                error=f"HTTP {exc.code}: {exc.reason}",
            )
        except (URLError, OSError, ValueError, TypeError, TimeoutError) as exc:
            elapsed_ms = (time.monotonic() - start) * 1000.0
            return Observation(
                endpoint=endpoint,
                ok=False,
                latency_ms=round(elapsed_ms, 3),
                error=str(exc),
            )

    def score(self, observations: Sequence[Observation]) -> dict[int, float]:
        if not observations:
            return {}

        fast = [
            obs for obs in observations if obs.ok and obs.latency_ms <= self.latency_budget_ms
        ]
        slow = [
            obs for obs in observations if not (obs.ok and obs.latency_ms <= self.latency_budget_ms)
        ]

        if not fast or not slow:
            equal = 1.0 / len(observations)
            return {obs.uid: equal for obs in observations}

        weights: dict[int, float] = {}
        fast_share = self.fast_weight / len(fast)
        slow_share = self.slow_weight / len(slow)
        for obs in fast:
            weights[obs.uid] = fast_share
        for obs in slow:
            weights[obs.uid] = slow_share
        return weights


class ChallengeQualityAdapter:
    """Second distinct adapter: POST /evaluate JSON challenge scored by accuracy & confidence."""

    name = "challenge-quality"
    integration_type = "builtin"

    def __init__(
        self,
        *,
        challenge: str = "rehearsal",
        timeout_s: float = DEFAULT_HTTP_TIMEOUT_S,
    ) -> None:
        if not challenge:
            raise ValueError("challenge must be non-empty")
        if timeout_s <= 0:
            raise ValueError("timeout_s must be positive")
        self.challenge = challenge
        self.timeout_s = float(timeout_s)

    async def query(self, endpoint: str) -> Observation:
        url = f"{endpoint.rstrip('/')}/evaluate"
        expected_answer = self.challenge[::-1]
        body = json.dumps({"challenge": self.challenge}).encode("utf-8")
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        start = time.monotonic()
        try:
            status_code, elapsed_ms, payload = await asyncio.to_thread(
                _http_request_sync,
                url,
                method="POST",
                body=body,
                headers=headers,
                timeout_s=self.timeout_s,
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
            signal = exact_match * confidence
            return Observation(
                endpoint=endpoint,
                ok=True,
                latency_ms=round(elapsed_ms, 3),
                status_code=status_code,
                payload=payload,
                score_signal=signal,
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

    def score(self, observations: Sequence[Observation]) -> dict[int, float]:
        if not observations:
            return {}

        raw_scores = {
            obs.uid: (float(obs.score_signal) if obs.ok and obs.score_signal is not None else 0.0)
            for obs in observations
        }
        total = sum(raw_scores.values())
        if total <= 0.0:
            equal = 1.0 / len(observations)
            return {obs.uid: equal for obs in observations}
        return {uid: val / total for uid, val in raw_scores.items()}


from subnet_rehearsal.real_subnets import ApexChallengeAdapter, ChutesInferenceAdapter

BUILTIN_ADAPTERS: dict[str, type[SubnetAdapter]] = {
    "http-latency": HttpLatencyAdapter,
    "challenge-quality": ChallengeQualityAdapter,
    "chutes-sn64": ChutesInferenceAdapter,
    "apex-sn1": ApexChallengeAdapter,
}


def load_adapter(spec: str) -> SubnetAdapter:
    """Load a built-in, module-path, or file-path SubnetAdapter.

    Accepted formats:
      - Built-in alias: ``"http-latency"``, ``"challenge-quality"``, ``"chutes-sn64"``, or ``"apex-sn1"``
      - Import path: ``"package.module:ClassName"``
      - File path: ``"./path/to/adapter.py:ClassName"``
    """
    cleaned = spec.strip()
    if not cleaned:
        raise ValueError("Adapter spec must be non-empty")

    if cleaned in BUILTIN_ADAPTERS:
        return BUILTIN_ADAPTERS[cleaned]()

    if ":" not in cleaned:
        raise ValueError(
            f"Invalid adapter spec {spec!r}; expected one of {sorted(BUILTIN_ADAPTERS)} "
            "or '<module_or_file.py>:<ClassName>'"
        )

    target, attr_name = cleaned.rsplit(":", 1)
    if not target or not attr_name:
        raise ValueError(f"Invalid adapter spec {spec!r}; expected '<module_or_file.py>:<ClassName>'")

    target_path = Path(target)
    if target.endswith(".py") or target_path.is_file():
        resolved = target_path.resolve()
        if not resolved.is_file():
            raise ValueError(f"Adapter file not found: {target}")
        module_name = f"sr_external_adapter_{abs(hash(str(resolved)))}"
        mod_spec = importlib.util.spec_from_file_location(module_name, resolved)
        if mod_spec is None or mod_spec.loader is None:
            raise ValueError(f"Could not create module spec for {resolved}")
        module = importlib.util.module_from_spec(mod_spec)
        sys.modules[module_name] = module
        try:
            mod_spec.loader.exec_module(module)
        except Exception as exc:
            sys.modules.pop(module_name, None)
            raise ValueError(f"Failed to import adapter file {resolved}: {exc}") from exc
    else:
        try:
            module = importlib.import_module(target)
        except Exception as exc:
            raise ValueError(f"Failed to import adapter module {target!r}: {exc}") from exc

    factory = getattr(module, attr_name, None)
    if factory is None:
        raise ValueError(f"Adapter symbol {attr_name!r} not found in {target!r}")

    instance = factory() if callable(factory) else factory
    if not isinstance(instance, SubnetAdapter):
        raise ValueError(
            f"Adapter {spec!r} does not implement SubnetAdapter protocol (query/score)"
        )
    return instance
