# OpenAstro CPS

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.9+](https://img.shields.io/badge/python-3.9+-blue.svg)](https://www.python.org/downloads/)
[![Platform](https://img.shields.io/badge/platform-Windows%20%7C%20Fedora%20%2F%20Linux%20%7C%20macOS-lightgrey.svg)]()

> 🧭 **Working on this project (human or AI)? Start here:**
> **[docs/HANDOFF_RCMP_LIVE.md](docs/HANDOFF_RCMP_LIVE.md)** (current state, how-to,
> open work) and the **[docs index](docs/README.md)** (which docs are current,
> reference, historical, or unverified).

> ### Project status (2026-11-27) — Plain-English Overview
> **What works today (tested on Windows 11, Fedora Linux, and real Motorola XTS 5000 / XTS 2500 radios):**
> * **Standalone App & Dark-Mode UI (`open_astro_cli`):** Download a single standalone executable from [GitHub Releases](https://github.com/RivasMario/open-astro-cps/releases) (Windows or Linux, with `SHA256SUMS.txt`). Double-click it — or run `open_astro_cli web --port 8766` — to open the dark-mode CPS interface in your browser with zero Python or VM setup required.
> * **Built-In Safety Locks (Plain English):**
>   * **RF Tuning Protected (`0x82` Read-Only):** OpenAstro never writes to your radio's factory RF alignment/tuning memory, so it cannot wipe calibration.
>   * **Portable vs. Mobile Guard:** Automatically blocks writing an XTS Portable file to an XTL Mobile radio (or vice versa).
>   * **Serial Number Check (`--expect-serial`):** Refuses to flash if the plugged-in radio's serial number does not match what you expect.
> * **Live Codeplug Flashing & Direct Write Verification:** Operational and verified on physical hardware over USB-PPP (`/dev/ttyACM0` &rarr; TCP `192.168.128.1:8002`).
> * **Per-Channel Motorola ADP Encryption (Q667, 40-bit RC4):** Dual-personality routing (`0x0FFB:0` clear vs `0x0FFB:1` secure) keeps clear channels clear and shows the `Ø` lock icon only on encrypted channels.
> * **Physical Buttons & Side Switches:** Decoded `0x0020:0` / `0x0022:0` controls (Side 1 Purple = Backlight, Side 2 1-Dot = Zone Scan, Side 3 2-Dot = Monitor, concentric collar decoupled).
> * **Automated Test Suite:** `285 passed` Python tests + `35 passed` Rust tests verified on Windows 11 and Fedora Linux.
> * **Interactive Field Guide:** Visual chassis guide & printable operator card at [**docs/radio_controls_guide.html**](docs/radio_controls_guide.html).
> * **Offline `.cpg` Decode & Tooling:** 169 ISH codeplug block types mapped across Portable (`Q`/`H` options) and Mobile (`73` `G*` options), roundtripping to JSON, YAML, and CSV.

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
