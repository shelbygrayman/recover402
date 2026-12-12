"""Replay sequential x402 facilitator calls from a redacted JSONL trace.

Each row records one completed call for a purchase intent, including timeouts.
IDs are stable opaque labels, not signed payloads. See --demo and --help.
"""
import argparse
import json
import re
import sys
from collections import Counter
from dataclasses import dataclass

RESULTS = {
    "verify": {"ok", "unavailable", "invalid"},
    "settle": {"settled", "timeout", "settlement_pending", "failed"},
    "reconcile": {"settled", "failed"},
}
FIELDS = {"intent", "payment", "facilitator", "op", "result"}
LABEL = re.compile(r"[A-Za-z0-9_.:-]{1,128}")
OPEN = {"unknown", "pending", "verified", "unavailable"}


def unique(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("duplicate field")
        obj[key] = value
    return obj


def decode(line):
    try:
        event = json.loads(line, object_pairs_hook=unique)
    except (ValueError, RecursionError):
        raise ValueError("malformed JSON or duplicate field") from None
    if (not isinstance(event, dict) or not FIELDS <= event.keys()
            or event.keys() - FIELDS - {"transaction"}):
        raise ValueError("expected intent, payment, facilitator, op, result and optional transaction")
    if not all(isinstance(v, str) and LABEL.fullmatch(v) for v in event.values()):
        raise ValueError("use short opaque labels for all values")
    op, result = event["op"], event["result"]
    if result not in RESULTS.get(op, ()):
        raise ValueError("unsupported operation or result")
    needs_tx = result in {"settlement_pending", "settled"} or op == "reconcile"
    if needs_tx and "transaction" not in event:
        raise ValueError("missing transaction")
    if "transaction" in event and (op == "verify" or result == "timeout"):
        raise ValueError("unexpected transaction")
    return event


@dataclass
class Attempt:
    payment: str
    state: str = "new"
    provider: str = ""
    transaction: str = ""
    last: int = 0
    retried: bool = False

    def apply(self, event):
        op, result = event["op"], event["result"]
        provider = event["facilitator"]
        tx = event.get("transaction", "")
        if self.state in {"settled", "failed", "invalid"}:
            return "after_terminal"
        if self.payment != event["payment"]:
            return "payment_changed"
        if self.state in {"pending", "unknown"}:
            if provider != self.provider:
                return "provider_switch_unresolved"
            if self.transaction and tx and self.transaction != tx:
                return "transaction_changed"
            if op == "reconcile":
                self.state = result
                return
            if self.state == "unknown":
                return "retry_after_timeout"
            if op != "settle" or self.retried:
                return "unexpected_pending_retry"
            # Model one same-provider recovery call after settlement_pending.
            self.retried = True
            if result == "failed" and not tx:
                self.state = "unknown"
                return
        elif op == "verify":
            if self.state == "verified":
                return "already_verified"
            self.provider = provider
            self.state = "verified" if result == "ok" else result
            return
        elif op == "reconcile":
            return "nothing_to_reconcile"
        elif self.state != "verified":
            return "unverified_settle"
        elif provider != self.provider:
            return "wrong_facilitator"

        # If the recovery call times out, keep the original transaction binding.
        self.transaction = tx or self.transaction
        self.state = {"timeout": "unknown", "settlement_pending": "pending"}.get(result, result)


def check(lines):
    """Return the first violation per intent, while validating every input row."""
    attempts, owners, issues = {}, {}, []
    count = 0
    for count, line in enumerate(lines, 1):
        try:
            event = decode(line)
        except ValueError as exc:
            raise ValueError(f"line {count}: {exc}") from None
        key, payment = event["intent"], event["payment"]
        if key not in attempts:
            attempts[key] = Attempt(payment)
        attempt = attempts[key]
        if attempt.state == "violation":
            continue
        owner = owners.setdefault(payment, key)
        code = "payment_reused" if owner != key else attempt.apply(event)
        if code:
            issues.append(dict(line=count, previous=attempt.last or None,
                               code=code, state=attempt.state))
            attempt.state = "violation"
        attempt.last = count
    if not count:
        raise ValueError("empty trace")
    unresolved = [{"line": a.last, "state": a.state}
                  for a in attempts.values() if a.state in OPEN]
    status = "violation" if issues else "review" if unresolved else "pass"
    return dict(status=status, events=count, intents=len(attempts),
                states=dict(Counter(a.state for a in attempts.values())),
                issues=issues, unresolved=unresolved)


def demo():
    rows = [
        ("A", "east", "verify", "unavailable", ""),
        ("A", "west", "verify", "ok", ""),
        ("A", "west", "settle", "settled", "tx1"),
        ("B", "east", "verify", "ok", ""),
        ("B", "east", "settle", "timeout", ""),
        ("B", "west", "settle", "settled", "tx2"),
        ("C", "east", "verify", "ok", ""),
        ("C", "east", "settle", "settlement_pending", "tx3"),
        ("C", "east", "settle", "settled", "tx3"),
    ]
    for intent, provider, op, result, tx in rows:
        event = dict(intent=intent, payment="p" + intent, facilitator=provider,
                     op=op, result=result)
        if tx:
            event["transaction"] = tx
        yield json.dumps(event)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__, epilog="Exit 0 complete, 1 violation, 2 input error, 3 unresolved.")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("trace", nargs="?", help="JSONL file or - for stdin")
    source.add_argument("--demo", action="store_true", help="check a mixed trace (exit 1)")
    source.add_argument("--example", action="store_true", help="print demo JSONL and exit")
    parser.add_argument("--json", action="store_true", help="machine-readable report")
    args = parser.parse_args(argv)
    if args.example:
        print(*demo(), sep="\n")
        return 0
    try:
        if args.demo:
            report = check(demo())
        elif args.trace == "-":
            report = check(sys.stdin.buffer)
        else:
            with open(args.trace, "rb") as stream:
                report = check(stream)
    except (ValueError, OSError) as exc:
        message = str(exc) if isinstance(exc, ValueError) else "cannot read trace"
        print(json.dumps({"status": "error", "error": message}) if args.json else message,
              file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report, sort_keys=True))
    else:
        print(f"{report['status'].upper()}  {report['events']} calls / {report['intents']} intents")
        print("  ".join(f"{n} {s}" for s, n in sorted(report["states"].items())))
        for issue in report["issues"]:
            print(f"line {issue['line']}  {issue['code']}  (prior state: {issue['state']}, "
                  f"previous line: {issue['previous'] or '-'})")
        for item in report["unresolved"]:
            print(f"line {item['line']}  review: {item['state']}")
    return {"pass": 0, "violation": 1, "review": 3}[report["status"]]


if __name__ == "__main__":
    sys.exit(main())
