"""Report allowlist serialization, secret/signer URI redaction, and atomic writes."""

from __future__ import annotations

import json
import re
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

SCHEMA_VERSION = "2.1"

REPORT_ALLOWLIST: frozenset[str] = frozenset(
    {
        "schema_version",
        "run_id",
        "scenario",
        "adapter",
        "integration_type",
        "payload_source",
        "stage",
        "netuid",
        "validator_uid",
        "miners",
        "latency_ms",
        "latency_budget_ms",
        "injected_delay_ms",
        "extrinsic_id",
        "tx_block",
        "finalized_block",
        "reveal_round",
        "expected_weights",
        "observed_weights",
        "weight_tolerance",
        "assertions",
        "retry_count",
        "attempts",
        "carrier_fee_rao",
        "dispatch_error",
        "duration_ms",
        "peak_ram_bytes",
        "peak_ram_method",
        "status",
        "exit_code",
        "error",
        "cleanup_error",
        "retryable",
        "timeline",
        "drift",
        "divergence_summary",
        "diagnostics",
        "evidence_manifest",
    }
)

_SENSITIVE_KEY_WORDS = frozenset(
    {
        "seed",
        "mnemonic",
        "secret",
        "uri",
        "password",
        "passwd",
        "token",
        "apikey",
        "passphrase",
        "env",
    }
)
_SENSITIVE_COMPOUNDS = (
    "private_key",
    "secret_key",
    "signer_uri",
    "api_key",
    "seed_phrase",
)

# Match Substrate dev URIs (e.g. //Bob, //Charlie//miner-a, key://Bob) without matching http(s):// or ws(s)://.
_DEV_URI_PATTERN = re.compile(
    r"(?:(?<=^)|(?<=[\s'\"(=,;\[{])|(?<!http:)(?<!https:)(?<!ws:)(?<!wss:)(?<=:))//[A-Za-z][A-Za-z0-9_/-]*"
)
_MULTIWORD_SECRET_PATTERN = re.compile(
    r"(?i)\b(seed_phrase|seed|mnemonic|passphrase)\s*[:=]\s*('[^']*'|\"[^\"]*\"|[^\r\n,;'\"\])]+)"
)
_SECRET_ASSIGNMENT_PATTERN = re.compile(
    r"(?i)\b(private_key|secret_key|secret|signer_uri|uri|password|passwd|api_key|apikey|token)\s*[:=]\s*('[^']*'|\"[^\"]*\"|[^\s,;'\"]+)"
)
_BEARER_TOKEN_PATTERN = re.compile(r"(?i)\b(Bearer)\s+[A-Za-z0-9._~+/=-]+")
_HEX_SECRET_PATTERN = re.compile(r"\b0x[0-9a-fA-F]{64,}\b")


def redact_text(value: str) -> str:
    """Redact dev signer URIs, secret assignments, Bearer tokens, and raw 32+ byte hex secrets."""
    redacted = _MULTIWORD_SECRET_PATTERN.sub(r"\1=[REDACTED]", value)
    redacted = _SECRET_ASSIGNMENT_PATTERN.sub(r"\1=[REDACTED]", redacted)
    redacted = _BEARER_TOKEN_PATTERN.sub(r"\1 [REDACTED]", redacted)
    redacted = _DEV_URI_PATTERN.sub("[REDACTED_URI]", redacted)
    redacted = _HEX_SECRET_PATTERN.sub("[REDACTED_HEX]", redacted)
    return redacted


def _is_sensitive_key(key: str) -> bool:
    if key == "Token":
        return False
    snake = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", key).lower()
    words = [w for w in re.split(r"[^a-z0-9]+", snake) if w]
    if any(word in _SENSITIVE_KEY_WORDS for word in words):
        return True
    normalized = "_".join(words)
    return any(compound in normalized for compound in _SENSITIVE_COMPOUNDS)


def _sanitize_value(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, Mapping):
        sanitized: dict[str, Any] = {}
        for k, v in value.items():
            key_str = str(k)
            if _is_sensitive_key(key_str):
                continue
            sanitized[key_str] = _sanitize_value(v)
        return sanitized
    if isinstance(value, Sequence) and not isinstance(value, (bytes, bytearray)):
        return [_sanitize_value(item) for item in value]
    return redact_text(str(value))


def serialize_report(data: Mapping[str, Any]) -> dict[str, Any]:
    """Return a sanitized report containing only allowlisted contract fields."""
    output: dict[str, Any] = {}
    for key in sorted(REPORT_ALLOWLIST):
        if key in data and not _is_sensitive_key(key):
            output[key] = _sanitize_value(data[key])
    output.setdefault("schema_version", SCHEMA_VERSION)
    return output


def write_report(root: Path, report: Mapping[str, Any]) -> dict[str, Any]:
    """Sanitize ``report`` via allowlist and atomically write ``report.json``."""
    sanitized = serialize_report(report)
    temp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=root,
            prefix=".report-",
            suffix=".tmp",
            delete=False,
        ) as stream:
            temp_path = Path(stream.name)
            stream.write(json.dumps(sanitized, indent=2) + "\n")
        temp_path.replace(root / "report.json")
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)
    return sanitized
