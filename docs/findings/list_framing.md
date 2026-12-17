# ASTRO 25 List, Union & ILS Block Framing Specification

> Recovered directly from `cgIsh10c.dll` (ISH pack/unpack engine) and emulated `PatPort.exe` R20 / `PatMobDepot.exe` R15 block builders (`0` faults across all `169` portable and `191` mobile blocks). Verified **425 / 425 list blocks (0 failures)** and **200 / 200 ILS header blocks (0 failures)** across all 4 fleet backups (`205CFR2930.cpg`, `205CMB2249_ADP.cpg`, `407CHT0214.cpg`, `721CLZ0655.cpg`).

---

## 1. Exact `cgIsh10c.dll` Data Structures

### `CgIshListAttribStruct` (`0x20` bytes; ctors `0xa5e0`, `0x12b0`, `0xa5d0`)

| Offset | Type | Field | Semantics |
|---:|---|---|---|
| `+0x00` | `void*` | `vftable` | `??_7CgIshListAttribStruct@@6B@` |
| `+0x04` | `UINT` | `m_leqID` | Field ID of the List Entry Quantity (LEQ) field (`0x6f6a = 28522` for ILS) |
| `+0x08` | `UINT` | `m_listFormat` | `ListFormat` enum (`0..6`, copied to `CcgIshListFieldLayout+0x30`) |
| `+0x0c` | `UINT` | `m_maxEntryQty` | Maximum entry count (fixed count for format `0`; `0` when dynamic via `calcMaxLEQ` in ILS) |
| `+0x10` | `UINT` | `m_reserved_10` | Unused by `CcgIshListFieldLayout` ctor; always `0` across all 90 portable + 98 mobile lists |
| `+0x14` | `UINT` | `m_entrySzInBits` | Entry stride in bits (`entry_sz_bytes = m_entrySzInBits >> 3`; always a multiple of 8 in portable & mobile) |
| `+0x18` | `USHORT` | `m_leqBlkID` | Block ID holding the LEQ when `IsSplitFormat` (`ListFormat == 3`) |
| `+0x1c` | `fn*` | `m_calcUnpackLEQ` | Callback `UINT (*)(up, blkLayout, listID, instNum)` for calculated-LEQ formats (`4`/`5`) |

### `ListFormat` Enum (`0..6`)

From `IsFixedSzFormat` (`0xa880`), `IsVarSzFormat` (`0xa860`), `IsPresentFormat` (`0xa8a0`), `IsConstFormat` (`0xa8c0`), `IsCalculatedFormat` (`0xa900`), `IsSplitFormat` (`0xa820`), and `CcgIshListField::WriteToImage` (`0xa130`):

| Value | Name | Portable | Mobile | On-Disk Semantics |
|---:|---|---:|---:|---|
| `0` | `FIXED_SZ_ABSENT_LEQ` | 0 | 2 | Fixed count = `m_maxEntryQty`, no LEQ in image (`0x0013` mobile) |
| `1` | `VAR_SZ_CONTIG_SAME_LAYOUT_LEQ` | 4 | 4 | Variable size; LEQ field (`m_leqID`) sits immediately before the list in the same `DataLayout` (`0x0018`–`0x001b`, `open_astro` `counted`) |
| `2` | `VAR_SZ_SAME_BLK_LEQ` | 0 | 0 | Variable size; non-contiguous LEQ in same block |
| `3` | `VAR_SZ_SPLIT_BLK_LEQ` | 0 | 0 | Variable size; LEQ in another block (`m_leqBlkID`) |
| `4` | `VAR_SZ_CALC_LEQ_4` | 0 | 4 | Variable size; LEQ computed by `m_calcUnpackLEQ` (mobile `0x001c`/`1d`/`1e`/`24` reads BE `u16` at offset 6) |
| `5` | `VAR_SZ_CALC_LEQ_5` | 0 | 0 | Second calculated-LEQ variant (identical predicates to `4`) |
| `6` | `VAR_SZ_ILS_LEQ` | 86 | 88 | Variable size inside `CcgIshILSBlkLayout`; LEQ is config field `0x6f6a`, entry stride is config field `0x6f6c` (`ledSz * 8` bits) |

> **Important:** `fill` framing **does not exist** in `cgIsh10c.dll`. All 12 `fill` matches produced by the earlier heuristic decoder were corrupt fallbacks on ILS blocks (`0x0057`, `0x0fbf`, `0x0fd1`).

### `UnionFormat` Enum (`8..13`)

