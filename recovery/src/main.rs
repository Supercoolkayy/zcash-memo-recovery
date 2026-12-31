//! Synthetic receipt test. No real wallet inputs, network or persistent wallet files.
mod mined;
use orchard::keys::FullViewingKey;
use prost::Message;
use rand::{Rng, SeedableRng};
use rand_chacha::ChaChaRng;
use rusqlite::Connection;
use secrecy::SecretVec;
use serde_json::{Value, json};
use std::{
    collections::BTreeSet,
    io::{self, Read},
    time::{Duration, UNIX_EPOCH},
};
use zcash_client_backend::{
    data_api::{
        Account, AccountBirthday, WalletRead, WalletWrite,
        chain::{ChainState, scan_cached_blocks},
        testing::{AddressType, IronwoodFvk, TestCache, TestFvk},
        wallet::ConfirmationsPolicy,
    },
    proto::compact_formats::{ChainMetadata, CompactBlock, CompactTx},
    util::testing::FixedClock,
};
use zcash_client_sqlite::{
    AccountUuid, WalletDb, testing::BlockCache, wallet::init::init_wallet_db,
};
use zcash_keys::keys::{UnifiedAddressRequest, UnifiedSpendingKey};
use zcash_primitives::block::BlockHash;
use zcash_protocol::{
    consensus::{BlockHeight, NetworkUpgrade},
    local_consensus::LocalNetwork,
    value::Zatoshis,
};
use zip32::{DiversifierIndex, Scope};

const START: u64 = 1_790_000_000;
const EXPIRE: u64 = 7 * 86_400 + 1;
const OFFSET: u64 = 2_817_325_936;
type Wallet<'a> = WalletDb<&'a mut Connection, LocalNetwork, FixedClock, ChaChaRng>;
fn seed(wrong: bool) -> SecretVec<u8> {
    // Public BIP39 zero-entropy 24-word vector, English, empty passphrase. Test only.
    if wrong {
        return SecretVec::new(vec![91; 64]);
    }
    SecretVec::new(
        hex::decode(concat!(
            "408b285c123836004f4b8842c89324c1f01382450c0d439af345ba7fc49acf70",
            "5489c6fc77dbd4e3dc1dd8cc6bc9f043db8ada1e243c4a0eafb290d399480840"
        ))
        .unwrap(),
    )
}

fn wallet<'a>(
    conn: &'a mut Connection,
    net: LocalNetwork,
    clock: &FixedClock,
    prior: &ChainState,
    wrong: bool,
    restore_tip: Option<BlockHeight>,
    index: u32,
) -> (Wallet<'a>, AccountUuid, FullViewingKey) {
    rusqlite::vtab::array::load_module(conn).unwrap();
    let mut db = WalletDb::from_connection(conn, net, clock.clone(), ChaChaRng::from_seed([5; 32]));
    init_wallet_db(&mut db, None).unwrap();
    let day = AccountBirthday::from_parts(prior.clone(), restore_tip);
    let (account, key) = db
        .import_account_hd(
            "Local fixture",
            &seed(wrong),
            zip32::AccountId::try_from(index).unwrap(),
            &day,
            None,
        )
        .unwrap();
    db.update_chain_tip(restore_tip.unwrap_or(day.height()))
        .unwrap();
    let fvk = key.to_unified_full_viewing_key().orchard().unwrap().clone();
    (db, account.id(), fvk)
}

fn summary(db: &Wallet<'_>, id: AccountUuid) -> u64 {
    let report = db
        .get_wallet_summary(ConfirmationsPolicy::MIN)
        .unwrap()
        .unwrap();
    report
        .account_balances()
        .get(&id)
        .map_or(0, |a| a.total().into_u64())
}

