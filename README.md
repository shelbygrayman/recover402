# Recover402

**Keep the evidence when a paid API call loses its response.**

Java 21 library, CLI and loopback HTTP sidecar for durable payment-attempt tracking and read-only EVM transfer reconciliation. Zero runtime dependencies.

**Status: experimental prototype.** The benchmark uses local RPC fixtures and real process kills. No live x402 settlement has been exercised. This is an application recovery building block, not a payment SDK, facilitator, or guarantee against double charging.

## Check a saved receipt

A successful transaction can still send the wrong amount to the wrong person. If you saved the RPC results, you can check them against the original terms offline with Python 3.10 or newer.

```sh
python3 scripts/test_receipt.py --example evm > evm.json
python3 scripts/check_receipt.py evm.json
python3 scripts/test_receipt.py --example solana | python3 scripts/check_receipt.py -
```

Both examples are synthetic. To reproduce a mismatch, change only `expected.amount` in evm.json from `"9007199254740993"` to `"9007199254740992"`. The transaction still succeeded. The checker reports `UNRESOLVED` with reason `wrong_amount`.

### Use your own evidence

Start with the example for your chain. Replace **all** example values. Copy each RPC response's `result` into the indicated capture field. Keep the original request context alongside the capture. A missing result, provider error or conflicting snapshot leaves the attempt unresolved.

Use the saved order and bound transaction for `expected`. Copying these values from the receipt defeats the comparison. Supply `network`, `transaction`, `asset`, `payer`, `payTo` and `amount`. Amounts are positive integer strings in the smallest token units. Keep private keys, credentials and payment authorizations out of the file.

| Chain | Field in capture | Source |
| --- | --- | --- |
| evm | chainId | `eth_chainId` in hex |
| evm | receipt | `eth_getTransactionReceipt` for the bound hash |
| evm | canonical | `eth_getBlockByNumber` at the receipt height, with transactions omitted from the bundle |
| evm | finalized | `eth_getBlockByNumber` with tag `finalized`. Only number and hash are needed for either block. |
| solana | genesisHash | `getGenesisHash` for the cluster |
| solana | transaction | `getTransaction` with `jsonParsed` encoding and finalized commitment |
| solana | statusSignature | The single signature in the saved status request |
| solana | statuses | `getSignatureStatuses` for that signature, including context and value. Use transaction history for older signatures. |

For EVM, use a network such as `eip155:8453` and the ERC20 contract as asset. The receipt block must match the canonical snapshot and be at or below the finalized height. The checker requires one Transfer event from that contract with the exact payer, recipient and amount. Trust the token contract and provider. A log alone cannot prove compliant contract behaviour.

For Solana, the local network label is `solana:` followed by the **full genesis hash**. Use the mint as asset and the owners as payer and payTo. The checker accepts one direct classic SPL Token `transferChecked` instruction, two existing token accounts and no inner instructions. It checks the first signature, slot, finalized status, execution errors, authority, owners and both raw balance changes. Swaps, delegated payments, Token 2022, account creation and extra instructions are outside this first version.

### Read the result

| Settlement | Exit | Meaning |
| --- | ---: | --- |
| TRANSFER_FINALIZED | 0 | The captured evidence matches the expected transfer. |
| TRANSACTION_REVERTED | 1 | The EVM receipt reports a finalized revert. |
| TRANSACTION_FAILED | 1 | The Solana metadata and finalized status report the same execution error. |
| UNRESOLVED | 1 | Evidence is missing, ambiguous, unsupported or inconsistent. |

Unreadable files, invalid JSON, duplicate keys, unknown chain selectors and inputs above 4 MiB exit 2. Reports omit the supplied identifiers. Delivery stays UNKNOWN and automaticPaymentAllowed stays false. The checker never writes to the journal, signs transactions or contacts a network. It trusts the provenance of the snapshots and cannot verify signatures, prove block ancestry, rule out reused evidence across orders or decide whether a customer received a resource.

### Reproduce the receipt benchmark

```sh
python3 scripts/test_receipt.py
python3 scripts/test_receipt.py --benchmark
```

The baseline treats an EVM success status or a null Solana execution error as a match. The synthetic set deliberately includes misleading successes.

| Sample | Cases | Exact matches | False matches using status alone | False matches using the checker |
| --- | ---: | ---: | ---: | ---: |
| EVM | 20 | 1 | 15 | 0 |
| Solana | 23 | 1 | 19 | 0 |

