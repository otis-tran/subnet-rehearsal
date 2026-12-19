"""Tamper-evident SHA-256 evidence manifest for SubnetRehearsal reports."""

from __future__ import annotations

import hashlib
import json
import platform
import re
import subprocess
from collections.abc import Mapping
from pathlib import Path
from typing import Any

MANIFEST_VERSION = "1.0"
_IMAGE_DIGEST_RE = re.compile(r"image:\s*([^\s'\"#]+@sha256:[0-9a-f]{64})")


def canonical_report_sha256(data: Mapping[str, Any]) -> str:
    """Compute SHA-256 over canonical JSON excluding ``evidence_manifest`` itself."""
    payload = {k: v for k, v in data.items() if k != "evidence_manifest"}
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode(
        "utf-8"
    )
    return hashlib.sha256(encoded).hexdigest()


def _detect_git_sha(root: Path) -> str | None:
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--short=12", "HEAD"],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=3,
            check=True,
        )
        sha = out.stdout.strip()
        return sha if sha else None
    except (OSError, subprocess.SubprocessError):
        return None


def _detect_image_digest(root: Path) -> str | None:
    compose = root / "docker-compose.yml"
    if not compose.is_file():
        return None
    match = _IMAGE_DIGEST_RE.search(compose.read_text(encoding="utf-8"))
    return match.group(1) if match else None


def build_evidence_manifest(
    root: Path,
    report_data: Mapping[str, Any],
    *,
    sdk_version: str = "11.3.11",
) -> dict[str, Any]:
    """Build a tamper-evident manifest binding report contents to environment metadata."""
    return {
        "manifest_version": MANIFEST_VERSION,
        "report_sha256": canonical_report_sha256(report_data),
        "git_sha": _detect_git_sha(root),
        "image_digest": _detect_image_digest(root),
        "sdk_version": sdk_version,
        "python_version": platform.python_version(),
        "platform": f"{platform.system()}/{platform.machine()}",
    }


def verify_evidence_file(path: Path) -> dict[str, Any]:
    """Verify that ``path`` has an intact ``evidence_manifest.report_sha256``."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, Mapping):
        raise ValueError(f"Report {path} must contain a JSON object")
    manifest = raw.get("evidence_manifest")
    if not isinstance(manifest, Mapping) or not isinstance(manifest.get("report_sha256"), str):
        raise ValueError(f"Report {path} is missing evidence_manifest.report_sha256")
    recorded = str(manifest["report_sha256"])
    computed = canonical_report_sha256(raw)
    intact = recorded == computed
    return {
        "status": "pass" if intact else "fail",
        "exit_code": 0 if intact else 1,
        "path": str(path),
        "recorded_sha256": recorded,
        "computed_sha256": computed,
        "intact": intact,
        "image_digest": manifest.get("image_digest"),
        "git_sha": manifest.get("git_sha"),
    }
