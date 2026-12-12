"""Run with Python 3.10+. Pass --benchmark for the synthetic comparison."""
import io
import json
import platform
import statistics
import sys
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout

import check_failover as cli


def call(op, result, provider="a", tx="", payment="p"):
    row = dict(op=op, result=result, facilitator=provider, payment=payment)
    if tx:
        row["transaction"] = tx
    return row


def encode(rows, intent="i"):
    return [json.dumps(dict(row, intent=intent, payment=row["payment"] + intent))
            for row in rows]


OK = call("verify", "ok")
DOWN = call("verify", "unavailable")
BAD = call("verify", "invalid")
DONE = call("settle", "settled", tx="t")
TIMEOUT = call("settle", "timeout")
PENDING = call("settle", "settlement_pending", tx="t")
FAILED = call("settle", "failed")
RESOLVED = call("reconcile", "settled", tx="t")
BACKUP = dict(DONE, facilitator="b")
CASES = [
    ([OK, DONE], "pass"),
    ([DOWN, dict(OK, facilitator="b"), BACKUP], "pass"),
    ([OK, PENDING, DONE], "pass"),
    ([OK, TIMEOUT, RESOLVED], "pass"),
    ([OK, BACKUP], "wrong_facilitator"),
    ([OK, TIMEOUT, BACKUP], "provider_switch_unresolved"),
    ([OK, TIMEOUT, DONE], "retry_after_timeout"),
    ([OK, PENDING, dict(DONE, transaction="other")], "transaction_changed"),
    ([OK, PENDING, PENDING, DONE], "unexpected_pending_retry"),
    ([OK, TIMEOUT, dict(OK, payment="fresh")], "payment_changed"),
    ([OK, TIMEOUT], "review"),
    ([OK, PENDING], "review"),
]


class TestTrace(unittest.TestCase):
    def expect(self, rows, expected):
        report = cli.check(encode(rows))
        if expected in ("pass", "review"):
            self.assertEqual(report["status"], expected)
        else:
            self.assertEqual(report["issues"][0]["code"], expected)

    def test_corpus(self):
        for rows, label in CASES:
            with self.subTest(label=label):
                self.expect(rows, label)

    def test_unverified(self):
        self.expect([DOWN, DONE], "unverified_settle")
        self.expect([DONE], "unverified_settle")

    def test_verify(self):
        self.expect([OK, OK], "already_verified")
        self.expect([DOWN], "review")
        self.expect([OK], "review")
        self.expect([DOWN, dict(OK, payment="x")], "payment_changed")

    def test_terminal(self):
        for rows in ([OK, DONE], [BAD], [OK, FAILED]):
            self.expect(rows, "pass")
            self.expect([*rows, OK], "after_terminal")

    def test_reconcile(self):
        self.expect([OK, RESOLVED], "nothing_to_reconcile")
        self.expect([OK, PENDING, dict(RESOLVED, result="failed")], "pass")
        self.expect([OK, PENDING, TIMEOUT, RESOLVED], "pass")
        self.expect([OK, PENDING, TIMEOUT, dict(RESOLVED, transaction="z")],
                    "transaction_changed")
        self.expect([OK, PENDING, FAILED], "review")
        self.expect([OK, PENDING, PENDING], "review")
        self.expect([OK, PENDING, BACKUP], "provider_switch_unresolved")

    def test_payment_reuse(self):
        line = encode([OK])[0]
        other = json.dumps(dict(json.loads(line), intent="different"))
        self.assertEqual(cli.check([line, other])["issues"][0]["code"], "payment_reused")

    def test_interleaved(self):
        a = encode([OK, TIMEOUT, BACKUP, DONE], "a")
        b = encode([OK, DONE], "b")
        report = cli.check([a[0], b[0], a[1], b[1], *a[2:]])
        self.assertEqual(report["states"], {"violation": 1, "settled": 1})
        self.assertEqual([(i["previous"], i["line"]) for i in report["issues"]], [(3, 5)])

    def test_reject_malformed_even_after_violation(self):
        row = encode([OK])[0]
        for value in ("", "null", "{}", b"\xff", row[:-1] + ',"op":"verify"}',
                      *encode([dict(OK, signature="secret"), dict(OK, facilitator=""),
                               dict(OK, transaction="t"), dict(PENDING, transaction=""),
                               call("settle", "settlement_pending"), call("settle", "ok"),
                               dict(OK, intent=None, op=10), dict(OK, result=[])])):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "line 2"):
                cli.check([encode([DONE])[0], value])
        with self.assertRaises(ValueError):
            cli.check([])

    def test_cli(self):
        from unittest.mock import patch
        for rows, code in [([OK], 3), ([DONE], 1), ([OK, DONE], 0), ([], 2)]:
            output = io.StringIO()
            data = "\n".join(encode(rows, "redacted_id")).encode()
            with patch("sys.stdin", io.TextIOWrapper(io.BytesIO(data))), \
                    redirect_stderr(output), redirect_stdout(output):
                self.assertEqual(cli.main(["-", "--json"]), code)
                self.assertNotIn("redacted_id", output.getvalue())
                self.assertIn("status", json.loads(output.getvalue()))

    def test_short_histories(self):
        # Independent grammar for a reduced alphabet. There are no failed
        # settlements or changed transaction IDs in this particular enumeration.
        from itertools import product
        import re
        symbols = {
            "d": DOWN, "a": OK, "b": dict(OK, facilitator="b"), "i": BAD,
            "s": DONE, "t": BACKUP, "p": PENDING, "u": TIMEOUT, "r": RESOLVED,
        }
        complete = re.compile(r"d*(i|bt|a(s|ur|p(s|r|pr|ur)))")
        incomplete = re.compile(r"d*(b|a(u|p|pp|pu)?)?")
        encoded = {k: encode([v])[0] for k, v in symbols.items()}
        for length in range(1, 5):
            for seq in product(symbols, repeat=length):
                word = "".join(seq)
                expected = ("pass" if complete.fullmatch(word) else
                            "review" if incomplete.fullmatch(word) else "violation")
                report = cli.check(encoded[k] for k in seq)
                self.assertEqual(report["status"], expected, word)

    def test_demo(self):
        self.assertEqual(cli.check(cli.demo())["states"], {"settled": 2, "violation": 1})


