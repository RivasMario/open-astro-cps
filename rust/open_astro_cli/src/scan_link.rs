//! Scan-list linkage: make a Scan-keyed button actually engage scan.
//!
//! Three things must hold or the firmware just bonks and the `Z` icon never
//! lights: a non-empty member list (`0x0049:0`), a zone cursor (`0x0FF0:0`), and
//! a personality -> scan-list pointer (`0x0FFB:x[11..15] == 0x0FF1:0`). Factory
//! codeplugs have all members `0xFF` and a null pointer.
//!
//! Ground truth: `backups/407CHT0214.cpg` (VHF radio whose Scan button works,
//! ref `0F F1 00 00` at payload offset 11) and Radio 4's working objects in
//! `backups/Radio4_RedmondPD_721CLZ0655_master_codeplug.json` (`0x0049`
//! `...0d 00 00 00 00 01 ff…`, `0x0FF0` `…000f 0001 0100…`, `0x0FF1` count `03`
//! at offset 21). Mirror of `src/open_astro/parsers/scan_linkage.py`.

use anyhow::{bail, Result};
use serde_json::Value;

pub const TAG_PERSONALITY: u16 = 0x0FFB;
pub const TAG_MEMBERS: u16 = 0x0049;
pub const TAG_CURSOR: u16 = 0x0FF0;
pub const TAG_LIST: u16 = 0x0FF1;
pub const TAG_CHANNEL_NAMES: u16 = 0x0FFF;

pub const REF_OFFSET: usize = 11;
pub const LIST_COUNT_OFFSET: usize = 21;
pub const MEMBERS_OFFSET: usize = 13;
pub const MAX_MEMBERS: usize = 16;
pub const MISSING: u8 = 0xFF;

fn payload(hexs: &str) -> Result<Vec<u8>> {
    let blob = hex::decode(hexs)?;
    if blob.len() < 8 {
        bail!("stream too short");
    }
    Ok(blob[6..blob.len() - 2].to_vec())
}

fn tag_of(doc: &Value, i: usize) -> Option<u16> {
    let h = doc["streams"][i].get("decrypted_hex")?.as_str()?;
    let b = hex::decode(&h[..4]).ok()?;
    Some(u16::from_be_bytes([b[0], b[1]]))
}

fn find(doc: &Value, tag: u16, inst: usize) -> Option<usize> {
    let arr = doc.get("streams")?.as_array()?;
    (0..arr.len()).find(|&i| {
        tag_of(doc, i) == Some(tag) && arr[i].get("instance").and_then(|v| v.as_u64()).unwrap_or(0) == inst as u64
    })
}

fn personality_indexes(doc: &Value) -> Vec<usize> {
    let Some(arr) = doc.get("streams").and_then(|s| s.as_array()) else { return Vec::new() };
    (0..arr.len()).filter(|&i| tag_of(doc, i) == Some(TAG_PERSONALITY)).collect()
}

/// Channel count per zone, read from the `0x0FFF` name tables (index = zone).
pub fn zone_channel_counts(doc: &Value) -> Vec<usize> {
    let mut by_zone: std::collections::BTreeMap<usize, usize> = std::collections::BTreeMap::new();
    let Some(arr) = doc.get("streams").and_then(|s| s.as_array()) else { return Vec::new() };
    for i in 0..arr.len() {
        if tag_of(doc, i) != Some(TAG_CHANNEL_NAMES) {
            continue;
        }
        let Some(h) = arr[i].get("decrypted_hex").and_then(|v| v.as_str()) else { continue };
        let Ok(p) = payload(h) else { continue };
        if p.len() < 6 {
            continue;
        }
        let inst = arr[i].get("instance").and_then(|v| v.as_u64()).unwrap_or(0) as usize;
        by_zone.insert(inst, u16::from_be_bytes([p[4], p[5]]) as usize);
    }
    by_zone.into_values().collect()
}

/// True when the record already points at scan list 0.
pub fn references_scan_list(p: &[u8]) -> bool {
    p.len() >= REF_OFFSET + 4
        && u16::from_be_bytes([p[REF_OFFSET], p[REF_OFFSET + 1]]) == TAG_LIST
        && u16::from_be_bytes([p[REF_OFFSET + 2], p[REF_OFFSET + 3]]) == 0
}

