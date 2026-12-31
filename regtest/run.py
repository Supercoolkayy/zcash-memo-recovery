"""Mine shielded receipts on an isolated chain, then restore the same account into a new DB."""

import argparse
import hashlib
import json
import subprocess
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from checks import BINARY_HASHES, PAID, amount, memo, require, tidy, validate
from stack import RpcError, Stack, wait_for


def progress(message):
    print(datetime.now(UTC).strftime("%H:%M:%S"), message, flush=True)


def recover(stack, fp):
    rec = {
        "name": "Invite test",
        "seedfp": fp,
        "zip32_account_index": 1,
        "birthday_height": 1,
    }

    def ready():
        try:
            result = stack.wallet("z_recoveraccounts", [rec])
        except RpcError as exc:
            if "'code': -28" in str(exc):
                return None
            raise
        return result["accounts"][0]["account_uuid"]

    return wait_for("account import", ready)


def complete(stack, opid):
    def finished():
        records = stack.wallet("z_getoperationstatus", [opid])
        if not records:
            return None
        op = records[0]
        if op["status"] in ("failed", "cancelled"):
            raise RuntimeError(f"Zallet operation failed: {op.get('error')}")
        return op.get("result") if op["status"] == "success" else None

    return wait_for("transaction proof and broadcast", finished, timeout=720)["txid"]


def verify_builds(binary_dir):
    hashes = {}
    for name, expected in BINARY_HASHES.items():
        with (binary_dir / name).open("rb") as stream:
            hashes[name] = hashlib.file_digest(stream, "sha256").hexdigest()
        require(hashes[name] == expected, f"Expected the documented binary for {name}")
    versions = {
        name: subprocess.check_output(
            [binary_dir / name, "--version"], text=True
        ).strip()
        for name in ("zallet", "zebrad")
    }
    return {"sha256": hashes, "versions": versions}


def create_receivers(stack, account):
    addresses = {}
    for slot in range(1, 129):
        # Use a fresh range clear of any automatically assigned mixed receivers.
        index = 1000 + slot
        result = stack.wallet("z_getaddressforaccount", account, ["orchard"], index)
        require(
            int(result["diversifier_index"]) == index, "Incorrect diversifier index"
        )
        address = result["address"]
        require(
            set(stack.wallet("z_listunifiedreceivers", address)) == {"orchard"},
            "Receiver was not Orchard-only",
        )
        addresses[slot] = address
    require(len(set(addresses.values())) == 128, "Expected 128 distinct receivers")
    return addresses


def fund(stack, miner, miner_account, recipients, pool):
    source = stack.wallet("z_getaddressforaccount", miner_account, ["orchard"], 1000)[
        "address"
    ]
    stack.node("generate", 108)
    stack.synced()
    wait_for(
        "mature mining rewards",
        lambda: any(
            r.get("generated") and r["confirmations"] >= 100
            for r in stack.wallet("z_listunspent", 1)
        ),
    )
    progress("Shielding local mining rewards")
    op = stack.wallet("z_shieldcoinbase", miner, source, None, 3)
    shield_tx = complete(stack, op["opid"])
    stack.node("generate", 1)
    stack.synced()
    wait_for(
        "shielded funding",
        lambda: any(
            r["txid"] == shield_tx and r["pool"] == pool
            for r in stack.wallet("z_listunspent", 1)
        ),
    )
    progress("Building one transaction for 32 distinct recipients")
    outputs = [
        {
            "address": recipients[i],
            "amount": amount(i) / 100_000_000,
            "memo": memo(i).encode().hex(),
        }
        for i in PAID
    ]
    tx = complete(
        stack, stack.wallet("z_sendmany", source, outputs, 1, None, "FullPrivacy")
    )
    stack.node("generate", 1)
    tip = stack.synced()
    block = stack.node("getblock", tip["hash"], 1)
    require(tx in block["tx"], "Missing payment transaction in active tip block")
    return tx, tip


def export_chain(stack, tip, tx, out):
    blocks = [
        stack.node("getblock", stack.node("getblockhash", height), 0)
        for height in range(tip["height"] + 1)
    ]
    with out.open("x") as stream:
        json.dump(
            {
                "blocks": blocks,
                "txid": tx,
                "rawtx": stack.node("getrawtransaction", tx, 0),
            },
            stream,
            indent=2,
        )
        stream.write("\n")


def start_after_import(stack, directory, fp):
    account = recover(stack, fp)
    # This Zallet build reloads the account's scan state on startup.
    stack.stop_wallet()
    stack.start_wallet(directory)
    return account, stack.synced()


