//! Open Astro CLI – Rust implementation (standalone)
//!
//! This binary provides the same core functionality as the Python tools:
//!   * `flash` – perform the secret‑handshake (0x0107) and write the kitchen‑sink
//!     flashcode to partitions 0x81/0x1004 & 0x1006 for both XTS 2500 and XTS 5000.
//!   * `read` – perform a full code‑plug read (partition 0x80) and emit the
//!     captured RCMP packets as JSON lines on stdout.
//!   * `diff` – compare two JSONL capture files (timestamps are ignored).
//!
//! The implementation uses Tokio for async TCP, Clap for argument parsing, and
//! Serde for JSON serialization.  The core RCMP packet format and the Unlock
//! Security LFSR algorithm are re‑implemented in Rust; the logic mirrors the
//! Python reference implementation (`open_astro.protocol.unlock.unlock_response`).
//!
//! The code is deliberately kept minimal to be a solid foundation that can be
//! expanded later (e.g., add PCAP output, integrate with a GUI, etc.).

use anyhow::{anyhow, Result};
use clap::{Parser, Subcommand};

mod rcmp_crc;
mod partition_policy;
mod serial_gate;
mod cpg_codec;
mod flashcode;
mod channel_patch;
mod button_table;
mod scan_link;
mod adp_audit;
mod hdlc;
mod ppp_ipcp;
mod relay;
mod web_ui;
mod desktop_ui;
mod recovery;
mod serial_ppp;
use serde::Serialize;
use std::net::SocketAddr;
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::TcpStream;

/// CLI arguments.
#[derive(Parser)]
#[command(name = "open_astro_cli", version, author, about = "Standalone Rust tool for Astro 25 flashing and code‑plug handling")]
struct Cli {
    /// Host of the virtual/real radio (default 127.0.0.1)
    #[arg(long, default_value = "127.0.0.1")]
    host: String,

    /// TCP port of the RCMP server (default 8002)
    #[arg(long, default_value_t = 8002)]
    port: u16,

    #[command(subcommand)]
    command: Option<Commands>,
}

#[derive(Subcommand)]
enum Commands {
    /// Perform a FLASHcode write (with PartitionPolicy + optional --expect-serial gate).
    Flash {
        #[arg(long)]
        expect_serial: Option<String>,
        #[arg(long, default_value_t = false)]
        unlock_81: bool,
        #[arg(long, default_value = "540408-00078C-6")]
        flashcode: String,
    },
    /// Read the complete code‑plug (partition 0x80) and emit JSON lines.
    Read {},
    /// Diff two JSONL capture files (timestamps ignored).
    Diff {
        file_a: String,
        file_b: String,
    },
    /// Launch the native cross-platform desktop GUI (default when double-clicked).
    Gui {},
    /// Launch the embedded pure-Rust local Web UI (default http://127.0.0.1:8766).
    Web {
        #[arg(long, default_value_t = 8766)]
        port: u16,
    },
    /// Run bidirectional TCP relay (or serial-PPP probe bridge) for Tailscale remote workbench forwarding.
    Relay {
        #[arg(long, default_value = "127.0.0.1:8002")]
        listen: String,
        #[arg(long, default_value = "192.168.128.1:8002")]
        target: String,
        #[arg(long)]
        serial: Option<String>,
    },
    /// Compute Luhn mod-10 FLASHcode from 12 hex nibbles.
    Flashcode {
        #[arg(long, default_value = "000008002410")]
        start: String,
    },
    /// Show or patch conventional button assignments (0x0016 short / 0x0017 long).
    Buttons {
        /// Structural codeplug JSON dump (*_structural.json).
        file: String,
        /// Assignment as BUTTON=FUNCTION (e.g. orange=monitor); repeatable.
        #[arg(long = "set", value_name = "BUTTON=FUNCTION")]
        set: Vec<String>,
        /// Target the long-press (0x0017) table instead of short-press (0x0016).
        #[arg(long, default_value_t = false)]
        long: bool,
        /// List supported controls and function tokens, then exit.
        #[arg(long, default_value_t = false)]
        list: bool,
        /// Write patched JSON in place (default is a dry-run summary).
        #[arg(long, default_value_t = false)]
        write: bool,
    },
    /// Verify PartitionPolicy against a target partition byte (e.g. 0x80, 0x81, 0x82).
    CheckPartition {
        #[arg(long)]
        partition: String,
        #[arg(long, default_value_t = false)]
        unlock_81: bool,
    },
    /// List available serial ports (COMx on Windows, /dev/ttyACM* on Linux).
    Ports {},
    /// Probe native userspace PPP ("CLIENT" -> "CLIENTSERVER" + LCP/IPCP) on a serial port.
    PppProbe {
        #[arg(long)]
        serial: String,
        #[arg(long, default_value_t = serial_ppp::DEFAULT_BAUD)]
        baud: u32,
    },
    /// Detect radio family (Portable XTS/PRC vs Mobile XTL/PM) and verify cross-flash guard.
    CheckFamily {
        #[arg(long)]
        radio_model: String,
        #[arg(long)]
        codeplug_model: Option<String>,
    },
    /// Read-only USB VID/PID boot-mode & recovery triage (Normal / FlashZap / TI OMAP IPL).
    TriageUsb {
        #[arg(long)]
        vid: String,
        #[arg(long)]
        pid: String,
    },
}

