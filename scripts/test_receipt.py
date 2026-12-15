"""Generate synthetic captures, run the offline regressions or reproduce the benchmark."""
import argparse
import copy
import json
import random
import statistics
import subprocess
import sys
import time
import unittest
from pathlib import Path

import check_receipt as checker

OK = "TRANSFER_FINALIZED"
UNKNOWN = "UNRESOLVED"
PROGRAM = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
EVENT = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
UNITS = "9007199254740993"  # one unit beyond exact consecutive JavaScript integers


def evm():
    token, payer, payee = ["0x" + c * 40 for c in "abc"]
    tx, block, tip = ["0x" + c * 64 for c in "123"]
    binding = {"transactionHash": tx, "blockHash": block, "blockNumber": "0x2a"}
    event = {**binding, "address": token, "removed": False,
             "topics": [EVENT, "0x" + "0" * 24 + "b" * 40, "0x" + "0" * 24 + "c" * 40],
             "data": "0x" + format(int(UNITS), "064x")}
    return {"chain": "evm",
            "expected": {"network": "eip155:8453", "asset": token, "payer": payer,
                         "payTo": payee, "amount": UNITS, "transaction": tx},
            "capture": {"chainId": "0x2105",
                        "receipt": {**binding, "status": "0x1", "logs": [event]},
                        "canonical": {"number": "0x2a", "hash": block},
                        "finalized": {"number": "0x2b", "hash": tip}}}


def solana():
    mint, payer, payee, source, destination, genesis = ["1" * 31 + c for c in "234567"]
    signature = "1" * 63 + "8"
    keys = [{"pubkey": value, "writable": i < 3, "signer": i == 0}
            for i, value in enumerate([payer, source, destination, mint, PROGRAM])]

    def balance(index, owner, units):
        return {"accountIndex": index, "owner": owner, "mint": mint, "programId": PROGRAM,
                "uiTokenAmount": {"amount": units, "decimals": 6}}

    info = {"source": source, "destination": destination, "mint": mint, "authority": payer,
            "tokenAmount": {"amount": UNITS, "decimals": 6}}
    instruction = {"programId": PROGRAM, "parsed": {"type": "transferChecked", "info": info}}
    message = {"accountKeys": keys, "instructions": [instruction]}
    meta = {"err": None, "innerInstructions": [],
            "preTokenBalances": [balance(1, payer, UNITS), balance(2, payee, "0")],
            "postTokenBalances": [balance(2, payee, UNITS), balance(1, payer, "0")]}
    status = {"slot": 42, "confirmationStatus": "finalized", "err": None, "confirmations": None}
    return {"chain": "solana",
            "expected": {"network": "solana:" + genesis, "transaction": signature,
                         "payer": payer, "payTo": payee, "asset": mint, "amount": UNITS},
            "capture": {"genesisHash": genesis, "statusSignature": signature,
                        "statuses": {"context": {"slot": 56}, "value": [status]},
                        "transaction": {"slot": 42, "meta": meta,
                                        "transaction": {"signatures": [signature], "message": message}}}}


