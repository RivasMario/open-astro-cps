//! Physical button-assignment tables (`0x0020:0` Conventional / `0x0022:0` Trunking).
//!
//! Verified directly against `PatPort.exe` R20 and `PatMobDepot.exe` R15
//! (`docs/findings/controls_and_tokens.md`, `schema/feature_tokens.json`):
//! - `0x0020:0` / `0x0022:0` are Non-Dist ILS tables (`ledSz = 2`) storing 7
//!   `[BCO_id, feature_token]` pairs after the 8-byte header
//!   `[u16 listType=0][u16 ledSz][u16 maxLeq][u16 leq]`.
//! - `0x0016:0` / `0x0017:0` are LCD Display & Menu softkey items (not physical
//!   short/long press buttons).
//! - All control blocks share ONE unified ASTRO 25 feature token vocabulary.

use anyhow::{bail, Result};
use serde_json::Value;

use crate::rcmp_crc::crc16_ccitt;

pub const TAG_BTN_CONV: u16 = 0x0020;
pub const TAG_BTN_TRK: u16 = 0x0022;
/// Backward-compatible aliases pointing at Conventional (`0x0020`) and Trunking (`0x0022`).
#[allow(dead_code)]
pub const TAG_BTN_SHORT: u16 = TAG_BTN_CONV;
#[allow(dead_code)]
pub const TAG_BTN_LONG: u16 = TAG_BTN_TRK;
pub const HEADER_LEN: usize = 8;

/// Official ASTRO 25 unified feature token vocabulary (slug -> on-wire byte).
pub const FUNCTION_TOKENS: &[(&str, u8)] = &[
    ("unprogrammed", 0x23),
    ("blank", 0x26),
    ("light", 0x18),
    ("monitor", 0x19),
    ("talkaround", 0x1a),
    ("mute", 0x1c),
    ("channel-select", 0x1d),
    ("zone-select", 0x1e),
    ("emergency", 0x1f),
    ("scan", 0x21),
    ("call-alert", 0x25),
    ("pl-disable", 0x27),
    ("volume-set-tone", 0x29),
    ("tx-low-power", 0x2a),
    ("status", 0x2b),
    ("message", 0x2c),
    ("prog", 0x36),
    ("scan-list-program", 0x36),
    ("view", 0x37),
    ("site-display-search", 0x38),
    ("nuisance-delete", 0x3a),
    ("hub-monitor", 0x48),
    ("clock", 0x8e),
    ("zone-up", 0x01),
    ("zone-down", 0x02),
];

/// Physical control slug -> (index in `0x0020`/`0x0022`, human description).
pub const BUTTON_POSITIONS: &[(&str, usize, &str)] = &[
    ("orange", 0, "Top Orange Button (BCO 0x03)"),
    ("rotary", 1, "Rotary / 16-Pos Selector (BCO 0x04)"),
    ("side1", 2, "Side Button 1 / Purple (BCO 0x60)"),
    ("side2", 3, "Side Button 2 / 1-Dot (BCO 0x61)"),
    ("side3", 4, "Side Button 3 / 2-Dot (BCO 0x62)"),
    ("rsm-orange", 5, "RSM Orange Button (BCO 0x94)"),
    ("data", 6, "Data / Accessory Button (BCO 0x86)"),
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

/// One parsed button table: its tag and extracted feature token bytes.
#[derive(Debug, Clone)]
pub struct ButtonTable {
    pub tag: u16,
    pub stream_index: usize,
    pub tokens: Vec<u8>,
}

/// Bit set of the tables present (`short` = Conv `0x0020`, `long` = Trk `0x0022`).
#[derive(Debug, Default, Clone, Copy)]
pub struct Present {
    pub short: bool,
    pub long: bool,
}

fn entry_stride(payload: &[u8]) -> usize {
    if payload.len() >= 4 {
        let led = u16::from_be_bytes([payload[2], payload[3]]) as usize;
        if led == 1 || led == 2 {
            return led;
        }
    }
    2
}

/// Parse `0x0020` / `0x0022` out of a structural dump's `streams` array.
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
        if blob.len() < HEADER_LEN + 8 {
            continue;
        }
        let tag = u16::from_be_bytes([blob[0], blob[1]]);
        if tag != TAG_BTN_CONV && tag != TAG_BTN_TRK {
            continue;
        }
        let payload = &blob[6..blob.len() - 2];
        if payload.len() < HEADER_LEN {
            continue;
        }
        let stride = entry_stride(payload);
        let count = u16::from_be_bytes([payload[6], payload[7]]) as usize;
        if HEADER_LEN + count * stride > payload.len() {
            bail!("button table 0x{:04x} count {}*{} exceeds payload", tag, count, stride);
        }
        if tag == TAG_BTN_CONV {
            present.short = true;
        } else {
            present.long = true;
        }
        let tokens: Vec<u8> = if stride == 2 {
            (0..count).map(|k| payload[HEADER_LEN + 2 * k + 1]).collect()
        } else {
            payload[HEADER_LEN..HEADER_LEN + count].to_vec()
        };
        out.push(ButtonTable {
            tag,
            stream_index: i,
            tokens,
        });
    }
    Ok((out, present))
}