| Value | Name | VarSz | Padded | Split-Block Discriminator |
|---:|---|:---:|:---:|:---:|
| `8` | `FIXED_PADDED_SAME_BLK` | No | Yes | No |
| `9` | `FIXED_PADDED_SPLIT_BLK` | No | Yes | Yes |
| `10` | `VAR_UNPADDED_SAME_BLK` | Yes | No | No |
| `11` | `VAR_PADDED_SAME_BLK` | Yes | Yes | No |
| `12` | `VAR_UNPADDED_SPLIT_BLK` | Yes | No | Yes |
| `13` | `VAR_PADDED_SPLIT_BLK` | Yes | Yes | Yes |

---

## 2. The Three ILS Config Headers (Answers to Task B Header Words)

`cgIsh10c.dll` auto-prepends config fields (`0x6f69`–`0x6f6e`) via `CcgIshILSBlkLayout::AddCfgFieldsToLayout` (`0x9190`) and `CcgIshBlkLayout::AddHdrBlkCfgFields` (`0x1ac0`). Every integer is **big-endian**:

### A. Non-Distributed ILS (`isDistILS == 0`, 8 bytes — `open_astro` `header`)
*37 portable blocks / 44 mobile blocks (e.g., `0x000d` Zone Names, `0x0fd1` Preferred Sites, `0x0057`).*

| Offset | Size | Field ID | Symbol | Meaning |
|---:|---:|---:|---|---|
| `0..1` | `u16` | `0x6f69` (`28521`) | `m_listTypeFldID` | **Always `0`** (`GetListTypeValue()` = Non-Distributed ILS) |
| `2..3` | `u16` | `0x6f6c` (`28524`) | `m_ledSzFldID` | **LED size in bytes** = `listFieldLayout->GetEntrySzInBits() >> 3` (`WriteILSLedSz` `0xf890`) |
| `4..5` | `u16` | `0x6f6b` (`28523`) | `m_maxLeqFldID` | **Max LEQ** = `GetMaxEntryQty()` or `calcMaxLEQ` callback (`WriteILSMaxLEQ` `0xf730`) |
| `6..7` | `u16` | `0x6f6a` (`28522`) | `m_leqFldID` | **LEQ** = current entry count in this block (`WriteILSLeq` `0xf960`) |
| `8..` | `leq * ledSz` | — | entries | Contiguous list entries, `ledSz` bytes each |

### B. Distributed ILS Listlet (`isDistILS != 0`, 6 bytes — `open_astro` `header6`)
*38 portable blocks / 33 mobile blocks (e.g., `0x0fd4` Talkgroup Table, `0x0fcf` Phone Numbers, `0x0fb2`, `0x0fee`, `0x0fea`, `0x0ffd` Channels).*

| Offset | Size | Field ID | Symbol | Meaning |
|---:|---:|---:|---|---|
| `0..3` | `u32` | `0x6f6d` (`28525`) | `m_linkFldID` | **Next Listlet ISH Name** (`[u16 ishType][u16 nextInst]`, or `0x00000000` on the final listlet). Words 0 and 1 of `header6` are this single 32-bit linked-list pointer (`WriteListletCfgData` `0x10150`). |
| `4..5` | `u16` | `0x6f6a` (`28522`) | `m_leqFldID` | **LLEQ** = entry count in *this* listlet |
| `6..` | `lleq * ledSz` | — | entries | Contiguous list entries; `ledSz` comes from the paired **Header Block** (`hdr_blk_id`, offset `2..3`) |

### C. Distributed ILS Header Block (`isHdrBlk != 0`, 12 bytes)
*38 portable blocks / 33 mobile blocks — paired 1:1 with the 38/33 Distributed ILS listlet block types (e.g., `0x0049` → `0x0fcf`, `0x0fd5` → `0x0fd4`, `0x0fb3` → `0x0fb2`, `0x0fef` → `0x0fee`, `0x0feb` → `0x0fea`, `0x005e` → `0x0fbf`, `0x0ffc` → `0x0ffd`). Verified **200 / 200** in fleet backups (`listType == 1`).*