def cases():
    for make in (evm, solana):
        sample = make()
        yield make.__name__ + " exact", sample, OK
        for field in sample["expected"]:
            changed = make()
            terms = changed["expected"]
            if field == "amount":
                terms[field] = str(int(UNITS) - 1)
            elif field == "network":
                terms[field] = "eip155:1" if make is evm else "solana:" + "1" * 31 + "9"
            else:
                terms[field] = terms[field][:-1] + "9"
            yield make.__name__ + " wrong " + field, changed, UNKNOWN

    sample = evm()
    record = sample["capture"]["receipt"]
    record.update(status="0x0", logs=[])
    yield "reverted", sample, "TRANSACTION_REVERTED"
    sample = solana()
    capture = sample["capture"]
    err = {"InstructionError": [0, {"Custom": 1}]}
    capture["statuses"]["value"][0]["err"] = err
    capture["transaction"]["meta"]["err"] = err
    capture["transaction"]["meta"]["postTokenBalances"] = capture["transaction"]["meta"]["preTokenBalances"]
    yield "execution error", sample, "TRANSACTION_FAILED"

    for make, changes in [
        (evm, [
            ("receipt", None), ("receipt.logs", []),
            ("receipt.logs", evm()["capture"]["receipt"]["logs"] * 2),
            ("receipt.logs.0.removed", True), ("receipt.logs.0.data", "0x" + "0" * 64),
            ("receipt.logs.0.transactionHash", "0x" + "4" * 64),
            ("receipt.logs.0.topics.0", "0x" + "f" * 64),
            ("canonical.hash", "0x" + "4" * 64), ("finalized.number", "0x29"),
            ("finalized.number", "0x2a"), ("receipt.status", "0x0"),
            ("receipt.status", "0x2")]),
        (solana, [
            ("transaction", None), ("statuses.value.0", None),
            ("statusSignature", "1" * 63 + "9"),
            ("statuses.value.0.confirmationStatus", "confirmed"),
            ("statuses.value.0.slot", 41), ("transaction.meta.err", "AccountInUse"),
            ("transaction.meta.status", {"Err": "AccountInUse"}),
            ("transaction.meta.innerInstructions", None),
            ("transaction.transaction.message.instructions.0.programId", "1" * 31 + "9"),
            ("transaction.meta.postTokenBalances.0.uiTokenAmount.amount", "0"),
            ("transaction.meta.postTokenBalances.1.uiTokenAmount.amount", "1"),
            ("transaction.meta.postTokenBalances.0.owner", "1" * 31 + "9"),
            ("transaction.meta.preTokenBalances.0.accountIndex", True),
            ("transaction.meta.postTokenBalances.1.accountIndex", 2),
            ("transaction.transaction.message.instructions.0.parsed.type", "transfer")])
    ]:
        for path, value in changes:
            sample = make()
            parent = sample["capture"]
            *parts, last = [int(k) if k.isdigit() else k for k in path.split(".")]
            for part in parts:
                parent = parent[part]
            parent[last] = value
            yield f"{make.__name__} {path} {value!r}"[:70], sample, UNKNOWN


def status_only(bundle):
    c = bundle["capture"]
    if bundle["chain"] == "evm":
        return (c["receipt"] or {}).get("status") == "0x1"
    tx = c["transaction"]
    return tx is not None and tx["meta"]["err"] is None


def encode(bundle):
    return json.dumps(bundle, separators=(",", ":")).encode()


