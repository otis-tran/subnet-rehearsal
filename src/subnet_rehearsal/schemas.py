"""JSON Schema (Draft 2020-12) definitions and validator for ``sr audit`` and ``sr compare``."""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from subnet_rehearsal.audit import ALL_AUDIT_CHECKS

DRAFT_2020_12 = "https://json-schema.org/draft/2020-12/schema"


class SchemaValidationError(ValueError):
    """Raised when a CLI JSON payload violates its JSON Schema contract."""


AUDIT_OUTPUT_SCHEMA: dict[str, Any] = {
    "$schema": DRAFT_2020_12,
    "$id": "https://subnetrehearsal.dev/schemas/sr-audit.schema.json",
    "title": "sr audit output",
    "description": "JSON output contract for `sr audit --json`.",
    "oneOf": [
        {
            "type": "object",
            "additionalProperties": False,
            "required": [
                "status",
                "exit_code",
                "adapter",
                "checks",
                "passed",
                "failed",
                "warnings",
                "diagnostics",
                "duration_ms",
            ],
            "properties": {
                "status": {"type": "string", "enum": ["pass", "fail"]},
                "exit_code": {"type": "integer", "enum": [0, 1]},
                "adapter": {"type": "string", "minLength": 1},
                "checks": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["check", "status", "duration_ms"],
                        "properties": {
                            "check": {"type": "string", "enum": list(ALL_AUDIT_CHECKS)},
                            "status": {"type": "string", "enum": ["pass", "fail", "warn"]},
                            "duration_ms": {"type": "number", "minimum": 0},
                            "weights": {
                                "type": "object",
                                "additionalProperties": {"type": "number", "minimum": 0},
                            },
                            "error": {"type": "string"},
                            "warning": {"type": "string"},
                        },
                    },
                },
                "passed": {"type": "array", "items": {"type": "string"}},
                "failed": {"type": "array", "items": {"type": "string"}},
                "warnings": {"type": "array", "items": {"type": "string"}},
                "diagnostics": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["check", "code", "severity", "title", "cause", "fix"],
                        "properties": {
                            "check": {"type": "string"},
                            "code": {"type": "string"},
                            "severity": {"type": "string", "enum": ["info", "warn", "error"]},
                            "title": {"type": "string"},
                            "cause": {"type": "string"},
                            "fix": {"type": "string"},
                            "retryable": {"type": "boolean"},
                        },
                    },
                },
                "duration_ms": {"type": "number", "minimum": 0},
            },
        },
        {
            "type": "object",
            "additionalProperties": False,
            "required": ["status", "exit_code", "error"],
            "properties": {
                "status": {"type": "string", "enum": ["error"]},
                "exit_code": {"type": "integer", "enum": [2]},
                "error": {"type": "string"},
                "retryable": {"type": "boolean"},
            },
        },
    ],
}


COMPARE_OUTPUT_SCHEMA: dict[str, Any] = {
    "$schema": DRAFT_2020_12,
    "$id": "https://subnetrehearsal.dev/schemas/sr-compare.schema.json",
    "title": "sr compare output",
    "description": "JSON output contract for `sr compare --json`.",
    "oneOf": [
        {
            "type": "object",
            "additionalProperties": False,
            "required": [
                "status",
                "exit_code",
                "baseline_scenario",
                "current_scenario",
                "max_weight_drift_threshold",
                "max_abs_drift",
                "weights",
                "latency_delta_ms",
                "latency_ratio",
                "retry_delta",
                "carrier_fee_delta_rao",
                "finality_lag_delta_blocks",
                "warnings",
                "reasons",
            ],
            "properties": {
                "status": {"type": "string", "enum": ["pass", "fail"]},
                "exit_code": {"type": "integer", "enum": [0, 1]},
                "baseline_scenario": {"type": ["string", "null"]},
                "current_scenario": {"type": ["string", "null"]},
                "max_weight_drift_threshold": {"type": "number", "minimum": 0},
                "max_abs_drift": {"type": "number", "minimum": 0},
                "weights": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": [
                            "uid",
                            "baseline",
                            "current",
                            "delta",
                            "abs_delta",
                            "status",
                        ],
                        "properties": {
                            "uid": {"type": "string", "minLength": 1},
                            "baseline": {"type": "number"},
                            "current": {"type": "number"},
                            "delta": {"type": "number"},
                            "abs_delta": {"type": "number", "minimum": 0},
                            "status": {"type": "string", "enum": ["pass", "fail"]},
                        },
                    },
                },
                "latency_delta_ms": {"type": ["number", "null"]},
                "latency_ratio": {"type": ["number", "null"]},
                "retry_delta": {"type": ["integer", "null"]},
                "carrier_fee_delta_rao": {"type": ["integer", "null"]},
                "finality_lag_delta_blocks": {"type": ["integer", "null"]},
                "warnings": {"type": "array", "items": {"type": "string"}},
                "reasons": {"type": "array", "items": {"type": "string"}},
                "attribution": {"type": "array", "items": {"type": "string"}},
                "outputs": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "html": {"type": "string"},
                        "markdown": {"type": "string"},
                    },
                },
            },
        },
        {
            "type": "object",
            "additionalProperties": False,
            "required": ["status", "exit_code", "error"],
            "properties": {
                "status": {"type": "string", "enum": ["error"]},
                "exit_code": {"type": "integer", "enum": [2]},
                "error": {"type": "string"},
                "retryable": {"type": "boolean"},
            },
        },
    ],
}


