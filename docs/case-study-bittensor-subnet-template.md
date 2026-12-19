# Case study: `bittensor-subnet-template` integration

This case study documents an open-source integration built with the official
Bittensor subnet template (`bittensor-subnet-template`) on the public fork
[`otis-tran/bittensor-subnet-template`](https://github.com/otis-tran/bittensor-subnet-template).

## Integration

- The adapter calls the template's `template/validator/reward.py` directly (with
  scoped `bt.logging`/`numpy` shims for Bittensor v11) without modifying
  `src/subnet_rehearsal/chain.py`.
- Demo PR (inverted `==` → `!=` in `reward.py`):
  [PR #1](https://github.com/otis-tran/bittensor-subnet-template/pull/1).
- Results measured on Linux x86-64 before the regression suite expansion:
  baseline `exit 0` at blocks `104/110`; regression `exit 1` at blocks
  `121/131`, catching UID 1 receiving `0.0000` instead of `1.0000`.

## CI

- Public CI run using the composite GitHub Action in `action.yml` (mode
  `audit`, adapter `./rehearsal/template_adapter.py:TemplateRewardAdapter`,
  config `./rehearsal.toml`) on branch `ci/subnet-rehearsal-action` (PR #2):
  [workflow run](https://github.com/otis-tran/bittensor-subnet-template/actions/runs/50488294439)
  — `conclusion: success`, ~10s.
- The workflow file lives at `.github/workflows/subnet-rehearsal.yml` on that
  branch and invokes `uses: otis-tran/subnet-rehearsal@main`.

## Adapter labels

- `chutes-sn64` and `apex-sn1` are `reference_rewrite` adapters (they mirror
  scoring patterns; they do not import production code from SN64/SN1).
- `http-latency` and `challenge-quality` are `builtin` adapters.
- An adapter that imports a subnet's production scoring code should declare
  `integration_type = "production_import"`; the value is recorded in JSON,
  HTML, and Markdown reports.