def benchmark():
    # Compare decisions, not speed, with a rule that flags any provider change.
    rows, labels, switches = [], [], []
    for i in range(12000):
        calls, expected = CASES[i % len(CASES)]
        rows.extend(encode(calls, str(i)))
        labels.append(expected)
        switches.append(len({r["facilitator"] for r in calls}) > 1)
    data = ("\n".join(rows) + "\n").encode()
    line_ids = [int(json.loads(line)["intent"]) for line in rows]
    durations = []
    for run in range(10):
        start = time.perf_counter_ns()
        report = cli.check(io.BytesIO(data))
        elapsed = (time.perf_counter_ns() - start) / 1e6
        if run:
            durations.append(round(elapsed, 3))
        actual = ["pass"] * len(labels)
        for issue in report["issues"]:
            actual[line_ids[issue["line"] - 1]] = issue["code"]
        for item in report["unresolved"]:
            actual[line_ids[item["line"] - 1]] = "review"
        if actual != labels:
            raise RuntimeError("benchmark decisions differ from expected labels")
    # Unresolved traces are a separate class. Exclude them from binary scoring.
    def score(predictions):
        totals = dict(tp=0, fp=0, tn=0, fn=0)
        for label, flag in zip(labels, predictions):
            if label != "review":
                totals[("t" if flag == (label != "pass") else "f") + ("p" if flag else "n")] += 1
        return totals
    print(json.dumps(dict(python=platform.python_version(), cases=len(CASES),
                          intents=len(labels), events=len(rows), bytes=len(data),
                          review=labels.count("review"), any_switch=score(switches),
                          checker=score([x != "pass" for x in actual]),
                          median_ms=statistics.median(durations), runs_ms=durations), indent=2))


if __name__ == "__main__":
    if sys.argv[1:] == ["--benchmark"]:
        benchmark()
    else:
        unittest.main()