The other 41 cases comprise 39 unresolved results and two finalized execution failures. A separate seeded sweep checks 1,000 exact amounts and 1,000 mismatches of one unit. These fixtures describe supported behaviour. They cannot estimate error rates in live traffic.

On Python 3.12.16 the median was 247.240 ms for 4,300 in memory parses and checks. Seven runs after one warmup took 252.292, 242.141, 247.240, 243.970, 248.029, 245.212 and 263.027 ms. Input generation, file reads and process startup are excluded.

## Replay the Base retry study

Did a retry produce a second settlement for the same purchase? Run a read-only replay of PaidFor's published Base USDC experiment. Python 3.10+ is sufficient. The download below fetches a pinned public export. The replay itself runs offline.

```sh
git clone https://github.com/shelbygrayman/recover402.git
cd recover402
curl -fsSLo stress.json https://raw.githubusercontent.com/sarmadahsan/paidfor-data/ae6907719b9317d3f04c43fdb8733897d1536dc1/stress.json
python3 scripts/replay_stress.py stress.json --check
```

| Experiment | Purchase intents | Two distinct settlement transactions | No attributed transaction in the export |
| --- | ---: | ---: | ---: |
| Back-to-back purchases for one intent | 10 | 5 | 5 |
| Retry experiment | 10 | 5 | 5 |

Across 40 calls, all 20 per-intent counts matched the publisher's reference. The script derives these counts from the call records before reading the labels. It matches each reported chain event to the call's nonce, recipient and exact USDC amount, then counts distinct transactions per intent. Repeated observations of the same transaction count once. An empty evidence list leaves the outcome unobserved. Only three first calls in the retry experiment actually aborted. These ten-resource samples describe the experiment.

Use `--details` to inspect IDs and hashes, or `--benchmark` to time seven warm reads, parses and replays. On Python 3.12.14 the median with `--check` was 0.27 ms for this 45 KB input, excluding interpreter startup and download. Run `python3 scripts/test_replay_stress.py` for the offline regression suite. Exit 0 means the replay completed, including any multiple-settlement findings. Exit 2 signals invalid input or a failed reference check.

The attribution comes from the published export. This replay makes no RPC calls and establishes neither chain finality nor delivery. The Java journal and reconciler below cover recovery for an application recording its own attempts.