fn write_stream(doc: &mut Value, i: usize, tokens: &[u8]) -> Result<()> {
    let hexs = doc["streams"][i]["decrypted_hex"].as_str().ok_or_else(|| anyhow::anyhow!("no decrypted_hex"))?.to_string();
    let blob = hex::decode(&hexs)?;
    if blob.len() < 8 {
        bail!("stream too short");
    }
    // Generic re-frame: <tag><instance><len=payload+2><payload><crc>. Unlike the
    // button helper there is no 8-byte array header to preserve.
    let mut framed = blob[0..4].to_vec();
    framed.extend_from_slice(&((tokens.len() + 2) as u16).to_be_bytes());
    framed.extend_from_slice(tokens);
    let crc = crate::rcmp_crc::crc16_ccitt(&framed[6..]);
    framed.extend_from_slice(&crc.to_be_bytes());
    doc["streams"][i]["decrypted_hex"] = serde_json::json!(hex::encode(framed));
    Ok(())
}

pub fn link_personalities(doc: &mut Value) -> Result<usize> {
    let mut changed = 0;
    for i in personality_indexes(doc) {
        let hexs = doc["streams"][i]["decrypted_hex"].as_str().unwrap_or("").to_string();
        let mut p = payload(&hexs)?;
        if p.len() < REF_OFFSET + 4 {
            bail!("personality instance {} too short for the scan ref", i);
        }
        if references_scan_list(&p) {
            continue;
        }
        p[REF_OFFSET..REF_OFFSET + 2].copy_from_slice(&TAG_LIST.to_be_bytes());
        p[REF_OFFSET + 2..REF_OFFSET + 4].copy_from_slice(&[0, 0]);
        write_stream(doc, i, &p)?;
        changed += 1;
    }
    Ok(changed)
}

pub fn write_members(doc: &mut Value, members: &[u8]) -> Result<bool> {
    if members.len() > MAX_MEMBERS {
        bail!("at most {} members, got {}", MAX_MEMBERS, members.len());
    }
    let i = find(doc, TAG_MEMBERS, 0).ok_or_else(|| anyhow::anyhow!("no 0x0049 member table"))?;
    let hexs = doc["streams"][i]["decrypted_hex"].as_str().unwrap_or("").to_string();
    let old = payload(&hexs)?;
    if old.len() < MEMBERS_OFFSET {
        bail!("member table too short");
    }
    let mut new = old.clone();
    new[MEMBERS_OFFSET..].fill(MISSING);
    for (k, m) in members.iter().enumerate() {
        if MEMBERS_OFFSET + k < new.len() {
            new[MEMBERS_OFFSET + k] = *m;
        }
    }
    if new == old {
        return Ok(false);
    }
    write_stream(doc, i, &new)?;
    Ok(true)
}

pub fn write_cursor(doc: &mut Value, zone_index: usize) -> Result<bool> {
    let i = find(doc, TAG_CURSOR, 0).ok_or_else(|| anyhow::anyhow!("no 0x0FF0 cursor table"))?;
    let hexs = doc["streams"][i]["decrypted_hex"].as_str().unwrap_or("").to_string();
    let old = payload(&hexs)?;
    let mut new = old.clone();
    while new.len() < 10 {
        new.push(0);
    }
    new[6..].fill(0);
    new[6..8].copy_from_slice(&1u16.to_be_bytes());
    new[8] = (zone_index + 1) as u8;
    new[9] = 0;
    if new == old {
        return Ok(false);
    }
    write_stream(doc, i, &new)?;
    Ok(true)
}

pub fn write_list_count(doc: &mut Value, count: usize) -> Result<bool> {
    let i = find(doc, TAG_LIST, 0).ok_or_else(|| anyhow::anyhow!("no 0x0FF1 scan list"))?;
    let hexs = doc["streams"][i]["decrypted_hex"].as_str().unwrap_or("").to_string();
    let mut p = payload(&hexs)?;
    // Truncated structural dumps stop before the count byte; extend, then set it.
    while p.len() <= LIST_COUNT_OFFSET {
        p.push(0);
    }
    if p[LIST_COUNT_OFFSET] == count as u8 {
        return Ok(false);
    }
    p[LIST_COUNT_OFFSET] = count as u8;
    write_stream(doc, i, &p)?;
    Ok(true)
}

