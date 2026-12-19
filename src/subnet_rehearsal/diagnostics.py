"""Actionable root-cause diagnostics and fix hints for failed rehearsals and audits."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

# (code, pattern, title, cause, fix, retryable)
_RULES: tuple[tuple[str, re.Pattern[str], str, str, str, bool], ...] = (
    (
        "VERSION_KEY_STALE",
        re.compile(
            r"VERSION_KEY_STALE|IncorrectWeightVersionKey|IncorrectWeightVersion|"
            r"version_key\s+\d+\s+is older|submitted_version_key",
            re.IGNORECASE,
        ),
        "Submitted weights version_key is older than the subnet requirement",
        (
            "With commit-reveal enabled, a stale version_key extrinsic can succeed while its "
            "weights are silently dropped at reveal; with commit-reveal disabled the chain "
            "rejects it with IncorrectWeightVersionKey."
        ),
        (
            "Read weights_version from chain hyperparameters and pass it as version_key to "
            "SetWeights; re-run `sr run stale-version --version-key <chain version> --json`."
        ),
        False,
    ),
    (
        "SILENT_DROP_COMMIT_REVEAL",
        re.compile(r"SILENT_DROP_COMMIT_REVEAL", re.IGNORECASE),
        "Extrinsic succeeded but finalized weights never appeared after reveal",
        (
            "The validator row stayed empty even after the commit-reveal window and the "
            "submitted version_key matched the chain requirement."
        ),
        (
            "Inspect chain commit-reveal hyperparameters, pending commits, and localnet logs; "
            "re-send weights only after checking chain state."
        ),
        False,
    ),
    (
        "UID_HOTKEY_DRIFT",
        re.compile(r"UID_HOTKEY_DRIFT", re.IGNORECASE),
        "Finalized weights landed on a different hotkey than scored",
        (
            "Pruning or metagraph drift reassigned a cached UID to another hotkey, so "
            "extrinsic submission succeeded but a stranger hotkey received the weight."
        ),
        (
            "HOLD submission for drifted UIDs instead of submitting cached UIDs; re-read the "
            "current UID-to-hotkey map at submit time and map scores by hotkey before building SetWeights."
        ),
        False,
    ),
    (
        "COMMIT_UNREVEALABLE_AFTER_SWAP",
        re.compile(r"COMMIT_UNREVEALABLE_AFTER_SWAP", re.IGNORECASE),
        "Pending weight commit cannot be revealed after swap_hotkey",
        (
            "A commit was submitted before swapping the hotkey, so neither the old nor the "
            "new hotkey can reveal it (upstream RaoFoundation/subtensor#3368)."
        ),
        "Reveal or wait out pending commits before calling swap_hotkey, then resubmit weights.",
        False,
    ),
    (
        "INVALID_WEIGHTS_PAYLOAD",
        re.compile(r"INVALID_WEIGHTS_PAYLOAD", re.IGNORECASE),
        "Adapter build_weights_payload returned an invalid payload",
        "The payload failed length, UID, finiteness, or raw-u16 validation before submission.",
        (
            "Return equal-length uids/weights for observed UIDs with finite non-negative values and "
            "let sr submit only validated payloads."
        ),
        False,
    ),
    (
        "MEV_SHIELD_EXPIRED",
        re.compile(r"ShieldInnerExpired", re.IGNORECASE),
        "MevShield inner era expired on fast blocks",
        "Fast 0.25s blocks elapsed past Bittensor SDK v11's default 8-block inner era before inclusion.",
        "Re-run with SubnetRehearsal's bounded retry loop (do not inject era period=64, which triggers Stale nonces).",
        True,
    ),
    (
        "NONCE_STALE",
        re.compile(r"\bStale\b|nonce", re.IGNORECASE),
        "Extrinsic nonce went stale",
        "Another extrinsic from the same signer landed or an incompatible custom era period was used.",
        "Keep separate ephemeral signers per role and rely on chain state reconciliation before retrying.",
        True,
    ),
    (
        "WEIGHTS_RATE_LIMIT",
        re.compile(r"weights_rate_limit|rate.?limit|too soon to set weights", re.IGNORECASE),
        "Submitted SetWeights inside rate-limit cooldown",
        "Subtensor blocks SetWeights until block >= 100 and weights_rate_limit blocks elapsed since last update.",
        "Await chain.wait_for_weights_window(client, netuid, last_update_block=..., validator_uid=...) before submitting.",
        True,
    ),
    (
        "COMMIT_REVEAL_EMPTY",
        re.compile(r"empty.*weights|no validator row|finalized.*\{\}", re.IGNORECASE),
        "Read weights before commit-reveal finalization",
        "With commit_reveal_weights_enabled=True, snapshot.weights.weights(netuid) returns {} at tx_block.",
        "Poll finalized blocks via await client.at(int(finalized_block)) until the validator row appears.",
        True,
    ),
    (
        "WEIGHT_MISMATCH",
        re.compile(r"Weight mismatch|did not outrank|observed=.*expected=", re.IGNORECASE),
        "Validator scoring regression or inverted weights",
        "Finalized on-chain weights diverged from the independent scenario expectation beyond u16 tolerance.",
        "Inspect adapter.score() ranking/sign logic and run `sr audit` + `sr compare` to isolate the offending UID.",
        False,
    ),
    (
        "NON_FINITE_WEIGHT",
        re.compile(r"non-finite|nan|inf|negative weight", re.IGNORECASE),
        "Invalid NaN/Inf or negative weight emitted",
        "Subtensor rejects or corrupts non-finite or negative weight vectors.",
        "Clamp/filter NaN, Inf, and negative values in score(), then normalize finite weights to sum to 1.0.",
        False,
    ),
    (
        "OVERSIZED_PAYLOAD",
        re.compile(r"exceeded .* bytes", re.IGNORECASE),
        "Miner returned payload exceeding safety cap",
        "A miner response exceeded MAX_RESPONSE_BYTES (1 MiB), risking runner OOM.",
        "Treat oversized responses as failed observations (ok=False) and enforce payload size limits in the miner.",
        False,
    ),
    (
        "HTTP_SERVER_ERROR",
        re.compile(r"HTTP 5\d\d", re.IGNORECASE),
        "Miner returned HTTP 5xx server error",
        "Validator probed a failing miner endpoint.",
        "Ensure score() assigns zero/minimum weight to ok=False observations without raising.",
        False,
    ),
    (
        "TIMEOUT_EXCEEDED",
        re.compile(r"timed out|timeout", re.IGNORECASE),
        "Miner probe timed out",
        "Miner latency exceeded the adapter HTTP timeout.",
        "Increase adapter timeout_s above slow-miner delay for latency tests, or penalize timed-out UIDs cleanly.",
        True,
    ),
    (
        "DOCKER_UNAVAILABLE",
        re.compile(r"docker\.sock|docker daemon|cannot connect to the docker", re.IGNORECASE),
        "Docker daemon is not running",
        "Live localnet rehearsals require a reachable Docker daemon with >= 4 GiB RAM.",
        "Start Docker Desktop (or systemctl start docker), then re-run `sr doctor --json`.",
        True,
    ),
    (
        "PORT_IN_USE",
        re.compile(r"9944.*in use|port.*already|address already in use", re.IGNORECASE),
        "Loopback port 9944 is already occupied",
        "Another localnet container or node is bound to 127.0.0.1:9944.",
        "Run `sr reset --json` or stop the conflicting process bound to port 9944.",
        True,
    ),
)


def diagnose_error(
    error_text: str | None,
    *,
    dispatch_error: str | None = None,
    retry_count: int = 0,
    status: str | None = None,
) -> list[dict[str, Any]]:
    """Return structured root-cause diagnostics and remediation hints."""
    findings: list[dict[str, Any]] = []
    combined = " ".join(part for part in (error_text, dispatch_error) if part)
    if combined:
        for code, pattern, title, cause, fix, retryable in _RULES:
            if pattern.search(combined):
                if code == "COMMIT_REVEAL_EMPTY" and any(
                    f["code"]
                    in {
                        "VERSION_KEY_STALE",
                        "SILENT_DROP_COMMIT_REVEAL",
                        "UID_HOTKEY_DRIFT",
                    }
                    for f in findings
                ):
                    continue
                findings.append(
                    {
                        "code": code,
                        "severity": "error" if status != "warn" else "warn",
                        "title": title,
                        "cause": cause,
                        "fix": fix,
                        "retryable": retryable,
                    }
                )
    if retry_count > 0 and not any(f["code"] == "MEV_SHIELD_EXPIRED" for f in findings):
        findings.append(
            {
                "code": "MEV_SHIELD_RETRIES_RECOVERED",
                "severity": "info",
                "title": f"Auto-recovered after {retry_count} retry attempt(s)",
                "cause": "Transient fast-block era expiry or nonce contention occurred during submission.",
                "fix": "No action needed; bounded retries reconciled chain state automatically.",
                "retryable": True,
            }
        )
    return findings


def is_retryable(
    findings: list[dict[str, Any]],
    *,
    status: str | None = None,
    cleanup_error: str | None = None,
) -> bool:
    """Decide whether re-running the command can resolve the failure.

    A cleanup error leaves chain state uncertain, so the caller must run
    ``sr reset --json`` first and the failure is reported non-retryable. Any
    non-retryable error diagnostic (code defect, weight mismatch, stale
    version_key, UID drift, invalid payload) also makes re-running pointless.
    Everything else (prerequisites, transient chain windows, miner latency)
    is safe to retry because ``sr run`` tears down its chain on exit.
    """
    if status == "pass":
        return True
    if cleanup_error:
        return False
    return not any(
        f.get("severity") == "error" and f.get("retryable") is False for f in findings
    )


def diagnose_report(data: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Run diagnostics across a sanitized report mapping."""
    err = data.get("error")
    disp = data.get("dispatch_error")
    retries = data.get("retry_count")
    return diagnose_error(
        str(err) if err else None,
        dispatch_error=str(disp) if disp else None,
        retry_count=int(retries) if isinstance(retries, (int, float)) and not isinstance(retries, bool) else 0,
        status=str(data.get("status")) if data.get("status") else None,
    )
