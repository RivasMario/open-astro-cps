# Session Log — 2026-12-15 / 2026-12-17

Agent: Antigravity (`agy`, Gemini). Scope: Took over the PatPort/PatMobDepot/RDK DLL static & emulator schema recovery side from Claude's `cb39691` handoff (range conversion transforms, list framing & the 22 unframed lists, 1,461 unattached field rules, 34 untargeted reference fields, complete `xchg` links, UI layout false-positive cleanup, and button token `0x36`). **100% offline — zero radio writes, partition `0x82` untouched.**

---

## 1. Range Display Scaling Solved (`tools/range_scaling.py`, `schema/range_scaling[_mobile].json`)

- **Straight exchange proof (`udcIsh10c.dll` + `Rdb50c.dll`):**
  - `CgToDbStraightXchg` (`0x5350`) → `SetDbValue` (`0x4010`) → `CgValueToAmValue` (`0x4930`) reads raw `CcgIshNumField+0x18` as `AM_INT` with zero arithmetic and writes `CDbRange` slot `0x395` directly (`CDbRange::SetValue` `0xe750`). `DbToCgStraightXchg` (`0xc020`) reads `0x395` directly (`CDbRange::GetValue` `0xe550`).
  - Therefore **straight exchange ALWAYS stores the raw display value (`shown == stored`)** — NO automatic `min + stored * step` conversion. Every non-identity range field registers an explicit `(fn_CgToDb, fn_DbToCg, unpack_name, pack_name, user_val)` transform on `CudcIshDbCgXchg::Add` / `UdcIshXchgInfoList::Add`.
- **Handoff examples verified:**
  - `0x0fe6:11288` **RFSS Response Time**: `unpackFactor(user_val=25)` → `shown = stored * 25` (`21 * 25 = 525`, exact default).
  - `0x000b:4843` **Maximum Password Length**: `unpackStdCpValue` → `as_shown` (`8 -> 8`).
  - `0x0fa8:13836` **ASTRO 25 Data Group ID**: `unpackStdCpValue` → `as_shown` (`10,000,000 -> 10,000,000`).
- **Special transforms recovered:** 52-entry lookup table for `0x000a:9295` Alert Tone Volume Offset (`-26..25`), `unpackNegationOfValMinusTwelve` (`12 - stored`), `unpackHexToNeg` (signed int8), `unpackExtTimeToRetryRate`, `unpackLogicalIndexToRangeValue` (plus recovered missing double steps for `0x27e4` `0.5`, `0x4913` `0.1`, `0x491b` `0.1`), `unpackFactorDbl` (`stored / uv`), `unpackFactorPlusOne`, `unpackPlusConstant`, `unpackIshConvFreqValue`, `unpackAPCOFailsoftTalkGrpChannelNumber`, plus split-nibble MSN shifts and multi-field `CList` transforms (`unpackPretimeAndPreambles`, `unpackManDownFields`, `unpackSpecialRangeFromIndexForTxGainCtrl`, `unpackObtTableFreq`, mobile `unpackBandPlanMaxChanList`).
- **Coverage:** **314 / 314** portable range fields (`0` missing, `0` unknown) and **353 / 353** mobile range fields (`0` missing, `0` unknown) — including the 24 portable / 28 mobile newly-linked `CList` range fields.
- **Fleet validation:** **2,422 / 2,422 (100.0%)** evaluated non-`0x0fd1`, applicable fleet range values fit `[min, max]` with 0 formula errors. (New test: `tests/test_range_scaling.py`.)

---

## 2. List Framing & All 22 Unframed Lists Solved (`docs/findings/list_framing.md`, `src/open_astro/schema/__init__.py`)

- Disassembled `cgIsh10c.dll` (`CgIshListAttribStruct` `0xa5e0`, `ListFormat` enum `0..6`, `UnionFormat` enum `8..13`, `AddCfgFieldsToLayout` `0x9190`, `AddHdrBlkCfgFields` `0x1ac0`, `WriteListletCfgData` `0x10150`, `UnpackListEntries` `0x9cb0`):
  - **Non-Distributed ILS (8 B, `header`):** `[u16 listType=0][u16 ledSz][u16 maxLeq][u16 leq]`.
  - **Distributed ILS Listlet (6 B, `header6`):** `[u32 nextListletIshName (u16 tag, u16 inst)][u16 lleq]` (`ledSz` comes from the paired 12-byte Header Block).
  - **Distributed ILS Header Block (12 B):** `[u16 listType=1][u16 ledSz][u16 maxLeq][u16 maxLLeq][u32 firstListletIshName]` (38 portable / 33 mobile header blocks paired 1:1 with the 38/33 listlet types; verified **200 / 200** in fleet backups).
  - **`fill` framing does not exist** in `cgIsh10c.dll` — all 12 previous `fill` hits were corrupt fallbacks.