[Buyer report](https://github.com/x402-foundation/x402/issues/4367) · [Pinned input](https://github.com/sarmadahsan/paidfor-data/blob/ae6907719b9317d3f04c43fdb8733897d1536dc1/stress.json)

## The problem

A facilitator broadcasts a transaction; the application crashes before it records the outcome. A fresh payment could be unnecessary, but a missing API response does not tell you whether settlement happened or the resource was delivered.

Recover402 persists attempt terms, binds a known transaction, and tracks transfer evidence independently from caller-observed delivery. It never signs, broadcasts, or authorizes a replacement payment.

## Quick start

Requires a **JDK 21+** (not just a JRE). Python 3.10+ and Node 22.18+ are needed only for tests and benchmarks. Linux local filesystems are the supported prototype environment.

```bash
bash scripts/build.sh
java -jar build/recover402.jar /tmp/recovery.journal claim demo eip155:8453 \
  0x1111111111111111111111111111111111111111 \
  0x2222222222222222222222222222222222222222 \
  0x3333333333333333333333333333333333333333 \
  1000 7595216e55c4bd365f526e17048716aa18561764cbfcf96efcb28f53eecc1a53
java -jar build/recover402.jar /tmp/recovery.journal inspect demo
java -jar build/recover402.jar /tmp/recovery.journal timeline
```

The addresses and request digest above are illustrative. Use the digest of your canonical request including method, URL, body and any identity or pricing context that changes its meaning. Amounts are integer token units, never floating point dollars.

A new claim returns `newlyCreated: true`; identical subsequent claims return `false`. Different terms for the same ID are rejected. A lost acknowledgement is treated as uncertain: inspect/reconcile rather than sending again. Use a stable ID per logical operation. Different IDs are different attempts; callers must not manufacture a new ID on retry.

## Connect to an x402 application

1. Call `Journal.reserve(...)` **before** entering the existing payment flow. Only the caller receiving `newlyCreated=true` may begin that one initial attempt under its own payment policy. A duplicate must return to recovery, not dispatch again.
2. When the facilitator provides a broadcast hash (including a `settlement_pending` response), call `bind(id, transaction)`. The network must match the original attempt.
3. If a response is lost, retain the same logical ID. Run `reconcile` with an explicitly configured RPC for that network.
4. Record `delivered` only when your application observes successful resource delivery. This is an application assertion, not cryptographic proof.

```bash
java -jar build/recover402.jar recovery.journal bind demo 0x4444444444444444444444444444444444444444444444444444444444444444
java -jar build/recover402.jar recovery.journal reconcile demo https://YOUR_BASE_RPC
```

**Critical gap:** a crash after broadcast but before `bind` leaves the transaction unknown. Recover402 cannot reconstruct a lost hash, prevent an external sender from rebroadcasting, or make a remote payment and a local journal append atomic. The sending/facilitator integration must durably expose transaction identity. An unknown attempt remains unresolved.

## HTTP sidecar

```bash
java -cp build/recover402.jar dev.recover402.Api recovery.journal 8080
```

Binds loopback only. `GET /attempts` lists records. `POST /attempts` accepts `claim`, `bind`, or `delivered`; claim fields are `id`, `network`, `asset`, `payer`, `payTo`, `amount`, `requestDigest`. Bind fields are `id`, `transaction`. There is no HTTP endpoint accepting arbitrary RPC targets. The CLI can reconcile while the sidecar is stopped; the journal allows one owning process at a time. Java callers can use `EvmReconciler` in the owning process.

Do not expose this unauthenticated sidecar on a public interface. The local caller is trusted. All commands emit JSON; CLI errors exit 2.

## Evidence states

| Settlement | Meaning |
|---|---|
| `UNRESOLVED` | No sufficient evidence. Includes absent receipt, unavailable RPC, insufficient finality or mismatching transfer. |
| `TRANSFER_FINALIZED` | Trusted RPC reports a successful canonical finalized transaction with exactly one matching ERC-20 Transfer log. |
| `TRANSACTION_REVERTED` | Trusted RPC reports that the bound transaction reverted in a canonical finalized block. |

Delivery is independently `UNKNOWN` or `OBSERVED`. `automaticPaymentAllowed` is always false: the tool never grants permission to issue another payment.

## Scope and trust boundaries

- Supports one exact ERC-20 transfer per transaction on EVM networks. Multiple logical attempts cannot bind the same transaction on the same network in one journal.
- Checks RPC chain ID, receipt transaction hash, canonical block hash/height, finalized height, status, token address, sender, recipient, integer amount and log identity. Duplicate matching logs stay unresolved.
- A matched Transfer event is **not proof of x402 authorization, receipt authenticity, resource identity, merchant honesty or delivery**. Nonstandard tokens may emit misleading events. Configure trusted token addresses and RPC operators.
- RPC reads are sequential and are not a proof against a lying node or catastrophic finalized-chain reorganization. Terminal results are retained; automatic rollback/revalidation is not implemented.
- No x402 challenge parser, signature verification, wallet handling, Solana, Permit2 semantic validation, batch settlement, refunds, resource-response cache, or distributed locking.
- The journal uses append-only checksum records, `force(true)`, and a lifetime file lock. Incomplete final records are truncated on restart; complete corrupt records fail closed. CRC detects accidental corruption, not malicious tampering. Back up journals and protect local access. Local storage only, 256 MiB startup replay limit; no compaction or encryption.
- Power-loss guarantees depend on filesystem and hardware honoring flushes. SIGKILL tests do not simulate hardware power loss.

## Reproduce the benchmark

```bash
bash scripts/test.sh
```

See [benchmark methodology](docs/BENCHMARK.md) and [raw results](benchmarks/results.json). CI compiles with all Java warnings treated as errors and reruns the suite. There are no hardcoded performance pass thresholds.

## Next integration milestone

Exercise a pinned full x402 resource server and facilitator on a local EVM chain, including signed authorization, nonce identity, lost response and a crash between broadcast and binding. Only then evaluate testnet use. Durable retention alone is not financial safety.

Apache-2.0. The benchmark includes an unmodified Apache-2.0 upstream source file with its license and exact revision recorded under `benchmarks/upstream/`.