RUN_OUTPUT_SCHEMA: dict[str, Any] = {
    "$schema": DRAFT_2020_12,
    "$id": "https://subnetrehearsal.dev/schemas/sr-run.schema.json",
    "title": "sr run report",
    "description": "JSON output contract for report.json produced by `sr run --json`.",
    "type": "object",
    "additionalProperties": False,
    "required": ["schema_version", "run_id", "scenario", "stage", "status", "exit_code"],
    "properties": {
        "schema_version": {"type": "string", "minLength": 1},
        "run_id": {"type": "string", "minLength": 1},
        "scenario": {"type": "string", "minLength": 1},
        "adapter": {"type": "string"},
        "integration_type": {"type": "string"},
        "payload_source": {"type": "string", "enum": ["sr_default", "adapter"]},
        "stage": {"type": "string"},
        "netuid": {"type": ["integer", "null"]},
        "validator_uid": {"type": ["integer", "null"]},
        "miners": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "uid": {"type": "integer"},
                    "ok": {"type": "boolean"},
                    "latency_ms": {"type": "number"},
                    "injected_delay_ms": {"type": "number"},
                    "status_code": {"type": ["integer", "null"]},
                    "error": {"type": ["string", "null"]},
                },
            },
        },
        "latency_ms": {"type": "number"},
        "latency_budget_ms": {"type": "number"},
        "injected_delay_ms": {"type": "number"},
        "extrinsic_id": {"type": ["string", "null"]},
        "tx_block": {"type": ["integer", "null"]},
        "finalized_block": {"type": ["integer", "null"]},
        "reveal_round": {"type": ["integer", "null"]},
        "expected_weights": {
            "type": "object",
            "additionalProperties": {"type": "number"},
        },
        "observed_weights": {
            "type": "object",
            "additionalProperties": {"type": "number"},
        },
        "weight_tolerance": {"type": "number", "minimum": 0},
        "assertions": {"type": "object"},
        "retry_count": {"type": "integer", "minimum": 0},
        "attempts": {"type": "integer", "minimum": 0},
        "carrier_fee_rao": {"type": "integer", "minimum": 0},
        "dispatch_error": {"type": ["object", "null"]},
        "duration_ms": {"type": "number", "minimum": 0},
        "peak_ram_bytes": {"type": ["integer", "null"], "minimum": 0},
        "peak_ram_method": {"type": "string"},
        "status": {"type": "string", "enum": ["pass", "fail", "error"]},
        "exit_code": {"type": "integer", "enum": [0, 1, 2]},
        "error": {"type": "string"},
        "cleanup_error": {"type": "string"},
        "retryable": {"type": "boolean"},
        "timeline": {"type": "object"},
        "drift": {"type": "array", "items": {"type": "object"}},
        "divergence_summary": {"type": "object"},
        "diagnostics": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["code", "severity", "title", "cause", "fix", "retryable"],
                "properties": {
                    "code": {"type": "string"},
                    "severity": {"type": "string", "enum": ["info", "warn", "error"]},
                    "title": {"type": "string"},
                    "cause": {"type": "string"},
                    "fix": {"type": "string"},
                    "retryable": {"type": "boolean"},
                },
            },
        },
        "evidence_manifest": {"type": "object"},
    },
}