/// Simple representation of a captured RCMP packet for JSON output.
#[derive(Serialize)]
struct RcmpPacket {
    direction: String,
    opcode: u16,
    framed_hex: String,
    // Additional fields can be added as needed (e.g., partition, object).
    // Timestamp is omitted for deterministic diffs.
}

/// Send a CRC-16-CCITT framed RCMP packet and verify the response CRC.
async fn tx(stream: &mut TcpStream, opcode: u16, body: &[u8]) -> Result<(u16, Vec<u8>)> {
    let mut payload = opcode.to_be_bytes().to_vec();
    payload.extend_from_slice(body);
    let frame = rcmp_crc::frame_with_crc(&payload);
    stream.write_all(&frame).await?;

    // Read length prefix
    let mut len_bytes = [0u8; 2];
    stream.read_exact(&mut len_bytes).await?;
    let len = u16::from_be_bytes(len_bytes) as usize;
    let mut buf = vec![0u8; len];
    stream.read_exact(&mut buf).await?;
    let clean = rcmp_crc::verify_and_strip_crc(&buf)?;
    if clean.len() < 2 {
        return Err(anyhow!("RCMP response too short ({} bytes)", clean.len()));
    }
    let op = u16::from_be_bytes([clean[0], clean[1]]);
    Ok((op, clean[2..].to_vec()))
}

/// Perform the UnlockSecurity 0x0107 handshake and return true on success.
async fn unlock_security(stream: &mut TcpStream) -> Result<()> {
    // 1️⃣ request seed (tag 0x2011)
    let (op, seed) = tx(stream, 0x0107, &[0x81, 0x20, 0x11, 0x00]).await?;
    if op != 0x8107 {
        return Err(anyhow!("Unexpected opcode {} for seed response", op));
    }
    // 2️⃣ compute LFSR response (same algorithm as Python's unlock_response)
    let resp = unlock_lfsr(&seed)?;
    // 3️⃣ send response
    let (op_ack, _) = tx(stream, 0x0107, &[0x81].iter().chain(resp.iter()).cloned().collect::<Vec<u8>>()).await?;
    if op_ack != 0x8107 {
        return Err(anyhow!("Unlock response not acknowledged"));
    }
    Ok(())
}

/// NextGen10 UnlockSecurity scramble – faithful port of Python's
/// `open_astro.protocol.unlock.unlock_response` (NextGen10.dll `FUN_1000fd89`).
///
/// For each output byte `i` (0..31): base value is `seed[i]`; the keystream is
/// driven by the bits of `seed[31 - i]` (input block read in reverse), bits 7
/// down to 1 — bit 0 is never processed, so the low bit passes through unchanged.
/// For each processed bit `b`: `fb = (in_bit_b) XOR (state >> 9 & 1)`, then
/// `state = (state * 2 + fb) & 0xFFFFFFFF`, and `fb` is XORed into bit `b` of the
/// output byte.
const UNLOCK_INIT_STATE: u32 = 0x51E8_8D21;
const UNLOCK_TAP_BIT: u32 = 9;
const UNLOCK_SEED_LEN: usize = 32;

fn unlock_lfsr(seed: &[u8]) -> Result<Vec<u8>> {
    if seed.len() != UNLOCK_SEED_LEN {
        return Err(anyhow!(
            "seed must be {} bytes, got {}",
            UNLOCK_SEED_LEN,
            seed.len()
        ));
    }
    let mut state: u32 = UNLOCK_INIT_STATE;
    let mut out = vec![0u8; UNLOCK_SEED_LEN];
    for i in 0..UNLOCK_SEED_LEN {
        let mut val = seed[i];
        let in_byte = seed[UNLOCK_SEED_LEN - 1 - i];
        // bits 7..1; bit 0 skipped (matches FUN_1000fd89)
        for b in (1..=7).rev() {
            let fb = ((in_byte >> b) & 1) ^ (((state >> UNLOCK_TAP_BIT) & 1) as u8);
            state = state.wrapping_mul(2).wrapping_add(fb as u32);
            val ^= fb << b;
        }
        out[i] = val;
    }
    Ok(out)
}

