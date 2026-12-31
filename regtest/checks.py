"""Checks for the fixed 31 + 96 + 1 regtest fixture. Uses no network or wallet."""

import json
import sys
from pathlib import Path

PAID = [*range(1, 32), 128]
BINARY_HASHES = {
    "zallet": "6d1ce05f593ad624b1550fe14c2391a7f5d12732ffc0054566535d1ab5acc1bd",
    "zallet-zebra": "cda324ed45b13d0b8c2389e875741c85498f62adb0adfe7ff35a3ebdef8efe1d",
    "zebrad": "384f72dc7748bf10dd6514497c44c5c6afdd6247d421e181d022e41f6243a7cc",
}


def memo(i):
    return f"invite-{i:03}"


def amount(i):
    return 1_000_000 + i


def require(ok, message):
    if not ok:
        raise ValueError(message)


def tidy(rows, addresses):
    """Preserve every receipt identity, then look up issued slots for reporting only."""
    by_address = {address: slot for slot, address in addresses.items()}
    clean = []
    for row in rows:
        require(
            row["is_watch_only"] is False and row["confirmations"] >= 1,
            "Unconfirmed or watch-only receipt",
        )
        require(
            row["walletInternal"] is False, "Unexpected change on the recipient account"
        )
        label = row.get("memoStr", "")
        data = bytes.fromhex(row.get("memo", ""))
        require(
            len(data) == 512 and data == label.encode().ljust(512, b"\x00"),
            "Memo bytes differ from the 512-byte padded text",
        )
        slot = by_address.get(row.get("address"))
        clean.append(
            {
                "slot": slot,
                "index": 1000 + slot if slot is not None else None,
                "txid": row["txid"],
                "pool": row["pool"],
                "outindex": row["outindex"],
                "address": row.get("address"),
                "valueZat": row["valueZat"],
                "memo": label,
            }
        )
    return sorted(clean, key=lambda row: (row["slot"] or 0, row["outindex"]))


def validate(result):
    require(result["network"] == "regtest", "Regtest only")
    require(result["builds"]["sha256"] == BINARY_HASHES, "Unknown build")
    require(
        result["birthday_height"] == 1 and result["account_index"] == 1, "Wrong account"
    )
    require(
        (result["upgrade"], result["branch"], result["pool"])
        in (("nu6.2", "5437f330", "orchard"), ("nu7", "77190ad9", "ironwood")),
        "Inconsistent protocol schedule",
    )
    addresses = result["issued"]
    require(
        len(addresses) == len(set(addresses)) == 128, "Expected 128 distinct addresses"
    )
    require(
        all(a.startswith("uregtest1") for a in addresses), "Unexpected address type"
    )
    require(result["before"]["tip"] == result["after"]["tip"], "Tips disagree")
    require(result["before"]["tip"]["height"] == 112, "Unexpected block height")
    require(len(bytes.fromhex(result["before"]["tip"]["hash"])) == 32, "Bad tip hash")
    require(len(bytes.fromhex(result["txid"])) == 32, "Bad transaction ID")

    def check_rows(side):
        rows = result[side]["receipts"]
        require(len(rows) == 32, f"{side} expected 32 receipts, got {len(rows)}")
        require(
            len({r["outindex"] for r in rows}) == len(rows), f"{side} duplicated output"
        )
        require(
            sorted(r["slot"] or 0 for r in rows) == PAID, f"{side} incorrect slot set"
        )
        for row in rows:
            i = row["slot"]
            require(
                row["outindex"] >= 0 and isinstance(row["outindex"], int),
                f"{side} invalid action index",
            )
            require(
                row["pool"] == result["pool"] and row["txid"] == result["txid"],
                f"{side} wrong pool or transaction",
            )
            require(
                row["index"] == 1000 + i and row["address"] == addresses[i - 1],
                f"{side} wrong address at {i}",
            )
            require(
                row["valueZat"] == amount(i) and row["memo"] == memo(i),
                f"{side} wrong value or memo at {i}",
            )
        return {r["outindex"]: r for r in rows}

    before = check_rows("before")
    after = check_rows("after")
    require(before == after, "Output identity or content changed after restore")
    return {
        "matched": len(after),
        "total_zats": sum(r["valueZat"] for r in after.values()),
        "unused_between_paid": 96,
        "last_slot": 128,
        "status": "PASS",
    }


if __name__ == "__main__":
    for path in (
        map(Path, sys.argv[1:])
        if sys.argv[1:]
        else sorted((Path(__file__).parent / "evidence").glob("*.json"))
    ):
        result = json.loads(path.read_text())
        summary = validate(result)
        require(summary == result.get("summary"), "Stored summary mismatch")
        print(path.name, summary)
