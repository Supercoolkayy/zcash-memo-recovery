"""Fixed-fixture Zcash recovery exercise. Takes no wallet, address or key inputs."""

import argparse
import gzip
import hashlib
import json
import os
import subprocess
import sys
import tarfile
import tempfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "regtest"))
from checks import PAID, amount, memo, require, validate

PIN = "43fdac0a65a3fb913d5e66e3c54caea046b7824e"
ARCHIVE_SHA = "e8a6536249757fa63225791ea1c626d76ec2d40b980267403cac2a6a244a1f84"
EXE = (
    ROOT
    / "recovery/target/debug"
    / ("zignal-receipt-restore.exe" if os.name == "nt" else "zignal-receipt-restore")
)
POOLS = {"orchard": "nu6.2", "ironwood": "nu7"}
# Prefix length, final paid address, three equal notes on that final address.
CASES = {
    "exact": (31, 128, False),
    "dense": (31, 32, False),
    "last_only": (0, 128, False),
    "repeated": (31, 128, True),
    "long": (31, 1024, False),
}
FIELDS = ("txid", "pool", "action", "zats", "height", "version", "diversifier", "index")
START = 1790000000 + 2817325936
AGE = 7 * 86400 + 1


def dump(path, obj):
    path.write_text(json.dumps(obj, sort_keys=True, indent=2) + "\n", encoding="utf-8")


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def build():
    src = ROOT / "source"
    if not src.exists():
        archive = ROOT / "vendor" / "librustzcash.tar.gz"
        require(
            hashlib.sha256(archive.read_bytes()).hexdigest() == ARCHIVE_SHA,
            "SDK source hash mismatch",
        )
        with tempfile.TemporaryDirectory(dir=ROOT) as d:
            with tarfile.open(archive) as tar:
                tar.extractall(d, filter="data")
            (Path(d) / ("librustzcash-" + PIN)).rename(src)
    subprocess.run(
        ["cargo", "build", "--locked", "-j", "4"], cwd=ROOT / "recovery", check=True
    )


def invoke(*args, data=None):
    message = None if data is None else json.dumps(data).encode()
    result = subprocess.run(
        [EXE, *map(str, args)],
        input=message,
        capture_output=True,
        cwd=ROOT,
        check=False,
    )
    if result.returncode:
        raise RuntimeError(f"{args} failed:\n{result.stderr.decode(errors='replace')}")
    return json.loads(result.stdout)


def ordered(rows):
    return Counter(tuple(row[k] for k in FIELDS) for row in rows)


def compare(notes, expected, label):
    # Counters preserve multiplicity. Equal totals alone are insufficient.
    observed, reference = ordered(notes), ordered(expected)
    require(
        observed == reference,
        f"{label}: {sum((reference - observed).values())} missing, "
        f"{sum((observed - reference).values())} extra or changed",
    )
    require(
        len({(n["txid"], n["pool"], n["action"]) for n in notes}) == len(notes),
        f"{label}: duplicate output key",
    )


def blank(s):
    require(
        s["notes"] == [] and s["balance_zats"] == 0, "Other fixture seed saw a payment"
    )


def simulated(pool, name, record=None):
    first, last, repeated = CASES[name]
    if record is None:
        record = invoke("make", pool, first, last, "repeat" if repeated else "single")
        record["after"] = invoke("restore", data=record["blocks"])
        if name == "exact":
            record["wrong_seed"] = invoke("other-seed", data=record["blocks"])
            record["no_final_block"] = invoke("restore", data=record["blocks"][:-1])
    issued = record["issued"]
    require(len(issued) == len({x[1] for x in issued}) == last, "Nonunique issuance")
    require(
        [r[0] for r in issued]
        == [START + i + (AGE if i == last - 1 else 0) for i in range(last)],
        "Unexpected SDK issuance schedule",
    )
    expected = record["sender"]
    positions = [*range(1, first + 1)] + [last] * (3 if repeated else 1)
    require(
        [n["position"] for n in expected] == positions, "Incorrect payment schedule"
    )
    for n in expected:
        p = n["position"]
        require(
            issued[p - 1] == [n["index"], n["diversifier"]]
            and n["zats"] == 100000 + p
            and n["pool"] == pool
            and n["height"] == (3 if p == last else 1),
            "Incorrect generated payment",
        )
    total = sum(100000 + i for i in positions)
    for phase in ("before", "after"):
        result = record[phase]
        compare(result["notes"], expected, phase)
        require(result["balance_zats"] == total, f"{phase}: wrong wallet summary")
    require(
        record["before"]["listed_before_scan"] == last + 1
        and record["after"]["listed_before_scan"] == 1,
        "Wallet was not freshly initialized",
    )
    require(
        record["before"]["high_external_indices"] == [a[0] for a in issued],
        "Incomplete issuance",
    )
    # This comparison records address metadata separately from the payment check.
    present = set(record["after"]["high_external_indices"])
    require(
        present == {issued[i - 1][0] for i in positions},
        "Observed different address inventory",
    )
    if name == "exact":
        blank(record["wrong_seed"])
        early = record["no_final_block"]
        compare(early["notes"], expected[:-1], "prefix control")
        require(early["balance_zats"] == total - 100128, "Incorrect prefix balance")
        expect_rejection(early["notes"], expected)
        swapped = deepcopy(record["after"]["notes"])
        swapped[0]["zats"], swapped[1]["zats"] = swapped[1]["zats"], swapped[0]["zats"]
        expect_rejection(swapped, expected)
        expect_rejection(
            record["after"]["notes"] + [record["after"]["notes"][0]], expected
        )
    return record, {
        "case": name,
        "pool": pool,
        "issued": last,
        "unused": last - first - 1,
        "receipts": len(positions),
        "total_zats": total,
        "paid_indices_after_restore": len(present),
        "status": "PASS",
    }