/// Perform a write of a flashcode string to partition 0x81, object 0x1006.
async fn write_flashcode(stream: &mut TcpStream, payload: &str, unlock_81: bool) -> Result<()> {
    partition_policy::PartitionPolicy::new(unlock_81).check_write(partition_policy::PART_EEPROM_LOCKED)?;
    // Build RCMP WRITE payload: B (partition) H (object) H (instance) H (length) + data
    // Partition 0x81, object 0x1006, instance 0, length = payload.len()
    let mut body = Vec::new();
    body.push(partition_policy::PART_EEPROM_LOCKED);
    body.extend_from_slice(&0x1006u16.to_be_bytes());
    body.extend_from_slice(&0u16.to_be_bytes()); // instance
    body.extend_from_slice(&(payload.len() as u16).to_be_bytes());
    body.extend_from_slice(payload.as_bytes());
    let (op, _) = tx(stream, 0x0101, &body).await?;
    if op != 0x8101 {
        return Err(anyhow!("Flashcode write not ACKed (opcode 0x{:04X})", op));
    }
    Ok(())
}

/// High‑level flash routine with PartitionPolicy and optional serial gate.
async fn flash_routine(
    host: &str,
    port: u16,
    expect_serial: Option<&str>,
    unlock_81: bool,
    flashcode: &str,
) -> Result<()> {
    partition_policy::PartitionPolicy::new(unlock_81).check_write(partition_policy::PART_EEPROM_LOCKED)?;
    let addr: SocketAddr = format!("{}:{}", host, port).parse()?;
    let mut stream = TcpStream::connect(addr).await?;

    // Session start
    tx(&mut stream, 0x0106, &[0x00]).await?;
    // Identity reads (model, serial 0x81:0x1004, depot, etc.)
    tx(&mut stream, 0x0012, &[]).await?; // model
    let (_op_ser, serial_resp) = tx(&mut stream, 0x0100, &[0x81, 0x10, 0x04, 0x00, 0x00, 0x00, 0x00]).await?;
    if let Some(expected) = expect_serial {
        let actual = serial_gate::extract_serial_ascii(&serial_resp)?;
        serial_gate::verify_expected_serial(&actual, expected)?;
    }

    // Secret handshake
    unlock_security(&mut stream).await?;

    // Write flashcode (actual payload string)
    write_flashcode(&mut stream, flashcode, unlock_81).await?;

    // Session end (commit)
    tx(&mut stream, 0x0106, &[0x01]).await?;
    Ok(())
}

/// Read full code‑plug (partition 0x80) and emit JSON lines.
async fn read_codeplug(host: &str, port: u16) -> Result<()> {
    let addr: SocketAddr = format!("{}:{}", host, port).parse()?;
    let mut stream = TcpStream::connect(addr).await?;
    // Session start & identity (same as flash)
    tx(&mut stream, 0x0106, &[0x00]).await?;
    tx(&mut stream, 0x0012, &[]).await?;
    tx(&mut stream, 0x0011, &[0x00]).await?;
    tx(&mut stream, 0x000F, &[0x00]).await?;
    tx(&mut stream, 0x000F, &[0x10]).await?;

    // Wildcard read for partition 0x80 (object=0, length=0)
    let mut body = Vec::new();
    body.push(0x80u8); // partition
    body.extend_from_slice(&0u16.to_be_bytes()); // object 0
    body.extend_from_slice(&0u16.to_be_bytes()); // instance 0
    body.extend_from_slice(&0u16.to_be_bytes()); // length 0 (wildcard)
    let (op, resp) = tx(&mut stream, 0x0100, &body).await?;
    if op != 0x8100 {
        return Err(anyhow!("Code‑plug read not ACKed (opcode {})", op));
    }
    // The response contains concatenated objects; we split them naively for demo.
    // In a real implementation we would parse the RCMP object headers.
    let pkt = RcmpPacket {
        direction: "IN".to_string(),
        opcode: op,
        framed_hex: hex::encode(&resp),
    };
    println!("{}", serde_json::to_string(&pkt)?);

    // Session end
    tx(&mut stream, 0x0106, &[0x01]).await?;
    Ok(())
}

