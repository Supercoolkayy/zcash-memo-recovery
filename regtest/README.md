# Seed restore with 96 unused addresses

This is a local integration test of the stock Zallet wallet against a disposable Zebra chain. It covers one account's payment history after a long run of unused addresses. It makes no external connections and uses only the public all-zero 256-bit BIP-39 English fixture with an empty passphrase. Never use these test inputs for real money.

## What the test measures

1. Allocate 128 distinct Orchard-only unified addresses on account 1. Address numbers 1 to 128 describe creation order. The fixture uses diversifier indices 1001 to 1128 to avoid the wallet's automatically created mixed addresses. The unused interval is positions 32 through 127.
2. Shield local mining rewards in account 0 and send one transaction to positions 1 through 31 and 128. Each recipient gets 1,000,000 zatoshis plus its position and a distinct text memo such as `invite-128`. The 32 payments total 32,000,624 zatoshis. Mining account change is excluded.
3. Mine the transaction, synchronize the wallet and record each confirmed incoming output. Start a separate, empty wallet database with a fresh encryption identity. Import the same test seed, recover account 1 from height 1, restart the wallet and wait for full synchronization. Do not import any previously generated addresses or receipts.
4. Compare wallet views at the same tip hash and height. Require a one-to-one match on transaction ID, shielded pool and action index. Check each amount as integer zatoshis, each address against the issued list, and all 512 memo bytes including padding. The output stores the decoded fixture memo for readability. The checker reads the issued list separately from the restore.

The same Orchard-only receiver type is exercised on two isolated chains. With NU6.2 active the wallet sends to Orchard. With NU7 active, this build sends to Ironwood. Receipt discovery is measured through `z_listunspent` with one confirmation. No recipient spends any test note. This setup does not test spent notes, chat history, invite timers, iOS behavior or any proposed future encryption scheme.

## Check the captures offline

From this directory, with Python 3.11 or newer, run

```sh
python3 checks.py
python3 -m unittest -v test_checks
```

The checks read the two JSON files under `evidence/`. They validate the contents and the before/after comparison. The negative controls modify copies in memory to verify that missing, duplicated, changed and incorrectly attributed outputs are rejected. This check does not execute a wallet restore.

## Reproduce with new blocks

On Linux amd64, use Python 3.11+, `pexpect==4.9.0` and the binaries below in the same directory. Both workflow archives may require a GitHub login or expire. The exact SHA-256 hashes are in each capture and in `checks.py`. The runner checks them before launching anything. No binaries, wallet databases or process logs are bundled here.

* [Zallet v0.1.0-beta.4](https://github.com/zcash/zallet/releases/tag/v0.1.0-beta.4) provides [zallet and zallet-zebra](https://github.com/zcash/zallet/actions/runs/41316645933/artifacts/13088103174).
* [Zebra 7.1.0 at 58c61ad](https://github.com/ZcashFoundation/zebra/tree/58c61ad3d97d9a3f31a6201a848ec58e3e9cf1d9) provides [zebrad with the indexer feature](https://github.com/zcash/integration-tests/actions/runs/44870464980/artifacts/14694132798).

```sh
python3 run.py --bin-dir /absolute/path/to/bin --upgrade nu6.2 --result orchard.json
python3 run.py --bin-dir /absolute/path/to/bin --upgrade nu7 --result ironwood.json
python3 checks.py orchard.json ironwood.json
```

Supply an unused filename with `--blocks` to keep the public fixture's raw block hex, payment transaction ID and transaction hex in a separate JSON file. The fixture configures each upgrade through the selected branch at block 1. Each replay creates new transaction and block hashes, and the action order may change. The wallet reads from loopback only. Allow several minutes per run. The temporary wallet and node data are removed on exit.
