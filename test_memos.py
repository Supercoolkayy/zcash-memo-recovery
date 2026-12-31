"""Check zero-value memo discovery on two local chain captures. No real wallet inputs."""

import argparse
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path

from memo_data import payload, value

import exercise as e

ROOT = Path(__file__).resolve().parent
POOLS = {"orchard": ("5437f330", 2), "ironwood": ("77190ad9", 3)}
FIRST = list(range(1, 32))
TOTAL = sum(map(value, FIRST))


def run_case(folder, pool):
    blocks = e.chain("timed", folder)
    # The reference reissues the addresses. The three other processes do not.
    # Each process receives a mode, a network and only an ordered stream of blocks.
    return {
        "reference": e.invoke("message-issued", pool, data=blocks),
        "restored": e.invoke("message", pool, data=blocks),
        "through_114": e.invoke("message", pool, data=blocks[:-1]),
        "other_seed": e.invoke("message-other", pool, data=blocks),
    }


def check_sender(sender, pool):
    branch, _ = POOLS[pool]
    e.require(
        (sender["account"], sender["birthday"], sender["branch"], sender["pool"])
        == (1, 1, branch, pool),
        "Wrong network or account",
    )
    addrs = sender["addresses"]
    txs = sender["transfers"]
    e.require(
        [x["slot"] for x in addrs] == list(range(1, 129))
        and len({x["address"] for x in addrs}) == 128,
        "Issuance mismatch",
    )
    e.require(
        [x["index"] for x in addrs]
        == [e.START + i + (e.AGE if i == 127 else 0) for i in range(128)],
        "Issuance clock mismatch",
    )
    e.require(
        [x["slots"] for x in txs] == [FIRST, [128]]
        and len({x["txid"] for x in txs}) == 2
        and [x["tip"]["height"] for x in txs] == [113, 115],
        "Unexpected transaction schedule",
    )
    e.require(
        sender["zats_128"] == 0
        and bytes.fromhex(sender["memo_128_hex"]) == payload(128),
        "Sender memo differs",
    )
    e.require(
        len(payload(128)) == 512 and payload(128)[0] == 255 and payload(128)[-1] != 0,
        "Not the 512-byte binary fixture",
    )


def check_one(v, sender, mode):
    pool = sender["pool"]
    _, version = POOLS[pool]
    issued = sender["addresses"]
    batches = sender["transfers"]
    count = 0 if mode == "other_seed" else 1 if mode == "through_114" else 2
    slots = [s for t in batches[:count] for s in t["slots"]]
    expected = [t["txid"] for t in batches[:count]]
    e.require(
        v["height"] == (114 if mode == "through_114" else 115), "Wrong tip height"
    )
    if mode != "through_114":
        e.require(v["tip"] == batches[-1]["tip"]["hash"], "Tip changed")
    compact, full = v["compact"], v["enhanced"]
    for snap in (compact, full):
        e.require(
            snap["listed_before_scan"] == (129 if mode == "reference" else 1),
            "Initial address state changed",
        )
        e.require(
            snap["balance_zats"] == sum(value(i) for i in slots), "Incorrect balance"
        )
        e.require(
            all(n["pool"] == pool and n["version"] == version for n in snap["notes"]),
            "Wrong pool or note version",
        )
        e.require(
            sorted(n["index"] for n in snap["notes"])
            == [issued[i - 1]["index"] for i in slots],
            "Unexpected receipt set",
        )
    e.compare(compact["notes"], full["notes"], "compact and full transaction discovery")
    e.require(
        all(n["memo_hex"] is None for n in compact["notes"]), "Memo in compact scan"
    )
    e.require(
        full["requested"] == sorted(expected) and full["delivered"] == expected,
        "Wallet did not request or receive the expected transactions",
    )
    by_index = {a["index"]: a for a in issued}
    for n in full["notes"]:
        addr = by_index[n["index"]]
        pos = addr["slot"]
        batch = batches[int(pos == 128)]
        e.require(
            (n["txid"], n["height"], n["diversifier"], n["zats"])
            == (batch["txid"], batch["tip"]["height"], addr["diversifier"], value(pos)),
            f"Wrong receiver or transaction at position {pos}",
        )
        # SQLite may store text without right padding. Compare the public API byte-for-byte.
        raw = bytes.fromhex(n["memo_hex"])
        expected_bytes = payload(pos).ljust(512, b"\x00")
        e.require(
            raw.ljust(512, b"\x00") == expected_bytes
            and (pos != 128 or len(raw) == 512),
            f"Stored memo differs at position {pos}",
        )
        e.require(
            n["wallet_memo_hex"] == expected_bytes.hex(),
            f"get_memo mismatch at position {pos}",
        )


