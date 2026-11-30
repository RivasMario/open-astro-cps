# OpenAstro Radio Expansion Plan (Mobile XTL / PM & Additional Families)

This roadmap covers expanding OpenAstro CPS beyond the currently hardware-verified **XTS 2500 / XTS 5000 / PRC-153** portables—including **Mobile XTL 1500 / 2500 / 5000 & PM 1500** support before a physical mobile unit is on the bench.

---

## 1. Current Coverage vs. Expansion Targets

| Verified Portable Hardware (`XTS 5000`) | Interactive Controls Reference |
|---|---|
| ![Motorola XTS 5000 Portable Radio](images/xts5000_real.jpg) | ![XTS Controls Guide](xts_radio_controls_guide.jpg) |

*(Photo: [Zapacit](https://commons.wikimedia.org/wiki/File:XTS_5000_Motorola_Radio_used_by_Victoria_Police.jpg), CC BY-SA 4.0 via Wikimedia Commons. Mobile `XTL 2500/5000` photo will be added once a physical bench unit is acquired.)*

| Radio Family | Models | Transport | Schema / RE Status | Physical Bench Status |
|---|---|---|---|---|
| **ASTRO 25 Portable** | XTS 2500, XTS 5000, PRC-153 | USB CDC-ACM (`0cad:1001`) / USB-UART | 169 ISH blocks mapped; `Q`/`H` FLASHcode options | **Verified on 3 physical radios** |
| **ASTRO 25 Portable (Entry)** | XTS 1500, MT 1500, PR 1500 | USB CDC-ACM (`0cad:1001`) | Shared `0x80`/`0x81` RCMP + ISH layout; model table check needed | Ready for bench test |
| **ASTRO 25 Mobile** | XTL 1500, XTL 2500, XTL 5000, PM 1500 | USB (`0cad:1003`, `1010`, `1011`, `1014`, `1015`) / RS-232 | `73` `G*` options (`mobile_flashcode_options.json`) + `60` HW strings (`mobile_hardware_map.json`) + `Rdb50c`/`cgIsh10c` RE complete | **No physical mobile unit yet** (simulator + schema ready) |
| **Boot / Recovery Mode** | FlashZap (`0cad:1000`/`10f0`), TI OMAP IPL (`0451:3f00`/`3f02`) | Direct USB | `scripts/99-openastro.rules` updated; protocol parser planned | Future recovery tool |

---

## 2. Testing Mobile (`XTL` / `PM`) Without a Physical Radio Yet

Because no physical XTL/PM mobile unit is on the bench yet, all Mobile work is staged so it stays 100% safe and testable today:
1. **Virtual Radio Simulator (`tools/virtual_radio.py` & `tools/mock_radio_capture.py`):**
   - Add an `--xtl` / `--model "XTL 5000"` profile returning a Mobile `0x81:1004` serial, `0x81:1006` Mobile `G*` FLASHcode, and Mobile `0x0020` control-head ISH layout.
2. **Cross-Flash Lock Testing (`open_astro_cli check-family` & Web UI):**
   - Already enforced in `rust/open_astro_cli/src/flashcode.rs` and `web_ui.rs`: Portable `.json` files cannot flash to Mobile radios and vice versa.
3. **Golden `.json` / `.cpg` Round-Trip Fixtures:**
   - Use `+ New XTL` in the Web UI (`web_ui.rs`) and `schema/mobile_flashcode_options.json` to validate Mobile channel, zone, and `G*` option encoding in `pytest` and `cargo test`.

---

## 3. Phased Engineering Milestones

### Phase E1 — Mobile Control Heads & Hardware Layouts (`schema/field_layouts.json`)
- Map Mobile-specific control head buttons/knobs (`O5`, `M5`, `W3`, `W4`, `W5`, `W7`, `W9`) into `schema/field_layouts.json`.
- Map Mobile-only peripherals: Dual-Radio / Dual-Head routing, Siren / PA (`DEK`), Ignition Sense, and High/Mid/Low mobile RF power tiers.
- Surface control-head selection in the Web UI `[XTL] Mobile XTL / PM (G-Opts)` panel.

### Phase E2 — XTS 1500 / MT 1500 / PR 1500 Verification
- Confirm model string & button count differences (Model I/1.5 displayless vs keypad models) against `schema/field_layouts.json`.
- Verify USB CDC-ACM (`0cad:1001`) detection and safe `0x80` round-trip.

### Phase E3 — First Physical Mobile Bench Bring-Up (Once an XTL/PM Unit Arrives)
1. **Read-Only Discovery First:** Plug in via USB/RS-232, verify `scripts/99-openastro.rules` (`0cad:1003`/`1010`–`1015`), run `open_astro_cli ports` and `open-astro probe`.
2. **Full Backup Before Any Write:** Read and archive `0x80`, `0x81`, and `0x82` (`.tun` RF tuning, strictly read-only).
3. **Verify `0x0020` Control-Head Table & `0x80` Write:** Compare live Mobile `0x0020` bytes against `Batch 8b/8c` findings before enabling Mobile live flashing by default.

### Phase E4 — FlashZap / Recovery & Standalone Desktop Polish
- Optional WebView wrapper (`msedge --app=...` / `wry`) so double-clicking `open_astro_cli.exe` opens a frameless desktop window without browser tabs.
- Read-only FlashZap (`0cad:1000`) / OMAP IPL (`0451:3f00`) diagnostics for bricked-radio triage.