def expect_rejection(observed, expected):
    try:
        compare(observed, expected, "expected mismatch")
    except ValueError:
        return
    raise ValueError("An incorrect set of payments was accepted")


def chain(name, input_dir=ROOT / "fixtures"):
    return json.loads(gzip.decompress((input_dir / (name + ".json.gz")).read_bytes()))


def check_enhancement(v, pool):
    a, b = v["compact"], v["enhanced"]
    compare(a["notes"], b["notes"], "compact and full data")
    require(
        a["balance_zats"] == b["balance_zats"] == sum(map(amount, PAID)),
        "Wrong wallet totals",
    )
    require(
        all(n["memo_hex"] is None for n in a["notes"]),
        "Unexpected memo before enhancement",
    )
    require(
        all(
            n["pool"] == pool and n["version"] == (2 if pool == "orchard" else 3)
            for n in b["notes"]
        ),
        "Wrong pool or note version",
    )
    require(len(a["notes"]) == len(b["notes"]) == 32, "Expected 32 receipts")


def batched(pool, record=None):
    original = read(ROOT / "regtest" / "evidence" / (POOLS[pool] + ".json"))
    require(validate(original) == original["summary"], "Zallet evidence mismatch")
    blocks = chain(pool)
    if record is None:
        record = {
            "sdk": invoke("mined", pool, data=blocks),
            "other_seed": invoke("mined-other", pool, data=blocks),
        }
    v = record["sdk"]
    check_enhancement(v, pool)
    for phase in ("compact", "enhanced"):
        blank(record["other_seed"][phase])
        require(v[phase]["listed_before_scan"] == 1, "Not a clean wallet")
    require(
        {"height": v["height"], "hash": v["tip"]} == original["before"]["tip"]
        and len(blocks) == 1 + v["height"],
        "Chain tip mismatch",
    )
    ledger = {(r["txid"], r["outindex"]): r for r in original["before"]["receipts"]}
    for n in v["enhanced"]["notes"]:
        row = ledger[(n["txid"], n["action"])]
        require(
            n["index"] == row["index"]
            and n["zats"] == row["valueZat"]
            and n["height"] == v["height"]
            and bytes.fromhex(n["memo_hex"]).rstrip(b"\0") == row["memo"].encode(),
            "Mined receipt mismatch",
        )
    return record, {
        "case": "mined_batch",
        "pool": pool,
        "issued": 128,
        "unused": 96,
        "receipts": 32,
        "total_zats": v["enhanced"]["balance_zats"],
        "tip_height": v["height"],
        "status": "PASS",
    }


