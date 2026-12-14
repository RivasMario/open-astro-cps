//! Conventional button-function tables (`0x0016:0` short press / `0x0017:0` long).
//!
//! Structural `.json` dumps written by the Python `CpgParser` carry each object as
//! `decrypted_hex` = `<tag:2><instance:2><len:2><payload><crc:2>`, where `len`
//! counts the payload *and* the trailing CRC. The payload of a button table is an
//! 8-byte `CcgIshListField` header (`u32 stride`, `u16 field type = 0x0010`,
//! `u16 count`) followed by one function token per control index.
//!
//! The two tables hold *different vocabularies* from the switch tables
//! (`0x0020`/`0x0022`): momentary press tokens are Light `0x2c`, Monitor `0x2b`,
//! Emergency `0x48`, whereas the switch tables use `0x18`, `0x19`, `0x1f` for the
//! same functions. Do not reuse one table's tokens for the other block.
//!
//! Sources: `docs/depot_controls_analysis.md` (disassembly of PatPortDepot.exe),
//! `docs/astro25_button_switch_catalog.md`, and the hardware-verified 7-token
//! payload `2c1e2b291c1a8e` flashed to 205CFR2930.

use anyhow::{bail, Result};
use serde_json::Value;

use crate::rcmp_crc::crc16_ccitt;

pub const TAG_BTN_SHORT: u16 = 0x0016;
pub const TAG_BTN_LONG: u16 = 0x0017;
pub const HEADER_LEN: usize = 8;

/// Function name -> on-wire token for the conventional momentary tables.
pub const FUNCTION_TOKENS: &[(&str, u8)] = &[
    ("unprogrammed", 0x26),
    ("blank", 0x18),
    ("light", 0x2c),
    ("monitor", 0x2b),
    ("tx-low-power", 0x29),
    ("emergency", 0x48),
    ("scan", 0x1e),
    ("zone-up", 0x01),
    ("zone-down", 0x02),
    ("zone-select", 0x23),
    ("channel-select", 0x1d),
    ("call-response", 0x1c),
    ("cursor-right", 0x1a),
    ("talkaround", 0x21),
    ("nuisance-delete", 0x8e),
    ("scan-list-program", 0x37),
    ("power-switch", 0x19),
];

/// Physical control slug -> (token index, human description).
pub const BUTTON_POSITIONS: &[(&str, usize, &str)] = &[
    ("side1", 0, "Side Button 1 (Purple)"),
    ("side2", 1, "Side Button 2 (1-Dot)"),
    ("side3", 2, "Side Button 3 (2-Dot)"),
    ("orange", 3, "Top Orange/Red Button"),
    ("front-left", 4, "Front Keypad Left Arrow"),
    ("front-right", 5, "Front Keypad Right Arrow"),
    ("front-select", 6, "Front Keypad Select / Home"),
];

pub fn function_token(name: &str) -> Option<u8> {
    let key = name.trim().to_ascii_lowercase();
    if let Some((_, tok)) = FUNCTION_TOKENS.iter().find(|(n, _)| *n == key) {
        return Some(*tok);
    }
    let stripped = key.strip_prefix("0x").unwrap_or(&key);
    u8::from_str_radix(stripped, 16).ok()
}

pub fn function_name(token: u8) -> String {
    match FUNCTION_TOKENS.iter().find(|(_, t)| *t == token) {
        Some((n, _)) => format!("{} (0x{:02x})", n, token),
        None => format!("0x{:02x} (unknown)", token),
    }
}

pub fn position_index(slug: &str) -> Option<usize> {
    let key = slug.trim().to_ascii_lowercase();
    let key = match key.as_str() {
        "top" | "red" => "orange",
        "purple" => "side1",
        other => other,
    };
    BUTTON_POSITIONS
        .iter()
        .find(|(s, _, _)| *s == key)
        .map(|(_, idx, _)| *idx)
}

/// One parsed button table: its tag and token bytes.
#[derive(Debug, Clone)]
pub struct ButtonTable {
    pub tag: u16,
    pub stream_index: usize,
    pub tokens: Vec<u8>,
}

/// Bit set of the tables present, so callers can report a partial codeplug
/// (Model I / II radios legitimately have a 4-entry table) without failing.
#[derive(Debug, Default, Clone, Copy)]
pub struct Present {
    pub short: bool,
    pub long: bool,
}