| Offset | Size | Field ID | Symbol | Meaning |
|---:|---:|---:|---|---|
| `0..1` | `u16` | `0x6f69` (`28521`) | `m_listTypeFldID` | **Always `1`** (Distributed ILS) |
| `2..3` | `u16` | `0x6f6c` (`28524`) | `m_ledSzFldID` | **LED size in bytes** for the paired Distributed ILS listlets |
| `4..5` | `u16` | `0x6f6b` (`28523`) | `m_maxLeqFldID` | **Max total LEQ** across all chained listlets |
| `6..7` | `u16` | `0x6f6e` (`28526`) | `m_maxLLeqFldID` | **Max LLEQ** (maximum entries per individual listlet before spilling to a new linked listlet) |
| `8..11` | `u32` | `0x6f6d` (`28525`) | `m_linkFldID` | **First Listlet ISH Name** (`[u16 distIshType][u16 firstInst]`) |
| `12..` | — | — | user fields | Any additional header-block scalar fields (e.g., `0x0049`: byte `12` = fid `8803` `u8`, bytes `13..30` = fid `8908` 36-digit 4-bit BCD = 18B; total `12 + 1 + 18 = 31` bytes exact) |

---

## 3. Why `0x0fd4` / `0x0fd1` Had "Extra" Bytes & Resolution of All 22 Unframed Lists (Task C)

Two bugs in the previous pipeline accounted for **100% of the 22 `unknown` lists**, **100% of the 12 corrupt `fill` decodes**, and **36 missed `0x0ffd` channel blocks**:

### Root Cause 1: 4-Bit BCD String Length Bug (`src/open_astro/schema/__init__.py`)
`CcgIshStrFieldLayout` (`0x11a30`) computes `len_bits = num_chars * char_type` where `char_type ∈ {4, 8, 16}`. The previous `str_len()` did `a5 * max(1, char_type // 8)`, producing **2× the true byte length** for 4-bit BCD (`char_type == 4`). Correct formula: `(a5 * char_type + 7) // 8`.

This single bug caused **12 of the 22 `unknown` instances** and **5 of the 12 corrupt `fill` decodes**:

| Tag | Count | Framing | Paired Hdr | `char_type` × `num_chars` | True `ledSz` | Old `extent` | Fleet Payload Example |
|---|---:|---|---|---|---:|---:|---|
| `0x0fb2` | 4 (`unknown`) | Dist ILS (6B) | `0x0fb3` | `4 × 8` | **4 B** | 8 B | `10 B = 6 + 1×4` (`12345678` BCD) |
| `0x0fcf` | 4 (`unknown`) | Dist ILS (6B) | `0x0049` | `4 × 36` | **18 B** | 36 B | `348 B = 6 + 19×18`, `24 B = 6 + 1×18` |
| `0x0fee` | 3 (`unknown`) | Dist ILS (6B) | `0x0fef` | `4 × 6` | **3 B** | 6 B | `9 B = 6 + 1×3` |
| `0x0fea` | 1 (`unknown`) | Dist ILS (6B) | `0x0feb` | `4 × 8` | **4 B** | 8 B | `10 B = 6 + 1×4` |
| `0x0057` | 4 (`fill` corrupt) | Non-Dist ILS (8B) | — | `4 × 4` + scalars | **4 B** | 6 B | `12 B = 8 + 1×4` (old read header as 2×6B) |
| `0x0fbf` | 1 (`fill` corrupt) | Dist ILS (6B) | `0x005e` | `4 × 6` + scalars | **11 B** | 14 B | `28 B = 6 + 2×11` (old read header as 2×14B) |

### Root Cause 2: Union Truncation via `GetUnionMap()` `#DE` Double-Fault (`tools/patport_field_emu.py`)
Stubbing `CcgIshUnionFieldLayout::GetUnionMap()` returned a zeroed `CMap` (`m_nHashTableSize == 0`), causing PatPort's `CMap::Lookup` to divide by zero (`INT 0` → double fault) and silently abort every union block builder after Option #1.

Fixing `GetUnionMap()` (plus `CgIshListAttribStruct`, `GetNumCfgBytes`, and `cgIshUpdateAsPerByteSpread`) recovered every union branch with **0 faults**:

- **`0x0fd4` (Dist ILS 6B, hdr `0x0fd5`):** Top-level `VAR_UNPADDED_SPLIT_BLK` union `11674` (discriminator field `10617` in block `0x0fe4`) switches between:
  - Branch 1: List `10643` (4 fields covering bytes `0..4`, padded `entry_sz_bits = 88` = 11 B)
  - **Branch 2: List `10863` (6 fields covering all 11 bytes `0..10`, adding `14601` `u16@5` and `14610` `u32@7`)** — *this* is why `0x0fd4` entries are 11 bytes on disk!
- **`0x0fd1` (Non-Dist ILS 8B):** Top-level union `10724` (same discriminator `10617` in `0x0fe4`) switches between:
  - Branch 1: List `10642` (3 fields covering bytes `0..4`, `entry_sz_bits = 72` = 9 B)
  - **Branch 2: List `10804` (5 fields covering all 9 bytes `0..8`, adding `14611` `u32@5`)** — missing branch 2 caused `extent=5` vs `ledSz=9`, producing **the remaining 10 of 22 `unknown` instances** (`17 B = 8 + 1×9`) and **the remaining 7 of 12 corrupt `fill` decodes** (`80 B = 8 + 8×9`, old parsed as `16×5 B`).