def inspect(folder, pool, record):
    s = e.read(folder / "timed-sender.json")
    check_sender(s, pool)
    for key in ("reference", "restored", "through_114", "other_seed"):
        check_one(record[key], s, key)
    full = record["restored"]["enhanced"]
    early = record["through_114"]["enhanced"]
    ref = record["reference"]["enhanced"]
    e.require(full["notes"] == ref["notes"], "Restore differs from reference")
    e.require(
        early["notes"] == [n for n in full["notes"] if n["height"] == 113],
        "Early receipts changed",
    )
    last = next(n for n in full["notes"] if n["index"] == s["addresses"][-1]["index"])
    e.require(
        early["balance_zats"] == full["balance_zats"] == TOTAL == 31_000_496,
        "Balance changed",
    )
    return {
        "pool": pool,
        "issued": 128,
        "unused": 96,
        "paid": 31,
        "late_position": 128,
        "late_zats": last["zats"],
        "receipts_without_late_block": len(early["notes"]),
        "receipts_after_restore": len(full["notes"]),
        "before_zats": early["balance_zats"],
        "after_zats": full["balance_zats"],
        "memo_bytes_matched": len(bytes.fromhex(last["wallet_memo_hex"])),
        "compact_found": len(record["restored"]["compact"]["notes"]),
        "requested": full["requested"],
        "other_seed_receipts": len(record["other_seed"]["compact"]["notes"]),
        "memo_sha256": hashlib.sha256(
            bytes.fromhex(last["wallet_memo_hex"])
        ).hexdigest(),
        "late_txid": last["txid"],
        "action": last["action"],
        "status": "PASS",
    }


def negative_controls(record, sender):
    snapshot = record["restored"]
    for failure in (
        "omit_late",
        "change_memo",
        "duplicate",
        "no_request",
        "wrong_receiver",
        "truncate",
    ):
        v = deepcopy(snapshot)
        full = v["enhanced"]
        notes = full["notes"]
        late = next(n for n in notes if n["height"] == 115)
        if failure == "omit_late":
            notes.remove(late)
            v["compact"]["notes"] = [
                n for n in v["compact"]["notes"] if n["height"] != 115
            ]
        elif failure == "duplicate":
            notes.append(late.copy())
        elif failure == "change_memo":
            late["wallet_memo_hex"] = late["wallet_memo_hex"][:-2] + "00"
        elif failure == "no_request":
            full["requested"].remove(late["txid"])
        elif failure == "truncate":
            late["memo_hex"] = late["memo_hex"][:128]
        elif failure == "wrong_receiver":
            late["index"] = sender["addresses"][126]["index"]
        e.require(
            full["balance_zats"] == TOTAL, "Control should keep the correct total"
        )
        try:
            check_one(v, sender, "restored")
        except ValueError:
            continue
        raise ValueError(f"Checker accepted altered record: {failure}")


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    modes = cli.add_mutually_exclusive_group()
    modes.add_argument(
        "--replay", action="store_true", help="Run the wallet on both bundled captures"
    )
    modes.add_argument(
        "--fresh",
        type=Path,
        help="Run the wallet on one capture made by temporal/mine_memo.py",
    )
    args = cli.parse_args()
    for line in (ROOT / "INPUTS.sha256").read_text().splitlines():
        digest, name = line.split("  ", 1)
        e.require(
            hashlib.sha256((ROOT / name).read_bytes()).hexdigest() == digest,
            f"Check inputs: {name}",
        )
    if args.replay or args.fresh:
        e.build()
    if args.fresh:
        pool = e.read(args.fresh / "timed-sender.json")["pool"]
        e.require(pool in POOLS, "Unknown network")
        raw = run_case(args.fresh, pool)
        print(json.dumps(inspect(args.fresh, pool, raw), indent=2))
        return
    if args.replay:
        (ROOT / "rerun").mkdir(exist_ok=True)

    def check(pool):
        folder = ROOT / "fixtures" / pool
        filename = pool + "-memo.json"
        saved = ROOT / "evidence" / filename
        if args.replay:
            record = run_case(folder, pool)
            e.dump(ROOT / "rerun" / filename, record)
        else:
            record = e.read(saved)
        summary = inspect(folder, pool, record)
        negative_controls(record, e.read(folder / "timed-sender.json"))
        if args.replay:
            e.require(record == e.read(saved), "Wallet replay differs from capture")
        print(
            f"{pool}: PASS. 31 payments, 1 zero-value memo, all 512 bytes match. Six altered copies rejected.",
            flush=True,
        )
        return summary

    with ThreadPoolExecutor(max_workers=2) as workers:
        results = list(workers.map(check, POOLS))
    report = {"sdk_commit": e.PIN, "cases": results}
    if args.replay:
        e.dump(ROOT / "rerun" / "memo-summary.json", report)
    e.require(
        report == e.read(ROOT / "evidence" / "memo-summary.json"), "Summary mismatch"
    )
    print("Ran fresh wallets." if args.replay else "Checked saved results only.")


if __name__ == "__main__":
    main()
