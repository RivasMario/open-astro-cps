//! ADP security audit for the UI.
//!
//! Advisory: it cannot prove a radio decrypts, but it catches the mistakes that
//! make an encrypted channel mute on air -- Secure with no key assigned, an
//! unknown key id, an empty or wrong-length key body -- and, when clean, prints
//! the DSD-FME command that exercises decryption on a receiver.
//!
//! Mirror of `audit_encryption` / `dsd_fme_command` in
//! `src/open_astro/exporters/sdr_export.py`.

use serde_json::{json, Value};

fn is_digital(ch: &Value) -> bool {
    ch.get("voice_type")
        .and_then(|v| v.as_str())
        .map(|v| {
            let u = v.to_ascii_uppercase();
            u.starts_with("ASTRO") || u.starts_with("P25") || u.starts_with("MIXED")
        })
        .unwrap_or(false)
}

fn slug(v: &str) -> String {
    let s: String = v.chars().map(|c| if c.is_alphanumeric() || c == '-' || c == '_' { c } else { '_' }).collect();
    let t = s.trim_matches('_');
    if t.is_empty() { "codeplug".into() } else { t.into() }
}

fn clean_key(key: &str) -> Result<String, String> {
    let k = key.trim().replace(' ', "");
    if k.is_empty() {
        return Err("key is empty".into());
    }
    let k = k.strip_prefix("0x").or_else(|| k.strip_prefix("0X")).unwrap_or(&k).to_string();
    if k.len() % 2 != 0 {
        return Err(format!("key must be even-length hex ({} chars)", k.len()));
    }
    if !k.chars().all(|c| c.is_ascii_hexdigit()) {
        return Err("key must be hexadecimal".into());
    }
    Ok(k)
}


/// Decrypted payload of every stream with `tag`, in file order.
fn streams_with_tag(doc: &Value, tag: u16) -> Vec<Vec<u8>> {
    let Some(arr) = doc.get("streams").and_then(|v| v.as_array()) else { return Vec::new() };
    let mut out = Vec::new();
    for s in arr {
        let Some(h) = s.get("decrypted_hex").and_then(|v| v.as_str()) else { continue };
        let Ok(b) = hex::decode(h) else { continue };
        if b.len() < 8 || u16::from_be_bytes([b[0], b[1]]) != tag {
            continue;
        }
        out.push(b[6..b.len() - 2].to_vec());
    }
    out
}

/// 0x005D carries `<index:u16> 0000 <body:10>` entries; `*` pads empty slots.
fn keys_from_streams(doc: &Value) -> Vec<u64> {
    let mut ids = Vec::new();
    for p in streams_with_tag(doc, 0x005D) {
        let mut pos = 8;
        let mut slot = 0u64;
        while pos + 14 <= p.len() {
            let body = &p[pos + 4..pos + 14];
            pos += 14;
            slot += 1;
            if body.contains(&0x2A) || !body.iter().all(|b| (32..127).contains(b)) {
                continue;
            }
            ids.push(slot);
        }
    }
    ids
}

/// (strapping, key id) per 0x0FFB record: key id at 26, algorithm at 27.
/// 0x40 ADP / 0x48 secure-ADP -> Selectable/Secure; 0x80/0x88 AES (the fleet has
/// none, and every such record also carries an ADP key, so treat as encrypted).
fn strapping_from_streams(doc: &Value) -> Vec<(&'static str, u64)> {
    let mut out = Vec::new();
    for p in streams_with_tag(doc, 0x0FFB) {
        if p.len() <= 27 {
            continue;
        }
        let (kid, alg) = (p[26] as u64, p[27]);
        let strap = match alg {
            0x48 | 0x88 if kid > 0 => "Secure",
            0x40 | 0x80 if kid > 0 => "Selectable",
            _ => "Clear",
        };
        out.push((strap, kid));
    }
    out
}

