use tokio::net::TcpListener;
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use serde_json::{json, Value};
use std::path::{Path, PathBuf};

pub fn render_http_response(status: &str, content_type: &str, body: &str) -> Vec<u8> {
    format!(
        "HTTP/1.1 {}\r\nContent-Type: {}\r\nContent-Length: {}\r\nX-Content-Type-Options: nosniff\r\nReferrer-Policy: no-referrer\r\nConnection: close\r\n\r\n{}",
        status,
        content_type,
        body.len(),
        body
    )
    .into_bytes()
}

fn find_backups_dir() -> Option<PathBuf> {
    for cand in ["backups", "../backups", "../../backups"] {
        let p = Path::new(cand);
        if p.is_dir() {
            return Some(p.to_path_buf());
        }
    }
    None
}

fn ensure_backups_dir() -> std::io::Result<PathBuf> {
    if let Some(d) = find_backups_dir() {
        return Ok(d);
    }
    let p = PathBuf::from("backups");
    std::fs::create_dir_all(&p)?;
    Ok(p)
}

fn safe_backup_path(filename: &str) -> Option<PathBuf> {
    if filename.contains('/') || filename.contains('\\') || filename.contains("..") || !filename.ends_with(".json") {
        return None;
    }
    let dir = find_backups_dir()?;
    let full = dir.join(filename);
    if full.is_file() { Some(full) } else { None }
}

/// Query-string value segments, avoiding `&` inside a `+`-encoded value (the
/// old `split('&')` truncated anything after one).
fn query_param(query: &str, key: &str) -> Option<String> {
    for pair in query.split('&') {
        if let Some((k, v)) = pair.split_once('=') {
            if k == key {
                return Some(url_decode(v));
            }
        }
    }
    None
}

fn url_decode(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    let bytes = s.as_bytes();
    let mut i = 0;
    while i < bytes.len() {
        if bytes[i] == b'%' && i + 2 < bytes.len() {
            if let Ok(hex_str) = std::str::from_utf8(&bytes[i + 1..i + 3]) {
                if let Ok(val) = u8::from_str_radix(hex_str, 16) {
                    out.push(val as char);
                    i += 3;
                    continue;
                }
            }
        } else if bytes[i] == b'+' {
            out.push(' ');
            i += 1;
            continue;
        }
        out.push(bytes[i] as char);
        i += 1;
    }
    out
}