// Read actual wallet records. No join against the generator's list of addresses.
fn snapshot(conn: &Connection, total: u64, at_start: usize) -> Value {
    let mut notes = vec![];
    for pool in ["orchard", "ironwood"] {
        let mut q = conn
            .prepare(&format!(
                "SELECT t.txid,n.action_index,n.value,n.diversifier,t.mined_height,
        n.note_version,n.memo,a.diversifier_index_be FROM {pool}_received_notes n
        JOIN transactions t ON t.id_tx=n.transaction_id LEFT JOIN addresses a ON a.id=n.address_id
        ORDER BY t.mined_height,t.txid,n.action_index"
            ))
            .unwrap();
        let mut rows = q.query([]).unwrap();
        while let Some(row) = rows.next().unwrap() {
            let mut txid: Vec<u8> = row.get(0).unwrap();
            txid.reverse();
            let index: Option<Vec<u8>> = row.get(7).unwrap();
            let di = index.map(|b| u64::from_be_bytes(b[3..].try_into().unwrap()));
            let memo: Option<Vec<u8>> = row.get(6).unwrap();
            notes.push(json!({"txid":hex::encode(txid),"pool":pool,"action":row.get::<_,u32>(1).unwrap(),
                "zats":row.get::<_,u64>(2).unwrap(),"diversifier":hex::encode(row.get::<_,Vec<u8>>(3).unwrap()),
                "height":row.get::<_,u32>(4).unwrap(),"version":row.get::<_,u32>(5).unwrap(),
                "memo_hex":memo.map(hex::encode),"index":di}));
        }
    }
    let mut q=conn.prepare("SELECT diversifier_index_be FROM addresses WHERE key_scope=0 AND diversifier_index_be IS NOT NULL ORDER BY 1").unwrap();
    let known: Vec<_> = q
        .query_map([], |r| r.get::<_, Vec<u8>>(0))
        .unwrap()
        .map(|r| {
            let bytes = r.unwrap();
            u64::from_be_bytes(bytes[3..].try_into().unwrap())
        })
        .filter(|&d| d >= OFFSET)
        .collect();
    json!({"listed_before_scan":at_start,"balance_zats":total,"notes":notes,"high_external_indices":known})
}

fn scan(db: &mut Wallet<'_>, network: &LocalNetwork, prior: &ChainState, blocks: &[CompactBlock]) {
    let mut cache = BlockCache::new();
    for block in blocks {
        cache.insert(block);
    }
    let tip = blocks.last().unwrap().height();
    db.update_chain_tip(tip).unwrap();
    let s = scan_cached_blocks(
        network,
        cache.block_source(),
        db,
        prior.block_height() + 1,
        prior,
        blocks.len(),
    )
    .unwrap();
    assert_eq!(s.scanned_range(), prior.block_height() + 1..tip + 1);
}
fn net() -> LocalNetwork {
    LocalNetwork::new(&[(NetworkUpgrade::Nu8, BlockHeight::from_u32(1))]).unwrap()
}
fn origin() -> ChainState {
    ChainState::empty(BlockHeight::from_u32(0), BlockHash([0; 32]))
}

