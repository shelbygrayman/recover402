"""Offline evidence for one bound ERC20 or classic SPL token transfer."""
import argparse
import json
import math
import re
import sys

TRANSFER = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
TOKEN = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
LIMIT = 4 * 1024 * 1024


class Unresolved(Exception):
    pass


def require(ok, reason):
    if not ok:
        raise Unresolved(reason)


def unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate JSON key")
    return result


def reject_number(_):
    raise ValueError("Invalid JSON number")


def parse(raw):
    if len(raw) > LIMIT:
        raise ValueError("Input too large")
    return json.loads(raw.decode("utf8"), object_pairs_hook=unique,
                      parse_constant=reject_number, parse_float=finite_float)


def finite_float(text):
    value = float(text)
    if not math.isfinite(value):
        raise ValueError("Nonfinite number")
    return value


def amount(value, bits=64):
    require(isinstance(value, str) and len(value) <= 78 and
            re.fullmatch(r"0|[1-9][0-9]*", value), "invalid_amount")
    result = int(value)
    require(result < 1 << bits, "amount_overflow")
    return result


def number(value):
    require(type(value) is int and 0 <= value < 1 << 64, "invalid_number")
    return value


def quantity(value):
    require(isinstance(value, str) and len(value) <= 66 and
            re.fullmatch("0x(0|[1-9a-fA-F][0-9a-fA-F]*)", value), "invalid_quantity")
    return int(value, 16)


def hex_data(value, size=32):
    require(isinstance(value, str) and len(value) == 2 + size * 2 and
            re.fullmatch("0x[0-9a-fA-F]+", value), "invalid_hex")
    return value.lower()