def timed(record=None, *, input_dir=ROOT / "fixtures"):
    sender = read(input_dir / "timed-sender.json")
    require(
        sender["account"] == 1
        and sender["birthday"] == 1
        and sender["branch"] == "77190ad9",
        "Unexpected timed test network or account",
    )
    issued = sender["addresses"]
    batches = sender["transfers"]
    require(
        len(issued) == len({a["address"] for a in issued}) == 128
        and [r["slot"] for r in issued] == list(range(1, 129)),
        "Expected 128 distinct addresses",
    )
    require(
        [r["index"] for r in issued]
        == [START + i + (AGE if i == 127 else 0) for i in range(128)],
        "Wrong issuance clock",
    )
    require(
        [b["slots"] for b in batches] == [PAID[:-1], [128]]
        and batches[0]["tip"]["height"] + 1 < batches[1]["tip"]["height"]
        and batches[0]["txid"] != batches[1]["txid"],
        "Expected separated payments",
    )
    blocks = chain("timed", input_dir)
    if record is None:
        record = {
            "before": invoke("issued-mined", "ironwood", data=blocks),
            "after": invoke("mined", "ironwood", data=blocks),
            "no_final_block": invoke("mined", "ironwood", data=blocks[:-1]),
            "wrong_seed": invoke("mined-other", "ironwood", data=blocks),
        }
    for side in ("before", "after"):
        v = record[side]
        check_enhancement(v, "ironwood")
        require(
            v["height"] == len(blocks) - 1
            and {"hash": v["tip"], "height": v["height"]} == batches[1]["tip"],
            "Tip mismatch",
        )
        n0 = 129 if side == "before" else 1
        require(
            v["compact"]["listed_before_scan"] == n0, "Unexpected initial address count"
        )
        indices = range(1, 129) if side == "before" else PAID
        require(
            v["enhanced"]["high_external_indices"]
            == [issued[i - 1]["index"] for i in indices],
            "Different address inventory",
        )
        by_di = {r["index"]: r for r in issued}
        notes = v["enhanced"]["notes"]
        require(
            sorted(by_di[n["index"]]["slot"] for n in notes) == PAID,
            "Incorrect paid slots",
        )
        for n in notes:
            recipient = by_di[n["index"]]
            i = recipient["slot"]
            batch = batches[int(i == 128)]
            require(
                n["diversifier"] == recipient["diversifier"]
                and n["zats"] == amount(i)
                and n["txid"] == batch["txid"]
                and n["height"] == batch["tip"]["height"]
                and bytes.fromhex(n["memo_hex"]).rstrip(b"\0") == memo(i).encode(),
                f"Mismatched sender record for {i}",
            )
    full = record["after"]["enhanced"]["notes"]
    compare(full, record["before"]["enhanced"]["notes"], "two transactions")
    for phase in ("compact", "enhanced"):
        blank(record["wrong_seed"][phase])
        cut = record["no_final_block"][phase]
        compare(
            cut["notes"],
            [n for n in full if n["txid"] == batches[0]["txid"]],
            "withheld last block",
        )
        require(
            cut["balance_zats"] == sum(map(amount, PAID[:-1])),
            "Unexpected partial balance",
        )
        expect_rejection(cut["notes"], full)
    tail = next(n for n in full if n["index"] == issued[-1]["index"])
    return record, {
        "case": "mined_separate",
        "pool": "ironwood",
        "issued": 128,
        "unused": 96,
        "receipts": 32,
        "total_zats": sum(map(amount, PAID)),
        "heights": [b["tip"]["height"] for b in batches],
        "late_payment": tail,
        "without_last_block": len(record["no_final_block"]["compact"]["notes"]),
        "status": "PASS",
    }


def run(args):
    for line in (ROOT / "INPUTS.sha256").read_text(encoding="utf-8").splitlines():
        digest, name = line.split("  ", 1)
        require(
            hashlib.sha256((ROOT / name).read_bytes()).hexdigest() == digest,
            f"Input differs: {name}",
        )
    if args.replay:
        build()
    out = ROOT / ("rerun" if args.replay else "evidence")
    out.mkdir(exist_ok=True)
    jobs = [
        (pool + "-" + name, simulated, (pool, name)) for name in CASES for pool in POOLS
    ]
    jobs += [(pool + "-batch", batched, (pool,)) for pool in POOLS]
    jobs += [("ironwood-separate", timed, ())]

    def process(job):
        name, fn, params = job
        path = out / (name + ".json")
        record, summary = fn(*params, record=None if args.replay else read(path))
        if args.replay:
            dump(path, record)
            baseline = ROOT / "evidence" / path.name
            require(read(baseline) == record, f"{name}: capture differs")
        print(
            f"{name:23} PASS  {summary['receipts']:2} receipts  {summary['total_zats']:>10} zats",
            flush=True,
        )
        return summary

    with ThreadPoolExecutor(max_workers=2) as threads:
        rows = list(threads.map(process, jobs))
    result = {"status": "PASS", "sdk_commit": PIN, "runs": rows}
    if args.replay:
        dump(out / "summary.json", result)
    require(read(ROOT / "evidence/summary.json") == result, "Summary mismatch")
    print(
        f"{len(rows)} cases passed. "
        + ("Ran the wallet backend." if args.replay else "Checked saved records only.")
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--replay",
        action="store_true",
        help="Compile Rust, run fresh wallets and compare them with the captures",
    )
    run(parser.parse_args())
