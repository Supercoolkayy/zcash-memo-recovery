# Recovering a zero-value memo after 96 unused addresses

Can a wallet restored from seed find a memo at address 128 if the previous 96 addresses went unused and the sender sent zero ZEC? A balance check would miss it. [Zkignal asked us to test this](https://github.com/zcash/pqzcash/issues/32#issuecomment-8259964087) because Zignal carries messages in these outputs.

## Results on 31 December 2026

In both pools the restored wallet found 31 payments and the zero-value output at address 128. It requested both full transactions and returned all 512 memo bytes through `WalletRead::get_memo`.

| Pool | Receipts through 114 | Receipts through 115 | Balance at both heights | Recovered memo |
| --- | ---: | ---: | ---: | ---: |
| Orchard | 31 | 32 | 31,000,496 zats | 512 of 512 bytes |
| Ironwood | 31 | 32 | 31,000,496 zats | 512 of 512 bytes |

With the last block withheld, a balance check alone would have passed despite the missing memo. A different test seed found no receipts on either chain. For each pool the checker rejected six altered records with unchanged balances. Those cases removed the last receipt, duplicated it, changed the API memo, truncated the stored memo, omitted the request or assigned the wrong receiver.

## What the two new runs tested

We mined two independent local chains, one using Orchard with NU6.2 and one using Ironwood with NU7. Zallet and Zebra ran on loopback with disposable test funds. We used the same Rust wallet source as [Zignal’s pinned SDK](https://github.com/Zkignal/zignal/blob/f3ae1f9f76883f30cdc331a12ee0428f688355fd/vendor/zcash-swift-wallet-sdk/Cargo.toml#L147-L160), [Zkignal/librustzcash at 43fdac0a65a3fb913d5e66e3c54caea046b7824e](https://github.com/Zkignal/librustzcash/commit/43fdac0a65a3fb913d5e66e3c54caea046b7824e).

1. The Rust issuer requested a fresh Orchard receiver for each position. A batch of 31 positive payments with text memos confirmed at block 113. Positions 32 through 127 went unused.
2. We advanced the address issuer’s test clock by an extra seven days and one second. A separate transaction at block 115 sent a zero-value output to position 128. Its 512-byte memo starts with 0xFF, contains embedded zeros and ends with a nonzero byte. This synthetic ZIP 302 payload follows the binary memo format used by [Zignal](https://github.com/Zkignal/zignal/blob/f3ae1f9f76883f30cdc331a12ee0428f688355fd/README.md#L252-L256).
3. A reference wallet recreated the same address sequence before scanning. The clean restore started in another process with a fresh SQLite database, the public fixture seed, account index 1, birthday height 1 and the local chain. Only the account’s initial address existed. The restored wallet had no list of issued addresses, recipient labels or expected transaction IDs.
4. The harness converted the raw chain to compact blocks. It recorded the wallet’s scan result before loading memos. It supplied full transactions only for IDs requested by the wallet via `TransactionDataRequest::Enhancement`. The recipient had no sending account in its database.
5. The checker compared each receipt’s pool, transaction ID, action index, height, note version, address index, diversifier, value and memo against the reference and sender records. It compared all 512 bytes returned by `WalletRead::get_memo` against the expected bytes, including padding on text memos. The binary memo was also checked against the wallet’s stored bytes.

## Inspect or rerun

Run the commands from the repository root with Python 3.12 or newer. No keys or user data are required. All seeds are public test fixtures. Never send funds to test addresses or reuse this seed.

To verify the recorded data offline, run

```sh
python3 test_memos.py
python3 exercise.py
python3 -m unittest discover -s regtest -v
```

To execute the wallet from scratch, run

```sh
python3 test_memos.py --replay
python3 exercise.py --replay
```

The first command in each group covers the zero-value case. The second covers the earlier 13 cases with positive amounts. See [the original payment test notes](PAYMENTS.md) and [the original results](Zcash-Receipt-Recovery.html) for those separate runs. The earlier 992-address gap case used generated compact blocks and positive payments.

The replay uses Rust 1.101.0 and Python 3.12 on Linux x86_64. Linux under WSL is a practical option for Windows. Allow several GB of disk space, with a C compiler, make and pkg-config available. Cargo downloads any missing dependencies on the first build. Leave the Cargo target directory at its default. With cached dependencies, set `CARGO_NET_OFFLINE=true` to run without network access. The Rust source archive includes its upstream licenses. Replays extract it to `source/` and compare the results under `rerun/` with the saved evidence. No Zcash network, running node or iPhone is required for replay.

* [Memo summary](evidence/memo-summary.json) records the integer amounts, transaction IDs and receipt counts for each pool.
* [Orchard](evidence/orchard-memo.json) and [Ironwood](evidence/ironwood-memo.json) hold the four raw wallet views for each capture. Search for wallet_memo_hex under restored, then enhanced, at height 115.
* The two subdirectories in `fixtures/` contain the locally mined blocks and the issuer records. `INPUTS.sha256` covers the inputs. Run `sha256sum -c SHA256SUMS` to verify the files in this checkout.
* [Rust replay](recovery/src/mined.rs) handles block conversion, wallet requests and memo retrieval. [Python checks](test_memos.py) compare the results. [Memo fixture](memo_data.py) defines the payload.

## Optional fresh mining

Use the exact binary builds and pexpect version in [regtest/README.md](regtest/README.md). After building the Rust replay, run the following with a new output directory for each chain.

```sh
python3 temporal/mine_memo.py --pool orchard --bin-dir /absolute/path/to/bin --out new-orchard
python3 test_memos.py --fresh new-orchard
python3 temporal/mine_memo.py --pool ironwood --bin-dir /absolute/path/to/bin --out new-ironwood
python3 test_memos.py --fresh new-ironwood
```

New transaction hashes and action order can differ. The fresh check uses the new issuer’s independent record and preserves the original captures.

## Limits

Only the backend was exercised. The seven-day interval models address issuance and does not run Zignal’s invite expiration logic. The memo is test data. Finding its bytes does not restore Zignal chats or app keys. No mainnet, iPhone UI, network sync service, spent recipient notes or proposed NU9 behavior was tested. This is a current baseline for discussing [upstream issue 3437](https://github.com/zcash/librustzcash/issues/3437).
