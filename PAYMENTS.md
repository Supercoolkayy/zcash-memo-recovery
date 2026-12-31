# Zcash receipt recovery after 96 unused addresses

Local regtest • 31 December 2026

**The restored wallet found 32 of 32 incoming payments.** The first 31 addresses were paid, positions 32 through 127 went unused and address 128 received the last payment. No receipt was missing, duplicated or attributed to the wrong address. All values refer to disposable local test funds. The scenario comes from [our 128 address example](https://github.com/zcash/pqzcash/issues/32#issuecomment-8043129889) and [Zkignal’s account of unused invites](https://github.com/zcash/pqzcash/issues/32#issuecomment-8257124185). The gap length is a test choice. Zignal did not report user statistics.

Open `Zcash-Receipt-Recovery.html` locally and expand the table to inspect every payment. The JSON results and source code are independent of the HTML.

## Run the test

Use the extracted project directory. No input from a real wallet is needed or accepted. The test uses a public BIP39 test vector with 256 zero entropy bits and an empty passphrase. Never fund it.

### Check the saved results offline

With Python 3.12 or newer, run these commands from this directory.

```sh
python3 exercise.py
python3 -m unittest discover -s regtest -v
```

The first command checks the inputs against `INPUTS.sha256`, validates all 13 saved cases and compares the summary. The second runs four tests of the Zallet receipt comparison, including eight deliberate changes per pool. Both use only the Python standard library. These checks read the saved evidence without executing the wallet.

### Repeat the wallet restore

The verified environment was Debian Linux x86_64, Python 3.12.16 and Rust 1.101.0. On Windows, use Linux under WSL. Install Rust with Cargo, a C compiler, make and pkg-config. Allow a few GB for dependencies and compilation. Leave Cargo’s target directory at its default.

```sh
python3 exercise.py --replay
```

The first run extracts the bundled wallet source to `source/` and builds with `cargo build --locked`. Cargo needs access to crates.io unless the crates are already cached. No running node, iPhone, Zallet installation, Xcode or remote wallet service is needed. With dependencies cached, run offline with the following command.

```sh
CARGO_NET_OFFLINE=true python3 exercise.py --replay
```

Each restore runs in a fresh process and starts with an empty SQLite database. The runner replays the three local block captures and regenerates the ten synthetic cases. It writes `rerun/`, compares each JSON record against `evidence/` and exits with an error on any discrepancy. The expected last line is `13 cases passed. Ran the wallet backend.` The supplied records were reproduced by a clean build with cached dependencies and a new target directory.

## How the separate payment was tested

1. Zallet funded a disposable Zebra regtest chain. The pinned Rust wallet issued 31 distinct Orchard only unified addresses for account 1. A transaction paying each of them was mined at height 113.
2. After confirmation, the issuer created addresses 32 through 127 without paying them. The test advanced the address issuer’s clock by an extra seven days and one second before requesting address 128. The issuer used the wallet’s address allocation API. Position 128 is its ordinal in the test, not a derivation index. Its actual index was 4,607,930,864.
3. A separate transaction paid address 128 at height 115. The transaction paid 1,000,128 zatoshis and included the text memo `invite-128`. The test saved the raw chain and sender instructions separately.
4. A reference wallet recreated the original issuance schedule before scanning. A second wallet started with the public seed, account 1, birthday height 1 and the local chain. It had the usual initial account address and none of the 128 test addresses. The restore received no expected count, issued address list, memo labels or expected transaction IDs.
5. The Rust code parsed the local blocks, checked their ordering and converted their shielded data to compact blocks. The compact scan already found the receipts. Reading the full transactions filled in memos. The Python checker separately matched the sender instructions, reference and restore.
6. The checker compared transaction ID, pool, action number, height, note version, recipient diversifier, address index and integer value. It verified the memo of each mined payment. It also checked the wallet balance, absence of duplicate receipts and the restored address inventory.

| Data available to the fresh wallet | Receipts | Zatoshis |
| --- | ---: | ---: |
| Blocks through 114 | 31 | 31,000,496 |
| Blocks through 115 | 32 | 32,000,624 |
| All blocks, different public test seed | 0 | 0 |

The 32 paid addresses from the issued set appeared in the restored database. The 96 unused addresses did not. The wallet did not need a list of them to find the last payment. The test makes no claim about whether the app can restore unused invitations or chat state.

## Other runs

Two independent Zallet restores used one mined transaction per pool. Each used 128 explicitly indexed addresses on a new chain. Both Zallet and the pinned Rust wallet recovered all 32 receipts, matching the amount and memo for every output. The Orchard run activated NU6.2 and the Ironwood run activated NU7. See [the mining instructions](regtest/README.md).

Ten synthetic cases used the same pinned scanner, a test account at index 0 and generated compact blocks with unrelated outputs. These cases exercise wallet discovery without mining. The smaller generated payments deliberately use a different amount schedule.

| Scenario per pool | Orchard found | Ironwood found |
| --- | ---: | ---: |
| First 31 then 128 | 32 of 32 | 32 of 32 |
| First 32 in order | 32 of 32 | 32 of 32 |
| Only 128 paid | 1 of 1 | 1 of 1 |
| First 31 then three equal payments to 128 | 34 of 34 | 34 of 34 |
| First 31 then 1,024 after 992 unused | 32 of 32 | 32 of 32 |

The comparison rejected a missing payment, a duplicate and two swapped amounts even when the total stayed the same. Unrelated outputs were excluded. The late receipt disappears when its block is withheld.

## Optional fresh mining

For new block hashes, first complete the replay and follow [regtest/README.md](regtest/README.md) for the verified Zallet and Zebra binaries and the Python dependency. These optional binaries are not included. The following commands run the two transaction case on a fresh loopback chain, then check that new capture independently of the saved transaction IDs.

```sh
python3 temporal/mine.py --bin-dir /absolute/path/to/bin --out new-run
python3 temporal/verify.py new-run
```

Choose a directory that does not exist yet. The second command also accepts `fixtures` to verify the original two transaction capture after compilation. Fresh mining can change hashes and action ordering. Do not replace the original captures with the new ones.

## Where to look

* `evidence/summary.json` lists all 13 outcomes. `evidence/ironwood-separate.json` records the reference, restore and both controls at the compact and full transaction stages.
* `fixtures/timed-sender.json` records the 128 issued addresses and two confirmed payments. The three compressed JSON files in `fixtures/` hold locally mined blocks in hex, starting at genesis.
* `regtest/evidence/` contains both independent Zallet comparisons and the binary versions and hashes. `regtest/` also contains the mining and comparison code.
* `recovery/src/main.rs` creates test wallets and generated blocks. `recovery/src/mined.rs` handles real local blocks, address issuance and memo retrieval. `exercise.py` coordinates the processes and checks the outputs.
* `vendor/librustzcash.tar.gz` contains the [unmodified upstream fork](https://github.com/Zkignal/librustzcash/tree/43fdac0a65a3fb913d5e66e3c54caea046b7824e) with its original MIT and Apache licenses. The Rust dependency versions are locked in `recovery/Cargo.lock`.

## Scope

This is a wallet backend test. It follows Zignal’s [address request](https://github.com/Zkignal/zignal/blob/f3ae1f9f76883f30cdc331a12ee0428f688355fd/ios/Zignal/Zignal/Core/WalletEngine.swift#L364-L369) and [wallet dependency pin](https://github.com/Zkignal/zignal/blob/f3ae1f9f76883f30cdc331a12ee0428f688355fd/vendor/zcash-swift-wallet-sdk/Cargo.toml#L138-L160). The test models the gap left by [unused invitations](https://github.com/Zkignal/zignal/blob/f3ae1f9f76883f30cdc331a12ee0428f688355fd/ios/Zignal/Zignal/Core/ProfileSession.swift#L869-L892). Zignal uses chain time for expiration. Advancing the issuer’s clock here does not run the app’s expiration logic or advance the chain by a week.

No iPhone app, live wallet, spent recipient notes, account discovery, production sync service, mainnet or proposed NU9 design was tested. No inference about every possible address gap, phone performance or future designs follows from these results.
