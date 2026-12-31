"""A batch of payments followed by a zero-value binary memo to addresses issued by the pinned Rust SDK.
Synthetic, loopback regtest only. Do not supply a wallet or real seed.
"""

import argparse
import gzip
import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "regtest"))
from run import complete, progress, require, verify_builds

sys.path.insert(0, str(ROOT))
from memo_data import payload as memo_bytes
from memo_data import value
from stack import Stack, wait_for


def mine(stack, issuer, output):
    versions = verify_builds(stack.bin)
    pool = "ironwood" if stack.upgrade == "nu7" else "orchard"
    stack.prepare(stack.original)
    miner = stack.cli(
        stack.original, "regtest", "generate-account-and-miner-address"
    ).strip()
    stack.start_node(miner)
    stack.start_wallet(stack.original)
    stack.node("generate", 2)
    stack.synced()
    branch = stack.node("getblockchaininfo")["consensus"]["chaintip"]
    require(branch == stack.branch_ids[-1], "Unrecognized network")
    source_id = stack.wallet("z_listaccounts")[0]["account_uuid"]
    source = stack.wallet("z_getaddressforaccount", source_id, ["orchard"], 1000)[
        "address"
    ]
    stack.node("generate", 108)
    stack.synced()
    wait_for(
        "mature blocks",
        lambda: any(
            r.get("generated") and r["confirmations"] >= 100
            for r in stack.wallet("z_listunspent", 1)
        ),
    )
    progress("Shielding separately for the first and last transfers")
    for i in range(2):
        tx = complete(
            stack, stack.wallet("z_shieldcoinbase", miner, source, None, 3)["opid"]
        )
        stack.node("generate", 1)
        stack.synced()
        wait_for(
            "funding",
            lambda tx=tx: any(
                r["txid"] == tx and r["pool"] == pool
                for r in stack.wallet("z_listunspent", 1)
            ),
        )
    batches = []

    def send(slots):
        outputs = [
            {
                "address": r["address"],
                "amount": value(r["slot"]) / 100_000_000,
                "memo": memo_bytes(r["slot"]).hex(),
            }
            for r in slots
        ]
        progress(
            f"Sending to {len(slots)} address(es), ending at slot {slots[-1]['slot']}"
        )
        tx = complete(
            stack, stack.wallet("z_sendmany", source, outputs, 1, None, "FullPrivacy")
        )
        stack.node("generate", 1)
        tip = stack.synced()
        require(
            tx in stack.node("getblock", tip["hash"], 1)["tx"], "Transaction not mined"
        )
        progress(f"Confirmed at height {tip['height']}")
        batches.append({"txid": tx, "tip": tip, "slots": [r["slot"] for r in slots]})

    with subprocess.Popen(
        [issuer, "issue"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
    ) as child:
        first = json.loads(child.stdout.readline())
        require(
            [r["slot"] for r in first] == list(range(1, 32)), "Expected 31 receivers"
        )
        send(first)
        child.stdin.write("confirmed\n")
        child.stdin.flush()
        rest = json.loads(child.stdout.readline())
        require(child.wait(timeout=45) == 0, "Issuer failed")
    require([r["slot"] for r in rest] == list(range(32, 129)), "Wrong late batch")
    require(len({r["address"] for r in first + rest}) == 128, "Duplicate address")
    require(rest[-1]["index"] - rest[-2]["index"] > 604800, "Missing expiry interval")
    stack.node("generate", 1)
    stack.synced()
    send(rest[-1:])
    blocks = [
        stack.node("getblock", stack.node("getblockhash", h), 0)
        for h in range(batches[-1]["tip"]["height"] + 1)
    ]
    payload = json.dumps(blocks, separators=(",", ":")).encode()
    (output / "timed.json.gz").write_bytes(gzip.compress(payload, mtime=0))
    manifest = {
        "branch": branch,
        "pool": pool,
        "memo_128_hex": memo_bytes(128).hex(),
        "zats_128": value(128),
        "versions": versions,
        "account": 1,
        "birthday": 1,
        "addresses": first + rest,
        "transfers": batches,
    }
    (output / "timed-sender.json").write_text(json.dumps(manifest, indent=2) + "\n")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--bin-dir", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--pool", choices=["orchard", "ironwood"], required=True)
    args = p.parse_args()
    args.out.mkdir(parents=True, exist_ok=False)
    issuer = ROOT / "recovery/target/debug/zignal-receipt-restore"
    with tempfile.TemporaryDirectory(dir=ROOT, prefix="local-temporal-") as tmp:
        stack = Stack(
            args.bin_dir,
            Path(tmp) / "regtest",
            "nu7" if args.pool == "ironwood" else "nu6.2",
        )
        try:
            mine(stack, issuer, args.out)
        finally:
            stack.close()
