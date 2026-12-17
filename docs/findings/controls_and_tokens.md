# ASTRO 25 Controls, Softkey Menus & Unified Feature Token Vocabulary

> Recovered directly from `PatPort.exe` R20 (`0x619151` for `0x0016`, `0xe1ff31` for `0x0017`, `0x11c24db` for `0x001b`, plus `0x0020`/`0x0022`/`0x0014`/`0x0015`) and cross-verified against `PatMobDepot.exe` R15 (`0x5f4f57`, `0xe8f727`). Complete machine-readable table: [`schema/feature_tokens.json`](../../schema/feature_tokens.json).

---

## 1. Resolution of Token `0x36`

- **`0x36` (54) = `PROG`** (Scan List Program / Program softkey menu item) in the unified ASTRO 25 feature token namespace (`0x0016` Conventional Menu Items and `0x0017` Trunking Menu Items).
- In the separate **hardware BCO key ID** namespace (`0x001b` fid `4076`), `0x36` is physical keypad key **`Digit 6`** (ASCII `'6'`).

---

## 2. Critical Correction: `0x0016` / `0x0017` vs `0x0020` / `0x0022`

Earlier notes (`docs/depot_controls_analysis.md`, `src/open_astro/parsers/button_edit.py`, and `rust/open_astro_cli/src/button_table.rs`) treated `0x0016` and `0x0017` as Conventional Short-Press / Long-Press physical button tables and assumed two conflicting token vocabularies. **`PatPort.exe` proves otherwise:**

1. **`0x0016` and `0x0017` are LCD Display & Menu Softkey Item lists** (`Display & Menu -> Menu Items`):
   - `0x0016` (`fid 4313` / `4832`) = **Conventional Menu Item Select** (1-byte feature tokens)
   - `0x0017` (`fid 10283` / `10325`) = **Trunking Menu Item Select** (1-byte feature tokens)
2. **Physical buttons live in `0x0020` (Conventional) and `0x0022` (Trunking)** as `[BCO_id, feature_token]` pairs:
   - `0x03` = Top / Orange button
   - `0x04` = Rotary / Concentric
   - `0x60` = Side Button 1 (Top)
   - `0x61` = Side Button 2 (Mid)
   - `0x62` = Side Button 3 (Bot)
   - `0x86` = Data / Side accessory
   - `0x94` = RSM Orange / Emergency
3. **Switches live in `0x0014` (Conventional) and `0x0015` (Trunking)**; **HHCH buttons** in `0x0021` / `0x0023`; **Hardware Lab Buttons** in `0x001b` (`[BCO_hw_key_id, feature_token]`, e.g., `0x01=PTT -> 0x16=PTT`, `0x30..0x3b=Digit 0..# -> 0x22=Keypad Digit`).
4. **ALL control blocks share ONE unified 108-token feature vocabulary** (there are NOT two conflicting token tables).

---

## 3. Factory `205CFR2930.cpg` `0x0016:0` Verified Decode

Raw bytes in `205CFR2930.cpg` `0x0016:0`: `1e 21 36 37 1c 1a 8e`.

| Byte | Official Motorola Name (`0x0016` / `0x0020`) | Previously Mislabeled In `button_edit.py` |
|---|---|---|
| `0x1e` | **`ZONE`** (`Zone/Sys Select`) | `scan` *(actual Scan is `0x21`)* |
| `0x21` | **`SCAN`** (`Scan`) | `talkaround` *(actual Talkaround/DIR is `0x1a`)* |
| `0x36` | **`PROG`** (Scan List Program) | `unknown` |
| `0x37` | **`VIEW`** (View) | `scan-list-program` |
| `0x1c` | **`MUTE`** (`Mute`) | `call-response` |
| `0x1a` | **`DIR`** (`TalkAround/Direct`) | `cursor-right` |
| `0x8e` | **`CLCK`** (Clock) | `nuisance-delete` *(actual Nuisance Delete is `0x3a`)* |

Additional corrections from the unified table (`schema/feature_tokens.json`):
- `0x18` = **Light** (old `button_edit.py` used `0x2c`, which is actually **`MSG` / Message**)
- `0x19` = **Monitor** (`0x27` = **`PL Disable` / `MON`**; old `button_edit.py` used `0x2b`, which is actually **`STS` / Status**)
- `0x1f` = **Emergency** (old `button_edit.py` used `0x48`, which is actually **`Hub Monitor`**)
- `0x2a` = **Tx Low Power / `PWR`** (old `button_edit.py` used `0x29`, which is actually **`Volume Set Tone`**)

> **Action item before next physical radio button edit:** Update `src/open_astro/parsers/button_edit.py` and `rust/open_astro_cli/src/button_table.rs` to target `0x0020`/`0x0022` for physical buttons, label `0x0016`/`0x0017` as softkey menus, and load the single authoritative vocabulary from `schema/feature_tokens.json`. *(Deferred for Mario's sign-off so existing CLI/Rust button contracts are not silently changed overnight.)*