/// Rewrite a stream's hex with `tokens` patched in (preserving `BCO_id` bytes
/// for stride-2 `[BCO_id, token]` tables) and the CRC recomputed.
pub fn rewrite_stream_hex(hexs: &str, tokens: &[u8]) -> Result<String> {
    let blob = hex::decode(hexs)?;
    if blob.len() < HEADER_LEN + 8 {
        bail!("button stream too short");
    }
    let tag = u16::from_be_bytes([blob[0], blob[1]]);
    let inst = u16::from_be_bytes([blob[2], blob[3]]);
    let payload = &blob[6..blob.len() - 2];
    let stride = entry_stride(payload);
    let count = u16::from_be_bytes([payload[6], payload[7]]) as usize;
    if tokens.len() < count {
        bail!("expected {} tokens, got {}", count, tokens.len());
    }
    let mut new_payload = payload.to_vec();
    if stride == 2 {
        for (k, &tok) in tokens[..count].iter().enumerate() {
            new_payload[HEADER_LEN + 2 * k + 1] = tok;
        }
    } else {
        new_payload[HEADER_LEN..HEADER_LEN + count].copy_from_slice(&tokens[..count]);
    }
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

/// Current tokens for Conventional (`long_press=false`) or Trunking (`long_press=true`).
pub fn tokens_for<'a>(tables: &'a [ButtonTable], long_press: bool) -> Option<&'a ButtonTable> {
    let want = if long_press { TAG_BTN_TRK } else { TAG_BTN_CONV };
    tables.iter().find(|t| t.tag == want)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn make_conv_hex() -> String {
        let payload = hex::decode("0000000200070007031f041d601861196225941f8623").unwrap();
        let len = (payload.len() + 2) as u16;
        let mut buf = Vec::new();
        buf.extend_from_slice(&0x0020u16.to_be_bytes());
        buf.extend_from_slice(&0x0000u16.to_be_bytes());
        buf.extend_from_slice(&len.to_be_bytes());
        buf.extend_from_slice(&payload);
        let crc = crc16_ccitt(&payload);
        buf.extend_from_slice(&crc.to_be_bytes());
        hex::encode(buf)
    }

    #[test]
    fn test_token_lookup_by_name_and_hex() {
        assert_eq!(function_token("light"), Some(0x18));
        assert_eq!(function_token("monitor"), Some(0x19));
        assert_eq!(function_token("emergency"), Some(0x1f));
        assert_eq!(function_token("scan"), Some(0x21));
        assert_eq!(function_token("prog"), Some(0x36));
        assert_eq!(function_token("0x21"), Some(0x21));
        assert_eq!(function_token("21"), Some(0x21));
        assert_eq!(function_token("teleport"), None);
    }

    #[test]
    fn test_position_aliases() {
        assert_eq!(position_index("top"), Some(0));
        assert_eq!(position_index("purple"), Some(2));
        assert_eq!(position_index("side3"), Some(4));
        assert_eq!(position_index("pinky"), None);
    }

    #[test]
    fn test_parse_and_rewrite_roundtrip_preserves_bco_and_crc() {
        let conv_hex = make_conv_hex();
        let doc = serde_json::json!({ "streams": [{ "decrypted_hex": conv_hex }] });
        let (tables, present) = parse_tables(&doc).unwrap();
        assert!(present.short && !present.long);
        assert_eq!(tables[0].tokens, vec![0x1f, 0x1d, 0x18, 0x19, 0x25, 0x1f, 0x23]);

        let mut toks = tables[0].tokens.clone();
        toks[4] = 0x21; // side3 (BCO 0x62) -> scan (0x21)
        let new_hex = rewrite_stream_hex(&conv_hex, &toks).unwrap();
        let blob = hex::decode(&new_hex).unwrap();

        let declared = u16::from_be_bytes([blob[4], blob[5]]) as usize;
        assert_eq!(declared + 6, blob.len());
        let crc = u16::from_be_bytes([blob[blob.len() - 2], blob[blob.len() - 1]]);
        assert_eq!(crc16_ccitt(&blob[6..blob.len() - 2]), crc);
        // BCO_id 0x62 preserved at index 4*2, token 0x21 at index 4*2+1
        assert_eq!(blob[6 + HEADER_LEN + 8], 0x62);
        assert_eq!(blob[6 + HEADER_LEN + 9], 0x21);
    }

    #[test]
    fn test_rewrite_rejects_short_token_list() {
        let conv_hex = make_conv_hex();
        assert!(rewrite_stream_hex(&conv_hex, &[0x18]).is_err());
    }
}
