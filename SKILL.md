---
name: subnet-rehearsal
description: Check local prerequisites and run or reset a disposable Subtensor validator rehearsal.
---

# SubnetRehearsal

## 60-Second Agent Verification (No Docker Required)

```sh
UV_PROJECT_ENVIRONMENT=.venv-sr312 uv sync --python 3.12 --extra test && source .venv-sr312/bin/activate
sr doctor --json
sr audit --json
sr verify-evidence docs/evidence/healthy.json --json
sr verify-evidence docs/evidence/regression.json --json
sr compare --baseline docs/evidence/healthy.json --current docs/evidence/regression.json --json
```

Run from the checkout root. If `sr` is unavailable, sync the isolated Python
3.12 environment (`>=3.12,<3.14`, `bittensor==11.3.11`) without system site
packages and without modifying any existing `.venv` (see [README.md](README.md)):
`UV_PROJECT_ENVIRONMENT=.venv-sr312 uv sync --python 3.12 --extra test && source .venv-sr312/bin/activate`
(or `python -m pip install -e .` in an active Python 3.12/3.13 virtual environment).

1. Run `sr doctor --json`. Inspect each failed check's `error` before proceeding.
2. Run fast offline adversarial checks (no Docker required):
   `sr audit [--adapter <alias|module:Class|file.py:Class>] [--config rehearsal.toml] [--strict-sybil] --json`.
3. Run `sr run <scenario> [--adapter <spec>] --json` with a built-in scenario
   (`healthy`, `slow-miner`, `role-swap`, `stale-version`, `uid-reuse`,
   `swap-hotkey-trap`). Flags: `--version-key N` (stale-version PASS pair),
   `--commit-reveal on|off`, `--map-hotkeys` (uid-reuse PASS pair). Capture the
   exit code and stdout even on a nonzero exit.
   New failure outcomes: `stale-version` exit 1 with `VERSION_KEY_STALE`,
   `uid-reuse` exit 1 with `UID_HOTKEY_DRIFT`, `swap-hotkey-trap` exit 1 with
   `COMMIT_UNREVEALABLE_AFTER_SWAP`; their PASS pairs exit 0.
10. Scaffold `sr` into a subnet repo with `sr init [--dir DIR] --json` (creates
    `rehearsal_adapter.py`, `rehearsal.toml`, `tests/test_rehearsal.py`;
    refuses to overwrite and exits 2 with JSON error).
4. Read `report.json` only when the current command's stdout includes
   `"report": "report.json"`. Each run replaces the previous report atomically.
5. Render human-readable reports with
   `sr report --input report.json --html report.html --markdown report.md --json`
   (at least one of `--html` or `--markdown` is required). On success, JSON
   output includes `status: "pass"`, `exit_code: 0`, `input`, and `outputs`
   (`html` / `markdown` file paths). Malformed JSON or I/O errors emit JSON
   with `status: "error"` and `exit_code: 2`.
6. Compare against a golden baseline when available:
   `sr compare --baseline baseline.json --current report.json --html diff.html --markdown diff.md --json`.
7. Run a 3-round `healthy -> degraded -> recovered` localnet sequence (Docker):
   `sr lifecycle [--adapter <spec>] --json`.
8. Verify tamper-evident SHA-256 report integrity anytime:
   `sr verify-evidence <report.json> --json` (`exit 0` if intact, `1` if tampered).
9. Use `sr reset --json` to idempotently remove leftover checkout-scoped
   resources and `report.json`.

Valid invocations with `--json` emit a single JSON object on stdout. All
results include `status` (`pass`, `fail`, or `error`) and `exit_code`:
- `0` (`pass`): prerequisites met, scenario & finalized on-chain weights
  verified, or reset succeeded.
- `1` (`fail`): proven scenario or on-chain weight mismatch.
- `2` (`error`): operational failure (prerequisites, lock, port collision,
  SDK/RPC/retry/finality failure, interrupt, or cleanup error).

`doctor` includes `checks` keyed by `platform`, `docker`, `compose`, `disk`,
`ram`, `python`, `sdk`, `sdk_localnet_compat`, and `port`. Each check has an `ok`
boolean and failed checks include `error`. `sdk_localnet_compat` verifies SDK
symbols (`SetWeights`, `SetHyperparameter`), records `version_key_supported`,
`commit_reveal_supported`, `pinned_image_digest`, `digest_matches_tested`, and
adds a `warning` on digest drift without network or Docker access.

Every diagnostic carries `retryable` and failed `sr run` / CLI error objects
carry a top-level `retryable` boolean. `retryable: false` means fix the code,
payload, or chain state first (`VERSION_KEY_STALE`,
`SILENT_DROP_COMMIT_REVEAL`, `UID_HOTKEY_DRIFT`,
`COMMIT_UNREVEALABLE_AFTER_SWAP`, `INVALID_WEIGHTS_PAYLOAD`,
`WEIGHT_MISMATCH`, `NON_FINITE_WEIGHT`, `OVERSIZED_PAYLOAD`); `retryable: true`
means the bounded retry/rerun can help (pre-execution failures, MEV Shield
window, nonce, weights rate limit, timeouts) unless `cleanup_error` is present,
in which case run `sr reset --json` first.

Completed `run` reports use an explicit allowlist and redact secrets and dev
signer URIs:
- Identity: `schema_version`, `run_id`, `scenario`, `netuid`
- Validator & miners: `validator_uid`, `miners`, `latency_ms`,
  `latency_budget_ms`, `injected_delay_ms`
- Transaction: `extrinsic_id`, `tx_block`, `finalized_block`, `reveal_round`
- Verification: `expected_weights`, `observed_weights`, `weight_tolerance`,
  `assertions`, `timeline` (stale-version), `drift` (uid-reuse)
- Adapter metadata: `adapter`, `integration_type`, `payload_source`
  (`sr_default` | `adapter`)
- Reliability: `retry_count`, `attempts`, `carrier_fee_rao`, `dispatch_error`,
  `retryable`
- Resources: `duration_ms`, `peak_ram_bytes`, `peak_ram_method`
- Result: `stage`, `status`, `exit_code`, `error`, `cleanup_error`,
  `divergence_summary`
- Evidence & Diagnostics: `diagnostics` (each with `code`, `retryable`,
  `title`, `cause`, `fix`), `evidence_manifest` (`report_sha256`, `git_sha`, `image_digest`)

Schema version is `2.1`; machine-readable contract in
[schemas/sr-run.schema.json](schemas/sr-run.schema.json). Adapters may set
`integration_type` and optionally implement
`build_weights_payload(scores, metagraph_view)`; invalid payloads exit 2 with
`INVALID_WEIGHTS_PAYLOAD`. Setup `BurnedRegister` submits directly without MEV
Shield on the pinned fast-block localnet; `SetWeights` remains on the shielded
path.

See [llms.txt](llms.txt), [docs/benchmarks.md](docs/benchmarks.md), and [docs/evidence/manifest.json](docs/evidence/manifest.json) for the verification index.