async fn diff_files(a: &str, b: &str) -> Result<()> {
    // Very simple line‑by‑line diff ignoring timestamps (assumes JSONL lines).
    let content_a = tokio::fs::read_to_string(a).await?;
    let content_b = tokio::fs::read_to_string(b).await?;
    let set_a: std::collections::HashSet<_> = content_a.lines().collect();
    let set_b: std::collections::HashSet<_> = content_b.lines().collect();
    for line in set_a.difference(&set_b) {
        println!("- {}", line);
    }
    for line in set_b.difference(&set_a) {
        println!("+ {}", line);
    }
    Ok(())
}

fn main() -> Result<()> {
    let cli = Cli::parse();
    let cmd = match cli.command {
        Some(c) => c,
        None => Commands::Gui {},
    };
    if matches!(cmd, Commands::Gui {}) {
        match desktop_ui::run_desktop_gui() {
            Ok(()) => return Ok(()),
            Err(err) => {
                eprintln!(
                    "Native GPU GUI unavailable on this display ({}). Falling back to standalone app window...",
                    err
                );
                #[cfg(target_os = "windows")]
                {
                    let edge_launched = [
                        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
                        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
                    ]
                    .iter()
                    .find(|p| std::path::Path::new(p).exists())
                    .and_then(|edge| {
                        std::process::Command::new(edge)
                            .arg("--app=http://127.0.0.1:8766")
                            .spawn()
                            .ok()
                    })
                    .is_some();
                    if !edge_launched {
                        let _ = std::process::Command::new("cmd")
                            .args(["/C", "start", "", "http://127.0.0.1:8766"])
                            .spawn();
                    }
                }
                #[cfg(target_os = "linux")]
                {
                    let _ = std::process::Command::new("xdg-open")
                        .arg("http://127.0.0.1:8766")
                        .spawn();
                }
                let rt = tokio::runtime::Runtime::new()?;
                return rt.block_on(async_main(cli.host, cli.port, Commands::Web { port: 8766 }));
            }
        }
    }
    let rt = tokio::runtime::Runtime::new()?;
    rt.block_on(async_main(cli.host, cli.port, cmd))
}