def _matches_type(value: Any, expected_type: str) -> bool:
    if expected_type == "null":
        return value is None
    if expected_type == "boolean":
        return isinstance(value, bool)
    if expected_type == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected_type == "number":
        return (
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and math.isfinite(float(value))
        )
    if expected_type == "string":
        return isinstance(value, str)
    if expected_type == "array":
        return isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray))
    if expected_type == "object":
        return isinstance(value, Mapping)
    raise SchemaValidationError(f"Unsupported schema type: {expected_type!r}")


def validate_schema(instance: Any, schema: Mapping[str, Any], *, path: str = "$") -> None:
    """Validate ``instance`` against a Draft 2020-12 JSON Schema subset."""
    if "oneOf" in schema:
        errors: list[str] = []
        matched = 0
        for branch in schema["oneOf"]:
            try:
                validate_schema(instance, branch, path=path)
                matched += 1
            except SchemaValidationError as exc:
                errors.append(str(exc))
        if matched != 1:
            detail = "; ".join(errors) if matched == 0 else f"matched {matched} oneOf branches"
            raise SchemaValidationError(f"{path}: failed oneOf ({detail})")
        return

    if "type" in schema:
        raw_types = schema["type"]
        allowed = [raw_types] if isinstance(raw_types, str) else list(raw_types)
        if not any(_matches_type(instance, t) for t in allowed):
            raise SchemaValidationError(
                f"{path}: expected type {allowed}, got {type(instance).__name__}"
            )

    if "enum" in schema and instance not in schema["enum"]:
        raise SchemaValidationError(f"{path}: value {instance!r} not in enum {schema['enum']!r}")

    if isinstance(instance, str) and "minLength" in schema and len(instance) < schema["minLength"]:
        raise SchemaValidationError(
            f"{path}: string length {len(instance)} < minLength {schema['minLength']}"
        )

    if (
        isinstance(instance, (int, float))
        and not isinstance(instance, bool)
        and "minimum" in schema
        and instance < schema["minimum"]
    ):
        raise SchemaValidationError(f"{path}: {instance} < minimum {schema['minimum']}")

    if isinstance(instance, Mapping):
        props = schema.get("properties", {})
        for req in schema.get("required", ()):
            if req not in instance:
                raise SchemaValidationError(f"{path}: missing required property {req!r}")
        additional = schema.get("additionalProperties", True)
        for key, val in instance.items():
            key_path = f"{path}.{key}"
            if key in props:
                validate_schema(val, props[key], path=key_path)
            elif additional is False:
                raise SchemaValidationError(f"{path}: unexpected property {key!r}")
            elif isinstance(additional, Mapping):
                validate_schema(val, additional, path=key_path)

    if (
        isinstance(instance, Sequence)
        and not isinstance(instance, (str, bytes, bytearray))
        and "items" in schema
    ):
        for idx, item in enumerate(instance):
            validate_schema(item, schema["items"], path=f"{path}[{idx}]")


def validate_audit_output(data: Any) -> None:
    """Validate ``sr audit --json`` output against ``AUDIT_OUTPUT_SCHEMA``."""
    validate_schema(data, AUDIT_OUTPUT_SCHEMA)


def validate_compare_output(data: Any) -> None:
    """Validate ``sr compare --json`` output against ``COMPARE_OUTPUT_SCHEMA``."""
    validate_schema(data, COMPARE_OUTPUT_SCHEMA)


def validate_run_output(data: Any) -> None:
    """Validate a sanitized ``sr run`` report against ``RUN_OUTPUT_SCHEMA``."""
    validate_schema(data, RUN_OUTPUT_SCHEMA)


def export_schema_files(output_dir: Path) -> None:
    """Write audit, compare, and run JSON Schema files into ``output_dir``."""
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "sr-audit.schema.json").write_text(
        json.dumps(AUDIT_OUTPUT_SCHEMA, indent=2) + "\n", encoding="utf-8"
    )
    (output_dir / "sr-compare.schema.json").write_text(
        json.dumps(COMPARE_OUTPUT_SCHEMA, indent=2) + "\n", encoding="utf-8"
    )
    (output_dir / "sr-run.schema.json").write_text(
        json.dumps(RUN_OUTPUT_SCHEMA, indent=2) + "\n", encoding="utf-8"
    )
