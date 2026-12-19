# Bittensor agent tooling and CLI

## Agent workflow

Bittensor publishes a documentation index and machine-readable catalogs for read operations, transaction intents, and errors. Agents can discover transaction input schemas via `btcli tools` or `bt.intents.list_tools()`, and find SDK reads via `bt.reads.list_reads()`. The SDK can execute an operation by name with a parameter dictionary via `execute_tool`. [Bittensor For agents](https://www.bittensor.com/docs/agents)

Use the SDK’s `plan` or CLI’s `--dry-run` to preview fees, expected effects, warnings, and policy checks before submitting. SDK `Policy` can limit spending and allowed subnet IDs. Transaction failures carry semantic error codes and remediation hints that an agent can branch on. [Bittensor For agents](https://www.bittensor.com/docs/agents)

## CLI workflow

`btcli query <name>` runs chain reads and `btcli tx <name>` submits transactions. The commands are generated from the SDK registries. `--network` selects a named network or WebSocket endpoint, and flags take precedence over environment variables, saved configuration, and built-in defaults. `--json` produces machine-readable output. Transactions that need confirmation are declined in a non-interactive session unless the caller supplies `--yes`. [Bittensor CLI](https://www.bittensor.com/docs/cli)

## Where SubnetRehearsal fits

Use `sr` for a repeatable localnet validator regression rehearsal before merging or deploying Bittensor subnet code. It checks host prerequisites, boots a disposable digest-pinned Subtensor localnet, registers a subnet, validator, and loopback HTTP miners, submits `SetWeights` with bounded MEV Shield retries, verifies finalized on-chain weights, tears the stack down, and writes a sanitized `report.json`. Built-in scenarios cover latency scoring (`healthy`, `slow-miner`, `role-swap`) and real chain failure modes (`stale-version`, `uid-reuse`, `swap-hotkey-trap`) using ephemeral dev signers (no wallet credentials required), while `sr init --json` scaffolds integration files into a subnet repository. [SubnetRehearsal README](../README.md)

Automation can branch on the current `sr --json` result and exit code. Read the report path from that result when present, since the next run replaces the report. [SubnetRehearsal JSON contract](../SKILL.md)