async fn async_main(host: String, port: u16, cmd: Commands) -> Result<()> {
    match cmd {
        Commands::Gui {} => unreachable!(),
        Commands::Flash {
            expect_serial,
            unlock_81,
            flashcode,
        } => {
            flash_routine(
                &host,
                port,
                expect_serial.as_deref(),
                unlock_81,
                &flashcode,
            )
            .await?;
            eprintln!("✅ Flash completed ({}).", flashcode);
        }
        Commands::Read {} => {
            read_codeplug(&host, port).await?;
        }
        Commands::Diff { file_a, file_b } => {
            diff_files(&file_a, &file_b).await?;
        }
        Commands::Web { port } => {
            web_ui::run_web_server(port).await?;
        }
        Commands::Relay { listen, target, serial } => {
            if let Some(port_name) = serial {
                let pkts = serial_ppp::probe_ppp_serial(&port_name, serial_ppp::DEFAULT_BAUD)?;
                let mut sess = serial_ppp::PppTcpSession::new(8001, 8002, 1);
                let _syn = sess.build_syn_hdlc();
                eprintln!("Serial PPP link probed on {} ({} LCP/IPCP frames)", port_name, pkts.len());
            }
            let listener = relay::bind_relay(&listen).await?;
            eprintln!("Relay listening on {} -> {}", listen, target);
            loop {
                let (client, _) = listener.accept().await?;
                let tgt = target.clone();
                tokio::spawn(async move {
                    let _ = relay::proxy_stream(client, &tgt).await;
                });
            }
        }
        Commands::Flashcode { start } => {
            println!("{}", flashcode::format_flashcode(&start)?);
        }
        Commands::Buttons { file, set, long, list, write } => {
            if list {
                println!("Controls:");
                for (slug, idx, desc) in button_table::BUTTON_POSITIONS {
                    println!("  {:<13} (index {}): {}", slug, idx, desc);
                }
                println!("\nFunctions:");
                for (n, t) in button_table::FUNCTION_TOKENS {
                    println!("  {:<20} : 0x{:02x}", n, t);
                }
                return Ok(());
            }
            let raw = std::fs::read_to_string(&file)?;
            let mut doc: serde_json::Value = serde_json::from_str(&raw)?;
            let (tables, _present) = button_table::parse_tables(&doc)?;
            if set.is_empty() {
                for (slug, idx, desc) in button_table::BUTTON_POSITIONS {
                    let s = button_table::tokens_for(&tables, false).and_then(|t| t.tokens.get(*idx).copied());
                    let l = button_table::tokens_for(&tables, true).and_then(|t| t.tokens.get(*idx).copied());
                    if s.is_some() || l.is_some() {
                        println!("{:<13} {:<26} short={:<18} long={}", slug, desc,
                            s.map(button_table::function_name).unwrap_or_else(|| "-".into()),
                            l.map(button_table::function_name).unwrap_or_else(|| "-".into()));
                    }
                }
                return Ok(());
            }
            for item in &set {
                let Some((slug, func)) = item.split_once('=') else {
                    anyhow::bail!("bad --set '{}' (want BUTTON=FUNCTION)", item);
                };
                let idx = button_table::position_index(slug)
                    .ok_or_else(|| anyhow!("unknown button '{}'", slug))?;
                let token = button_table::function_token(func)
                    .ok_or_else(|| anyhow!("unknown function '{}'", func))?;
                let Some(tbl) = button_table::tokens_for(&tables, long).cloned() else {
                    anyhow::bail!("no {}-press table in {}", if long { "long" } else { "short" }, file);
                };
                if idx >= tbl.tokens.len() {
                    anyhow::bail!("{} is index {} but the table has {} entries", slug, idx, tbl.tokens.len());
                }
                let mut toks = tbl.tokens.clone();
                let before = toks[idx];
                toks[idx] = token;
                let hexs = doc["streams"][tbl.stream_index]["decrypted_hex"]
                    .as_str().ok_or_else(|| anyhow!("stream has no decrypted_hex"))?.to_string();
                let new_hex = button_table::rewrite_stream_hex(&hexs, &toks)?;
                doc["streams"][tbl.stream_index]["decrypted_hex"] = serde_json::json!(new_hex);
                println!("{} ({}): {} -> {}", button_table::BUTTON_POSITIONS[idx].2,
                    if long { "long" } else { "short" },
                    button_table::function_name(before), button_table::function_name(token));
            }
            if write {
                std::fs::write(&file, serde_json::to_string_pretty(&doc)?)?;
                println!("[+] wrote {}", file);
            } else {
                println!("[dry-run] pass --write to persist");
            }
        }
        Commands::CheckPartition { partition, unlock_81 } => {
            let p = u8::from_str_radix(partition.trim_start_matches("0x"), 16)?;
            partition_policy::PartitionPolicy::new(unlock_81).check_write(p)?;
            println!("OK: partition 0x{:02X} write allowed (unlock_81={})", p, unlock_81);
        }
        Commands::Ports {} => {
            for p in serial_ppp::list_serial_ports()? {
                println!("{}", p);
            }
        }
        Commands::PppProbe { serial, baud } => {
            let pkts = serial_ppp::probe_ppp_serial(&serial, baud)?;
            println!("PPP probe received {} frames on {} @ {}", pkts.len(), serial, baud);
        }
        Commands::CheckFamily { radio_model, codeplug_model } => {
            let fam = match codeplug_model {
                Some(ref cm) => flashcode::guard_family_match(&radio_model, cm)?,
                None => flashcode::detect_family_from_model(&radio_model),
            };
            println!("OK: {}", fam);
        }
        Commands::TriageUsb { vid, pid } => {
            let rep = recovery::triage_usb_ids(&vid, &pid);
            println!("USB {}:{} -> {:?}", rep.vid, rep.pid, rep.mode);
            println!("  Mode: {}", rep.summary);
            println!("  Next: {}", rep.next_step);
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::unlock_lfsr;

    // Known-answer vectors generated from the Python reference
    // (open_astro.protocol.unlock.unlock_response).
    #[test]
    fn matches_python_reference() {
        let seq: Vec<u8> = (0u8..32).collect();
        assert_eq!(
            hex::encode(unlock_lfsr(&seq).unwrap()),
            "56357851b4291addc4a7cae702dfe423bacba4a968b1ca45d427d8e720d9c645"
        );
        let aa = vec![0xAAu8; 32];
        assert_eq!(
            hex::encode(unlock_lfsr(&aa).unwrap()),
            "483c32729a8604d4eee8483c32729a8604d4eee8483c32729a8604d4eee8483c"
        );
    }

    #[test]
    fn rejects_wrong_length() {
        assert!(unlock_lfsr(&[0u8; 16]).is_err());
    }
}