class Tests(unittest.TestCase):
    def test_labels(self):
        for name, bundle, expected in cases():
            with self.subTest(case=name):
                finding = checker.inspect(checker.parse(encode(bundle)))
                self.assertEqual(finding["settlement"], expected)
                self.assertIs(finding["automaticPaymentAllowed"], False)
                self.assertEqual(finding["delivery"], "UNKNOWN")
                self.assertNotIn(bundle["expected"]["transaction"], str(finding))

    def test_solana_account_flags(self):
        for index in range(5):
            for field in ("signer", "writable"):
                for bad in (None, {}, [], 1, "false"):
                    data = solana()
                    tx = data["capture"]["transaction"]["transaction"]
                    tx["message"]["accountKeys"][index][field] = bad
                    self.assertEqual(checker.inspect(data)["settlement"], UNKNOWN)
        data = solana()
        data["capture"]["transaction"]["transaction"]["message"]["accountKeys"][1]["signer"] = True
        self.assertEqual(checker.inspect(data)["settlement"], UNKNOWN)

    def test_amount_sweep(self):
        rng = random.Random(402)
        for make, bits in ((evm, 256), (solana, 64)):
            amounts = [1, 2 ** 53 - 1, 2 ** 53, 2 ** 53 + 1, 2 ** bits - 1]
            amounts.extend(rng.randrange(1, 2 ** bits) for _ in range(495))
            for amount in amounts:
                bundle = make()
                bundle["expected"]["amount"] = str(amount)
                if make is evm:
                    event = bundle["capture"]["receipt"]["logs"][0]
                    event["data"] = f"0x{amount:064x}"
                else:
                    tx = bundle["capture"]["transaction"]
                    info = tx["transaction"]["message"]["instructions"][0]["parsed"]["info"]
                    info["tokenAmount"]["amount"] = str(amount)
                    for key in ("preTokenBalances", "postTokenBalances"):
                        tx["meta"][key][0]["uiTokenAmount"]["amount"] = str(amount)
                self.assertEqual(checker.inspect(bundle)["settlement"], OK)
                bundle["expected"]["amount"] = str(amount - 1 if amount > 1 else 2)
                self.assertEqual(checker.inspect(bundle)["settlement"], UNKNOWN)

    def test_missing_fields(self):
        for make in (evm, solana):
            for group in ("capture", "expected"):
                for field in make()[group]:
                    data = make()
                    del data[group][field]
                    self.assertEqual(checker.inspect(data)["settlement"], UNKNOWN)

    def test_integer_units(self):
        for make in (evm, solana):
            for invalid in ("0", "01", "-1", "1.0", 5, True, str(2 ** 256)):
                data = make()
                data["expected"]["amount"] = invalid
                self.assertEqual(checker.inspect(data)["settlement"], UNKNOWN)

    def test_strict_json(self):
        for raw in (b'{"meta":{"err":1,"err":null}}', b'NaN', b'1e999',
                    b' ' * (checker.LIMIT + 1)):
            with self.assertRaises(ValueError):
                checker.parse(raw)

    def test_equal_height_and_mixed_case(self):
        data = evm()
        data["capture"]["finalized"] = copy.copy(data["capture"]["canonical"])
        data["expected"]["asset"] = "0x" + "A" * 40
        self.assertEqual(checker.inspect(data)["settlement"], OK)

    def test_cli(self):
        for raw, code in ((encode(evm()), 0), (encode(solana()), 0),
                          (b'{"chain":"evm"}', 1), (b'invalid', 2)):
            result = subprocess.run([sys.executable, str(Path(checker.__file__)), "-"],
                                    input=raw, capture_output=True)
            self.assertEqual(result.returncode, code, result.stderr)


def benchmark():
    samples = list(cases())
    raw = [encode(bundle) for _, bundle, _ in samples]
    reference = [expected for _, _, expected in samples]
    false_positives = sum(status_only(bundle) and expected != OK for _, bundle, expected in samples)

    def run():
        return [checker.inspect(checker.parse(row))["settlement"] for row in raw]

    observed = run()
    false_matches = sum(actual == OK and expected != OK for actual, expected in zip(observed, reference))
    if observed != reference:
        raise RuntimeError("Fixture mismatch")
    times = []
    for _ in range(7):
        start = time.perf_counter_ns()
        results = [run() for _ in range(100)]
        times.append(round((time.perf_counter_ns() - start) / 1e6, 3))
        if any(row != reference for row in results):
            raise RuntimeError("Unstable result")
    print(json.dumps({"synthetic": True, "cases": len(raw), "exact": reference.count(OK),
                      "unresolved": reference.count(UNKNOWN), "statusOnlyFalseMatches": false_positives,
                      "checkerFalseMatches": false_matches, "bundlesPerRun": len(raw) * 100,
                      "runsMs": times, "medianMs": statistics.median(times)}, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--example", choices=["evm", "solana"])
    mode.add_argument("--benchmark", action="store_true")
    args = parser.parse_args()
    if args.example:
        print(json.dumps({"evm": evm, "solana": solana}[args.example](), indent=2))
    elif args.benchmark:
        benchmark()
    else:
        unittest.main(argv=[sys.argv[0]])
