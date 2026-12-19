# Reproducible Benchmarks & Measured Evidence

All figures below are **directly measured** on pinned software (`bittensor==11.3.11`, CPython `3.12.15`, `ghcr.io/raofoundation/subtensor-localnet@sha256:6199daa887c28a3fcbc6524ba4e34a714ab9c0c9e181d1da90eca97c2f27cd9e`).

## 1. Live Subtensor Localnet E2E Runs

| Scenario / Proof | Platform | Exit | Status | TX / Finalized Block | Extrinsic ID | Observed vs Expected Weights | MEV Retries | Duration | Peak RAM (`cgroup:memory.peak`) |
| --- | --- | ---: | --- | --- | --- | --- | ---: | ---: | ---: |
| `healthy` (built-in) | Linux x86-64 | `0` | `pass` | `130 / 134` | — | `{1: 0.5000, 2: 0.5000}` | `0` | `76.97s` | `1.65 GiB` |
| `slow-miner` (built-in) | Linux x86-64 | `0` | `pass` | `147 / 153` | — | `{1: 0.9000, 2: 0.1000}` | `0` | `80.78s` | `1.67 GiB` |
| `role-swap` (built-in) | Linux x86-64 | `0` | `pass` | `107 / 114` | — | `{1: 0.1000, 2: 0.9000}` | `0` | `66.54s` | `1.63 GiB` |
| `healthy` (auto MEV recovery) | macOS arm64 | `0` | `pass` | `120 / 123` | — | `{1: 0.5000, 2: 0.5000}` | `7` | `66.91s` | `1.71 GiB` |
| Live validator regression (`slow-miner`) | Linux x86-64 | `1` | `fail` | `107 / 114` | — | UID 1 `0.1000` vs expected `0.9000` | `0` | `68.25s` | `1.63 GiB` |
| `bittensor-subnet-template` baseline (`main`) | Linux x86-64 | `0` | `pass` | `104 / 110` | `104-0002` | `{1: 1.0000}` (UID 2 `0.0` dropped) | `4` | `68.58s` | `1.64 GiB` |
| `bittensor-subnet-template` [PR #1](https://github.com/otis-tran/bittensor-subnet-template/pull/1) (`==` → `!=`) | Linux x86-64 | `1` | `fail` | `121 / 131` | `121-0002` | UID 1 `0.0000` vs expected `1.0000` | `7` | `73.66s` | `1.63 GiB` |

### Real-world regression suite (measured 19/12/2026, macOS arm64, Docker Desktop)

| Scenario / command | Exit | Status | TX / Finalized block | Observed vs Expected | Duration |
| --- | ---: | --- | --- | --- | ---: |
| `sr run healthy --json` | `0` | `pass` | `108 / 114` | `{1: 0.5, 2: 0.5}` | `51.75s` |
| `sr run stale-version --json` | `1` | `fail` | `146 / 192` | finalized `{}` (silent drop, `VERSION_KEY_STALE`) | `78.32s` |
| `sr run stale-version --version-key 5 --json` | `0` | `pass` | `109 / 115` | `{1: 0.9000, 2: 0.1000}` | `52.44s` |
| `sr run stale-version --commit-reveal off --json` | `1` | `fail` | rejected, no tx | `IncorrectWeightVersionKey` (`VERSION_KEY_STALE`) | `48.94s` |
| `sr run uid-reuse --json` | `1` | `fail` | `578 / 584` | UID 1 stranger hotkey received `0.1000` (`UID_HOTKEY_DRIFT`) | `210.22s` |
| `sr run uid-reuse --map-hotkeys --json` | `0` | `pass` | `446 / 453` | `{2: 0.9000, 3: 0.1000}` by hotkey | `167.56s` |
| `sr run swap-hotkey-trap --json` | `1` | `fail` | `107 / 171` | pending commit not applied (`COMMIT_UNREVEALABLE_AFTER_SWAP`) | `72.08s` |

Note: `uid-reuse` runs longer on this machine because owner/admin hyperparameter updates retry through `AdminActionProhibitedDuringWeightsWindow` / `TxRateLimitExceeded` windows. Stability check on 19/12/2026 (macOS arm64): 3/3 FAIL runs returned `exit 1` with `UID_HOTKEY_DRIFT` (`83.5s–210.2s`) and 3/3 PASS runs (`--map-hotkeys`) returned `exit 0` (`167.6s–373.2s`); duration varies with admin-window retry waits.

### Mock/offline check vs localnet divergence (19/12/2026)

`divergence_summary.offline_status` is a real mock scoring check (`adapter.score()` vs independent `expected_weights()`, no chain). The following rows are measured from the evidence reports in `docs/evidence/`:

| Regression | Mock/offline scoring | Localnet finalized | Localnet duration | Caught by `sr`? |
| --- | --- | --- | ---: | --- |
| `stale-version` (commit-reveal on) | PASS | FAIL (`{}`, `VERSION_KEY_STALE`) | `78.32s` | Yes |
| `uid-reuse` (cached UID) | PASS | FAIL (`UID_HOTKEY_DRIFT`, stranger hotkey `0.1000`) | `210.22s` | Yes |
| `swap-hotkey-trap` | PASS | FAIL (pending commit not applied) | `72.08s` | Yes |

Baseline comparison above uses established offline mock scoring (`adapter.score()` vs `expected_weights()`, no chain) rather than comparing against other active hackathon submissions. A separate `pytest+mock` harness or manual `btcli` localnet workflow was not timed in this environment; no unmeasured figures are claimed. `uid-reuse` timings include owner/admin window retries (`AdminActionProhibitedDuringWeightsWindow` / `TxRateLimitExceeded`).

## 2. Offline Tier 1 Benchmarks (No Docker Required)

| Check / Command | Scope | Measured Result |
| --- | --- | --- |
| `sr doctor --json` | 9 prerequisite checks (`platform`, `docker`, `compose`, `disk`, `ram`, `python`, `sdk`, `sdk_localnet_compat`, `port`) | `< 1s`, `exit 0` |
| `sr audit --json` | 7 adversarial checks (`timeout-flap`, `http-500`, `malformed-json`, `oversized-payload`, `nan-inf-guard`, `tie-fairness`, `sybil-duplicate`) | `~3.1s`, `exit 0` (`exit 1` with `--strict-sybil`) |
| `UV_PROJECT_ENVIRONMENT=.venv-sr312 uv run --no-sync pytest -q -m "not e2e"` | Full offline unit & integration suite | `148 passed` in `~27s` |
| `sr verify-evidence docs/evidence/*.json --json` | Canonical SHA-256 integrity verification | `< 0.1s` per report, `exit 0` |

## 3. Reproduce These Benchmarks

```sh
# 1. Offline suite (< 25s total)
sr doctor --json
sr audit --json
UV_PROJECT_ENVIRONMENT=.venv-sr312 uv run --no-sync pytest -q -m "not e2e"

# 2. Live Subtensor localnet scenarios (requires Docker + Compose v2)
sr run healthy --json
sr run slow-miner --json
sr run role-swap --json
sr run stale-version --json
sr run stale-version --version-key 5 --json
sr run uid-reuse --json
sr run uid-reuse --map-hotkeys --json
sr run swap-hotkey-trap --json
sr report --input report.json --html report.html --markdown report.md --json
sr reset --json
```
