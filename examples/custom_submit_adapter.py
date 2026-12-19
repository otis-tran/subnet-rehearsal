"""Example adapter using the optional ``build_weights_payload`` submit hook.

Run the offline audit against it:
    sr audit --adapter examples/custom_submit_adapter.py:CustomSubmitAdapter --json

On a live run the hook receives ``scores`` (score-time UID -> weight) and a
``metagraph_view`` mapping containing ``uid_to_hotkey``, ``hotkey_to_uid``,
``score_uid_to_hotkey`` and ``valid_uids`` read from chain at submit time.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from subnet_rehearsal.adapter import (
    DEFAULT_HTTP_TIMEOUT_S,
    LATENCY_BUDGET_MS,
    HttpLatencyAdapter,
    Observation,
)


class CustomSubmitAdapter:
    """Example subnet that derives payload UIDs from hotkeys instead of caching UIDs."""

    name = "custom-submit-example"
    integration_type = "custom"

    def __init__(
        self,
        *,
        timeout_s: float = DEFAULT_HTTP_TIMEOUT_S,
        latency_budget_ms: float = LATENCY_BUDGET_MS,
    ) -> None:
        self.timeout_s = float(timeout_s)
        self._probe = HttpLatencyAdapter(
            timeout_s=self.timeout_s,
            latency_budget_ms=latency_budget_ms,
        )

    async def query(self, endpoint: str) -> Observation:
        return await self._probe.query(endpoint)

    def score(self, observations: Sequence[Observation]) -> dict[int, float]:
        return self._probe.score(observations)

    def build_weights_payload(
        self,
        scores: Mapping[int, float],
        metagraph_view: Mapping[str, object],
    ) -> tuple[list[int], list[float], int]:
        score_map = metagraph_view.get("score_uid_to_hotkey") or metagraph_view.get("uid_to_hotkey") or {}
        hotkey_to_uid = metagraph_view.get("hotkey_to_uid") or {}
        if isinstance(score_map, Mapping) and isinstance(hotkey_to_uid, Mapping) and score_map:
            uids: list[int] = []
            weights: list[float] = []
            for uid, weight in sorted(scores.items()):
                hotkey = score_map.get(int(uid)) or score_map.get(uid)
                new_uid = hotkey_to_uid.get(hotkey) if hotkey else None
                if new_uid is None:
                    raise ValueError(f"hotkey for scored UID {uid} is not in the current metagraph")
                uids.append(int(new_uid))
                weights.append(float(weight))
            return uids, weights, 0
        ordered = sorted(int(uid) for uid in scores)
        return ordered, [float(scores[uid]) for uid in ordered], 0
