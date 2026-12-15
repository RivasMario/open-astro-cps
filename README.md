# OpenAstro CPS

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.9+](https://img.shields.io/badge/python-3.9+-blue.svg)](https://www.python.org/downloads/)
[![Platform](https://img.shields.io/badge/platform-Windows%20%7C%20Fedora%20%2F%20Linux%20%7C%20macOS-lightgrey.svg)]()

> 🧭 **Working on this project (human or AI)? Start here:**
> **[docs/HANDOFF_RCMP_LIVE.md](docs/HANDOFF_RCMP_LIVE.md)** (current state, how-to,
> open work) and the **[docs index](docs/README.md)** (which docs are current,
> reference, historical, or unverified).

> ### Project status (2026-12-14) — where this actually is
>
> **Read the two status boards first:** [decode status](docs/decode_status_report.html) and
> [feature coverage](docs/feature_coverage_report.html). Serve them with
> `docs/serve.ps1` (defaults to `http://127.0.0.1:8900/`) and open the two pages. No login, no build.
>
> **The short version:** the codeplug model, the editors, the transport and the safety locks all work.
> **Decode coverage is the ceiling** — 4 of 153 object tags have a field layout, so 8 of the 48 features
> the original software offers are implemented. The other 40 are not started or read-only.
>
> **Working** (proven against a virtual radio, previously against hardware):
> * **Editors and transport.** Channel, button and scan editors in the web UI, the desktop app and the CLI.
>   Read and write over RCMP; a 152-object write session plus read-back verifies clean against
>   `tools/virtual_radio.py`, which faithfully cuts read-acks to the real 248-byte MTU.
> * **Scan that engages.** A Scan key was never the problem — a null personality pointer plus an empty
>   member list is. `open-astro scan-link` fills the list, writes the zone cursor and plants the pointer.
>   Omit `--channels` and it scans the whole zone.
> * **Safety locks.** `0x82` RF tuning is hard read-only, `0x81` needs an explicit unlock, Portable/Mobile
>   cross-flash is blocked, and `--expect-serial` gates a flash on identity.
> * **ADP, read and audited.** Keys decode from `0x005D`, strapping from key id at 26 / algorithm at 27, and
>   an audit fails on a Secure channel with no key. `tools/decode_check.py` refuses a bench session whose
>   channel map or key cannot work.
> * **Mobile and Depot schemas.** 73 `G*` options, 60 hardware strings, control heads `O5 M5 W3-W9`, USB
>   triage for the mobile PIDs. Depot's menu surface, control tokens and `0x001B` multiplexer are documented.
> * **Tests.** 62 Rust, 332 Python, all offline.
>
> **Not done, and known:**
> * **Two radios cannot decrypt.** `407CHT0214` (32 Secure channels) and `721CLZ0655` (55) carry no `0x005D`
>   key table at all. The audit fails them loudly rather than pretending.
> * **Signalling is untouched** — MDC, Quik-Call II, Singletone, DTMF, Phone, NAT and the alias lists.
> * **Firmware work is untouched** — Flash Radio, UCM upgrade, CBI, Program Auth Code. The `0x0107` wire
>   bytes remain unconfirmed behind `WIRE_PROFILE_CONFIRMED = False`.
> * **No Mobile radio has ever been attached.** Everything Mobile is schema-level.
> * **No hardware since 2026-12-02.** The Windows box is down; every claim above is offline.
>
> ### On not needing the decompilation
>
> Most of this arrived by reading the codeplug as data — diffing backups, replaying captures, matching a
> known-good radio against a broken one — with no function decompiled to do it. That works, and it is why the
> channel editor, the button tables and the scan wiring exist at all. It also has a clear ceiling: an object
> whose bytes are carried untouched is only *known by tag*, which is the four-versus-153 number above.
>
> Full capability parity is the goal, so the decomp has to cover everything — not a subset. Field layouts are
what break the tag-only ceiling, and that extractor now works: `tools/patport_field_layouts.py` disassembles
each block builder and reads all **5,904 `AddField` calls across all 169 builders**. An emulator was tried
first and abandoned after it died on the SEH prologue, on `__chkstk` moving ESP, and on an object slot that
reads back as a size; the static sweep needs none of that.

**What that does and does not give yet:** the constants turn out to be bitstream **field ids**, not byte
offsets — a 35-byte record's ids run past 14,000. `tools/build_field_ids.py` splits them: 1,955 belong to a
single block (that object's own fields), 104 low ids are boilerplate shared across many blocks. That gives
every block's field order and list, which is the reference an editor and the byte-mapping pass both need, but
not the bytes themselves: the lengths are register expressions, so a live layout table has to supply them.
`tools/layout_sheet.py 0x<tag>` prints a block's ids beside real payloads to work one out by hand.

The four decoded tags are still the only four an editor can name a field in. Signalling tables (MDC,
Quik-Call, Singletone, DTMF, aliases) and the firmware paths have no field work started.

> **Offline `.cpg` Decode & Tooling:** 169 ISH codeplug block types mapped across Portable (`Q`/`H` options)
> and Mobile (`73` `G*` options), roundtripping to JSON, YAML, and CSV.

**OpenAstro CPS** is an open-source codeplug engine, format converter, and serial programming toolkit for **Motorola ASTRO 25** radios:
* **Motorola XTS 2500** (Model I, Model II, Model III)
* **Motorola PRC-153 IISR** (Integrated Intra-Squad Radio)
* **Motorola XTS 5000**
* **Motorola XTS 1500 / MT1500 / PR1500**
* **Motorola XTL 5000 / XTL 2500 Mobile Radios**

### Visual Hardware & UI Examples

| Real Motorola XTS 5000 Portable | OpenAstro Dark-Mode CPS Web UI |
|---|---|
| ![Motorola XTS 5000 Portable Radio](docs/images/xts5000_real.jpg) | ![OpenAstro Dark-Mode CPS Web UI](docs/images/openastro_webui_dark.png) |

*XTS 5000 photo: [Zapacit](https://commons.wikimedia.org/wiki/File:XTS_5000_Motorola_Radio_used_by_Victoria_Police.jpg), [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/) via Wikimedia Commons. See also: [Interactive Controls & Screen Icon Guide](docs/radio_controls_guide.html) ([visual card](docs/xts_radio_controls_guide.jpg)).*

---

## 🎯 Motivation

Proprietary radio programming software (CPS) has historically been:
* Locked to legacy 32-bit Windows XP/7 operating systems (Motorola CPS **never** ran on Linux).
* Tied to discontinued 32-bit Windows XP installer packages and legacy parallel/serial dongles.
* Storing configurations in opaque, proprietary binary archives (`.cpg`).

**OpenAstro** liberates these radios by providing:
1. **100% Cross-Platform**: Runs natively on **Fedora Linux**, Ubuntu, Arch, Windows 11, and macOS without virtual machines or Wine.
2. **Human-Readable Configurations**: Full codeplugs stored in structured **JSON**, **YAML**, or **CSV spreadsheets**.
3. **Spreadsheet Workflow**: Edit channels in Excel, LibreOffice Calc, or Google Sheets and import directly into your radio.
4. **Software Encryption (Motorola ADP)**: Native support for configuring 40-bit RC4 digital privacy keys without external hardware.
5. **Safety First (`rx_only: true`)**: Hardware transmitter power amplifier lockout to guarantee zero accidental interference on public safety channels.
6. **Direct USB / Serial Link**: The XTS 1500 / 2500 / MT 1500 is itself a USB
   CDC-ACM device (`0cad:1001`) and appears as `/dev/ttyACM0` with no FTDI cable
   involved; XTS 5000 and mobiles use a USB-UART bridge (`/dev/ttyUSB0`). Both
   are detected automatically by USB VID/PID. The cleanroom flasher establishes
   a native PPP link to interface directly with the radio's onboard RCMP TCP stack (`192.168.128.1:8002`).

---

## 🧱 Architecture

```
                 +-----------------------------------+
                 | LibreOffice Calc / Excel / Web UI |
                 +-----------------+-----------------+
                                   |
                                   v
                 +-----------------------------------+
                 | OpenAstro Data Model (JSON / YAML)|
                 +-----------------+-----------------+
                                   |
                                   v
                 +-----------------------------------+
                 | RCMP Engine (Dual-Personality ADP)|
                 | Partition 0x82 Firewall Enforced  |
                 +-----------------+-----------------+
                                   |
                                   v
                 +-----------------------------------+
                 | PPP Link /dev/ttyACM0 (TCP: 8002) |
                 +-----------------+-----------------+
                                   |
                                   v
                 +-----------------------------------+
                 | Motorola XTS 5000 / XTS 2500 / PRC|
                 +-----------------------------------+
```

---

## 🚀 Quickstart

### Installation

#### On Windows:
```powershell
git clone https://github.com/RivasMario/open-astro-cps.git
cd open-astro-cps
pip install -e .
```

#### On Fedora Linux:
```bash
# See docs/linux_fedora_setup.md for full instructions & udev rules
sudo dnf install -y python3 python3-pip git
sudo usermod -aG dialout $USER
git clone https://github.com/RivasMario/open-astro-cps.git
cd open-astro-cps
pip install -e .
```

---

## 📋 Usage Examples

### 1. View 800 MHz King County Fleet Plan
```bash
open-astro info examples/king_county_800mhz_fleet.json
```
Output:
```
==========================================
 Radio Model  : Motorola XTS 2500 Model II
 Bandsplit    : 700/800 MHz (764-870 MHz)
 Serial Number: OPENASTRO_SURPLUS
 Total Zones  : 3
 Total Chans  : 9
 Crypto Keys  : 1 defined
   -> Key 1 (TEAM_ADP_1): ADP [Hash: A1B2****]
==========================================

[Zone 1: TEAM SECURE] (3 channels) - Transmit Enabled
  Ch  1: TEAM CLEAR     | Rx: 851.51250 | Tx: 851.51250 | ASTRO P25 NAC:$293 TG:1
  Ch  2: TEAM ENCRYPT   | Rx: 852.01250 | Tx: 852.01250 | ASTRO P25 NAC:$293 TG:1 [ENC:TEAM_ADP_1]
  Ch  3: TEAM ANALOG    | Rx: 853.01250 | Tx: 853.01250 | Analog PL:156.7/156.7Hz

[Zone 2: 800 INTEROP] (3 channels) - National Mutual Aid
  Ch  1: 8CALL90        | Rx: 851.01250 | Tx: 806.01250 | Analog PL:156.7/156.7Hz
  Ch  2: 8TAC91         | Rx: 851.51250 | Tx: 806.51250 | Analog PL:156.7/156.7Hz
  Ch  3: 8TAC92         | Rx: 852.01250 | Tx: 807.01250 | Analog PL:156.7/156.7Hz

[Zone 3: PS MONITOR] (3 channels) - Passive Reception Only
  Ch  1: PSERN CTRL 1   | Rx: 851.88750 | Tx: 851.88750 | ASTRO P25 [RX-ONLY LOCK]
  Ch  2: PSERN CTRL 2   | Rx: 852.86250 | Tx: 852.86250 | ASTRO P25 [RX-ONLY LOCK]
  Ch  3: PSERN CTRL 3   | Rx: 853.82500 | Tx: 853.82500 | ASTRO P25 [RX-ONLY LOCK]
```

### 2. Edit in LibreOffice Calc / Excel
```bash
# Export to CSV
open-astro to-csv examples/king_county_800mhz_fleet.json channels.csv

# ... edit channels in your spreadsheet editor ...

# Import back to codeplug JSON
open-astro from-csv channels.csv updated_fleet.json
```

### 3. Detect Connected Programming Cables
```bash
open-astro ports
```
```
[+] Detected serial ports:
  -> /dev/ttyACM0 (MOTOROLA XTS 1500 , 2500 & MT 1500 RADIO - Motorola Communication Interface) [RADIO: Motorola XTS 1500 / XTS 2500 / MT 1500]

[+] Auto-detect would use: /dev/ttyACM0
    Native USB radio: XTS 1500 / XTS 2500 / MT 1500 (VID:PID 0CAD:1001, CDC-ACM)
```
Legacy motherboard ports (`/dev/ttyS*`) are listed but never auto-selected.
If the port is not accessible, install the udev rule from `scripts/`.

### 4. Probe a Real Radio (works today, verified against hardware)
```bash
open-astro probe
```
```
[*] Probing radio on port /dev/ttyACM0...
[+] Radio responded OK to AT -- link established.
[+] Radio Identity (AT&V):
    Firmware: Motorola System Release 6.0 Radio
    RADIO: XTS 2500
    MODEL: H46UCF9PW6AN
    SERIAL: 205CFR2930
    SECURE: R000000
    PORT: SIDE CONNECTOR AS USB
    ...
```
This uses the radio's own AT command interface (see
[**docs/AT_INTERFACE_DISCOVERY.md**](docs/AT_INTERFACE_DISCOVERY.md)) — a
safe, read-only query. For live RCMP read/write status and safety checks, see
[**docs/HANDOFF_RCMP_LIVE.md**](docs/HANDOFF_RCMP_LIVE.md).

### 5. Standalone Rust CLI & Dark-Mode Web UI
```bash
# Launch the dark-mode CPS Web UI (auto-opens browser on Windows when double-clicked)
open_astro_cli web --port 8766

# Decode a FLASHcode and verify radio family / partition safety
open_astro_cli flashcode --start 000008002410
open_astro_cli check-family --radio-model "Motorola XTS 5000 Model III"
open_astro_cli check-partition --partition 0x80
```

![OpenAstro Dark-Mode CPS Web UI](docs/images/openastro_webui_dark.png)

---

## 🗺️ What's Next (Roadmap Highlights)

Full details in [**ROADMAP.md**](ROADMAP.md):
* **Native Cross-Platform Desktop App (`egui` / `eframe`):** Pure-Rust standalone desktop window on Windows, Fedora/Linux, and macOS (zero browser or WebKitGTK dependency), keeping `open_astro_cli web` for headless/SSH use.
* **Mobile (`XTL 1500/2500/5000`, `PM 1500`) & Entry Portable (`XTS 1500 / MT 1500 / PR 1500`):** Mobile `--xtl` virtual radio simulator, control-head (`O5`/`M5`/`W3`–`W9`) & Siren/DEK schemas, and first physical Mobile bench bring-up.
* **Add-Ons & Tactical Bridges:** **Meshtastic / LoRa** off-grid telemetry/text/APRS bridge, **Non-Affiliate Scan (NAS)** RX-only generator, **SDR** (`DSD-FME` / `SDRTrunk` / RTL-SDR / HackRF), **Remote TCP/Serial Relay**, **MMDVM / LibreP25**, and **FlashZap / OMAP IPL** read-only recovery diagnostics.

---

## 📚 Documentation

Start with the [**docs index**](docs/README.md). Key interactive guides and technical references:

* [**Master Project Roadmap (`ROADMAP.md`)**](ROADMAP.md) -- upcoming **native `egui` desktop app**, **Mobile `XTL` expansion**, and **add-ons (Meshtastic/LoRa bridge, NAS, SDR, Relay, MMDVM)**
* [**Radio Expansion Plan (`docs/RADIO_EXPANSION_PLAN.md`)**](docs/RADIO_EXPANSION_PLAN.md) -- Mobile `XTL/PM` & `XTS 1500` roadmap (including simulator testing before hardware arrives)
* [**Clean-Room Compliance (`docs/CLEAN_ROOM_COMPLIANCE.md`)**](docs/CLEAN_ROOM_COMPLIANCE.md) -- white-room policy and repository audit
* [**Interactive Controls & Screen Icon Guide**](docs/radio_controls_guide.html) -- interactive visual chassis, button functions, and LCD symbol decoder
* [**Reverse Engineering Dashboard & Stash View**](docs/re/astro25_re_dashboard.html) -- full EEPROM/partition architecture, 169 ISH block catalog, and flasher status
* [**Handoff: live RCMP read/write status**](docs/HANDOFF_RCMP_LIVE.md) -- state, how-to, open work
* [**RCMP wire protocol**](docs/RCMP_WIRE_PROTOCOL.md) -- records, opcodes, CRC, session shape
* [**CPS ISH schema**](docs/CPS_ISH_SCHEMA.md) -- partitions, access rights, block map, `.cpg` directory, what the CPS DLLs do
* [**`.cpg` file format**](docs/CPG_FILE_FORMAT.md) -- OLE container, RC4, per-object CRC
* [**Provenance audit**](docs/PROVENANCE_AUDIT.md) -- which claims are verified vs. contradicted
* [**Fedora Linux setup & udev rules**](docs/linux_fedora_setup.md)

---

## ⚖️ License & Legal

This project is licensed under the [MIT License](LICENSE).

*Disclaimer: Motorola, ASTRO, XTS, and XTL are registered trademarks of Motorola Solutions, Inc. This project is an independent, clean-room open-source effort for protocol analysis, interoperability, and education.*