struct Slot {
    j: DiversifierIndex,
    d: String,
}
fn output(
    fvk: &FullViewingKey,
    ironwood: bool,
    tx: &mut CompactTx,
    at: u32,
    j: DiversifierIndex,
    zats: u64,
    rng: &mut ChaChaRng,
) {
    let kind = AddressType::DiversifiedExternal(j);
    let value = Zatoshis::from_u64(zats).unwrap();
    if ironwood {
        IronwoodFvk(fvk.clone()).add_output(tx, &net(), at.into(), None, kind, value, 0, rng);
    } else {
        fvk.add_output(tx, &net(), at.into(), None, kind, value, 0, rng);
    }
}
fn make(pool: &str, first: usize, last: usize, extra: bool) -> Value {
    assert!(last > first && last <= 4096 && first <= 31);
    assert!(matches!(pool, "orchard" | "ironwood"));
    let ironwood = pool == "ironwood";
    let mut conn = Connection::open_in_memory().unwrap();
    let clock = FixedClock::new(UNIX_EPOCH + Duration::from_secs(START));
    let (mut db, id, fvk) = wallet(&mut conn, net(), &clock, &origin(), false, None, 0);
    let other = UnifiedSpendingKey::from_seed(&net(), &[33; 64], zip32::AccountId::ZERO)
        .unwrap()
        .to_unified_full_viewing_key();
    let mut slots = vec![];
    let mut seen = BTreeSet::new();
    for pos in 1..=last {
        if pos == last {
            clock.tick(Duration::from_secs(EXPIRE));
        }
        let (ua, j) = db
            .get_next_available_address(id, UnifiedAddressRequest::ORCHARD)
            .unwrap()
            .unwrap();
        let address = ua.orchard().unwrap();
        assert_eq!(*address, fvk.address_at(j, Scope::External));
        let d = hex::encode(address.diversifier().as_array());
        assert!(seen.insert(d.clone()));
        slots.push(Slot { j, d });
        clock.tick(Duration::from_secs(1));
    }
    let mut rng = ChaChaRng::from_seed([71; 32]);
    let mut blocks = vec![];
    let mut expected = vec![];
    let mut tree = 0;
    let mut prev = vec![0u8; 32];
    // Three linked blocks: early payments, only unrelated activity, late payment.
    for h in 1..=3u32 {
        let mut hash = vec![0; 32];
        rng.fill_bytes(&mut hash);
        let mut cb = CompactBlock {
            height: h.into(),
            hash: hash.clone(),
            prev_hash: prev,
            time: (START + last as u64 + if h == 3 { EXPIRE + 1 } else { u64::from(h) }) as u32,
            ..Default::default()
        };
        prev = hash;
        let pay: Vec<_> = match h {
            1 => (1..=first).collect(),
            2 => vec![],
            _ => vec![last],
        };
        // Decoys include one unrelated action in every payment and a payment-free middle block.
        for &pos in if pay.is_empty() { &[0][..] } else { &pay[..] } {
            let mut bytes = vec![0; 32];
            rng.fill_bytes(&mut bytes);
            let mut tx = CompactTx {
                index: (cb.vtx.len() + 1) as u64,
                txid: bytes,
                ..Default::default()
            };
            let leading = pos % 2 == 0;
            let foreign = other.orchard().unwrap();
            if leading {
                output(
                    foreign,
                    ironwood,
                    &mut tx,
                    h,
                    0u32.into(),
                    100_000,
                    &mut rng,
                );
                tree += 1;
            }
            if pos != 0 {
                let slot = &slots[pos - 1];
                for n in 0..if pos == last && extra { 3 } else { 1 } {
                    let zats = 100_000 + pos as u64;
                    expected.push(json!({"txid":tx.txid().to_string(),"pool":pool,"action":usize::from(leading)+n,
                        "height":h,"version":if ironwood{3}else{2},"zats":zats,
                        "diversifier":slot.d,"index":u64::try_from(slot.j).unwrap(),"position":pos}));
                    output(&fvk, ironwood, &mut tx, h, slot.j, zats, &mut rng);
                    tree += 1;
                }
            }
            if !leading || pos == 0 {
                output(
                    foreign,
                    ironwood,
                    &mut tx,
                    h,
                    1u32.into(),
                    100_001,
                    &mut rng,
                );
                tree += 1;
            }
            cb.vtx.push(tx);
        }
        cb.chain_metadata = Some(ChainMetadata {
            orchard_commitment_tree_size: if ironwood { 0 } else { tree },
            ironwood_commitment_tree_size: if ironwood { tree } else { 0 },
            ..Default::default()
        });
        blocks.push(cb);
    }
    let listed = db.list_addresses(id).unwrap().len();
    scan(&mut db, &net(), &origin(), &blocks);
    let total = summary(&db, id);
    drop(db);
    json!({"blocks":blocks.iter().map(|b|hex::encode(b.encode_to_vec())).collect::<Vec<_>>(),
        "issued":slots.iter().map(|s|json!([u64::try_from(s.j).unwrap(),s.d])).collect::<Vec<_>>(),
        "sender":expected,"before":snapshot(&conn,total,listed)})
}

// Process boundary: the only input here is a sequence of encoded compact blocks.
// The public test seed, network, birthday, and account are fixed. No address list.
fn restore(data: &str, wrong: bool) -> Value {
    let enc: Vec<String> = serde_json::from_str(data).unwrap();
    let blocks: Vec<_> = enc
        .iter()
        .map(|b| CompactBlock::decode(&hex::decode(b).unwrap()[..]).unwrap())
        .collect();
    let mut conn = Connection::open_in_memory().unwrap();
    let clock = FixedClock::new(UNIX_EPOCH + Duration::from_secs(START + 2_000_000));
    let (mut db, id, _) = wallet(
        &mut conn,
        net(),
        &clock,
        &origin(),
        wrong,
        Some(blocks.last().unwrap().height()),
        0,
    );
    let listed = db.list_addresses(id).unwrap().len();
    scan(&mut db, &net(), &origin(), &blocks);
    let total = summary(&db, id);
    drop(db);
    snapshot(&conn, total, listed)
}
fn main() {
    let args: Vec<String> = std::env::args().collect();
    if args[1] == "issue" {
        mined::issue_for_mining();
        return;
    }
    let mut input = String::new();
    if args[1] != "make" {
        io::stdin().read_to_string(&mut input).unwrap();
    }
    let v = match args[1].as_str() {
        "make" => make(
            &args[2],
            args[3].parse().unwrap(),
            args[4].parse().unwrap(),
            args[5] == "repeat",
        ),
        "message" | "message-issued" | "message-other" => mined::replay(
            &input,
            &args[2],
            args[1] == "message-other",
            args[1] == "message-issued",
            true,
        ),
        "issued-mined" => mined::replay(&input, &args[2], false, true, false),
        "mined" => mined::replay(&input, &args[2], false, false, false),
        "mined-other" => mined::replay(&input, &args[2], true, false, false),
        "restore" => restore(&input, false),
        "other-seed" => restore(&input, true),
        _ => panic!("Use exercise.py or test_memos.py."),
    };
    println!("{v}");
}