- **`0x0ffd` (Dist ILS 6B, hdr `0x0ffc`):** 36 instances previously missed by the schema loader now decode cleanly: List `11522` (`entry_sz = 35 B`) containing embedded `FIXED_PADDED_SAME_BLK` union `11556` (`31 B = 248 bits`, discriminator `11501` at byte `0`).

### Root Cause 3: `GetNumCfgBytes()` Offset Shift on ILS Header Blocks
Previously, `patport_field_emu.py` stubbed `GetNumCfgBytes()` to a page-aligned heap pointer (`0x7000x000`, low byte `0`), shifting all **38 portable (33 mobile) ILS header blocks** left by 12 bytes (e.g., `0x0049` fid `8803` was reported at byte `0` instead of byte `12`).

---

## 4. Rules for Adding / Removing List Entries (Task B Implementation Guide)

When implementing list entry insertion or deletion in `open_astro.schema` + `CpgWriter` (variable-length `set_block_payload`):

1. **Non-Distributed ILS (`ListFormat=6`, `isDistILS=0`, 8-byte header):**
   - Check `new_count <= max_leq` (u16 at `[4..6]`).
   - Update `leq` (`u16` at `[6..8]`) to `new_count`; keep `listType = 0` (`[0..2]`) and `ledSz` (`[2..4]`) unchanged.
   - Resize payload to `8 + new_count * ledSz` bytes; recompute block header length, CRC-16-CCITT, and `Strm_0` directory length + CRC.
2. **Distributed ILS Listlet (`ListFormat=6`, `isDistILS=1`, 6-byte header) + Header Block (12-byte header):**
   - Read `ledSz` (`[2..4]`), `maxLeq` (`[4..6]`), `maxLLeq` (`[6..8]`), and `firstLink` (`[8..12]`) from the paired Header Block (`hdr_blk_id`).
   - Walk the singly-linked chain via each listlet's `[0..4]` `nextLink` (`[u16 tag][u16 inst]`, `0` = tail).
   - If `lleq < maxLLeq` in the target listlet: insert/remove `ledSz` bytes, update `lleq` (`[4..6]`), resize the stream, and update `Strm_0`.
   - If inserting exceeds `maxLLeq` (and total entries `< maxLeq`): allocate a new listlet instance (`[tag, new_inst]`), write `new_link` into the previous tail's `[0..4]`, set the new tail's `[0..4] = 0` and `[4..6] = 1`, and register the new stream in `DataStg/Strm_0`.
   - If removing empties a non-first listlet: unlink it from the predecessor's `[0..4]` and remove its stream from `Strm_0`.
   - Update any paired cross-block structures (e.g., adding a zone/channel updates `0x000d` zone names, `0x0ffc` header + `0x0ffd` channel listlet, and `0x0fff` channel text listlet).
3. **Standard Contiguous-LEQ List (`ListFormat=1`, `0x0018`–`0x001b`):**
   - Update the preceding LEQ field (`m_leqID`), resize by `±entry_sz`, and update block length/CRC/`Strm_0`.
4. **Cross-Block Reference / Directory Invariants:**
   - Every stream length change updates the stream's 2-byte length header, trailing CRC-16-CCITT, and its 10-byte entry in `DataStg/Strm_0`.
   - Never touch Partition `0x82`.

---

## 5. Fleet Verification Summary

| Metric | Previous `open_astro.schema` | Exact `cgIsh10c.dll` Model |
|---|---:|---:|
| Non-Dist ILS (`8B` header) | 161 (`header`) | **182** |
| Dist ILS (`6B` header) | 179 (`header6`) | **228** (includes 36 `0x0ffd` previously missed) |
| Standard `ListFormat=1` | 15 (`counted`) | **15** |
| `fill` (false positives) | 12 (all corrupt) | **0** |
| `unknown` | 22 | **0** |
| **Total list blocks verified** | 389 (34 bad) | **425 / 425 (0 failures)** |
| **ILS Header blocks verified** | — | **200 / 200 (0 failures)** |
| Floating fields (`is_fixed_addr == 0`) | unknown | **2** (`0x0048` fids `4861`, `4860` only) |
| Sub-byte list strides (`entry_sz_bits % 8 != 0`) | unknown | **0** (portable & mobile) |
