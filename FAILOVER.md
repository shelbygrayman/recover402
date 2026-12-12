# Recover402 · x402 failover replay

**Can a backup take over here?** Try switching facilitators after a failed verification. Then switch after a settlement timeout. This offline checker shows the first call that breaks a conservative routing policy for each purchase.

Python 3.10+ with the standard library is enough. No accounts, network calls or keys.

```sh
python3 scripts/check_failover.py --demo
```

The intentional failure exits 1. The first purchase switches during verification, the second switches after losing a settlement response, and the third recovers a known pending transaction on the same facilitator.

```text
VIOLATION  9 calls / 3 intents
2 settled  1 violation
line 6  provider_switch_unresolved  (prior state: unknown, previous line: 5)
```

## Try a trace

```sh
python3 scripts/check_failover.py --example > sample.jsonl
head -n 3 sample.jsonl | python3 scripts/check_failover.py - --json
python3 scripts/check_failover.py sample.jsonl --json
```

The first check passes. The second reports the line numbers above. To check your own router, record one JSON object per completed call or observed timeout, in order. Use a single trace per run. This is an application log format. Raw wire responses and the Java journal use different fields.

```jsonl
{"intent":"order1","payment":"p1","facilitator":"east","op":"verify","result":"ok"}
{"intent":"order1","payment":"p1","facilitator":"east","op":"settle","result":"timeout"}
{"intent":"order1","payment":"p1","facilitator":"east","op":"reconcile","result":"settled","transaction":"tx1"}
```

Use stable, opaque labels. Keep the mapping local and never store payment signatures, credentials, headers or customer data here. Every value is a string of 1–128 ASCII letters, digits, dots, hyphens, underscores or colons. Unexpected fields, duplicate keys and blank lines are errors.

- `intent` identifies one purchase across all attempts. A new purchase needs a distinct ID.
- `payment` identifies one signed payment payload and its terms. Give identical evidence the same label across calls, including retries. The checker trusts this association.
- `facilitator` identifies the provider or shared pending store. For reconciliation use the original settlement provider's label, even if an independent indexer supplied the evidence.
- `transaction` identifies one network and transaction. Use the same alias throughout. Required for a pending result, a settled result and all reconciliation records. Optional for a failed settlement. Omit otherwise.

| Operation | Accepted results | Policy |
| --- | --- | --- |
| verify | ok, unavailable, invalid | Only unavailability permits another verification. Keep the same payment. A successful verification pins a facilitator. |
| settle | settled, failed, timeout, settlement_pending | Use the verified facilitator. A timeout or ambiguous transport failure leaves the purchase unknown. Use failed only for definitive negative evidence. |
| reconcile | settled, failed | Record an independently established final outcome for a pending or unknown purchase. Match any previously known transaction. |

For an x402 response with `errorReason=settlement_pending`, preserve the returned transaction identity. Allow one same-provider settlement retry for this recovery path. A second pending response, a timeout, or an unbound failure on that retry requires review until reconciled. A bare settlement timeout never permits another settle call under this policy.

This is a conservative sequential policy for one authorization per intent. It flags attempts to reuse a payment across intents and calls after terminal outcomes. A rejected verification and a definitive failure both end the trace cleanly. Interleaved intents are supported. Concurrent calls within an intent, missing events, incorrect labels, provider-side idempotency, chain finality and delivery are outside its scope. A violation signals routing behavior. It cannot establish a second charge.

## CI and benchmarks

Run `python3 scripts/check_failover.py path/to/trace.jsonl --json` in CI. Output contains counts and 1-based lines, without raw labels. Exit 0 means complete and policy-compliant, 1 flags a violation, 2 indicates an input or usage error, and 3 requests review of an incomplete or unresolved trace. Input errors take precedence over violations, which take precedence over review. Only the first violation per intent is reported. All lines still undergo input validation.

```sh
python3 scripts/test_failover.py
python3 scripts/test_failover.py --benchmark
```

On 12 December 2026, CPython 3.12.16 on a virtualized Intel Xeon Platinum 8573C took a median **296.323 ms** for 33,000 calls across 12,000 synthetic intents. Nine timed runs followed one warm-up. This measures in-memory JSONL parsing, validation and replay. It excludes input generation, interpreter startup, disk access and reporting.

| Rule | Violations caught | False alarms | Missed violations |
| --- | ---: | ---: | ---: |
| Flag every facilitator switch | 2 / 6 | 1 / 4 | 4 |
| Replay call order and payment identity | 6 / 6 | 0 / 4 | 0 |

The two unresolved scenarios are scored separately as review. Each of the 12 hand-written scenarios repeats 1,000 times for timing. The benchmark checks the exact expected classification on every pass. The comparison rule is a simple baseline, independent of any SDK. These results describe the fixtures only. A separate test enumerates all 7,380 nonempty sequences of up to four calls over a reduced nine-symbol vocabulary against a regular-expression grammar.

## Background

- [Wafermap on verify-only failover](https://x.com/wafermap/status/2129903348635890100) and [ambiguous settlement](https://x.com/wafermap/status/2129903428201750885)
- [x402 facilitator recovery and timeouts](https://github.com/x402-foundation/x402/blob/main/docs/core-concepts/facilitator.md#settlement-pending-and-auto-recovery)
- [x402 discussion about interrupted settlements](https://github.com/x402-foundation/x402/issues/4253)

The policy combines patterns from those references. It makes no claims about a specific deployment. A useful regression contribution includes a minimal synthetic trace, expected exit code and rationale.
