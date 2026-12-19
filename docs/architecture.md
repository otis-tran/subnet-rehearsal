# Architecture

SubnetRehearsal (`sr`) is a pre-merge regression gate for Bittensor validators.
It runs in two tiers that share the same report, diagnostics, and evidence
contracts.

```text
Tier 1 (offline, no Docker)
  sr audit   -> adapter.query/score -> audit.py -> diagnostics.py -> JSON
  sr compare -> baseline/current report.json -> compare.py -> HTML/MD/JSON

Tier 2 (live Subtensor localnet, Docker)
  cli.py (preflight, compose, lock, arg parsing)
    -> runner.py (scenario execution: healthy / slow-miner / role-swap /
                  stale-version / uid-reuse / swap-hotkey-trap)
      -> scenarios.py + validator.py + miners.py (local HTTP miners)
      -> chain.py (subnet setup, weights window, retries, finalized readback)
        -> chain_compat.py (pinned Bittensor SDK compatibility boundary)
      -> report.py (allowlist + redaction)
      -> render.py / render_markdown.py / render_compare.py (offline HTML/MD)
      -> evidence.py (canonical SHA-256 manifest)
```

## Module responsibilities

| Module | Responsibility |
| --- | --- |
| `cli.py` | `sr` argument parser and dispatch, `doctor`, Docker Compose lifecycle (`compose`, `checkout_lock`, `wait_for_chain`), RAM monitor, divergence summary assembly, and thin wrappers to `runner.py`. |
| `runner.py` | Scenario execution (`execute_rehearsal`), stale-version / UID-reuse / swap-hotkey logic, payload construction, offline mock scoring probe (`_offline_status`), and lifecycle wrapper. |
| `chain.py` | Reusable chain operations: subnet/validator/miner setup, bounded MEV Shield retries, hyperparameter updates, root sudo calls, `SetWeights`, finalized weight polling, UID↔hotkey reads, weight verification. |
| `chain_compat.py` | Single compatibility boundary for the pinned SDK (`bittensor==11.3.11`) and localnet image digest: raw substrate transport (`submit_unshielded_intent`), ephemeral dev signers, dispatch-error decoding, and `probe_sdk_compat()` used by `sr doctor`. |
| `adapter.py` | `SubnetAdapter` protocol (`query`, `score`, optional `build_weights_payload`, `integration_type`), built-in adapters, and dynamic loader. |
| `real_subnets.py` | `reference_rewrite` adapters mirroring SN64/SN1 scoring patterns (not production imports). |
| `validator.py` | Queries miners via an adapter, resolves/validates `WeightsPayload`, and returns `ValidationResult`. |
| `miners.py`, `config.py` | Loopback HTTP miner fixtures and `rehearsal.toml` loading. |
| `scenarios.py` | Scenario registry, independent expectations, outcome assertions, hotkey drift checks, and lifecycle rounds. |
| `audit.py` | Tier 1 adversarial offline checks (timeout, HTTP 5xx, malformed JSON, oversized payload, NaN/Inf, tie fairness, sybil duplicate). |
| `compare.py` | Baseline-vs-current drift gate: weight/latency/retry/finality deltas, reasons, warnings, and failure attribution. |
| `diagnostics.py` | Actionable error codes, remediation hints, and `retryable` policy. |
| `report.py` | Report allowlist, secret/dev-URI redaction, atomic `report.json` writes, schema version `2.1`. |
| `render.py` | Self-contained offline HTML report and `render_report_files`; re-exports Markdown/compare helpers. |
| `render_markdown.py` | Markdown report rendering plus shared text-formatting helpers (`_md_cell`, weight/duration formatting, `format_attribution_md`). |
| `render_style.py` | Embedded CSS stylesheet for the self-contained offline HTML report. |
| `render_compare.py` | Compare diff HTML/Markdown renderers and shared `format_attribution_html`. |
| `evidence.py` | Canonical report SHA-256 manifest builder and verifier. |
| `schemas.py` | JSON Schema definitions and validation for `sr audit`, `sr compare`, and `sr run`. |
| `init.py` | `sr init` scaffolding that refuses to overwrite existing files. |
| `pytest_plugin.py` | `pytest11` plugin exposing `@pytest.mark.rehearsal`, `sr_audit`, and `sr_compare`. |

All modules stay below ~1,000 lines: `render.py` keeps the offline HTML template
and `render_style.py` its embedded CSS, while Markdown and compare formatting
live in `render_markdown.py` and `render_compare.py`.

## Security and trust boundaries

- **Loopback only:** `docker-compose.yml` binds RPC/WS to `127.0.0.1:9944`; `cli.py` and `chain.py` reject non-loopback endpoints before any RPC or signing.
- **Ephemeral signers:** `chain_compat.py` creates in-memory dev keypairs (`//Alice`, `//Bob`, `//Charlie`, `//Dave` variants) and drops URI strings immediately; signer URIs are never written to `report.json` or stdout.
- **Allowlist & redaction:** `report.py` serializes only allowlisted fields, drops sensitive keys, and redacts dev URIs, secret assignments, Bearer tokens, and long hex secrets.
- **Tamper evidence:** `evidence.py` hashes canonical sanitized reports into `evidence_manifest`; `sr verify-evidence` detects edits.
- **Payload validation:** `validator.py` validates adapter-provided payloads (lengths, UID registration, finite non-negative weights, `raw_u16` bounds) before `SetWeights`.
- **Setup vs tested path:** `BurnedRegister` setup uses the direct unshielded transport encapsulated in `chain_compat.py` on the pinned fast-block localnet; `SetWeights` stays on the public shielded retry path.

## Add a scenario or adapter in 5 minutes

**New adapter**

1. Implement `query(endpoint)` and `score(observations)` (optionally `build_weights_payload(scores, metagraph_view)` and `integration_type`).
2. Smoke-test offline: `sr audit --adapter path/to/adapter.py:MyAdapter --json`.
3. Run live: `sr run healthy --adapter path/to/adapter.py:MyAdapter --json`.

**New localnet scenario**

1. Add a `ScenarioSpec` entry in `scenarios.py` (expectations and miner delays) and, if needed, a helper branch in `runner.py`.
2. Map any new failure mode to a diagnostic code in `diagnostics.py` with an explicit `retryable` value.
3. Add unit tests under `tests/` and run the full gate:
   `docker compose config --quiet`, `ruff check .`, `pytest -q -m "not e2e"`, `sr doctor --json`.
4. Keep `cli.py` limited to parsing/lifecycle; scenario logic belongs in `runner.py` and reusable chain calls in `chain.py`.

When upgrading the pinned Bittensor SDK or localnet image, start with
`chain_compat.py` and run `.github/workflows/compat-check.yml`.
