//! Take only mined raw regtest blocks. Do not pass the recipient manifest or payment id.
use super::*;
use zcash_client_backend::data_api::wallet::decrypt_and_store_transaction;
use zcash_client_backend::{data_api::TransactionDataRequest, wallet::NoteId};
use zcash_primitives::block::{Block, BlockHeader};
use zcash_protocol::ShieldedPool;

pub fn replay(
    data: &str,
    pool: &str,
    wrong: bool,
    with_addresses: bool,
    requested_only: bool,
) -> Value {
    let upgrade = match pool {
        "orchard" => NetworkUpgrade::Nu6_2,
        "ironwood" => NetworkUpgrade::Nu7,
        _ => panic!("unknown fixture"),
    };
    let network = LocalNetwork::new(&[(upgrade, 1u32.into())]).unwrap();
    let raw: Vec<String> = serde_json::from_str(data).unwrap();
    let genesis = BlockHeader::read(&hex::decode(&raw[0]).unwrap()[..])
        .unwrap()
        .hash();
    let prior = ChainState::empty(BlockHeight::from_u32(0), genesis);
    let mut prev = genesis;
    let mut meta = ChainMetadata::default();
    let mut compact = vec![];
    let mut full = vec![];
    for (height, s) in raw.iter().enumerate().skip(1) {
        let bytes = hex::decode(s).unwrap();
        let mut reader = &bytes[..];
        let block = Block::read(&mut reader, &network).unwrap();
        assert!(reader.is_empty());
        assert_eq!(u32::from(block.claimed_height()), height as u32);
        assert_eq!(block.header().prev_block, prev);
        let hash = block.header().hash();
        let mut cb = CompactBlock {
            height: height as u64,
            hash: hash.0.to_vec(),
            prev_hash: prev.0.to_vec(),
            time: block.header().time,
            ..Default::default()
        };
        for (i, tx) in block.vtx().iter().enumerate() {
            let mut ctx = CompactTx {
                index: i as u64,
                txid: tx.txid().as_ref().to_vec(),
                ..Default::default()
            };
            if let Some(b) = tx.sapling_bundle() {
                for spend in b.shielded_spends() {
                    ctx.spends.push(spend.into());
                }
                for out in b.shielded_outputs() {
                    ctx.outputs.push(out.into());
                }
            }
            if let Some(b) = tx.orchard_bundle() {
                for a in b.actions() {
                    ctx.actions.push(a.into());
                }
            }
            if let Some(b) = tx.ironwood_bundle() {
                for a in b.actions() {
                    ctx.ironwood_actions.push(a.into());
                }
            }
            meta.sapling_commitment_tree_size += ctx.outputs.len() as u32;
            meta.orchard_commitment_tree_size += ctx.actions.len() as u32;
            meta.ironwood_commitment_tree_size += ctx.ironwood_actions.len() as u32;
            cb.vtx.push(ctx);
        }
        cb.chain_metadata = Some(meta);
        prev = hash;
        compact.push(cb);
        full.push(block);
    }
    let mut conn = Connection::open_in_memory().unwrap();
    let clock = FixedClock::new(
        UNIX_EPOCH + Duration::from_secs(START + if with_addresses { 0 } else { 2_000_000 }),
    );
    let (mut db, id, _) = wallet(
        &mut conn,
        network,
        &clock,
        &prior,
        wrong,
        Some(compact.last().unwrap().height()),
        1,
    );
    if with_addresses {
        issue(&mut db, id, &clock, 1, 128);
    }
    let listed = db.list_addresses(id).unwrap().len();
    scan(&mut db, &network, &prior, &compact);
    let total = summary(&db, id);
    drop(db);
    let scanned = snapshot(&conn, total, listed);
    // The compact scan must already have discovered the notes. Full transactions add memos.
    let mut db =
        WalletDb::from_connection(&mut conn, network, clock, ChaChaRng::from_seed([8; 32]));
    // In the memo test, only provide full transactions requested by this recipient.
    // There is no input file listing relevant transaction IDs or addresses.
    let mut requested = Vec::new();
    if requested_only {
        for request in db.transaction_data_requests().unwrap() {
            if let TransactionDataRequest::Enhancement(txid) = request {
                requested.push(txid.to_string());
            }
        }
        requested.sort();
    }
    let mut delivered = Vec::new();
    for block in &full {
        for tx in block.vtx().iter() {
            if tx.orchard_bundle().is_some() || tx.ironwood_bundle().is_some() {
                if requested_only && !requested.contains(&tx.txid().to_string()) {
                    continue;
                }
                delivered.push(tx.txid());
                decrypt_and_store_transaction(&network, &mut db, tx, Some(block.claimed_height()))
                    .unwrap();
            }
        }
    }
    let total = summary(&db, id);
    drop(db);
    let mut enhanced = snapshot(&conn, total, listed);
    if requested_only {
        let db = WalletDb::from_connection(
            &mut conn,
            network,
            FixedClock::new(UNIX_EPOCH + Duration::from_secs(START + 2_000_000)),
            ChaChaRng::from_seed([9; 32]),
        );
        for n in enhanced["notes"].as_array_mut().unwrap() {
            let txid = delivered
                .iter()
                .find(|t| t.to_string() == n["txid"].as_str().unwrap());
            let pool_id = match n["pool"].as_str().unwrap() {
                "orchard" => ShieldedPool::Orchard,
                "ironwood" => ShieldedPool::Ironwood,
                _ => unreachable!(),
            };
            let index = u16::try_from(n["action"].as_u64().unwrap()).unwrap();
            let bytes = txid
                .and_then(|id| db.get_memo(NoteId::new(*id, pool_id, index)).unwrap())
                .map(|memo| hex::encode(memo.encode().as_array()));
            n["wallet_memo_hex"] = json!(bytes);
        }
        enhanced["requested"] = json!(requested);
        enhanced["delivered"] = json!(
            delivered
                .iter()
                .map(ToString::to_string)
                .collect::<Vec<_>>()
        );
    }
    json!({"compact":scanned,"enhanced":enhanced,"tip":prev.to_string(),
        "height":compact.len(),"orchard_actions":meta.orchard_commitment_tree_size,
        "ironwood_actions":meta.ironwood_commitment_tree_size})
}