- **Two root causes fixed in `src/open_astro/schema/__init__.py`:**
  1. **4-bit BCD `str_len()` bug:** changed `a5 * max(1, char_type // 8)` → `(a5 * char_type + 7) // 8` (fixes `0x0fb2`, `0x0fcf`, `0x0fee`, `0x0fea`, `0x0057`, `0x0fbf`).
  2. **Union-padded Non-Dist ILS header matching:** allow `ltype == 0 and esz >= size and LIST_HEADER + cnt * esz == rest` using `esz` as entry stride (fixes `0x0fd1`, where `ledSz=9` vs branch-1 `extent=5`), plus empty 6-byte `header6` listlets (`cnt == 0, rest == 6`).
- **Result across all 4 fleet backups:** dropped from `22 unknown + 12 corrupt fill` to **`0 unknown, 0 fill, 0 problems`** (`182 header`, `192 header6`, `15 counted` = **389 / 389**). Tightened `test_fleet_decodes` in `tests/test_schema_loader.py` to assert `problems == 0` + added `test_previously_unframed_lists_decode`.
- **Note for next emulator pass (documented in `docs/findings/list_framing.md`):** `tools/patport_field_emu.py` still stubs `GetNumCfgBytes()` to `0` (shifting the 38 portable / 33 mobile ILS header blocks left by 12 bytes, e.g. `0x0049:8803` is at byte `12`, not `0`) and stubs `GetUnionMap()` to a zeroed `CMap` (truncating union option #2 on `0x0fd1`, `0x0fd4`, `0x0ffd`). Left `block_fields*.json` untouched this pass to avoid shifting offsets before coordinating `Schema._decode_list` and `test_block_fields.py`.

---

## 3. Complete `xchg_links` & 99/99 Reference Targets (`tools/patport_value_emu.py`, `tools/build_field_values.py`)

- **Ref-setup hooks added:** `dbRdkSetUpListRecRefSyncInNonRec`, `dbRdkSetUpListRecRefSyncInRecords`, `dbRdkSetUpListRecRefSyncInChildRecords`, `CDbRecRefIndex::Make`, `CDbRecSet` (`operator=`, copy ctors, `GetNumberOfRecords` → `1`, `GetRecord`, `operator Am_Wrapper*`), `CDbRecRefIndex` conversions, and `Am_Object::Get(slot >= 0x400)`.
- **Complete `xchg_links()`:** expanded from `CudcIshDbCgXchg::Add(I, G)` alone to also capture `UdcIshXchgInfoList::Add(I, G)` (`0x0016:4313`, `0x0017:10283`), all `CList<UINT>`/`CList<USHORT>` overloads (`N:M`, `N:1`, `1:M`), and `UdcIshXchgListTransform` (dynamically discovering each binary's `CList` ctor/AddTail/dtor addresses).
- **Results (0 emulator errors on both binaries):**
  - **Portable (`schema/field_values.json`):** typed fields **`1,899 → 2,001 / 2,106`** (`+102`), `unlinked` **`207 → 105`** (`hidden setting`: `94 → 6`, `opaque`: `12 → 0`), **`99 / 99` refs have known targets** (`98` measured directly by emulator + `1` dynamic runtime switch `0x0fe4:11660` slot `11233` → `[20350, 13575]` verified at `PatPort.exe 0xf857d1..0xf85881`; `0` name-rule fallbacks, `0` untyped).
  - **Mobile (`schema/field_values_mobile.json`):** typed fields **`2,291 → 2,391 / 2,518`** (`+100`), `unlinked` **`207 → 107`**, **`99 / 99` refs have known targets** (`0` name-rule fallbacks).

---

## 4. Field Dependency Rules Overhaul (`tools/field_rules.py`, `schema/field_rules[_mobile].json`)

- Replaced the 96-byte forward linear scan and buggy `ecx_imm_before()` with exact `B9 imm32` lookup + per-function x86 dataflow tracking (nested `Get_Part`/`Get_Object`, local `[ebp - X]` reuse, `Get(slot >= 0x400)`, per-option `CDbListInfo::GetList()` / `Get(0x393)` dropdown constraints, 1-hop inter-procedural caller propagation, direct high-slot attachments, `CDbRange::Make(..., Am_Formula&, ...)` range-bound formulas, and `Am_Formula::operator()` call graph for transitive reads).
- **Results:**
  - **Portable:** **`330 → 883`** formulas attached to codeplug fields (`818` direct + `65` dropdown option-item, **2.68×**); `field -> field` dependencies **`130 → 336` direct / `582` transitive (4.48×)**; only **`19`** unresolved out of `1,791` (`98.9%` classified).
  - **Mobile:** **`335 → 885`** attached to codeplug fields (`824` direct + `61` option-item); `field -> field` **`128 → 322` direct / `571` transitive**; only **`19`** unresolved out of `1,769`.

---

## 5. Exact UI Layout Extractor (`tools/ui_layout.py`, `schema/ui_layout[_mobile].json`)

- **Fixed 5 bugs:** added the 3 missing `CUiWinRep` ctors (`CUiPageWithTblRep`, `CUiTblDlgRep`, `CUiVwRep`), removed all **78** bogus `column slot` false positives (`CUiTblColumnCtrlRep` arg1 is `header_sid`, not a slot ID), removed `label id` heuristics, added exact `ConnectCtrl` (`MFC42.DLL` ordinal `5802`, dynamically resolved — 1,535 sites portable / 1,801 mobile) and `CudTblDlg::ConnectDbField` (linked via `CudTblPage`/`SetWinRep` vtables + column sets), and scanned all `55 8b ec` prologues (catching vtable-only virtual methods).
- **Results (0 heuristics, 100% page captions):**
  - **Portable:** `241` pages (was `182`), `1,578` slots bound (was `806`), **`1,213` placed (`1,213 / 1,213 = 100%` with page caption, `1,124` with sheet)**.
  - **Mobile:** `263` pages, `1,772` slots bound, **`1,294` placed (`1,294 / 1,294 = 100%` with page caption, `1,191` with sheet)**.
- Proved mathematically that the remaining ~690 portable fields have zero `CDbFieldAccess` / `ConnectCtrl` / `ConnectDbField` / `udSetCtrlRepSlot` bindings in `PatPort.exe` (dynamic caches, runtime state, factory RF test mode, ISH headers, hidden flags).

---

## 6. Button Token `0x36` & Unified Feature Vocabulary (`schema/feature_tokens.json`, `docs/findings/controls_and_tokens.md`)

- **`0x36` = `PROG`** (Scan List Program softkey menu item) in the unified 108-token ASTRO 25 feature vocabulary (in `0x001b` hardware BCO IDs, `0x36` is `Digit 6`).
- **Critical correction:** `0x0016` and `0x0017` are **Conventional / Trunking LCD Display & Menu Softkey Items**, NOT physical short/long press buttons. Factory `205CFR2930.cpg` `0x0016:0` (`1e 21 36 37 1c 1a 8e`) decodes as `ZONE | SCAN | PROG | VIEW | MUTE | DIR | CLCK`. Physical buttons live in `0x0020` (Conv) and `0x0022` (Trk) as `[BCO_id, feature_token]` pairs using the same unified vocabulary.
- Left `src/open_astro/parsers/button_edit.py` and `rust/open_astro_cli/src/button_table.rs` unchanged for now; documented the exact migration table in `docs/findings/controls_and_tokens.md` + pinned with `tests/test_feature_tokens.py`.

---

## 7. Addendum — Follow-up Wiring, CFBF Resize & Full ILS/Union Emulator (`4d653d1`, `a36dfa1`, `c55bdae`)

Completed all 4 offline follow-up tasks from §1–§6:

1. **Range scaling wired into `Schema`, CLI, and web editor (`a36dfa1`):**
   - Added `eval_to_display()`, `eval_to_stored()`, `Schema.scaling_info/to_display/to_stored`, `row["display"]` on decode, and `display: bool = False` on `Schema.set_field()`.
   - Wired `r["scaling"]` + `Edit.display` in `src/open_astro/web/editor_api.py`, `[shown: ...]` display in `open-astro block`, and `--display` flag in `open-astro set-field`.
2. **Button editor updated to `0x0020`/`0x0022` & unified tokens (`4d653d1`):**
   - Updated `src/open_astro/parsers/button_edit.py`, `src/open_astro/cli.py`, `src/open_astro/web/app.py`, `rust/open_astro_cli/src/button_table.rs`, and `rust/open_astro_cli/src/web_ui.rs` to target `0x0020` (Conv) / `0x0022` (Trk) stride-2 `[BCO_id, token]` pairs using the 108-token `schema/feature_tokens.json` vocabulary, keeping `0x0016`/`0x0017` labeled as LCD softkey menus and backward-compatible `short`/`long` aliases.
3. **Variable-length list add/remove + CFBF v3 writer (`a36dfa1`):**
   - Added pure-Python MS-CFB v3 writer `src/open_astro/parsers/cfbf_writer.py` (512 B sectors, 64 B mini-sectors, balanced BST with MS-CFB §2.6.4 name ordering).
   - Added `allow_resize: bool = False` to `CpgWriter.set_block_payload()` (updates stream header length, CRCs, and `Strm_0` CRC; stays in-place via `olefile` when unchanged, rebuilds via `write_cfbf()` when resized; still refuses `0x82`).
   - Added `Schema.add_list_entry()` and `Schema.remove_list_entry()` for `header` (8 B Non-Dist ILS), `header6` (6 B Dist ILS), and `counted` (`ListFormat=1`). Pinned in `tests/test_list_resize.py` (full add/remove zone round-trip on `205CFR2930.cpg` `0x000D`, 100% CRCs valid, all other streams byte-identical).
4. **Upgraded `tools/patport_field_emu.py` + regenerated all downstream schemas (`c55bdae`):**
   - Emulated real `CcgIshBlkLayout` / `CcgIshILSBlkLayout` (`GetNumCfgBytes()` → `0/6/8/12`), `CgIshListAttribStruct`, `CcgIshUnionFieldLayout` / `CcgIshUnionLayoutOpt`, and initialized `GetUnionMap()` (`m_nHashTableSize=17`, eliminating `#DE` union truncation).
   - Updated `Schema` (`Block` metadata, `hdr_off = off - num_cfg_bytes` for ILS lists, `_decode_union` branch selection by `ledSz` on `0x0fd1`/`0x0fd4`) and `tools/check_block_fields.py` (`fits=138, too_long=0, overlap=0`).
   - Classified 7 newly surfaced union-branch range callbacks in `tools/range_scaling.py` (`unpackImmediateForZeroWithFactor`, `unpackHomeIDForZero`, `unpackValueForTrkSysFNEResponseTimer`, `unpackValueForTrkSysMaxStoredLocReqst`, `unpackRebanded800MHzFreq`, `unpackApcoCtrlChan`, `unpackObtControlOrFailsoftFreq`).
   - **Final counts (0 errors, 0 bit overlaps, 0 fleet decode problems):**
     - `block_fields`: **2,534** P (`2,528` named) / **2,972** M (`2,965` named); `0x0049` verified at byte `12`/`13` (exact 31 B), `0x0ffd` `5 → 34`, `0x0fd4` `5 → 13`, `0x0fd1` `4 → 11`, `0x003c` `11 → 100`.
     - `field_values`: **2,335** P / **2,761** M typed; **122/123** P (1 name rule: `0x0fe6:13658`) / **122/122** M refs known.
     - `range_scaling`: **376/376** P / **420/420** M (`0` missing, `0` unknown).
     - `ui_layout`: **1,440** P / **1,528** M placed (**100%** with page caption).
     - Fleet list decoding: **425/425** (`182 header`, `228 header6`, `15 counted`, `0 unknown`, `0 fill`, `0 problems`).

5. **100% Schema Tail Closure (`tools/name_fields.py`, `tools/build_field_values.py`, `src/open_astro/schema/__init__.py`):**
   - Added `FALLBACK_NAMES` (tagged `name_source='fallback'`) for the 6 portable / 7 mobile IDs omitted from PE `RT_STRING` → **`2,534/2,534` P & `2,972/2,972` M named (`100.0%`)**.
   - Reclassified `kind == "union"` wrappers as `"union container"` (`33` P / `39` M), leaving `27` P / `26` M actual unlinked `num` fields.
   - Added `--sibling` cross-family typing + `feature_tokens.json` fallback in `tools/build_field_values.py`: typed all 22 portable `0x0fe6` HPD fields (correcting `13658` from name-rule `ref` to `bool`) and all 20 mobile `0x0021`/`0x0023` control-head button fields → **`2,356/2,356` P & `2,781/2,781` M UI-linked typed (`100.0%`, `0` untyped)**, **`122/122` refs measured (`0` name-rule guesses, both families)**, **`382/382` P & `420/420` M range scaling rules (`0` missing, `0` unknown)**.
   - Added dynamic-length `0x0048` (`ID Disp List Vector`) prefix string decoding via sibling `4858` (`"ID: "`, `"EM: "`, `"CA: "`, marking `count_for=4859`) and same-block `0x0ffd` union `11556` auto-selection via sibling `11501` (`0x0FE4` Trunking → `11554`, `0x0FFB` Conventional → `11555`, marking `discriminates=11556`). Fleet non-zero unmapped bytes dropped from `59 B` → **`11 B` out of `45,532 B` (`0.02%`)**, and unexpanded cross-block unions dropped from `9,425 B` → **`1,272 B`**.

6. **Offline Boundary Closure (cross-block unions, 100% formula classification, linked zone ops, CFBF template parity):**
   - Added `Schema.build_context()` and `Schema.decode_cpg()` covering all 13 cross-block/same-block union discriminator families (`0x0fe6`, `0x0fe1`, `0x0fe2`, `0x0fe3`, `0x0fe4`, `0x0fd3`, `0x0fd5`, `0x0fe5`, `0x0fe0`, `0x0fe7`, `0x0ff1`, `0x0ff3`, `0x0ffb`, `0x0fcd`, `0x003c`, `0x003d`), plus `step is None` guard in `eval_to_display()` for `logical_index` (e.g. `Maximum Slot Size`). **0 unselected unions** across all 4 fleet backups (`ext_union`: `1,272 B → 0 B`, `scalar`: `35,004 B`).
   - Named 8 constraint property slots (`max_chars`, `record_count`, `display_subst`, `dep_trigger`, `max_records`, `range_valid`, `update_ckr`, `update_key_id`) and classified the 19 runtime-receiver formulas as `dynamic_owner` in `tools/field_rules.py` → **`1,791/1,791` P & `1,769/1,769` M (`100.0%`, `0` unresolved)**.
   - Added `CpgWriter.add_block()` / `remove_block()` (refusing `0x82`), stream-removal rebuild detection, and `src/open_astro/schema/linked_ops.py` (`add_zone` / `remove_zone` coordinating `0x000D`, `0x0FFC`, `0x0FFD`, `0x0FFE`, `0x0FFF` with listlet chain walking and instance compaction).
   - Added `template_path` support in `write_cfbf()`: **4/4 exact outer `.cpg` SHA-256 parity** on unchanged rebuilds, and Root Entry CLSID + timestamp preservation on resized rebuilds. Pinned by `tests/test_linked_ops_and_unions.py`.

7. **Peripheral DLL Audit & `Strm_0` Checksum Solved (`docs/findings/peripheral_dlls.md`, `cpg_parser.py`, `cpg_writer.py`):**
   - Catalogued all 83 unique PE binaries in `depot_tree` (metadata-only on security/entitlement modules). Corrected earlier assumptions: `pip50c.dll` (208 KB) is CMU Amulet's core `Am_Object`/`Am_Constraint` runtime (1,147 exports), `ruiX50c`/`udcXAdk10c`/`udcDrXAdk10c` are File/Port picker dialogs + `udcDrXAdkGetUUIDFromDevice`, `PBT2.dll` (244 KB) is `MultiIntPbt4.Pbt4` (`.pbt` build format paired with `CFhAdkPbtHandler`), and `RemoteProtocols01.dll` (80 KB) implements legacy `RemSBEP`/`RemESBEP`/`RemSB9600`.
   - **Critical catch in `fhAdk10c.dll`:** `CFhAdkIshArchHandler::CalcDirStrmChecksum` (`0x10008220`) computes `Strm_0`'s 2-byte big-endian trailer as `(sum(records) - 0x5555) & 0xFFFF` (verified **4/4** exact on all fleet backups). Wired `strm0_checksum()` into `cpg_parser.py` and `CpgWriter._recompute_strm0_checksum()` on every `_update_strm0_entry`, `add_block`, and `remove_block`.

---

## 8. Verification

- `python -m pytest -q`: **779 passed, 19 subtests passed** (0 failures; up from 769 at handoff).
- `cargo test --quiet` (`rust/open_astro_cli`): **62 passed, 0 failed**.
