# OpenAstro CPS — Master Project Roadmap

> **Single Source of Truth:** Project priorities, verified milestones, native `egui` desktop app plan, Mobile/Portable hardware expansion, and add-on integrations (Meshtastic, NAS, SDR, Relay, MMDVM).

---

## 1. Current Verified Baseline (`v0.2.2` / `master`)

- **Verified Physical Radios:** Motorola **XTS 2500** (`205CFR2930`, `205CMB2249`), **XTS 5000** (`721CLZ0655`, `407CHT0214` VHF), **PRC-153** — live USB-PPP RCMP read/write on Partition `0x80`, dual-personality ADP (`0x0FFB:0/1`), side button mapping (`0x0020`/`0x003C`).
- **Standalone Rust CLI + Dark-Mode Web UI (`rust/open_astro_cli`):** Prebuilt Windows & Linux binaries via GitHub Releases (`SHA256SUMS.txt` + SLSA provenance); hardened `127.0.0.1` Web UI (`web_ui.rs`) with DOM-safe rendering, `Origin` CSRF lock, channel search, `+ New XTS / + New XTL`, NAS builder, ADP key slots, and SDR export.
- **Hardware Safety Locks (Always Enforced):** Partition `0x82` (RF tuning/soft-pots) strictly read-only; Partition `0x81` locked by default (`--unlock-81`); Portable vs. Mobile cross-flash guard (`check-family`); `--expect-serial` identity lock.
- **Clean-Room Compliance & Static RE:** `795 / 795` Portable (`R20`) & Mobile (`R15`) functions analyzed into clean-room specs ([CLEAN_ROOM_COMPLIANCE.md](docs/CLEAN_ROOM_COMPLIANCE.md)); zero vendor binaries or raw decompiles in git.
- **Automated Tests:** `285` Python `pytest` + `36` Rust `cargo test` passing.

---

## 2. Roadmap Epics

### Epic 1: Native Cross-Platform Desktop App (`egui` / `eframe`) — **[IMPLEMENTED]**
*Why: Most radio users expect a real desktop window, not a browser tab. `egui` is 100% pure Rust with zero OS browser/WebKitGTK dependencies, ensuring long-term stability on Windows 11, Fedora/Linux (X11 & Wayland), and macOS.*
- [x] **1.1** Scaffold `eframe` / `egui` native window in `rust/open_astro_cli` (`desktop_ui.rs`) as the default GUI when double-clicked (`gui` subcommand; keeping `open_astro_cli web` for headless/SSH use).
- [x] **1.2** Port sidebar CPS tree, inline channel/zone editor, live search filter, FLASHcode decoder, `0x82` read-only banner, and Portable/Mobile cross-flash lock.
- [x] **1.3** Native OS file-open / save dialogs (`rfd` `.json`) and sync `Cargo.toml` + `pyproject.toml` versions (`0.3.0`). *(Optional PyPI Trusted Publishing remains future release polish.)*

### Epic 2: Mobile (`XTL 1500/2500/5000`, `PM 1500`) & Entry Portable (`XTS 1500 / MT 1500 / PR 1500`)
*See full details in [docs/RADIO_EXPANSION_PLAN.md](docs/RADIO_EXPANSION_PLAN.md). No physical Mobile unit on the bench yet.*
- [x] **2.1** Extract `73` Mobile `G*` FLASHcode options (`schema/mobile_flashcode_options.json`) and `60` hardware strings (`schema/mobile_hardware_map.json`).
- [x] **2.2** Add `--xtl` Mobile profile to `tools/virtual_radio.py` & `tools/mock_radio_capture.py` to test Mobile RCMP read/write before physical hardware arrives.
- [x] **2.3** Map Mobile control heads (`O5`, `M5`, `W3`–`W9`), Dual-Radio, Siren/PA (`DEK`), and RF power tiers in `schema/field_layouts.json` and the `[XTL]` UI panel.
- [ ] **2.4** First physical Mobile bench bring-up: read-only `probe` + full `0x80` / `0x81` / `0x82` (`.tun`) backup before any write.
- [x] **2.5** Verify **XTS 1500 / MT 1500 / PR 1500** model & button-count differences in `schema/field_layouts.json`.

### Epic 3: Add-Ons & Tactical Bridges (Meshtastic, NAS, SDR, Relay, MMDVM)
- [x] **3.1a Meshtastic / LoRa Bridge (Virtual & Exporter):** Implemented `src/open_astro/exporters/meshtastic_bridge.py` + `tests/test_meshtastic_bridge.py` (Meshtastic text beacons, ATAK CoT XML, and virtual loopback framing). *(Live LoRa USB node test on standby for hardware.)*
- [x] **3.2 Non-Affiliate Scan (NAS) Builder:** Safe `rx_only: true` channel/scan-list generator in both CLI and Web UI (guarantees zero accidental TX on trunked/public-safety systems).
- [ ] **3.3 SDR Ecosystem (`DSD-FME`, `SDRTrunk`, RTL-SDR / HackRF):** Existing `export-sdr` CSV/XML exporter; live RTL-SDR/HackRF harness on standby for hardware.
- [ ] **3.4 Remote TCP / Serial Relay (`open_astro_cli relay`):** Implemented in `relay.rs`; live remote bench test on standby.
- [ ] **3.5 MMDVM / LibreP25 / OP25 Homelab Station:** On standby for MMDVM/Pi hardware.
- [x] **3.6 Boot / Recovery Diagnostics (Read-Only Triage):** Implemented `open_astro_cli triage-usb --vid ... --pid ...` (`recovery.rs`) classifying Normal CDC-ACM, Mobile XTL, FlashZap (`0cad:1000`/`10f0`), and TI OMAP IPL (`0451:3f00`/`3f02`).

### Epic 4: Remaining Portable Hardware & Protocol Polish
- [ ] **4.1** Over-the-air ADP voice verification between programmed fleet portables (`852.0125 MHz`) using user-owned keys.
- [ ] **4.2** Confirm `0x0107` (`UnlockSecurity`) live wire profile capture for user-owned `0x81` recovery (never enabled without `--unlock-81`).
- [ ] **4.3** Top concentric toggle switch (`Ø` / `O`) hardware Secure/Clear strapping map.

---

## 3. Operating Rules (Safety & Clean-Room)
1. **Never write to Partition `0x82` (RF Tuning / Soft-Pots).**
2. **Never commit vendor binaries, raw decompiles, System Keys/ASKs, or third-party decryption tools.**
3. **Always back up `0x80` + `0x81` + `0x82` before flashing any new radio model.**