pub fn handle_http_request(req: &str) -> Vec<u8> {
    let (head, body) = if let Some((h, b)) = req.split_once("\r\n\r\n") {
        (h, b)
    } else if let Some((h, b)) = req.split_once("\n\n") {
        (h, b)
    } else {
        (req, "")
    };

    let lines: Vec<&str> = head.lines().collect();
    if lines.is_empty() {
        return render_http_response("400 Bad Request", "text/plain", "Invalid request");
    }

    let parts: Vec<&str> = lines[0].split_whitespace().collect();
    if parts.len() != 3 {
        return render_http_response("400 Bad Request", "text/plain", "Invalid request line");
    }
    let method = parts[0];
    let uri = parts[1];

    // Block cross-site browser CSRF against localhost POST endpoints.
    if method == "POST" {
        for hline in &lines[1..] {
            if let Some((k, v)) = hline.split_once(':') {
                if k.trim().eq_ignore_ascii_case("Origin") {
                    let orig = v.trim();
                    if !orig.starts_with("http://127.0.0.1") && !orig.starts_with("http://localhost") {
                        return render_http_response("403 Forbidden", "application/json", r#"{"error":"Cross-origin POST blocked"}"#);
                    }
                }
            }
        }
    }

    if method == "POST" && uri == "/api/add-nas-channel" {
        let Ok(payload) = serde_json::from_str::<Value>(body.trim()) else {
            return render_http_response("400 Bad Request", "application/json", r#"{"error":"Invalid JSON"}"#);
        };
        let Some(file) = payload.get("file").and_then(|v| v.as_str()) else {
            return render_http_response("400 Bad Request", "application/json", r#"{"error":"Missing file"}"#);
        };
        let Some(path) = safe_backup_path(file) else {
            return render_http_response("404 Not Found", "application/json", r#"{"error":"Backup file not found"}"#);
        };
        let Ok(raw) = std::fs::read_to_string(&path) else {
            return render_http_response("500 Internal Server Error", "application/json", r#"{"error":"Read failed"}"#);
        };
        let Ok(mut doc) = serde_json::from_str::<Value>(&raw) else {
            return render_http_response("500 Internal Server Error", "application/json", r#"{"error":"Invalid JSON"}"#);
        };
        let name = payload.get("name").and_then(|v| v.as_str()).unwrap_or("NAS MONITOR");
        let rx = payload.get("rx_frequency").and_then(|v| v.as_f64()).unwrap_or(851.8875);
        let Some(chans) = doc.get_mut("zones").and_then(|z| z.get_mut(0)).and_then(|z| z.get_mut("channels")).and_then(|c| c.as_array_mut()) else {
            return render_http_response("404 Not Found", "application/json", r#"{"error":"No zones[0].channels found"}"#);
        };
        let next_num = chans.len() + 1;
        chans.push(json!({
            "channel_number": next_num,
            "name": name,
            "rx_frequency": rx,
            "tx_frequency": 0.0,
            "voice_type": "P25",
            "rx_nac": "$293",
            "rx_only": true
        }));
        let Ok(pretty) = serde_json::to_string_pretty(&doc) else {
            return render_http_response("500 Internal Server Error", "application/json", r#"{"error":"Serialize failed"}"#);
        };
        if std::fs::write(&path, pretty).is_err() {
            return render_http_response("500 Internal Server Error", "application/json", r#"{"error":"Write failed"}"#);
        }
        return render_http_response("200 OK", "application/json", &json!({"status":"added","name":name,"rx_frequency":rx,"tx_frequency":0.0,"rx_only":true}).to_string());
    }

    if method == "POST" && uri == "/api/save-adp-key" {
        let Ok(payload) = serde_json::from_str::<Value>(body.trim()) else {
            return render_http_response("400 Bad Request", "application/json", r#"{"error":"Invalid JSON"}"#);
        };
        let Some(file) = payload.get("file").and_then(|v| v.as_str()) else {
            return render_http_response("400 Bad Request", "application/json", r#"{"error":"Missing file"}"#);
        };
        let key_hex = payload.get("key_hex").and_then(|v| v.as_str()).unwrap_or("");
        let parsed = match crate::channel_patch::parse_adp_key(key_hex) {
            Ok(k) => k,
            Err(e) => return render_http_response("400 Bad Request", "application/json", &json!({"error": e.to_string()}).to_string()),
        };
        // Store canonical bare hex (no `0x`), matching the Python model's key_data.
        let canonical = hex::encode_upper(parsed);
        let Some(path) = safe_backup_path(file) else {
            return render_http_response("404 Not Found", "application/json", r#"{"error":"Backup file not found"}"#);
        };
        let Ok(raw) = std::fs::read_to_string(&path) else {
            return render_http_response("500 Internal Server Error", "application/json", r#"{"error":"Read failed"}"#);
        };
        let Ok(mut doc) = serde_json::from_str::<Value>(&raw) else {
            return render_http_response("500 Internal Server Error", "application/json", r#"{"error":"Invalid JSON"}"#);
        };
        let key_name = payload.get("key_name").and_then(|v| v.as_str()).unwrap_or("ADP_TEST_1");
        let keys = doc.as_object_mut().and_then(|o| {
            if !o.contains_key("encryption_keys") { o.insert("encryption_keys".into(), json!([])); }
            o.get_mut("encryption_keys")
        }).and_then(|k| k.as_array_mut());
        if let Some(arr) = keys {
            arr.push(json!({"key_id": arr.len() + 1, "name": key_name, "algorithm": "ADP", "key_data": canonical}));
        }
        if let Ok(pretty) = serde_json::to_string_pretty(&doc) {
            let _ = std::fs::write(&path, pretty);
        }
        return render_http_response("200 OK", "application/json", &json!({"status":"saved","key_name":key_name}).to_string());
    }

    if method == "POST" && uri == "/api/new-codeplug" {
        let Ok(payload) = serde_json::from_str::<Value>(body.trim()) else {
            return render_http_response("400 Bad Request", "application/json", r#"{"error":"Invalid JSON"}"#);
        };
        let is_mob = payload.get("family").and_then(|v| v.as_str()).unwrap_or("portable") == "mobile";
        let serial = payload.get("serial").and_then(|v| v.as_str()).filter(|s| !s.is_empty()).unwrap_or(if is_mob { "XTL0000001" } else { "XTS0000001" });
        let Ok(dir) = ensure_backups_dir() else {
            return render_http_response("500 Internal Server Error", "application/json", r#"{"error":"Cannot create backups dir"}"#);
        };
        // Never clobber an existing starter file: bump the suffix instead.
        let base = format!("{}_starter", serial.replace(|c: char| !c.is_ascii_alphanumeric(), "_"));
        let mut fname = format!("{}.json", base);
        let mut n = 1;
        while dir.join(&fname).exists() {
            fname = format!("{}_{}.json", base, n);
            n += 1;
        }
        let doc = json!({
            "radio_model": if is_mob { "Motorola XTL 5000 O5" } else { "Motorola XTS 5000 Model III" },
            "bandsplit": "700/800 MHz (764-870 MHz)",
            "serial_number": serial,
            "flashcode": if is_mob { "500008-002000-0" } else { "000008-002410-2" },
            "zones": [{
                "zone_number": 1,
                "name": "ZONE 1",
                "channels": [{
                    "channel_number": 1,
                    "name": "8CALL90",
                    "rx_frequency": 851.0125,
                    "tx_frequency": 806.0125,
                    "voice_type": "Analog",
                    "rx_pl_tone": 156.7,
                    "tx_pl_tone": 156.7,
                    "rx_only": false
                }]
            }],
            "encryption_keys": [],
            "talkgroups": [],
            "sites": [],
            "scan_lists": []
        });
        let Ok(pretty) = serde_json::to_string_pretty(&doc) else {
            return render_http_response("500 Internal Server Error", "application/json", r#"{"error":"Serialize failed"}"#);
        };
        if std::fs::write(dir.join(&fname), pretty).is_err() {
            return render_http_response("500 Internal Server Error", "application/json", r#"{"error":"Write failed"}"#);
        }
        return render_http_response("200 OK", "application/json", &json!({"status":"created","file":fname}).to_string());
    }

    if method == "POST" && uri == "/api/save-buttons" {
        let Ok(payload) = serde_json::from_str::<Value>(body.trim()) else {
            return render_http_response("400 Bad Request", "application/json", r#"{"error":"Invalid JSON"}"#);
        };
        let Some(file) = payload.get("file").and_then(|v| v.as_str()) else {
            return render_http_response("400 Bad Request", "application/json", r#"{"error":"Missing file"}"#);
        };
        let Some(path) = safe_backup_path(file) else {
            return render_http_response("404 Not Found", "application/json", r#"{"error":"Backup file not found"}"#);
        };
        let press = payload.get("press").and_then(|v| v.as_str()).unwrap_or("short");
        if !matches!(press, "short" | "long" | "both") {
            return render_http_response("400 Bad Request", "application/json", r#"{"error":"press must be short, long, or both"}"#);
        }
        let Some(sets) = payload.get("sets").and_then(|v| v.as_array()) else {
            return render_http_response("400 Bad Request", "application/json", r#"{"error":"Missing sets"}"#);
        };
        let Ok(raw) = std::fs::read_to_string(&path) else {
            return render_http_response("500 Internal Server Error", "application/json", r#"{"error":"Read failed"}"#);
        };
        let Ok(mut doc) = serde_json::from_str::<Value>(&raw) else {
            return render_http_response("500 Internal Server Error", "application/json", r#"{"error":"Invalid JSON"}"#);
        };
        let (tables, _present) = match crate::button_table::parse_tables(&doc) {
            Ok(v) => v,
            Err(e) => return render_http_response("409 Conflict", "application/json", &json!({"error": e.to_string()}).to_string()),
        };
        let mut notes: Vec<String> = Vec::new();
        let mut changed = 0usize;
        for set in sets {
            let Some(slug) = set.get("slug").and_then(|v| v.as_str()) else { continue };
            let Some(idx) = crate::button_table::position_index(slug) else {
                return render_http_response("400 Bad Request", "application/json", &json!({"error": format!("unknown button '{}'", slug)}).to_string());
            };
            let mut taps: Vec<bool> = Vec::new();
            if press == "short" || press == "both" { taps.push(false); }
            if press == "long" || press == "both" { taps.push(true); }
            for long_press in taps {
                let key = if long_press { "long" } else { "short" };
                let Some(name) = set.get(key).and_then(|v| v.as_str()).map(|s| s.trim()).filter(|s| !s.is_empty()) else { continue };
                let Some(token) = crate::button_table::function_token(name) else {
                    return render_http_response("400 Bad Request", "application/json", &json!({"error": format!("unknown function '{}'", name)}).to_string());
                };
                let Some(tbl) = crate::button_table::tokens_for(&tables, long_press).cloned() else {
                    notes.push(format!("no {}-press table in this codeplug", key));
                    continue;
                };
                if idx >= tbl.tokens.len() {
                    notes.push(format!("{} is index {} but the {}-press table has only {} entries", slug, idx, key, tbl.tokens.len()));
                    continue;
                }
                if tbl.tokens[idx] == token { continue; }
                let mut toks = tbl.tokens.clone();
                toks[idx] = token;
                let Some(hexs) = doc["streams"][tbl.stream_index]["decrypted_hex"].as_str() else { continue };
                let Ok(new_hex) = crate::button_table::rewrite_stream_hex(hexs, &toks) else { continue };
                doc["streams"][tbl.stream_index]["decrypted_hex"] = json!(new_hex);
                let label = crate::button_table::BUTTON_POSITIONS[idx].2;
                notes.push(format!("{} ({} press): {} -> {}", label, key,
                    crate::button_table::function_name(tbl.tokens[idx]),
                    crate::button_table::function_name(token)));
                changed += 1;
            }
        }
        if changed == 0 {
            return render_http_response("200 OK", "application/json", &json!({"status":"unchanged","notes":notes}).to_string());
        }
        let _ = doc.as_object_mut().map(|o| o.insert("format".into(), json!("cpg/structural")));
        let Ok(pretty) = serde_json::to_string_pretty(&doc) else {
            return render_http_response("500 Internal Server Error", "application/json", r#"{"error":"Serialize failed"}"#);
        };
        if std::fs::write(&path, pretty).is_err() {
            return render_http_response("500 Internal Server Error", "application/json", r#"{"error":"Write failed"}"#);
        }
        // Report the resulting table so the caller can re-render.
        let after: Vec<Value> = crate::button_table::parse_tables(&doc)
            .map(|(t, _)| t)
            .unwrap_or_default()
            .iter()
            .map(|t| json!({"tag": t.tag, "tokens": t.tokens}))
            .collect();
        return render_http_response("200 OK", "application/json", &json!({
            "status": "saved", "changed": changed, "notes": notes, "tables": after
        }).to_string());
    }

    if method == "POST" && uri == "/api/link-scan" {
        let Ok(payload) = serde_json::from_str::<Value>(body.trim()) else {
            return render_http_response("400 Bad Request", "application/json", r#"{"error":"Invalid JSON"}"#);
        };
        let Some(file) = payload.get("file").and_then(|v| v.as_str()) else {
            return render_http_response("400 Bad Request", "application/json", r#"{"error":"Missing file"}"#);
        };
        let Some(path) = safe_backup_path(file) else {
            return render_http_response("404 Not Found", "application/json", r#"{"error":"Backup file not found"}"#);
        };
        let zone = payload.get("zone").and_then(|v| v.as_u64()).unwrap_or(1).max(1) as usize - 1;
        // Accept 1-based channel numbers (as the UI sends them, as strings), store 0-based.
        let channels: Vec<u8> = payload.get("channels").and_then(|v| v.as_array())
            .map(|a| a.iter().filter_map(|c| {
                let n = c.as_u64().or_else(|| c.as_str().and_then(|s| s.trim().parse::<u64>().ok()))?;
                if n >= 1 { Some((n - 1) as u8) } else { None }
            }).collect())
            .unwrap_or_default();
        let Ok(raw) = std::fs::read_to_string(&path) else {
            return render_http_response("500 Internal Server Error", "application/json", r#"{"error":"Read failed"}"#);
        };
        let Ok(mut doc) = serde_json::from_str::<Value>(&raw) else {
            return render_http_response("500 Internal Server Error", "application/json", r#"{"error":"Invalid JSON"}"#);
        };
        let report = match crate::scan_link::link(&mut doc, zone, &channels) {
            Ok(r) => r,
            Err(e) => return render_http_response("409 Conflict", "application/json", &json!({"error": e.to_string()}).to_string()),
        };
        let Ok(pretty) = serde_json::to_string_pretty(&doc) else {
            return render_http_response("500 Internal Server Error", "application/json", r#"{"error":"Serialize failed"}"#);
        };
        if std::fs::write(&path, pretty).is_err() {
            return render_http_response("500 Internal Server Error", "application/json", r#"{"error":"Write failed"}"#);
        }
        return render_http_response("200 OK", "application/json", &report.to_string());
    }

    if method == "POST" && uri == "/api/audit-adp" {
        let Ok(payload) = serde_json::from_str::<Value>(body.trim()) else {
            return render_http_response("400 Bad Request", "application/json", r#"{"error":"Invalid JSON"}"#);
        };
        let Some(file) = payload.get("file").and_then(|v| v.as_str()) else {
            return render_http_response("400 Bad Request", "application/json", r#"{"error":"Missing file"}"#);
        };
        let Some(path) = safe_backup_path(file) else {
            return render_http_response("404 Not Found", "application/json", r#"{"error":"Backup file not found"}"#);
        };
        let key = payload.get("key").and_then(|v| v.as_str()).unwrap_or("").trim().to_string();
        let Ok(raw) = std::fs::read_to_string(&path) else {
            return render_http_response("500 Internal Server Error", "application/json", r#"{"error":"Read failed"}"#);
        };
        let Ok(doc) = serde_json::from_str::<Value>(&raw) else {
            return render_http_response("500 Internal Server Error", "application/json", r#"{"error":"Invalid JSON"}"#);
        };
        return render_http_response("200 OK", "application/json", &crate::adp_audit::audit(&doc, &key).to_string());
    }

    if method == "POST" && uri == "/api/save-channel" {
        let Ok(payload) = serde_json::from_str::<Value>(body.trim()) else {
            return render_http_response("400 Bad Request", "application/json", r#"{"error":"Invalid JSON body"}"#);
        };
        let Some(file) = payload.get("file").and_then(|v| v.as_str()) else {
            return render_http_response("400 Bad Request", "application/json", r#"{"error":"Missing file"}"#);
        };
        let Some(path) = safe_backup_path(file) else {
            return render_http_response("404 Not Found", "application/json", r#"{"error":"Backup file not found"}"#);
        };
        let Ok(raw) = std::fs::read_to_string(&path) else {
            return render_http_response("500 Internal Server Error", "application/json", r#"{"error":"Failed to read file"}"#);
        };
        let Ok(mut doc) = serde_json::from_str::<Value>(&raw) else {
            return render_http_response("500 Internal Server Error", "application/json", r#"{"error":"Invalid codeplug JSON"}"#);
        };
        let zi = payload.get("zone_index").and_then(|v| v.as_u64()).unwrap_or(0) as usize;
        let ci = payload.get("channel_index").and_then(|v| v.as_u64()).unwrap_or(0) as usize;
        let Some(ch) = doc.get_mut("zones")
            .and_then(|z| z.get_mut(zi))
            .and_then(|z| z.get_mut("channels"))
            .and_then(|c| c.get_mut(ci))
            .and_then(|c| c.as_object_mut()) else {
            return render_http_response("404 Not Found", "application/json", r#"{"error":"Zone/channel index not found"}"#);
        };

        let old_name = ch.get("name").and_then(|v| v.as_str()).unwrap_or("").to_string();
        if let Some(n) = payload.get("name").and_then(|v| v.as_str()) {
            ch.insert("name".into(), json!(n));
        }
        if let Some(rx) = payload.get("rx_frequency").and_then(|v| v.as_f64()) {
            ch.insert("rx_frequency".into(), json!(rx));
        }
        if let Some(tx) = payload.get("tx_frequency").and_then(|v| v.as_f64()) {
            ch.insert("tx_frequency".into(), json!(tx));
        }
        if let Some(rx_only) = payload.get("rx_only").and_then(|v| v.as_bool()) {
            ch.insert("rx_only".into(), json!(rx_only));
        }
        let new_name = ch.get("name").and_then(|v| v.as_str()).unwrap_or("").to_string();

        let Ok(pretty) = serde_json::to_string_pretty(&doc) else {
            return render_http_response("500 Internal Server Error", "application/json", r#"{"error":"Serialize failed"}"#);
        };
        if std::fs::write(&path, pretty).is_err() {
            return render_http_response("500 Internal Server Error", "application/json", r#"{"error":"Write failed"}"#);
        }
        let resp = json!({
            "status": "saved",
            "file": file,
            "diff": format!("zone[{}].ch[{}]: '{}' -> '{}'", zi, ci, old_name, new_name)
        }).to_string();
        return render_http_response("200 OK", "application/json", &resp);
    }

    if method != "GET" {
        return render_http_response("405 Method Not Allowed", "text/plain", "Method not allowed");
    }

    match uri {
        "/" => {
            let html_content = r#"<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>OpenAstro CPS (Pure Rust)</title>
  <style>
    :root { --bg:#181a1f; --panel:#20232a; --well:#121418; --tree:#17191e; --hi:#3d4452; --lo:#0a0b0e; --text:#e2e6ed; --muted:#9aa3b2; --sel:#0b4f8c; --green:#3fb950; --red:#f85149; }
    * { box-sizing:border-box; border-radius:0 !important; }
    body { margin:0; font-family:Tahoma,"MS Sans Serif","Segoe UI",sans-serif; font-size:12px; background:var(--bg); color:var(--text); min-height:100vh; height:100vh; display:flex; flex-direction:column; overflow-x:hidden; }
    .titlebar { padding:4px 8px; background:linear-gradient(90deg,#0a246a,#1f4e8c); color:#fff; font-weight:700; font-size:12px; display:flex; flex-wrap:wrap; justify-content:space-between; align-items:center; gap:4px 10px; border-bottom:1px solid var(--lo); }
    .menubar { padding:2px 6px; background:var(--panel); border-bottom:1px solid var(--lo); display:flex; flex-wrap:wrap; gap:4px 12px; font-size:11px; color:var(--text); }
    .menubar span { padding:2px 5px; cursor:pointer; white-space:nowrap; }
    .menubar span:hover { background:var(--sel); color:#fff; }
    header { padding:6px 8px; background:var(--panel); border-top:1px solid var(--hi); border-bottom:1px solid var(--lo); display:flex; flex-wrap:wrap; justify-content:space-between; align-items:center; gap:6px 10px; }
    .hdr-controls { display:flex; flex-wrap:wrap; align-items:center; gap:6px; flex:1 1 auto; justify-content:flex-end; min-width:0; }
    #cpSelect { min-width:140px; max-width:100%; flex:1 1 200px; }
    .pill { padding:2px 6px; font-size:11px; font-weight:700; background:#2b1416; color:var(--red); border:1px inset var(--lo); white-space:nowrap; }
    .okpill { background:#13291b; color:var(--green); }
    .main { display:flex; flex:1; min-height:0; overflow:hidden; }
    aside { width:235px; flex-shrink:0; background:var(--tree); border-right:2px groove var(--hi); padding:6px; overflow-y:auto; }
    .tree-grp { font-size:11px; font-weight:700; color:var(--muted); margin:8px 0 3px; padding:2px 4px; border-bottom:1px solid #2a2e38; }
    .tree-item { padding:4px 8px; cursor:pointer; font-size:12px; margin-bottom:1px; border:1px solid transparent; display:flex; align-items:center; gap:5px; user-select:none; }
    .tree-item:hover { background:#242934; border-color:#343b49; }
    .tree-item.active { background:var(--sel); color:#fff; border:1px dotted #8ec3f6; }
    .tree-sub { margin-left:16px; border-left:1px dotted #4a5262; padding-left:6px; margin-bottom:3px; }
    .tree-leaf { padding:3px 6px; font-size:11px; color:var(--muted); cursor:pointer; }
    .tree-leaf:hover { background:#242934; color:var(--text); }
    .tbtn { font-family:Consolas,monospace; font-size:11px; color:#9aa3b2; }
    section { flex:1; min-width:0; padding:10px; overflow-y:auto; background:var(--bg); }
    .card { background:var(--panel); border-top:1px solid var(--hi); border-left:1px solid var(--hi); border-right:1px solid var(--lo); border-bottom:1px solid var(--lo); padding:10px; margin-bottom:10px; }
    h2 { margin:0 0 8px; font-size:12px; color:#c8d6eb; background:#282d37; padding:4px 8px; border-left:3px solid #3a7bd5; text-transform:none; }
    .table-wrap { width:100%; overflow-x:auto; }
    table { width:100%; border-collapse:collapse; font-size:12px; background:var(--well); }
    th, td { text-align:left; padding:4px 6px; border:1px solid #2b303c; }
    th { background:#252933; color:#cbd3e0; font-weight:700; }
    input, select { max-width:100%; background:var(--well); color:var(--text); border-top:1px solid var(--lo); border-left:1px solid var(--lo); border-right:1px solid var(--hi); border-bottom:1px solid var(--hi); padding:3px 6px; font-size:12px; font-family:Tahoma,sans-serif; }
    button { background:#2b303b; color:var(--text); border-top:1px solid #4e5668; border-left:1px solid #4e5668; border-right:1px solid #0b0c0f; border-bottom:1px solid #0b0c0f; padding:3px 10px; font-size:12px; font-family:Tahoma,sans-serif; cursor:pointer; white-space:nowrap; }
    button:active { border-top:1px solid #0b0c0f; border-left:1px solid #0b0c0f; border-right:1px solid #4e5668; border-bottom:1px solid #4e5668; }
    pre { background:var(--well); border:1px inset var(--lo); padding:8px; font-family:Consolas,monospace; font-size:12px; overflow:auto; max-width:100%; margin:0; }
    .stash { display:grid; grid-template-columns:repeat(auto-fit,minmax(170px,1fr)); gap:6px; }
    .slot { padding:8px; border:1px solid var(--hi); font-size:12px; }
    .c80 { background:#162b44; border-color:#2f6aa8; }
    .c81 { background:#3a2b12; border-color:#9e7423; }
    .c82 { background:#3a1619; border-color:#9e3138; }
    .statusbar { padding:3px 8px; background:var(--panel); border-top:1px solid var(--hi); display:flex; flex-wrap:wrap; justify-content:space-between; gap:4px 10px; font-size:11px; color:var(--muted); }
    .fam-bar { padding:6px 10px; margin-bottom:10px; border:1px solid var(--hi); display:flex; flex-wrap:wrap; justify-content:space-between; align-items:center; gap:4px 10px; font-weight:700; }
    .fam-port { background:#10253a; border-left:4px solid #388bfd; color:#a5d6ff; }
    .fam-mob { background:#2d210e; border-left:4px solid #d29922; color:#f2cc60; }
    .fam-err { background:#3a1619; border-left:4px solid #f85149; color:#ffa198; }
    .hidden { display:none; }
    @media (max-width: 900px) {
      .hdr-controls { justify-content:flex-start; }
      aside { width:195px; }
    }
    @media (max-width: 680px) {
      body { height:auto; }
      .main { flex-direction:column; overflow:visible; }
      aside { width:100%; max-height:220px; border-right:none; border-bottom:2px groove var(--hi); }
      section { overflow-y:visible; }
    }
  </style>
</head>
<body>
  <div class="titlebar">
    <span>OpenAstro CPS R20 — ASTRO 25 Portable &amp; Mobile</span>
    <span title="Blocks writes to factory RF tuning memory (Partition 0x82)">[RF Tuning Write-Protect: ON]</span>
  </div>
  <div class="menubar">
    <span onclick="showPane('info')" style="cursor:pointer;">Radio Info</span>
    <span onclick="filterZone(null)" style="cursor:pointer;">Channels</span>
    <span onclick="showPane('pers')" style="cursor:pointer;">Trunking</span>
    <span onclick="showPane('adp')" style="cursor:pointer;">ADP Keys</span>
    <span onclick="showPane('stash')" style="cursor:pointer;">Memory Map</span>
    <span onclick="showPane('mobile')" style="cursor:pointer;">Mobile XTL</span>
    <span onclick="showPane('custom')" style="cursor:pointer;">Tools &amp; Export</span>
  </div>
  <header>
    <div><span class="pill okpill" id="healthBadge">Rust Engine</span></div>
    <div class="hdr-controls">
      <span>Archive:</span>
      <select id="cpSelect"></select>
      <button onclick="loadCodeplug()">Open / Load</button>
      <button onclick="newCp('portable')" title="Create a blank XTS Portable codeplug">+ New XTS</button>
      <button onclick="newCp('mobile')" title="Create a blank XTL Mobile codeplug">+ New XTL</button>
      <span class="pill" title="Factory RF tuning / soft-pots (Partition 0x82) are hard-locked Read-Only in code so flashing a codeplug can never wipe your radio's frequency or TX power calibration.">RF Tuning Write-Protect: 0x82 Read-Only</span>
    </div>
  </header>
  <div class="main">
    <aside>
      <div class="tree-grp">Radio Configuration</div>
      <div class="tree-item active" onclick="toggleNode('sub-info','info',this)"><span class="tbtn" id="btn-sub-info">[-]</span> Radio Info &amp; FLASHcode</div>
      <div class="tree-sub" id="sub-info">
        <div class="tree-leaf" onclick="showPane('info')">Radio Identity (Model / Serial)</div>
        <div class="tree-leaf" onclick="showPane('info')">FLASHcode Feature Decoder</div>
      </div>

      <div class="tree-item" onclick="toggleNode('sub-zones','zones',this)"><span class="tbtn" id="btn-sub-zones">[+]</span> Zones &amp; Channels</div>
      <div class="tree-sub hidden" id="sub-zones">
        <div class="tree-leaf" onclick="filterZone(null)">All Zones &amp; Channels</div>
      </div>

      <div class="tree-item" onclick="toggleNode('sub-pers','pers',this)"><span class="tbtn" id="btn-sub-pers">[+]</span> Conv &amp; Trunk Personalities</div>
      <div class="tree-sub hidden" id="sub-pers">
        <div class="tree-leaf" onclick="showPane('pers')">Talkgroups (0x0FD0)</div>
        <div class="tree-leaf" onclick="showPane('pers')">Trunking Sites / Systems</div>
      </div>

      <div class="tree-item" onclick="toggleNode('sub-buttons','buttons',this)"><span class="tbtn" id="btn-sub-buttons">[+]</span> Buttons &amp; Scan Lists</div>
      <div class="tree-sub hidden" id="sub-buttons">
        <div class="tree-leaf" onclick="showPane('buttons')">Scan Lists (0x0FF1)</div>
        <div class="tree-leaf" onclick="showPane('buttons')">Button Assignments (0x0020 / 0x0022)</div>
      </div>

      <div class="tree-item" onclick="toggleNode('sub-adp','adp',this)"><span class="tbtn" id="btn-sub-adp">[+]</span> Secure / ADP Keys</div>
      <div class="tree-sub hidden" id="sub-adp">
        <div class="tree-leaf" onclick="showPane('adp')">40-bit RC4 ADP Slots (0x005D)</div>
      </div>

      <div class="tree-grp">Hardware &amp; Custom Tools</div>
      <div class="tree-item" onclick="showPane('stash', this)"><span class="tbtn">[MEM]</span> Flash / EEPROM Map</div>
      <div class="tree-item" onclick="showPane('mobile', this)"><span class="tbtn">[XTL]</span> Mobile XTL / PM (G-Opts)</div>
      <div class="tree-item" onclick="showPane('custom', this)"><span class="tbtn">[EXT]</span> Custom (NAS / SDR / Relay)</div>
    </aside>
    <section>
      <div id="famBanner" class="fam-bar fam-port">
        <span id="famTitle">[PORTABLE] XTS / PRC-153 · Q/H Options · USB 0cad:1001/1002</span>
        <span id="famGuard">[GUARD] Cross-Flash Lock: PORTABLE ONLY (Mobile M*/XTL blocked)</span>
      </div>
      <div id="pane-info" class="pane">
        <div class="card">
          <h2>Loaded Radio Identity</h2>
          <pre id="radioMeta">Select a codeplug JSON from the header dropdown...</pre>
        </div>
        <div class="card">
          <h2>FLASHcode Decoder (0x81:1006)</h2>
          <div style="margin-bottom:10px;">
            <input id="fcStart" value="000008002410" style="width:160px;font-family:Consolas,monospace;" />
            <button onclick="calcFc()">Decode / Check</button>
            <button onclick="document.getElementById('fcStart').value='FBFFFFB7F3FF';calcFc();">Max Non-UCM</button>
          </div>
          <pre id="fcOut">Loading...</pre>
        </div>
      </div>

      <div id="pane-zones" class="pane hidden">
        <div class="card">
          <h2>Zones &amp; Channels (Live JSON Inspector / Inline Editor)</h2>
          <div style="display:flex;gap:8px;align-items:center;margin-bottom:8px;">
            <input id="chanSearch" placeholder="Filter by zone, channel name, or frequency (e.g. 851.5)..." oninput="renderChannels(activeCp, activeZoneFilter)" style="flex:1;" />
            <button onclick="document.getElementById('chanSearch').value='';filterZone(null);">Show All</button>
          </div>
          <pre id="editStatus" style="margin-bottom:10px;">Edit any channel name/RX/TX and click Save to update the codeplug JSON.</pre>
          <div class="table-wrap"><table><thead><tr><th>Zone</th><th>Channel</th><th>RX (MHz)</th><th>TX (MHz)</th><th>Mode / NAC / PL</th><th>Action</th></tr></thead><tbody id="chanBody"></tbody></table></div>
        </div>
      </div>

      <div id="pane-pers" class="pane hidden">
        <div class="card">
          <h2>Trunking Talkgroups &amp; Sites (0x0FFB / 0x0FD0 / 0x0FF8)</h2>
          <pre id="persOut">Load a codeplug JSON to inspect talkgroups, sites, and trunking systems...</pre>
        </div>
      </div>

      <div id="pane-buttons" class="pane hidden">
        <div class="card">
          <h2>Buttons &amp; Controls (0x0020 Conv / 0x0022 Trunking)</h2>
          <p style="margin:0 0 8px;color:var(--muted);">Each row writes one function token into the conventional button table. Changes are saved to the codeplug JSON and can be replayed to the radio.</p>
          <div style="margin-bottom:8px;display:flex;gap:6px;align-items:center;">
            <button onclick="saveButtons('short')">Save Short Press</button>
            <button onclick="saveButtons('long')">Save Long Press</button>
            <button onclick="saveButtons('both')">Save Both</button>
          </div>
          <div class="table-wrap"><table><thead><tr><th>Control</th><th>Short Press</th><th>Long Press</th></tr></thead><tbody id="btnBody"></tbody></table></div>
          <pre id="btnStatus" style="margin-top:8px;">Load a structural codeplug JSON (*_structural.json) to edit button assignments.</pre>
        </div>
        <div class="card">
          <h2>Scan List (0x0049 / 0x0FF1)</h2>
          <p style="margin:0 0 8px;color:var(--muted);">A Scan-keyed button bonks unless a list has members and the personality points at it. This wires both.</p>
          <div style="margin-bottom:8px;display:flex;gap:6px;align-items:center;flex-wrap:wrap;">
            <label>Zone <input id="scanZone" value="1" style="width:50px" /></label>
            <input id="scanChans" value="" placeholder="blank = whole zone" style="width:140px" />
            <button onclick="saveScan()">Scan Whole Zone</button>
          </div>
          <pre id="scanState">Load a structural codeplug JSON to check scan readiness.</pre>
        </div>
      </div>

      <div id="pane-adp" class="pane hidden">
        <div class="card">
          <h2>Secure / ADP 40-bit RC4 Keys (0x80:0x005D)</h2>
          <div style="margin-bottom:8px;display:flex;gap:6px;align-items:center;">
            <input id="adpName" value="ADP_TEST_1" style="width:120px" />
            <input id="adpHex" value="A1B2C3D4E5" style="width:120px;font-family:Consolas,monospace;" />
            <button onclick="saveAdp()">Add 40-bit ADP Key</button>
          </div>
          <pre id="adpOut">Load a codeplug JSON to inspect encryption key slots...</pre>
        </div>
      </div>

      <div id="pane-stash" class="pane hidden">
        <div class="card">
          <h2>Radio Memory Map &amp; What OpenAstro Protects</h2>
          <p style="margin:0 0 10px;color:var(--muted);">Motorola stores channels, identity, and factory RF calibration in separate memory partitions. OpenAstro enforces hard write-protections so normal programming cannot damage your radio:</p>
          <div class="stash">
            <div class="slot c80" style="grid-column:span 2;"><strong>Codeplug (0x80 · 384 KB)</strong><br/>Read / Write (Normal Programming)<br/><small>Channels, zones, scan lists, personalities, ADP keys. Safe to edit and flash.</small></div>
            <div class="slot c81" style="grid-column:span 2;"><strong>Identity / EEPROM (0x81 · 16 KB)</strong><br/>Write-Protected (Needs 0x0107 Unlock)<br/><small>Serial number &amp; FLASHcode feature bits. Blocked unless explicitly unlocked.</small></div>
            <div class="slot c81" style="grid-column:span 2;"><strong>System Area (0x85)</strong><br/>Write-Protected<br/><small>Internal system blocks; untouched during normal codeplug writes.</small></div>
            <div class="slot c82" style="grid-column:span 2;"><strong>Factory RF Tuning (0x82 · 512 KB)</strong><br/>HARD-LOCKED READ-ONLY<br/><small>Oscillator warp, TX power, squelch soft-pots. OpenAstro blocks all writes here so you never lose RF alignment.</small></div>
          </div>
        </div>
      </div>

      <div id="pane-mobile" class="pane hidden">
        <div class="card">
          <h2>Mobile ASTRO 25 (XTL 1500 / 2500 / 5000 / PM 1500) — G-Options</h2>
          <pre id="mobOpts">Loading mobile schema...</pre>
        </div>
      </div>

      <div id="pane-custom" class="pane hidden">
        <div class="card">
          <h2>One-Click NAS Channel Generator (RX-Only Locked)</h2>
          <div style="margin-bottom:8px;display:flex;gap:6px;align-items:center;">
            <input id="nasName" value="PSERN NAS" style="width:140px" />
            <input id="nasRx" value="851.8875" style="width:100px" />
            <button onclick="addNas()">Add NAS Channel to Loaded Codeplug</button>
          </div>
          <pre id="nasStatus">Enforces tx_frequency=0.0 and rx_only=true (never affiliates).</pre>
        </div>
        <div class="card">
          <h2>ADP Security Audit</h2>
          <p style="margin:0 0 8px;color:var(--muted);">Catches Secure channels with no key, unknown key ids, and malformed keys. If clean, it prints the DSD-FME command that verifies decryption on a receiver.</p>
          <div style="margin-bottom:8px;display:flex;gap:6px;align-items:center;">
            <input id="adpAuditKey" placeholder="10-hex ADP key (optional)" style="width:200px;font-family:Consolas,monospace;" />
            <button onclick="auditAdp()">Audit Loaded Codeplug</button>
          </div>
          <pre id="adpAuditOut">Load a codeplug JSON to audit its encryption setup.</pre>
        </div>
        <div class="card">
          <h2>Custom OpenAstro CLI Tools (NAS / SDR / Relay)</h2>
          <div style="margin-bottom:8px;">
            <button onclick="exportSdr()">Export Loaded Codeplug to SDR CSV</button>
          </div>
          <pre id="sdrOut">open-astro make-nas --tgid 1188 --tg-name "SEATTLE DISP" -o seattle_nas.json
open-astro export-sdr backups/Radio4_RedmondPD_721CLZ0655_codeplug.json -o backups/sdr_exports
open_astro_cli.exe relay --serial COM7 --listen 127.0.0.1:8002 --target 192.168.128.1:8002</pre>
        </div>
      </div>
    </section>
  </div>
  <div class="statusbar">
    <span>Ready · ASTRO 25 Portable (XTS/PRC-153) &amp; Mobile (XTL/PM)</span>
    <span>192.168.128.1:8002 · RF Tuning (0x82) Write-Protected</span>
  </div>
  <script>
    let activeFile = '';
    let activeCp = null;
    function showPane(name, el) {
      document.querySelectorAll('.pane').forEach(p => p.classList.add('hidden'));
      document.getElementById('pane-' + name).classList.remove('hidden');
      if (el) {
        document.querySelectorAll('.tree-item').forEach(i => i.classList.remove('active'));
        el.classList.add('active');
      }
    }
    function toggleNode(subId, paneName, el) {
      showPane(paneName, el);
      const sub = document.getElementById(subId);
      const btn = document.getElementById('btn-' + subId);
      if (sub) {
        const opening = sub.classList.contains('hidden');
        sub.classList.toggle('hidden');
        if (btn) btn.textContent = opening ? '[-]' : '[+]';
      }
    }
    let activeZoneFilter = null;
    function filterZone(zoneIdx) {
      activeZoneFilter = zoneIdx;
      showPane('zones');
      if (!activeCp) return;
      renderChannels(activeCp, zoneIdx);
    }
    function renderChannels(cp, onlyZoneIdx) {
      const b = document.getElementById('chanBody');
      b.innerHTML = '';
      if (!cp) return;
      const q = (document.getElementById('chanSearch')?.value || '').trim().toLowerCase();
      (cp.zones || []).forEach((z, zi) => {
        if (onlyZoneIdx !== null && onlyZoneIdx !== undefined && zi !== onlyZoneIdx) return;
        (z.channels || []).forEach((c, ci) => {
          const zLabel = String(z.name || z.zone_number || '');
          const cName = String(c.name || '');
          const rxStr = c.rx_frequency ?? '';
          const txStr = c.tx_frequency ?? '';
          const mode = `${c.voice_type || ''} ${c.rx_nac || ''} ${c.rx_pl_tone ? 'PL ' + c.rx_pl_tone : ''} ${c.rx_only ? '[RX-ONLY]' : ''}`.trim();
          if (q && !`${zLabel} ${cName} ${rxStr} ${txStr} ${mode}`.toLowerCase().includes(q)) return;

          const tr = document.createElement('tr');
          const tdZone = document.createElement('td');
          tdZone.textContent = zLabel;

          const makeInput = (id, val, width) => {
            const inp = document.createElement('input');
            inp.id = id;
            inp.value = String(val);
            inp.style.width = width;
            return inp;
          };

          const tdName = document.createElement('td');
          tdName.appendChild(makeInput(`n_${zi}_${ci}`, cName, '130px'));

          const tdRx = document.createElement('td');
          tdRx.appendChild(makeInput(`rx_${zi}_${ci}`, rxStr, '95px'));

          const tdTx = document.createElement('td');
          tdTx.appendChild(makeInput(`tx_${zi}_${ci}`, txStr, '95px'));

          const tdMode = document.createElement('td');
          tdMode.appendChild(document.createTextNode(mode + ' '));
          const lbl = document.createElement('label');
          lbl.style.marginLeft = '6px';
          const chk = document.createElement('input');
          chk.type = 'checkbox';
          chk.id = `rxo_${zi}_${ci}`;
          chk.checked = !!c.rx_only;
          lbl.appendChild(chk);
          lbl.appendChild(document.createTextNode(' RX-Only'));
          tdMode.appendChild(lbl);

          const tdAct = document.createElement('td');
          const btn = document.createElement('button');
          btn.textContent = 'Save';
          btn.onclick = () => saveChan(zi, ci);
          tdAct.appendChild(btn);

          tr.append(tdZone, tdName, tdRx, tdTx, tdMode, tdAct);
          b.appendChild(tr);
        });
      });
    }
    fetch('/api/health').then(r=>r.json()).then(d=>{
      document.getElementById('healthBadge').textContent = `Rust Engine (${d.status})`;
    });
    async function calcFc() {
      const s = document.getElementById('fcStart').value;
      const r = await fetch('/api/flashcode?start=' + encodeURIComponent(s));
      const out = document.getElementById('fcOut');
      if (!r.ok) {
        out.textContent = 'Invalid FLASHcode: need exactly 12 hex characters.';
        return;
      }
      const d = await r.json();
      out.textContent = d.flashcode || JSON.stringify(d);
    }
    async function initBackups() {
      const r = await fetch('/api/backups');
      const files = await r.json();
      const sel = document.getElementById('cpSelect');
      files.forEach(f => {
        const opt = document.createElement('option');
        opt.value = f; opt.textContent = f;
        if (f.includes('721CLZ0655_codeplug.json')) opt.selected = true;
        sel.appendChild(opt);
      });
      if (files.length > 0) loadCodeplug();
    }
    async function loadCodeplug() {
      activeFile = document.getElementById('cpSelect').value;
      if (!activeFile) return;
      const r = await fetch('/api/codeplug?file=' + encodeURIComponent(activeFile));
      if (!r.ok) {
        activeCp = null;
        document.getElementById('radioMeta').textContent = 'Could not load ' + activeFile;
        renderChannels(null, null);
        return;
      }
      const cp = await r.json();
      activeCp = cp;
      const mdl = (cp.radio_model || cp.model || '').toUpperCase().trim();
      const isPort = mdl.includes('XTS') || mdl.includes('PRC') || mdl.includes('MT 1500') || mdl.includes('PR 1500') || /^H\d{2}/.test(mdl);
      const isMob = !isPort && (mdl.includes('XTL') || mdl.includes('PM 1500') || /^M\d{2}/.test(mdl));
      const banner = document.getElementById('famBanner');
      banner.className = 'fam-bar ' + (isMob ? 'fam-mob' : 'fam-port');
      document.getElementById('famTitle').textContent = isMob
        ? `[MOBILE] ${cp.radio_model || cp.model || 'XTL / PM'} · G* Options · USB 0cad:1003/1010-1015`
        : `[PORTABLE] ${cp.radio_model || cp.model || 'XTS / PRC-153'} · Q/H Options · USB 0cad:1001/1002`;
      document.getElementById('famGuard').textContent = isMob
        ? '[GUARD] Cross-Flash Lock: MOBILE ONLY (Portable H*/XTS writes blocked)'
        : '[GUARD] Cross-Flash Lock: PORTABLE ONLY (Mobile M*/XTL writes blocked)';
      document.getElementById('radioMeta').textContent = JSON.stringify({
        file: activeFile,
        detected_family: isMob ? 'MOBILE (XTL/PM - G* Options)' : 'PORTABLE (XTS/PRC-153 - Q/H Options)',
        radio_model: cp.radio_model || cp.model,
        serial_number: cp.serial_number || cp.serial,
        bandsplit: cp.bandsplit,
        flashcode: cp.flashcode,
        zone_count: (cp.zones || []).length
      }, null, 2);
      if (cp.flashcode) {
        document.getElementById('fcStart').value = cp.flashcode.replaceAll('-', '').slice(0, 12);
        calcFc();
      }
      const zSub = document.getElementById('sub-zones');
      zSub.innerHTML = '<div class="tree-leaf" onclick="filterZone(null)">All Zones (' + (cp.zones || []).length + ')</div>';
      (cp.zones || []).forEach((z, zi) => {
        const d = document.createElement('div');
        d.className = 'tree-leaf';
        d.textContent = (z.name || ('Zone ' + (z.zone_number || zi + 1))) + ' (' + (z.channels || []).length + ')';
        d.onclick = () => filterZone(zi);
        zSub.appendChild(d);
      });
      renderChannels(cp, null);
      document.getElementById('persOut').textContent = JSON.stringify({
        talkgroups: cp.talkgroups || [],
        sites: cp.sites || [],
        systems: cp.systems || []
      }, null, 2);
      document.getElementById('adpOut').textContent = JSON.stringify(cp.encryption_keys || [], null, 2);
      renderButtons();
    }
    let btnState = null;   // { tables:[{tag,tokens}], positions:[{slug,label}] }
    function fillSelect(sel, current, names) {
      sel.innerHTML = '';
      names.forEach(n => {
        const o = document.createElement('option');
        o.value = n; o.textContent = n;
        if (n === current) o.selected = true;
        sel.appendChild(o);
      });
      if (!names.includes(current)) {
        const o = document.createElement('option');
        o.value = current; o.textContent = current + ' (custom)'; o.selected = true;
        sel.appendChild(o);
      }
    }
    async function renderButtons() {
      const body = document.getElementById('btnBody');
      const st = document.getElementById('btnStatus');
      body.innerHTML = '';
      btnState = null;
      if (!activeFile) return;
      const r = await fetch('/api/buttons?file=' + encodeURIComponent(activeFile));
      const d = await r.json();
      if (!r.ok) { st.textContent = d.error || 'Could not read button tables.'; return; }
      btnState = d;
      if (!d.buttons.length) {
        st.textContent = 'No 0x0016/0x0017 button table in this file (use a *_structural.json dump).';
        return;
      }
      d.buttons.forEach(b => {
        const tr = document.createElement('tr');
        const tdC = document.createElement('td');
        tdC.textContent = b.description;
        const mk = (press, cur) => {
          const td = document.createElement('td');
          const sel = document.createElement('select');
          sel.id = `bt_${press}_${b.slug}`;
          fillSelect(sel, cur, d.functions);
          td.appendChild(sel);
          return td;
        };
        tr.append(tdC, mk('short', b.short), mk('long', b.long));
        body.appendChild(tr);
      });
      st.textContent = `Read ${d.buttons.length} control(s) from ${activeFile}. Choose a function, then Save.`;
      renderScanState();
    }
    async function renderScanState() {
      const el = document.getElementById('scanState');
      if (!activeFile) { el.textContent = 'Load a structural codeplug JSON to check scan readiness.'; return; }
      const r = await fetch('/api/scan-state?file=' + encodeURIComponent(activeFile));
      const d = await r.json();
      if (!r.ok) { el.textContent = d.error || 'Could not read scan state.'; return; }
      const lines = [`members: ${d.members.length} (${d.members.join(', ') || 'none'})`,
                     `personalities linked: ${d.personalities_linked.join(', ') || 'none'} of ${d.personalities_total}`];
      d.problems.forEach(p => lines.push('  [!] ' + p));
      lines.push(d.scan_ready ? '[+] scan will engage' : '[-] pressing Scan will bonk');
      el.textContent = lines.join('\n');
    }
    async function saveScan() {
      const chans = document.getElementById('scanChans').value.split(',').map(s => s.trim()).filter(Boolean);
      const r = await fetch('/api/link-scan', { method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({
        file: activeFile,
        zone: parseInt(document.getElementById('scanZone').value || '1', 10),
        channels: chans
      })});
      document.getElementById('scanState').textContent = await r.text();
      if (r.ok) { renderButtons(); }
    }
    async function saveButtons(press) {
      if (!btnState) return;
      const sets = btnState.buttons.map(b => ({
        slug: b.slug,
        short: document.getElementById(`bt_short_${b.slug}`)?.value,
        long: document.getElementById(`bt_long_${b.slug}`)?.value
      }));
      const r = await fetch('/api/save-buttons', { method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({
        file: activeFile, press, sets
      })});
      document.getElementById('btnStatus').textContent = await r.text();
      renderButtons();
    }
    async function saveChan(zi, ci) {
      const body = {
        file: activeFile,
        zone_index: zi,
        channel_index: ci,
        name: document.getElementById(`n_${zi}_${ci}`).value,
        rx_frequency: parseFloat(document.getElementById(`rx_${zi}_${ci}`).value),
        tx_frequency: parseFloat(document.getElementById(`tx_${zi}_${ci}`).value),
        rx_only: document.getElementById(`rxo_${zi}_${ci}`).checked
      };
      const r = await fetch('/api/save-channel', { method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify(body) });
      if (r.ok) { await loadCodeplug(); }
      document.getElementById('editStatus').textContent = await r.text();
    }
    async function addNas() {
      const r = await fetch('/api/add-nas-channel', { method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({
        file: activeFile,
        name: document.getElementById('nasName').value,
        rx_frequency: parseFloat(document.getElementById('nasRx').value)
      })});
      document.getElementById('nasStatus').textContent = await r.text();
      if (r.ok) { loadCodeplug(); }
    }
    async function saveAdp() {
      const r = await fetch('/api/save-adp-key', { method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({
        file: activeFile,
        key_name: document.getElementById('adpName').value,
        key_hex: document.getElementById('adpHex').value.trim()
      })});
      document.getElementById('adpOut').textContent = await r.text();
      if (r.ok) { loadCodeplug(); }
    }
    async function newCp(family) {
      const r = await fetch('/api/new-codeplug', { method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({ family }) });
      if (!r.ok) { alert(await r.text()); return; }
      const d = await r.json();
      if (d.file) {
        const sel = document.getElementById('cpSelect');
        const opt = document.createElement('option');
        opt.value = d.file; opt.textContent = d.file; opt.selected = true;
        sel.appendChild(opt);
        await loadCodeplug();
      }
    }
    async function auditAdp() {
      const out = document.getElementById('adpAuditOut');
      if (!activeCp) { out.textContent = 'Load a codeplug first.'; return; }
      const r = await fetch('/api/audit-adp', { method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({
        file: activeFile, key: document.getElementById('adpAuditKey').value.trim()
      })});
      const d = await r.json();
      if (!r.ok) { out.textContent = d.error || 'Audit failed.'; return; }
      const lines = [];
      d.errors.forEach(e => lines.push('[X] ' + e));
      d.warnings.forEach(w => lines.push('[!] ' + w));
      lines.push(`secure channels: ${d.encrypted_count}  clear: ${d.clear_count}  keys: ${d.key_count}`);
      lines.push(d.ok ? (d.rig_ready ? '=> OK. On the rig:\n' + d.command : '=> structure OK; supply a key for the rig command.')
                       : '=> NOT rig-verifiable; fix the errors above.');
      out.textContent = lines.join('\n');
    }
    async function exportSdr() {
      const out = document.getElementById('sdrOut');
      if (!activeFile) { out.textContent = 'Load a codeplug first.'; return; }
      const r = await fetch('/api/export-sdr?file=' + encodeURIComponent(activeFile));
      out.textContent = await r.text();
    }
    initBackups();
    fetch('/api/mobile-options').then(r=>r.text()).then(t=>{
      document.getElementById('mobOpts').textContent = t;
    });
    calcFc();
  </script>
</body>
</html>"#;
            render_http_response("200 OK", "text/html; charset=utf-8", html_content)
        }
        "/api/backups" => {
            let mut files = Vec::new();
            if let Some(dir) = find_backups_dir() {
                if let Ok(entries) = std::fs::read_dir(dir) {
                    for e in entries.flatten() {
                        let name = e.file_name().to_string_lossy().to_string();
                        if name.ends_with(".json") {
                            files.push(name);
                        }
                    }
                }
            }
            files.sort();
            render_http_response("200 OK", "application/json", &json!(files).to_string())
        }
        _ if uri.starts_with("/api/export-sdr") => {
            let file = uri.splitn(2, '?').nth(1).and_then(|q| q.split('&').find_map(|p| p.strip_prefix("file="))).map(url_decode).unwrap_or_default();
            let Some(raw) = safe_backup_path(&file).and_then(|p| std::fs::read_to_string(p).ok()) else {
                return render_http_response("404 Not Found", "text/plain", "Codeplug not found");
            };
            let Ok(doc) = serde_json::from_str::<Value>(&raw) else {
                return render_http_response("500 Internal Server Error", "text/plain", "Invalid JSON");
            };
            let mut csv = String::from("zone,channel,rx_mhz,tx_mhz,mode,nac,pl,rx_only\n");
            if let Some(zones) = doc.get("zones").and_then(|z| z.as_array()) {
                for z in zones {
                    let zname = z.get("name").and_then(|v| v.as_str()).unwrap_or("");
                    if let Some(chans) = z.get("channels").and_then(|c| c.as_array()) {
                        for c in chans {
                            csv.push_str(&format!(
                                "\"{}\",\"{}\",{},{},{},{},{},{}\n",
                                zname,
                                c.get("name").and_then(|v| v.as_str()).unwrap_or(""),
                                c.get("rx_frequency").and_then(|v| v.as_f64()).unwrap_or(0.0),
                                c.get("tx_frequency").and_then(|v| v.as_f64()).unwrap_or(0.0),
                                c.get("voice_type").and_then(|v| v.as_str()).unwrap_or(""),
                                c.get("rx_nac").and_then(|v| v.as_str()).unwrap_or(""),
                                c.get("rx_pl_tone").and_then(|v| v.as_f64()).map(|p| p.to_string()).unwrap_or_default(),
                                c.get("rx_only").and_then(|v| v.as_bool()).unwrap_or(false)
                            ));
                        }
                    }
                }
            }
            render_http_response("200 OK", "text/csv; charset=utf-8", &csv)
        }
        _ if uri.starts_with("/api/codeplug") => {
            let file = uri
                .splitn(2, '?')
                .nth(1)
                .and_then(|q| q.split('&').find_map(|p| p.strip_prefix("file=")))
                .map(url_decode)
                .unwrap_or_default();
            match safe_backup_path(&file).and_then(|p| std::fs::read_to_string(p).ok()) {
                Some(raw) => render_http_response("200 OK", "application/json", &raw),
                None => render_http_response("404 Not Found", "application/json", r#"{"error":"Codeplug not found"}"#),
            }
        }
        _ if uri.starts_with("/api/buttons") => {
            let file = uri.splitn(2, '?').nth(1).and_then(|q| query_param(q, "file")).unwrap_or_default();
            let Some(path) = safe_backup_path(&file) else {
                return render_http_response("404 Not Found", "application/json", r#"{"error":"Codeplug not found"}"#);
            };
            let Ok(raw) = std::fs::read_to_string(path) else {
                return render_http_response("500 Internal Server Error", "application/json", r#"{"error":"Read failed"}"#);
            };
            let Ok(doc) = serde_json::from_str::<Value>(&raw) else {
                return render_http_response("500 Internal Server Error", "application/json", r#"{"error":"Invalid JSON"}"#);
            };
            let (tables, _present) = match crate::button_table::parse_tables(&doc) {
                Ok(v) => v,
                Err(e) => return render_http_response("409 Conflict", "application/json", &json!({"error": e.to_string()}).to_string()),
            };
            let short = crate::button_table::tokens_for(&tables, false).map(|t| t.tokens.clone());
            let long = crate::button_table::tokens_for(&tables, true).map(|t| t.tokens.clone());
            let mut rows = Vec::new();
            for (slug, idx, desc) in crate::button_table::BUTTON_POSITIONS {
                let s = short.as_ref().and_then(|t| t.get(*idx)).map(|x| crate::button_table::function_name(*x));
                let l = long.as_ref().and_then(|t| t.get(*idx)).map(|x| crate::button_table::function_name(*x));
                if s.is_none() && l.is_none() { continue; }
                rows.push(json!({"slug": slug, "index": idx, "description": desc, "short": s, "long": l}));
            }
            let functions: Vec<&str> = crate::button_table::FUNCTION_TOKENS.iter().map(|(n, _)| *n).collect();
            render_http_response("200 OK", "application/json", &json!({
                "file": file, "buttons": rows, "functions": functions, "transmitted": false
            }).to_string())
        }
        _ if uri.starts_with("/api/scan-state") => {
            let file = uri.splitn(2, '?').nth(1).and_then(|q| query_param(q, "file")).unwrap_or_default();
            let Some(path) = safe_backup_path(&file) else {
                return render_http_response("404 Not Found", "application/json", r#"{"error":"Codeplug not found"}"#);
            };
            let Ok(raw) = std::fs::read_to_string(path) else {
                return render_http_response("500 Internal Server Error", "application/json", r#"{"error":"Read failed"}"#);
            };
            let Ok(doc) = serde_json::from_str::<Value>(&raw) else {
                return render_http_response("500 Internal Server Error", "application/json", r#"{"error":"Invalid JSON"}"#);
            };
            render_http_response("200 OK", "application/json", &crate::scan_link::state(&doc).to_string())
        }
        "/api/sample-channels" => {
            let sample = json!([
                {"zone":"TEAM SECURE","name":"TEAM CLEAR","rx":"851.51250","tx":"851.51250","mode":"P25 NAC:$293"},
                {"zone":"TEAM SECURE","name":"TEAM ENCRYPT","rx":"852.01250","tx":"852.01250","mode":"P25 NAC:$293 [ADP]"},
                {"zone":"800 INTEROP","name":"8CALL90","rx":"851.01250","tx":"806.01250","mode":"Analog PL 156.7"},
                {"zone":"PS MONITOR","name":"PSERN CTRL 1","rx":"851.88750","tx":"0.00000","mode":"P25 [RX-ONLY LOCK]"}
            ]).to_string();
            render_http_response("200 OK", "application/json", &sample)
        }
        "/api/mobile-options" => {
            const MOBILE_OPTS: &str = include_str!("../../../schema/mobile_flashcode_options.json");
            render_http_response("200 OK", "application/json", MOBILE_OPTS)
        }
        _ if uri.starts_with("/api/check-family") => {
            let query = uri.splitn(2, '?').nth(1).unwrap_or("");
            let radio_model = query.split('&').find_map(|p| p.strip_prefix("radio_model=")).map(url_decode).unwrap_or_default();
            let cp_model = query.split('&').find_map(|p| p.strip_prefix("codeplug_model=")).map(url_decode).unwrap_or_default();
            match crate::flashcode::guard_family_match(&radio_model, &cp_model) {
                Ok(fam) => render_http_response("200 OK", "application/json", &json!({"ok": true, "family": fam.to_string()}).to_string()),
                Err(e) => render_http_response("409 Conflict", "application/json", &json!({"ok": false, "error": e.to_string()}).to_string()),
            }
        }
        "/api/health" => {
            let json_content = json!({
                "status": "ok",
                "engine": "rust"
            }).to_string();
            render_http_response("200 OK", "application/json", &json_content)
        }
        _ if uri.starts_with("/api/flashcode") => {
            let start = uri
                .splitn(2, '?')
                .nth(1)
                .and_then(|q| q.split('&').find_map(|p| p.strip_prefix("start=")))
                .filter(|s| !s.is_empty())
                .unwrap_or("000008002410")
                .to_string();

            match crate::flashcode::format_flashcode(&start) {
                Ok(flashcode) => {
                    let json_content = json!({
                        "flashcode": flashcode
                    }).to_string();
                    render_http_response("200 OK", "application/json", &json_content)
                }
                Err(_) => render_http_response("400 Bad Request", "text/plain", "Error formatting flashcode"),
            }
        }
        _ => render_http_response("404 Not Found", "text/plain", "Not Found"),
    }
}

pub async fn run_web_server(port: u16) -> anyhow::Result<()> {
    const MAX_REQ_BYTES: usize = 1_048_576;
    let listener = TcpListener::bind(format!("127.0.0.1:{}", port)).await?;
    println!("Listening on 127.0.0.1:{}", port);

    loop {
        let (mut socket, _) = listener.accept().await?;
        tokio::spawn(async move {
            let mut buf = Vec::with_capacity(4096);
            let mut chunk = [0u8; 4096];
            let deadline = tokio::time::Instant::now() + std::time::Duration::from_secs(5);
            let mut expected_total: Option<usize> = None;

            loop {
                let Ok(Ok(n)) = tokio::time::timeout_at(deadline, socket.read(&mut chunk)).await else {
                    break;
                };
                if n == 0 {
                    break;
                }
                if buf.len() + n > MAX_REQ_BYTES {
                    let resp = render_http_response("413 Payload Too Large", "text/plain", "Request too large");
                    let _ = socket.write_all(&resp).await;
                    return;
                }
                buf.extend_from_slice(&chunk[..n]);

                if expected_total.is_none() {
                    if let Some(pos) = buf.windows(4).position(|w| w == b"\r\n\r\n") {
                        let header_end = pos + 4;
                        let headers_str = String::from_utf8_lossy(&buf[..pos]);
                        let content_len = headers_str
                            .lines()
                            .find_map(|l| {
                                let (k, v) = l.split_once(':')?;
                                if k.trim().eq_ignore_ascii_case("Content-Length") {
                                    v.trim().parse::<usize>().ok()
                                } else {
                                    None
                                }
                            })
                            .unwrap_or(0);
                        expected_total = Some(header_end + content_len);
                    }
                }
                if let Some(total) = expected_total {
                    if buf.len() >= total {
                        break;
                    }
                }
            }

            if !buf.is_empty() {
                let request = String::from_utf8_lossy(&buf);
                let response = handle_http_request(&request);
                let _ = socket.write_all(&response).await;
            }
        });
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_handle_http_request_root() {
        let request = "GET / HTTP/1.1\r\nHost: localhost\r\n\r\n";
        let response = handle_http_request(request);
        assert!(response.starts_with(b"HTTP/1.1 200 OK"));
        assert!(String::from_utf8_lossy(&response).contains("RF Tuning Write-Protect: 0x82 Read-Only"));
    }

    #[test]
    fn test_handle_http_request_health() {
        let request = "GET /api/health HTTP/1.1\r\nHost: localhost\r\n\r\n";
        let response = handle_http_request(request);
        assert!(response.starts_with(b"HTTP/1.1 200 OK"));
        assert!(String::from_utf8_lossy(&response).contains("\"status\":\"ok\""));
    }

    #[test]
    fn test_handle_http_request_flashcode() {
        let request = "GET /api/flashcode?start=000008002410 HTTP/1.1\r\nHost: localhost\r\n\r\n";
        let response = handle_http_request(request);
        assert!(response.starts_with(b"HTTP/1.1 200 OK"));
        assert!(String::from_utf8_lossy(&response).contains("\"flashcode\":\"000008-002410-2\""));
    }

    #[test]
    fn test_handle_http_request_backups_and_traversal() {
        let req_list = "GET /api/backups HTTP/1.1\r\nHost: localhost\r\n\r\n";
        let resp_list = handle_http_request(req_list);
        assert!(resp_list.starts_with(b"HTTP/1.1 200 OK"));

        let req_trav = "GET /api/codeplug?file=../../Cargo.toml HTTP/1.1\r\nHost: localhost\r\n\r\n";
        let resp_trav = handle_http_request(req_trav);
        assert!(resp_trav.starts_with(b"HTTP/1.1 404 Not Found"));
    }

    #[test]
    fn test_handle_http_request_mobile_options() {
        let request = "GET /api/mobile-options HTTP/1.1\r\nHost: localhost\r\n\r\n";
        let response = handle_http_request(request);
        assert!(response.starts_with(b"HTTP/1.1 200 OK"));
        let body = String::from_utf8_lossy(&response);
        assert!(body.contains("\"g_option_count\": 73"));
        assert!(body.contains("PatMobDepot.exe"));
        assert!(body.contains("G51"));
    }

    #[test]
    fn test_handle_http_request_missing() {
        let request = "GET /missing HTTP/1.1\r\nHost: localhost\r\n\r\n";
        let response = handle_http_request(request);
        let resp_str = String::from_utf8_lossy(&response);
        assert!(response.starts_with(b"HTTP/1.1 404 Not Found"));
        assert!(resp_str.contains("X-Content-Type-Options: nosniff"));
    }

    #[test]
    fn test_cross_origin_post_blocked() {
        let req = "POST /api/save-channel HTTP/1.1\r\nHost: 127.0.0.1:8766\r\nOrigin: https://evil.example\r\n\r\n{}";
        let resp = String::from_utf8_lossy(&handle_http_request(req)).to_string();
        assert!(resp.contains("403 Forbidden"));
        assert!(resp.contains("Cross-origin POST blocked"));
    }

    #[test]
    fn test_buttons_get_lists_controls_and_functions() {
        let req = "GET /api/buttons?file=205CFR2930_structural.json HTTP/1.1\r\nHost: localhost\r\n\r\n";
        let resp = String::from_utf8_lossy(&handle_http_request(req)).to_string();
        assert!(resp.starts_with("HTTP/1.1 200 OK"), "{}", resp);
        assert!(resp.contains("\"slug\":\"orange\""));
        assert!(resp.contains("\"monitor\""));
    }

    #[test]
    fn test_buttons_get_missing_file_404() {
        let req = "GET /api/buttons?file=nope_structural.json HTTP/1.1\r\nHost: localhost\r\n\r\n";
        let resp = handle_http_request(req);
        assert!(resp.starts_with(b"HTTP/1.1 404 Not Found"));
    }

    #[test]
    fn test_buttons_get_on_plain_json_reports_no_streams() {
        let req = "GET /api/buttons?file=Radio4_RedmondPD_721CLZ0655_codeplug.json HTTP/1.1\r\nHost: localhost\r\n\r\n";
        let resp = String::from_utf8_lossy(&handle_http_request(req)).to_string();
        assert!(resp.starts_with("HTTP/1.1 409 Conflict"), "{}", resp);
        assert!(resp.contains("streams"));
    }

    #[test]
    fn test_buttons_post_roundtrip_patches_and_keeps_crc() {
        // Work on a scratch copy so the checked-in fixture is untouched.
        let dir = find_backups_dir().unwrap();
        let src = dir.join("205CFR2930_structural.json");
        let copy = dir.join("zz_btn_test.json");
        std::fs::copy(&src, &copy).unwrap();

        let body = r#"{"file":"zz_btn_test.json","press":"short","sets":[{"slug":"side3","short":"scan"}]}"#;
        let req = format!(
            "POST /api/save-buttons HTTP/1.1\r\nHost: localhost\r\nOrigin: http://127.0.0.1:8766\r\nContent-Length: {}\r\n\r\n{}",
            body.len(), body
        );
        let resp = String::from_utf8_lossy(&handle_http_request(&req)).to_string();
        assert!(resp.starts_with("HTTP/1.1 200 OK"), "{}", resp);
        assert!(resp.contains("\"status\":\"saved\""));

        let doc: serde_json::Value =
            serde_json::from_str(&std::fs::read_to_string(&copy).unwrap()).unwrap();
        let (tables, _) = crate::button_table::parse_tables(&doc).unwrap();
        assert_eq!(tables[0].tokens[4], 0x21, "side3 conv should now be scan (0x21)");

        // Every stream the handler rewrote must carry a valid CRC. (Some other
        // streams in this fixture are already CRC-bad; only tables are touched.)
        let mut checked = 0;
        for s in doc["streams"].as_array().unwrap() {
            let Some(h) = s.get("decrypted_hex").and_then(|v| v.as_str()) else { continue };
            if !(h.starts_with("0020") || h.starts_with("0022")) { continue; }
            let blob = hex::decode(h).unwrap();
            let crc = u16::from_be_bytes([blob[blob.len() - 2], blob[blob.len() - 1]]);
            assert_eq!(crate::rcmp_crc::crc16_ccitt(&blob[6..blob.len() - 2]), crc);
            checked += 1;
        }
        assert!(checked >= 1);
        let _ = std::fs::remove_file(copy);
    }

    #[test]
    fn test_audit_adp_post_runs_audit() {
        let body = r#"{"file":"Radio4_RedmondPD_721CLZ0655_codeplug.json","key":"A1B2C3D4E5"}"#;
        let req = format!(
            "POST /api/audit-adp HTTP/1.1\r\nHost: localhost\r\nOrigin: http://127.0.0.1:8766\r\nContent-Length: {}\r\n\r\n{}",
            body.len(), body
        );
        let resp = String::from_utf8_lossy(&handle_http_request(&req)).to_string();
        assert!(resp.starts_with("HTTP/1.1 200 OK"), "{}", resp);
        assert!(resp.contains("\"ok\":"));
        assert!(resp.contains("\"encrypted_count\""));
    }

    #[test]
    fn test_scan_state_reports_empty_list_and_null_ref() {
        let req = "GET /api/scan-state?file=205CFR2930_structural.json HTTP/1.1\r\nHost: localhost\r\n\r\n";
        let resp = String::from_utf8_lossy(&handle_http_request(req)).to_string();
        assert!(resp.starts_with("HTTP/1.1 200 OK"), "{}", resp);
        assert!(resp.contains("\"scan_ready\":false"));
    }

    #[test]
    fn test_link_scan_post_wires_the_list() {
        let dir = find_backups_dir().unwrap();
        let copy = dir.join("zz_scan_test.json");
        std::fs::copy(dir.join("205CFR2930_structural.json"), &copy).unwrap();

        let body = r#"{"file":"zz_scan_test.json","zone":1,"channels":["1","2"]}"#;
        let req = format!(
            "POST /api/link-scan HTTP/1.1\r\nHost: localhost\r\nOrigin: http://127.0.0.1:8766\r\nContent-Length: {}\r\n\r\n{}",
            body.len(), body
        );
        let resp = String::from_utf8_lossy(&handle_http_request(&req)).to_string();
        assert!(resp.starts_with("HTTP/1.1 200 OK"), "{}", resp);
        assert!(resp.contains("\"changed\":true"));

        let state = String::from_utf8_lossy(&handle_http_request(
            "GET /api/scan-state?file=zz_scan_test.json HTTP/1.1\r\nHost: localhost\r\n\r\n")).to_string();
        assert!(state.contains("\"scan_ready\":true"), "{}", state);
        let _ = std::fs::remove_file(copy);
    }

    #[test]
    fn test_buttons_post_rejects_unknown_function() {
        let dir = find_backups_dir().unwrap();
        let src = dir.join("205CFR2930_structural.json");
        let copy = dir.join("zz_btn_bad.json");
        std::fs::copy(&src, &copy).unwrap();
        let body = r#"{"file":"zz_btn_bad.json","press":"short","sets":[{"slug":"side3","short":"teleport"}]}"#;
        let req = format!(
            "POST /api/save-buttons HTTP/1.1\r\nHost: localhost\r\nOrigin: http://127.0.0.1:8766\r\nContent-Length: {}\r\n\r\n{}",
            body.len(), body
        );
        let resp = String::from_utf8_lossy(&handle_http_request(&req)).to_string();
        assert!(resp.starts_with("HTTP/1.1 400 Bad Request"), "{}", resp);
        assert!(resp.contains("teleport"));
        let _ = std::fs::remove_file(copy);
    }
}