/// Parse `0x0016` / `0x0017` out of a structural dump's `streams` array.
pub fn parse_tables(doc: &Value) -> Result<(Vec<ButtonTable>, Present)> {
    let Some(streams) = doc.get("streams").and_then(|s| s.as_array()) else {
        bail!("not a structural dump (no 'streams' array)");
    };
    let mut out = Vec::new();
    let mut present = Present::default();
    for (i, s) in streams.iter().enumerate() {
        let Some(hexs) = s.get("decrypted_hex").and_then(|h| h.as_str()) else {
            continue;
        };
        let Ok(blob) = hex::decode(hexs) else { continue };
        if blob.len() < HEADER_LEN + 2 {
            continue;
        }
        let tag = u16::from_be_bytes([blob[0], blob[1]]);
        if tag != TAG_BTN_SHORT && tag != TAG_BTN_LONG {
            continue;
        }
        let payload = &blob[6..blob.len() - 2]; // strip header + CRC
        if payload.len() < HEADER_LEN {
            continue;
        }
        let count = u16::from_be_bytes([payload[6], payload[7]]) as usize;
        if HEADER_LEN + count > payload.len() {
            bail!("button table 0x{:04x} count {} exceeds payload", tag, count);
        }
        if tag == TAG_BTN_SHORT {
            present.short = true;
        } else {
            present.long = true;
        }
        out.push(ButtonTable {
            tag,
            stream_index: i,
            tokens: payload[HEADER_LEN..HEADER_LEN + count].to_vec(),
        });
    }
    Ok((out, present))
}

/// Rewrite a stream's hex with `tokens` patched in and the CRC recomputed.
/// The stream layout (`<tag><instance><len>`) is reconstructed, not assumed.
pub fn rewrite_stream_hex(hexs: &str, tokens: &[u8]) -> Result<String> {
    let blob = hex::decode(hexs)?;
    if blob.len() < HEADER_LEN + 2 {
        bail!("button stream too short");
    }
    let tag = u16::from_be_bytes([blob[0], blob[1]]);
    let inst = u16::from_be_bytes([blob[2], blob[3]]);
    let payload = &blob[6..blob.len() - 2];
    let count = u16::from_be_bytes([payload[6], payload[7]]) as usize;
    if tokens.len() < count {
        bail!("expected {} tokens, got {}", count, tokens.len());
    }
    let mut new_payload = payload.to_vec();
    new_payload[HEADER_LEN..HEADER_LEN + count].copy_from_slice(&tokens[..count]);
    let new_len = (new_payload.len() + 2) as u16;

    let mut framed = Vec::with_capacity(6 + new_payload.len() + 2);
    framed.extend_from_slice(&tag.to_be_bytes());
    framed.extend_from_slice(&inst.to_be_bytes());
    framed.extend_from_slice(&new_len.to_be_bytes());
    framed.extend_from_slice(&new_payload);
    let crc = crc16_ccitt(&framed[6..]);
    framed.extend_from_slice(&crc.to_be_bytes());
    Ok(hex::encode(framed))
}

/// Current tokens for a press, or an empty vec when the table is absent.
pub fn tokens_for<'a>(tables: &'a [ButtonTable], long_press: bool) -> Option<&'a ButtonTable> {
    let want = if long_press { TAG_BTN_LONG } else { TAG_BTN_SHORT };
    tables.iter().find(|t| t.tag == want)
}

#[cfg(test)]
mod tests {
    use super::*;

    // Real decrypted 0x0016 stream from backups/205CFR2930_structural.json,
    // spliced with the hardware-verified 7 tokens `2c1e2b291c1a8e`.
    const SHORT_HEX: &str =
        "00160000001100000001001000072c1e2b291c1a8e7ccf";

    #[test]
    fn test_token_lookup_by_name_and_hex() {
        assert_eq!(function_token("monitor"), Some(0x2b));
        assert_eq!(function_token("0x2b"), Some(0x2b));
        assert_eq!(function_token("2b"), Some(0x2b));
        assert_eq!(function_token("teleport"), None);
    }

    #[test]
    fn test_position_aliases() {
        assert_eq!(position_index("purple"), Some(0));
        assert_eq!(position_index("top"), Some(3));
        assert_eq!(position_index("side3"), Some(2));
        assert_eq!(position_index("pinky"), None);
    }

    #[test]
    fn test_parse_and_rewrite_roundtrip_keeps_crc_valid() {
        let doc = serde_json::json!({ "streams": [{ "decrypted_hex": SHORT_HEX }] });
        let (tables, present) = parse_tables(&doc).unwrap();
        assert!(present.short && !present.long);
        assert_eq!(tables[0].tokens, vec![0x2c, 0x1e, 0x2b, 0x29, 0x1c, 0x1a, 0x8e]);

        let mut toks = tables[0].tokens.clone();
        toks[2] = 0x1e; // side3 -> scan
        let new_hex = rewrite_stream_hex(SHORT_HEX, &toks).unwrap();
        let blob = hex::decode(&new_hex).unwrap();

        // Declared length still matches, and the trailing CRC verifies.
        let declared = u16::from_be_bytes([blob[4], blob[5]]) as usize;
        assert_eq!(declared + 6, blob.len());
        let crc = u16::from_be_bytes([blob[blob.len() - 2], blob[blob.len() - 1]]);
        assert_eq!(crc16_ccitt(&blob[6..blob.len() - 2]), crc);
        assert_eq!(blob[HEADER_LEN + 6 + 2], 0x1e);
    }

    #[test]
    fn test_rewrite_rejects_short_token_list() {
        assert!(rewrite_stream_hex(SHORT_HEX, &[0x2c]).is_err());
    }
}