/// Read-only diagnosis for the UI.
pub fn state(doc: &Value) -> Value {
    let mut problems: Vec<String> = Vec::new();
    let mut members: Vec<u8> = Vec::new();
    match find(doc, TAG_MEMBERS, 0) {
        None => problems.push("no 0x0049 member table".into()),
        Some(i) => {
            let hexs = doc["streams"][i].get("decrypted_hex").and_then(|v| v.as_str()).unwrap_or("");
            if let Ok(p) = payload(hexs) {
                if p.len() > MEMBERS_OFFSET {
                    members = p[MEMBERS_OFFSET..].iter().copied().filter(|b| *b != MISSING).collect();
                }
            }
            if members.is_empty() {
                problems.push("scan list is empty (all 0xFF) - firmware bonks on Scan".into());
            }
        }
    }
    let all = personality_indexes(doc);
    let mut linked = Vec::new();
    for i in &all {
        let hexs = doc["streams"][*i].get("decrypted_hex").and_then(|v| v.as_str()).unwrap_or("");
        if let Ok(p) = payload(hexs) {
            if references_scan_list(&p) {
                linked.push(doc["streams"][*i].get("instance").and_then(|v| v.as_u64()).unwrap_or(0));
            }
        }
    }
    if !all.is_empty() && linked.is_empty() {
        problems.push("no personality points at scan list 1 - Scan key does nothing".into());
    }
    serde_json::json!({
        "members": members,
        "personalities_total": all.len(),
        "personalities_linked": linked,
        "problems": problems,
        "scan_ready": problems.is_empty(),
    })
}