/// Audit a codeplug JSON document. Returns the report the UI renders.
pub fn audit(doc: &Value, rig_key: &str) -> Value {
    let mut errors: Vec<String> = Vec::new();
    let mut warnings: Vec<String> = Vec::new();

    let mut key = None;
    if !rig_key.trim().is_empty() {
        match clean_key(rig_key) {
            Ok(k) => {
                if k.len() != 10 {
                    errors.push(format!("rig key must be 10 hex chars (40-bit RC4-ADP), got {}", k.len()));
                } else {
                    key = Some(k);
                }
            }
            Err(e) => errors.push(format!("supplied rig key: {e}")),
        }
    }

    let mut known = std::collections::BTreeSet::new();
    for k in doc.get("encryption_keys").and_then(|v| v.as_array()).cloned().unwrap_or_default() {
        let Some(kid) = k.get("key_id").and_then(|v| v.as_u64()) else { continue };
        known.insert(kid);
        let name = k.get("name").and_then(|v| v.as_str()).unwrap_or("?");
        let body = k.get("key_data").and_then(|v| v.as_str()).unwrap_or("").trim().to_string();
        let body = body.strip_prefix("0x").unwrap_or(&body).to_string();
        if body.is_empty() {
            errors.push(format!("key {kid} ({name}) has an empty key body"));
        } else if body.len() != 10 {
            errors.push(format!("key {kid} ({name}) is not 5 bytes / 10 hex chars"));
        }
    }
    for id in keys_from_streams(doc) {
        known.insert(id);
    }
    let key_count = known.len();

    let mut encrypted: Vec<String> = Vec::new();
    let mut clear: Vec<String> = Vec::new();
    for zone in doc.get("zones").and_then(|v| v.as_array()).cloned().unwrap_or_default() {
        let zname = zone.get("name").and_then(|v| v.as_str()).unwrap_or("?");
        for ch in zone.get("channels").and_then(|v| v.as_array()).cloned().unwrap_or_default() {
            let cname = ch.get("name").and_then(|v| v.as_str()).unwrap_or("?");
            let label = format!("{zname}/{cname}");
            let strap = ch.get("secure_strapping").and_then(|v| v.as_str()).unwrap_or("Clear").trim().to_ascii_lowercase();
            match strap.as_str() {
                "clear" => clear.push(label),
                "secure" | "selectable" => {
                    encrypted.push(label.clone());
                    match ch.get("key_id").and_then(|v| v.as_u64()) {
                        None => errors.push(format!("{label}: strapped Secure with no key assigned (mutes / KEY FAIL)")),
                        Some(kid) if !known.contains(&kid) => errors.push(format!("{label}: references unknown key id {kid}")),
                        Some(_) if is_digital(&ch)
                            && ch.get("rx_nac").and_then(|v| v.as_str()).unwrap_or("").trim().is_empty() =>
                        {
                            warnings.push(format!("{label}: P25 encrypted channel has no NAC"))
                        }
                        _ => {}
                    }
                }
                other => warnings.push(format!("{label}: unknown strapping {other:?}")),
            }
        }
    }

    // Structural dumps have no `zones`; classify their personality records.
    let stream_channels = strapping_from_streams(doc);
    for (n, (strap, kid)) in stream_channels.iter().enumerate() {
        let label = format!("personality {n}");
        match *strap {
            "Clear" => clear.push(label),
            "Secure" => {
                encrypted.push(label.clone());
                if *kid == 0 || !known.contains(kid) {
                    errors.push(format!("{label}: strapped Secure to a key that is not defined ({kid})"));
                }
            }
            _ => encrypted.push(label),
        }
    }

    if known.is_empty() {
        if encrypted.is_empty() {
            warnings.push("codeplug defines no ADP keys and no Secure channels".into());
        } else {
            errors.push("channels are strapped Secure but the codeplug defines no keys".into());
        }
    }

    let ok = errors.is_empty();
    let rig_ready = key.is_some() && ok;
    let command = match (&key, ok) {
        (Some(k), true) => {
            let base = doc.get("serial_number").and_then(|v| v.as_str()).unwrap_or("codeplug");
            let base = slug(base);
            Some(format!("dsd-fme -fp -C {base}_adp_chan_map.csv -K {k} -o {base}_adp_decode.wav   # tune the rig to each frequency; ADP frames decode as voice"))
        }
        _ => None,
    };

    json!({
        "ok": ok,
        "errors": errors,
        "warnings": warnings,
        "encrypted_channels": encrypted,
        "clear_channels": clear,
        "encrypted_count": encrypted.len(),
        "clear_count": clear.len(),
        "key_count": key_count,
        "rig_key_supplied": key.is_some(),
        "rig_ready": rig_ready,
        "channels_from": if doc.get("zones").is_some() { "zones" } else { "streams" },
        "command": command,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn doc(chans: Value, keys: Value) -> Value {
        json!({"serial_number": "205CFR2930", "encryption_keys": keys,
               "zones": [{"name": "ZONE 1", "channels": chans}]})
    }

    #[test]
    fn test_clean_secure_passes_and_builds_command() {
        let d = doc(json!([{"name": "SEC", "voice_type": "ASTRO P25", "secure_strapping": "Secure",
                            "key_id": 1, "rx_nac": "$293"}]),
                    json!([{"key_id": 1, "name": "K1", "key_data": "A1B2C3D4E5"}]));
        let r = audit(&d, "A1B2C3D4E5");
        assert_eq!(r["ok"], true);
        assert_eq!(r["rig_ready"], true);
        assert!(r["command"].as_str().unwrap().contains("-K A1B2C3D4E5"));
    }

    #[test]
    fn test_secure_without_key_id_fails() {
        let d = doc(json!([{"name": "SEC", "voice_type": "ASTRO P25", "secure_strapping": "Secure"}]),
                    json!([{"key_id": 1, "name": "K1", "key_data": "A1B2C3D4E5"}]));
        let r = audit(&d, "A1B2C3D4E5");
        assert_eq!(r["ok"], false);
        assert!(r["errors"][0].as_str().unwrap().contains("no key assigned"));
    }

    #[test]
    fn test_unknown_key_id_fails() {
        let d = doc(json!([{"name": "SEC", "secure_strapping": "Secure", "key_id": 7}]),
                    json!([{"key_id": 1, "name": "K1", "key_data": "A1B2C3D4E5"}]));
        assert_eq!(audit(&d, "A1B2C3D4E5")["ok"], false);
    }

    #[test]
    fn test_empty_and_short_key_bodies_fail() {
        for body in ["", "A1B2"] {
            let d = doc(json!([{"name": "SEC", "secure_strapping": "Secure", "key_id": 1}]),
                        json!([{"key_id": 1, "name": "K1", "key_data": body}]));
            assert_eq!(audit(&d, "A1B2C3D4E5")["ok"], false, "body {body:?}");
        }
    }

    #[test]
    fn test_secure_with_no_keys_at_all_fails() {
        let d = doc(json!([{"name": "SEC", "secure_strapping": "Secure", "key_id": 1}]), json!([]));
        let r = audit(&d, "");
        assert_eq!(r["ok"], false);
    }

    #[test]
    fn test_wrong_length_rig_key_fails_without_mutating_channels() {
        let d = doc(json!([{"name": "CLR", "secure_strapping": "Clear"}]),
                    json!([{"key_id": 1, "name": "K1", "key_data": "A1B2C3D4E5"}]));
        let r = audit(&d, "A1B2");
        assert_eq!(r["ok"], false);
        assert_eq!(r["rig_ready"], false);
    }
}