// Reproduce the SDK's Orchard-only issuance through get_next_available_address.
// Pool activation changes how the sender pays, not the Orchard receiver format.
fn issue(
    db: &mut Wallet<'_>,
    id: AccountUuid,
    clock: &FixedClock,
    start: usize,
    end: usize,
) -> Vec<Value> {
    let mut out = Vec::new();
    for n in start..=end {
        if n == 128 {
            clock.tick(Duration::from_secs(EXPIRE));
        }
        let (ua, j) = db
            .get_next_available_address(id, UnifiedAddressRequest::ORCHARD)
            .unwrap()
            .unwrap();
        let receiver = ua.orchard().unwrap();
        out.push(
            json!({"slot":n,"index":u64::try_from(j).unwrap(),"address":ua.encode(db.params()),
                   "diversifier":hex::encode(receiver.diversifier().as_array())}),
        );
        clock.tick(Duration::from_secs(1));
    }
    out
}
pub fn issue_for_mining() {
    use std::io::Write;
    let clock = FixedClock::new(UNIX_EPOCH + Duration::from_secs(START));
    let mut conn = Connection::open_in_memory().unwrap();
    let (mut db, id, _) = wallet(&mut conn, net(), &clock, &origin(), false, None, 1);
    println!("{}", json!(issue(&mut db, id, &clock, 1, 31)));
    io::stdout().flush().unwrap();
    let mut line = String::new();
    io::stdin().read_line(&mut line).unwrap();
    assert_eq!(line.trim(), "confirmed");
    println!("{}", json!(issue(&mut db, id, &clock, 32, 128)));
}