/// Populate the list and wire personalities.
///
/// `channels` are 0-based member slots; when empty the whole zone is used. The
/// member slots stop at 16 (one rotary revolution) but the recorded count is the
/// zone size, so a wider zone still schedules every channel.
pub fn link(doc: &mut Value, zone_index: usize, channels: &[u8]) -> Result<Value> {
    let counts = zone_channel_counts(doc);
    let zone_size = *counts.get(zone_index).ok_or_else(|| anyhow::anyhow!(
        "zone {} has no readable channel count (found {} zone name tables)", zone_index + 1, counts.len()))?;
    if zone_size == 0 {
        bail!("zone {} has zero channels", zone_index + 1);
    }
    let members: Vec<u8> = if channels.is_empty() {
        (0..zone_size.min(MAX_MEMBERS)).map(|n| n as u8).collect()
    } else {
        channels.to_vec()
    };
    if members.len() > MAX_MEMBERS {
        bail!("at most {} member slots, got {}", MAX_MEMBERS, members.len());
    }
    let linked = link_personalities(doc)?;
    let members_changed = write_members(doc, &members)?;
    let cursor = write_cursor(doc, zone_index)?;
    let header = write_list_count(doc, zone_size)?;
    Ok(serde_json::json!({
        "personalities_linked": linked,
        "members_written": members_changed,
        "cursor_written": cursor,
        "header_written": header,
        "zone_index": zone_index,
        "zone_size": zone_size,
        "members": members,
        "changed": linked + members_changed as usize + cursor as usize + header as usize > 0,
    }))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::rcmp_crc::crc16_ccitt;

    // 407CHT0214 personality (working radio): ref -> 0x0FF1:0.
    const PERS_LINKED: &str = "000fcd00004c748011001d0ff100000182000022220000010203801000000fbe00000000000001010101000ffa00000ff30000000000000ff7000000000000262626260000000000000000";
    const PERS_NULL: &str = "000fcd000040748000001c000000000102000122200001000003801000000fbe00000000000001010101000ffa00000ff30000000000000ff7000000000000262626260000000000000000";
    const MEMBERS_EMPTY: &str = "00010012003200140fcf000000ffffffffffffffffffffffffffffffffffff";
    const CURSOR_EMPTY: &str = "00000000000f000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000";
    const LIST_EMPTY: &str = "00010003000f000f0ff0000000ffffff000fe7000000000000000000000a";

    fn s(tag: u16, inst: u16, p: &str) -> Value {
        let p = hex::decode(p).unwrap();
        let mut f = tag.to_be_bytes().to_vec();
        f.extend_from_slice(&inst.to_be_bytes());
        f.extend_from_slice(&((p.len() + 2) as u16).to_be_bytes());
        f.extend_from_slice(&p);
        let crc = crc16_ccitt(&f[6..]);
        f.extend_from_slice(&crc.to_be_bytes());
        serde_json::json!({"instance": inst, "decrypted_hex": hex::encode(f)})
    }

    /// 0x0FFF name table: 4 reserved, u16 count, then count * 17 ASCII slots.
    fn names(count: u16) -> String {
        let mut v = vec![0u8; 4];
        v.extend_from_slice(&count.to_be_bytes());
        v.extend(std::iter::repeat(b'X').take(count as usize * 17));
        hex::encode(v)
    }

    fn doc(pers: &str) -> Value {
        doc_zone(pers, 2)
    }

    fn doc_zone(pers: &str, zone_count: u16) -> Value {
        serde_json::json!({"streams": [
            s(TAG_MEMBERS, 0, MEMBERS_EMPTY),
            s(TAG_CURSOR, 0, CURSOR_EMPTY),
            s(TAG_LIST, 0, LIST_EMPTY),
            s(TAG_CHANNEL_NAMES, 0, &names(zone_count)),
            s(TAG_PERSONALITY, 0, pers),
        ]})
    }

    #[test]
    fn test_detect() {
        assert!(!references_scan_list(&hex::decode(PERS_NULL).unwrap()));
        assert!(references_scan_list(&hex::decode(PERS_LINKED).unwrap()));
    }

    #[test]
    fn test_state_flags_both_problems() {
        let st = state(&doc(PERS_NULL));
        assert_eq!(st["scan_ready"], false);
        assert_eq!(st["problems"].as_array().unwrap().len(), 2);
    }

    #[test]
    fn test_link_plants_ref_and_is_idempotent() {
        let mut d = doc(PERS_NULL);
        assert_eq!(link_personalities(&mut d).unwrap(), 1);
        assert_eq!(link_personalities(&mut d).unwrap(), 0);
        let i = personality_indexes(&d)[0];
        let p = payload(d["streams"][i]["decrypted_hex"].as_str().unwrap()).unwrap();
        assert_eq!(&p[REF_OFFSET..REF_OFFSET + 4], &[0x0F, 0xF1, 0, 0]);
    }

    #[test]
    fn test_link_matches_ground_truth_shape_and_crc() {
        let mut d = doc(PERS_LINKED);
        let r = link(&mut d, 0, &[0, 1]).unwrap();
        assert!(r["changed"].as_bool().unwrap());
        let m = payload(d["streams"][0]["decrypted_hex"].as_str().unwrap()).unwrap();
        assert_eq!(&m[MEMBERS_OFFSET..MEMBERS_OFFSET + 2], &[0, 1]);
        let c = payload(d["streams"][1]["decrypted_hex"].as_str().unwrap()).unwrap();
        assert_eq!(&c[6..10], &[0, 1, 1, 0]);
        let l = payload(d["streams"][2]["decrypted_hex"].as_str().unwrap()).unwrap();
        assert_eq!(l[LIST_COUNT_OFFSET], 2);
        for i in [0usize, 1, 2, 4] {
            let b = hex::decode(d["streams"][i]["decrypted_hex"].as_str().unwrap()).unwrap();
            let crc = u16::from_be_bytes([b[b.len() - 2], b[b.len() - 1]]);
            assert_eq!(crc16_ccitt(&b[6..b.len() - 2]), crc, "stream {i} CRC");
        }
    }

    #[test]
    fn test_whole_zone_by_default_and_oversized_rejected() {
        // Empty channel list means "the whole zone" now.
        let mut d = doc(PERS_LINKED);
        let r = link(&mut d, 0, &[]).unwrap();
        assert_eq!(r["members"], serde_json::json!([0, 1]));

        let big: Vec<u8> = (0..17).collect();
        assert!(link(&mut doc(PERS_LINKED), 0, &big).is_err());
    }

    #[test]
    fn test_wide_zone_caps_slots_but_records_true_size() {
        let mut d = doc_zone(PERS_LINKED, 30);
        let r = link(&mut d, 0, &[]).unwrap();
        assert_eq!(r["members"].as_array().unwrap().len(), 16);
        assert_eq!(r["zone_size"], 30);
        let l = payload(d["streams"][2]["decrypted_hex"].as_str().unwrap()).unwrap();
        assert_eq!(l[LIST_COUNT_OFFSET], 30);
    }

    #[test]
    fn test_unknown_zone_rejected() {
        assert!(link(&mut doc(PERS_LINKED), 5, &[]).is_err());
    }

    #[allow(dead_code)]
    fn d_zone0() -> usize { 0 }
}