def run(stack, chain_path):
    pool = "orchard" if stack.upgrade == "nu6.2" else "ironwood"
    provenance = verify_builds(stack.bin)
    fp = stack.prepare(stack.original)
    miner = stack.cli(
        stack.original, "regtest", "generate-account-and-miner-address"
    ).strip()
    stack.start_node(miner)
    stack.start_wallet(stack.original)
    stack.node("generate", 2)
    stack.synced()
    branch = stack.node("getblockchaininfo")["consensus"]["chaintip"]
    require(branch == stack.branch_ids[-1], "Unexpected consensus rules")
    miner_account = stack.wallet("z_listaccounts")[0]["account_uuid"]
    owner, _ = start_after_import(stack, stack.original, fp)
    addresses = create_receivers(stack, owner)
    progress("Issued 128 distinct Orchard-only addresses")
    tx, before_tip = fund(stack, miner, miner_account, addresses, pool)
    progress("Payment confirmed. Reading original receipts")
    if chain_path is not None:
        export_chain(stack, before_tip, tx, chain_path)
    before = snapshot(stack, addresses, owner)
    require(len(before) == 32, "Original wallet did not establish a complete reference")
    require(stack.synced() == before_tip, "Chain moved while taking reference")
    stack.stop_wallet()

    # Never import the original addresses, transaction list, memo labels, or wallet.db.
    require(not stack.restored.exists(), "Expected an empty restore path")
    require(stack.prepare(stack.restored) == fp, "Fixture seed mismatch")
    stack.start_wallet(stack.restored)
    new_owner, after_tip = start_after_import(stack, stack.restored, fp)
    require(new_owner != owner, "Expected a newly allocated account record")
    require(after_tip == before_tip, "Restored at a different tip")
    progress("Restored wallet fully scanned the original chain")
    after = snapshot(stack, addresses, new_owner)
    require(stack.synced() == after_tip, "Chain moved during comparison")
    return assemble(
        provenance,
        stack.upgrade,
        branch,
        pool,
        tx,
        addresses,
        before_tip,
        before,
        after_tip,
        after,
    )


def snapshot(stack, addresses, account):
    def read():
        rows = [
            r
            for r in stack.wallet("z_listunspent", 1)
            if r.get("account_uuid") == account
        ]
        return rows if len(rows) >= 32 and all("memoStr" in r for r in rows) else None

    try:
        rows = wait_for("receipt enhancement", read, timeout=45)
    except RuntimeError:
        rows = [
            r
            for r in stack.wallet("z_listunspent", 1)
            if r.get("account_uuid") == account
        ]
    return tidy(rows, addresses)


def assemble(
    provenance,
    upgrade,
    branch,
    pool,
    tx,
    addresses,
    before_tip,
    before,
    after_tip,
    after,
):
    return {
        "network": "regtest",
        "upgrade": upgrade,
        "branch": branch,
        "pool": pool,
        "builds": provenance,
        "birthday_height": 1,
        "account_index": 1,
        "txid": tx,
        "issued": [addresses[i] for i in range(1, 129)],
        "before": {"tip": before_tip, "receipts": before},
        "after": {"tip": after_tip, "receipts": after},
    }


def save(result, path):
    try:
        result["summary"] = validate(result)
    except ValueError as exc:
        result["summary"] = {"status": "FAIL", "reason": str(exc)}
        raise
    finally:
        with path.open("x") as stream:
            json.dump(result, stream, indent=2)
            stream.write("\n")
    print(result["summary"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bin-dir", type=Path, required=True)
    parser.add_argument("--upgrade", choices=("nu6.2", "nu7"), required=True)
    parser.add_argument("--result", type=Path, required=True)
    parser.add_argument(
        "--blocks",
        type=Path,
        help="Optional separate public regtest-only block hex file",
    )
    args = parser.parse_args()
    require(not args.result.exists(), "Use a fresh output filename")
    if args.blocks:
        require(
            not args.blocks.exists() and args.blocks.resolve() != args.result.resolve(),
            "Use a separate fresh filename for raw blocks",
        )
    with tempfile.TemporaryDirectory(prefix="invite-regtest-", dir=".") as base:
        stack = Stack(args.bin_dir, Path(base) / "run", args.upgrade)
        try:
            result = run(stack, args.blocks)
            save(result, args.result)
        finally:
            stack.close()


if __name__ == "__main__":
    main()