def base58(value, size=32):
    require(isinstance(value, str) and size <= len(value) <= 88, "invalid_key")
    n = 0
    for char in value:
        digit = B58.find(char)
        require(digit >= 0, "invalid_key")
        n = n * 58 + digit
    zeros = len(value) - len(value.lstrip("1"))
    require(n and zeros + (n.bit_length() + 7) // 8 == size, "invalid_key")
    return value


def evm(expected, capture):
    token, payer, recipient = [hex_data(expected[k], 20)
                               for k in ("asset", "payer", "payTo")]
    require(payer != recipient and all(int(a, 16) for a in (token, payer, recipient)),
            "invalid_parties")
    units = amount(expected["amount"], 256)
    require(units > 0, "zero_amount")
    chain = quantity(capture["chainId"])
    require(chain and expected["network"] == f"eip155:{chain}", "wrong_network")
    tx = hex_data(expected["transaction"])
    receipt = capture["receipt"]
    require(receipt is not None, "missing_receipt")
    require(hex_data(receipt["transactionHash"]) == tx, "wrong_transaction")
    height, block = quantity(receipt["blockNumber"]), hex_data(receipt["blockHash"])
    canonical, final = capture["canonical"], capture["finalized"]
    require(quantity(canonical["number"]) == height and
            hex_data(canonical["hash"]) == block, "noncanonical_block")
    tip = quantity(final["number"])
    tip_hash = hex_data(final["hash"])
    require(all(int(h, 16) for h in (tx, block, tip_hash)), "zero_hash")
    require(tip >= height and (height == tip) == (block == tip_hash), "finality_unknown")
    logs = receipt["logs"]
    require(isinstance(logs, list), "invalid_logs")
    if receipt["status"] == "0x0":
        require(not logs, "contradictory_logs")
        return "TRANSACTION_REVERTED", "finalized_revert"
    require(receipt["status"] == "0x1", "unknown_status")
    matches = []
    for log in logs:
        require(log["removed"] is False and hex_data(log["transactionHash"]) == tx
                and hex_data(log["blockHash"]) == block
                and quantity(log["blockNumber"]) == height, "inconsistent_log")
        topics = log["topics"]
        require(isinstance(topics, list), "invalid_topics")
        if hex_data(log["address"], 20) == token and topics and hex_data(topics[0]) == TRANSFER:
            matches.append(log)
    require(len(matches) == 1, "expected_one_asset_transfer")
    event = matches[0]
    require([hex_data(t) for t in event["topics"][1:]] ==
            ["0x" + "0" * 24 + a[2:] for a in (payer, recipient)], "wrong_parties")
    require(int(hex_data(event["data"]), 16) == units, "wrong_amount")
    return "TRANSFER_FINALIZED", "erc20_transfer"


def balances(rows, keys, mint, owners, decimals):
    require(isinstance(rows, list) and len(rows) == 2, "unsupported_balances")
    found = {}
    for row in rows:
        key = keys[number(row["accountIndex"])]
        value = row["uiTokenAmount"]
        require(key in owners and key not in found and row["owner"] == owners[key]
                and row["mint"] == mint and row["programId"] == TOKEN
                and number(value["decimals"]) == decimals, "inconsistent_balance")
        found[key] = amount(value["amount"])
    return found


def solana(expected, capture):
    mint, payer, recipient = [base58(expected[k]) for k in ("asset", "payer", "payTo")]
    units = amount(expected["amount"])
    require(payer != recipient and units, "invalid_terms")
    require(expected["network"] == "solana:" + base58(capture["genesisHash"]),
            "wrong_network")
    signature = base58(expected["transaction"], 64)
    result = capture["transaction"]
    require(result is not None, "missing_receipt")
    tx, meta = result["transaction"], result["meta"]
    require(isinstance(tx["signatures"], list) and tx["signatures"][0] == signature
            and capture["statusSignature"] == signature, "wrong_transaction")
    statuses = capture["statuses"]["value"]
    require(isinstance(statuses, list) and len(statuses) == 1 and statuses[0] is not None,
            "missing_status")
    status = statuses[0]
    slot = number(result["slot"])
    require(number(status["slot"]) == slot and
            number(capture["statuses"]["context"]["slot"]) >= slot and
            status["confirmationStatus"] == "finalized" and status["confirmations"] is None,
            "finality_unknown")
    require(isinstance(meta, dict) and meta["err"] == status["err"], "inconsistent_error")
    error = meta["err"]
    execution = {"Ok": None} if error is None else {"Err": error}
    require(all(row.get("status", execution) == execution for row in (meta, status)),
            "inconsistent_execution")
    if error is not None:
        require(isinstance(error, (str, dict)) and error, "invalid_error")
        return "TRANSACTION_FAILED", "finalized_execution_error"
    message = tx["message"]
    instructions = message["instructions"]
    require(isinstance(instructions, list) and len(instructions) == 1
            and meta["innerInstructions"] == [], "unsupported_instruction_set")
    ix = instructions[0]
    require(ix["programId"] == TOKEN and ix["parsed"]["type"] == "transferChecked",
            "unsupported_program_or_instruction")
    info = ix["parsed"]["info"]
    source, dest = base58(info["source"]), base58(info["destination"])
    decimals = number(info["tokenAmount"]["decimals"])
    require(source != dest and decimals <= 255 and info["mint"] == mint
            and info["authority"] == payer and amount(info["tokenAmount"]["amount"]) == units,
            "wrong_transfer")
    accounts = message["accountKeys"]
    require(isinstance(accounts, list) and len(accounts) <= 256, "invalid_accounts")
    signers = len(tx["signatures"])
    require(1 <= signers <= len(accounts) and accounts[0]["writable"] is True
            and all(a["signer"] is (i < signers) and type(a["writable"]) is bool
                    for i, a in enumerate(accounts)), "invalid_account_flags")
    for item in tx["signatures"][1:]:
        base58(item, 64)
    keys = [base58(a["pubkey"]) for a in accounts]
    require(len(set(keys)) == len(keys) and {mint, payer, TOKEN, source, dest} <= set(keys)
            and accounts[keys.index(payer)]["signer"] is True and
            all(accounts[keys.index(k)]["writable"] is True for k in (source, dest)),
            "inconsistent_accounts")
    owners = {source: payer, dest: recipient}
    before, after = [balances(meta[k], keys, mint, owners, decimals)
                     for k in ("preTokenBalances", "postTokenBalances")]
    require(before[source] - after[source] == after[dest] - before[dest] == units,
            "balance_delta_mismatch")
    return "TRANSFER_FINALIZED", "spl_transfer_checked"


def inspect(bundle):
    """Return a redacted finding. The supplied capture is a trust boundary."""
    try:
        method = {"evm": evm, "solana": solana}[bundle["chain"]]
        state, reason = method(bundle["expected"], bundle["capture"])
    except Unresolved as exc:
        state, reason = "UNRESOLVED", str(exc)
    except (KeyError, IndexError, TypeError, ValueError, RecursionError):
        state, reason = "UNRESOLVED", "missing_or_invalid_field"
    return {"settlement": state, "reason": reason, "delivery": "UNKNOWN",
            "automaticPaymentAllowed": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", help="JSON bundle path or - for stdin")
    args = parser.parse_args()
    try:
        if args.file == "-":
            raw = sys.stdin.buffer.read(LIMIT + 1)
        else:
            with open(args.file, "rb") as source:
                raw = source.read(LIMIT + 1)
        bundle = parse(raw)
        if not isinstance(bundle, dict) or bundle.get("chain") not in ("evm", "solana"):
            raise ValueError("Unsupported bundle")
    except (ValueError, OSError, RecursionError):
        print("Invalid receipt bundle or unreadable input", file=sys.stderr)
        return 2
    report = inspect(bundle)
    print(json.dumps(report, sort_keys=True))
    return 0 if report["settlement"] == "TRANSFER_FINALIZED" else 1


if __name__ == "__main__":
    sys.exit(main())
