# Session Log — 2026-12-14

Agent: Claude Code (DeepSeek V4.1 Flash via `ccr`). Scope: UI/control audit of all three front ends
(`rust/open_astro_cli` web + desktop, `src/open_astro/web`), fix dead buttons, add a working button
editor, and record cross-project lessons in `decomp-kit/LESSONS.md` §15. Offline only — no radio writes.

## Root cause summary

The reported "buttons do nothing" was **not** styling. Four independent breaks, all reproduced live:

1. Web `#pane-buttons` was wired to the JSON key `buttons`, which no decoder emits, to the element
   `scanOut` (which lives in the ADP pane), under a `0x0020 / 0x003C` heading while the editable table
   is `0x0016`/`0x0017`. Result: a blank pane that only ever showed scan lists.
2. There was **no** button write path in any UI. The Python `/api/buttons` route existed with a passing
   test but had zero callers, in any of the three front ends.
3. `ButtonPatcher.from_file` could not read a real structural dump — it was built against a hand-made
   `{"objects":[...]}` fixture. `open-astro buttons backups/205CFR2930_structural.json` failed outright.
4. The Rust desktop `Buttons` pane was `render_json_field_pane(&["scan_lists","buttons"])` — read-only JSON.

## Fixes

- **New `rust/open_astro_cli/src/button_table.rs`**: parses `0x0016`/`0x0017` out of `streams[].decrypted_hex`
  (`<tag><instance><len><payload><crc>`, `len` includes the CRC), rewrites tokens and re-frames the length
  and CRC-16-CCITT. Carries the momentary token vocabulary **separately** from the switch tables
  (Light `0x2c` vs `0x18`, Monitor `0x2b` vs `0x19`, Emergency `0x48` vs `0x1f`). Unit tests cover the
  round-trip, aliases, and a short-token rejection.
- **Web UI**: real button editor (short/long `select` per control, Save Short / Long / Both) backed by
  `GET /api/buttons?file=` and `POST /api/save-buttons`. Pane heading corrected to `0x0016`/`0x0017`.
- **HTTP fixes**: `query_param` helper (old `split('&')` truncated `+`-encoded values); bad FLASHcode now
  renders a message instead of dumping the raw error; `activeCp` cleared when a load fails; save handlers
  check `r.ok` before re-rendering; `+ New XTS/XTL` probes for a free filename instead of clobbering.
- **ADP keys**: web/desktop saver normalises to bare uppercase hex in `key_data` (`parse_adp_key` result
  re-encoded), so a pasted `0xA1B2C3D4E5` no longer persists with the `0X` prefix into the Python model;
  renamed the desktop field from `key_hex` to `key_data`.
- **Desktop**: real `Buttons` pane with staged per-(control, press) selection and a Save that re-frames
  through `button_table` and writes the JSON.
- **Rust CLI**: new `buttons <file> [--set BTN=FUNC] [--long] [--list] [--write]` mirroring the Python
  `open-astro buttons` command, so the Rust binary is no longer missing a Python feature.
- **Python**: `ButtonPatcher.from_file` accepts the structural `streams` shape and strips header+CRC;
  `FUNCTION_TOKENS` extended (zone-select, channel-select, talkaround) with a comment that the two table
  families use different bytes, plus a structural-load test.

## Verification

- `cargo test` 46 passed (was 41; +4 `button_table`, +5 `web_ui` button/handler, −4 removed nothing).
- `pytest --ignore=tests/test_rcmp_and_kvl.py` 292 passed (kvl test aborts the run here because this box
  has no `pyserial`; unchanged, not caused by this work).
- Live smoke on `127.0.0.1:8811`: page serves 4 `saveButtons` hookups, `GET /api/buttons?file=zz_cli.json`
  returns rows + the 17-function vocabulary, `?start=ZZZ` returns 400. CLI patched `side3` 0x36→monitor
  with a valid rebuilt CRC.

## Still open / next

- `0x36` on `side3` decodes as unknown; real tables carry it (205CFR2930 short+long, 205CMB2249 both).
  Tag it from the Depot dialog resource map before calling it.
- Rust CLI has no `--edit` emitter; a confirmed button edit still needs the Python `buttons` command (or a
  conversion step) to reach `rcmp_replay_write.py`.
- Button editing is JSON-only. Writing it back into a `.cpg` needs a `CpgWriter` button patch (stream
  `0x0016`/`0x0017` by tag, CRC via `_recompute_stream_crc`) — not implemented this session.
- No on-hardware reflash of the button edits yet; screenshots of the new pane and a radio pass are owed.

## Addendum — the Scan button (why "red = scan" was silent)

**Two causes, not one, and neither was the button token.** The button token `scan`
(0x1e) writes fine; the radio refuses to engage scan because of the codeplug around it:

1. **Every fleet backup has an all-`0xFF` member list** (`0x0049:0`) — the documented
   "empty scan list, firmware bonks" condition.
2. **No personality carries the scan-list pointer.** Working ground truth:
   `backups/407CHT0214.cpg` has `0F F1 00 00` at personality payload offset 11; every
   other radio has `00 00 00 00`. Radio 4's working objects (commit `65dfe0e`) confirm
   the `0x0049`/`0x0FF0`/`0x0FF1` shapes.
3. Deployment slip: commit `02aefe1` added a scan patch to `tools/flash_radio_adp.py`
   but `apply_scan_patch.py` was never run, so the flasher has `sw_20`/`sw_22` and no
   `val_49`/`val_fcf` today. The patch was silently lost in a rewrite.

**Also found:** `CpgParser.parse()` truncated every `decrypted_hex` to 64 bytes, so any
object longer than 64 B (personalities are 75 B) could not round-trip from a structural
dump. Fixed to store the full stream.

**Fix:** `scan_linkage.py` / `scan_link.rs` / `open-astro scan-link` / web + desktop
panes populate the member list, write the zone cursor, set the list count, and plant the
`0x0FF1:0` ref. `0x36` remains an unidentified side-3 token; it is unrelated to scan.

**Verified offline:** detector flags both problems on a real 205CFR2930 dump, linking
clears them, every rewritten stream keeps a valid length+CRC, and the derived bytes match
Radio 4's working shapes. **Not yet proven on hardware** — needs a `0x80` write of a
linked dump to 205CFR2930 and a physical Scan press.

## Second addendum — whole-zone scan + ADP verification

**Scan is now per zone, not a hand-typed channel list.** The user's ask is "sit on a zone and let it walk
every channel". `link_scan`/`scan_link::link` treat an absent channel list as "the whole zone", reading the
zone size from its `0x0FFF` name table (count at `[4:6]`). Member slots still cap at 16 (one rotary
revolution) but the recorded `0x0FF1[21]` count is the true zone size, so a wider zone still schedules every
channel. CLI: omit `--channels`. Web/desktop: leave the box blank ("Scan Whole Zone").

**ADP: strapping was already correct, verification was missing.** `ch3_z1` in `flash_radio_adp.py` already
carries `01 40` at record offsets 26/27 (key id 1, secure) — matching the confirmed secure record
`0x0FFB:1` in `205CMB2249_ADP` (`…00 00 01 40…`, off 16–27 = `02 00 01 00 0a 00 00 10 00 03 88`). An earlier
edit of mine that assumed "empty" bytes and inserted a longer strapping block was reverted. So the data was
fine; what was missing was a way to *check* it. Added:

- `audit_encryption` / `adp_audit::audit`: Secure with no key id, unknown key id, empty or short key body,
  Secure channels with no keys defined at all. Warns on unknown strapping and missing NAC.
- `dsd_fme_command` / the audit's `command`: a DSD-FME `-K <key>` invocation over the encrypted frequencies —
  the actual rig decrypt test. Refused unless the audit is clean.
- CLI `export-sdr --audit-adp [--key HEX]`, web `POST /api/audit-adp` + audit card.

**Still unproven:** whether the radio decrypts these channels, and whether RSM on the speaker grille is
reachable. Both need the bench.

## Third addendum — virtual bench only (no radio connected)

Everything below was proven against `tools/virtual_radio.py`, not hardware.

Built the missing last mile: `scan-link` now takes a `.cpg` (plus `-t`/`-o`) and patches it through
`CpgWriter` by tag, asserting each payload keeps its size (all three do — 31/51/30 B). Emitted
`scratch/linked.cpg`, verified 148/148 CRCs clean, then added `tools/virtual_flash.py` (write session →
commit → read-back compare) and proved it: 146/146 objects match, 0 differ.

Read-back fidelity lesson: the mock caps a read-ack at the real 248-byte record MTU and truncates while
advertising the full length. That is faithful emulation, so the harness compares oversized objects on their
prefix only (`8 verified on prefix only, MTU-capped`) rather than treating the cap as a failure.

Secured path also proven end to end on `205CMB2249_ADP`: link → flash → read-back 152/152 → decode shows
key `A1B2C3D4E5`, channel Selectable key 1, audit clean, rig command emitted.

**ADP decode was broken and is fixed.** `cpg_decode.py` never read `0x005D` (so `encryption_keys` was always
empty) and never set strapping. Both added: key table is 14-byte entries of `<index:4 ascii> <body:10 ascii>`
after an 8-byte header, and strapping is key id at 26 / algorithm at 27 in a `0x0FFB` record.

**Real finding:** `721CLZ0655` straps 55 channels and `407CHT0214` straps 32, but neither backup carries a
`0x005D` key table — so those two radios cannot decrypt until a key is loaded and the audit now fails loudly
on them. Also fixed: zone decoding borrowed the next personality's records for trailing channels and inherited
its strapping (zone 12 reported zone 4's); ownership is now bounded by the head table's own count.

**Still needs the bench:** the physical Scan press, LED/button behaviour, and whether DSD-FME actually decodes
the ADP frames.

## Fourth addendum — the block is a file, and it is reachable

`cgIsh10c.dll` (the ISH layout engine holding `AddField`) is **not** on the Drive tree loose — only
`ISSetup.dll` and a handful of NetworkRadioProgrammer DLLs are. It lives inside the InstallShield cabinets:
`data1.cab` / `data2.cab` in both the CPS RAR and `ASTRO_25_PORTABLE_DEPOT_R20.01.00.zip`.

InstallShield cabinets are not readable by `bsdtar` ("Unrecognized archive format") and 7-Zip is not
installed, so `unshield` is required. It has no prebuilt release asset (1.6.2 publishes none), so it has to
be built: source is cloned at `~/unshield`, `cmake` and `gcc` are present via Strawberry Perl
(`C:/Strawberry/c/bin`). Cabinets are staged under `~/astro_extract` and `~/depot_x`.

To unblock, from `~/unshield`:

    mkdir b && cd b && cmake .. -DCMAKE_BUILD_TYPE=Release && cmake --build . --target unshield -j4

then

    ./b/unshield.exe x -d ~/cps_tree "<...>/data1.cab"
    ./b/unshield.exe x -d ~/cps_tree "<...>/data2.cab"

and grep the result for `cgIsh10c.dll`. Once present:

- `tools/patport_field_layouts.py` learns the real `AddField` semantics (bit vs byte), and the 104 shared
  field ids get names instead of staying anonymous;
- `docs/where_we_are.html` step 3 closes.

## Fifth addendum — gate cleared: `AddField` semantics settled

Built `unshield` (cmake + Strawberry gcc), extracted the Depot installer cabinets, and recovered
`RDK_DLL_s/cgIsh10c.dll` (204,800 B) to `~/depot_tree`. The CPS RAR's own cabinets produce a bit-identical
header but `unshield` still refuses them; the Depot copy unpacks, so use that one.

`CcgIshDataLayout::AddField` (export `0x6640`) disassembles as: `shr id, 4`, hash lookup on the result, and
the length stored on the field object at `+0xc`. Two consequences:

- the pushed constant is a **global field id**, not a per-block offset — ids are shared across blocks
  (0x0049 and 0x0FFB both use 3500), and groups are 16 ids;
- a bit position in the layout bitstream is `(id - 3176) * 8`. Successive ids land one bit apart with
  reserved gaps, which is what a bit-oriented schema looks like.

`schema/block_field_layouts.json` now emits `id` and `bit`; tests pin the global-id and bit maths.

Still open: **widths**. The length at each call site is still a register (`eax`/`ecx`/`edx` feeding AddField),
so it has to be traced to its source per field before a complete schema exists. That is step 4.

## Sixth addendum — Claude Code (Opus): fifth addendum was WRONG; real field layouts recovered

Re-checked the binaries. The `(id - 3176) * 8 = bit` reading is wrong, and so is "ids are shared across blocks":

- `AddField(id, alias, field*, ordinal)` only files the field object into three MFC `CMap`s keyed by `id`.
  `shr id,4` is the stock `HashKey<UINT>` bucket. `+0xc` is the CAssoc value slot, not a length.
- Layout lives in the **field-layout ctor args**, stored on base `CcgIshFieldLayout`: `+0x18` byte offset
  (`GetByteOffset`), `+0x20` MSB start (`GetMsbStart`). `NumFieldLayout(id, byte_off, nbits, msb, ...)`.
  Byte offset is a running cursor (helper `0x1228502`), so it only exists at run time.
- Generic builder `0xc47ac2` is a `switch(item_id)`. The old linear sweep followed only the fall-through
  case (0x0064), so 38 blocks got 0x0064's 101 fields — that is where "shared ids" came from.

**New:** `tools/patport_field_emu.py` (unicorn): runs dispatcher → builder per block, stubs IAT calls,
records ctor + AddField args, recovers from dangling-pointer faults / zero-size CMap #DE. Output
`schema/block_fields.json`: per field `id, layout, top, kind, byte_off, msb, nbits` (+ list `entry_layout`).
Validated by hand: 0x0FFB bytes 20–29 tile exactly (e.g. byte 20 = 1+1+1+1+1+2+1 bits msb7→0).
`tools/check_block_fields.py` = offline gates (no bit overlap per layout; top-level extent ≤ real payload
length in the 4 fleet backups). ~35 blocks have no fields in their builder (switch `default`) — labelled
"opaque/raw block", not failures.

PatPort used: sha256 `ae26c95c…0cc4` (re_paths resolves to the `Crack\` copy; same bytes as re_quarantine).
Builder code is the schema reference only.

**Next (pick up here):**
1. Gates PASS at handoff: 169 blocks, 1932 fields, 0 emu problems; fits=122 too_long=0 overlap=0 unseen=14 (14 = blocks absent from fleet backups).
2. Retire `patport_field_layouts.py` / `block_field_layouts.json` / `build_field_ids.py` / `test_field_ids.py`
   (built on the bogus semantics), repoint `layout_sheet.py` + `where_we_are.html` to `block_fields.json`.
3. Add a pytest on `block_fields.json` (tiling + 0x0FFB spot values).
4. Name fields: ids → CPS dialog/string resources.

## Seventh addendum (2026-12-15) — Claude Code (Opus): old field-id files retired

- Moved `patport_field_layouts.py`, `build_field_ids.py`, `block_field_layouts.json`, `field_ids.json` and
  `test_field_ids.py` to `deprecated/field_ids_bit_reading/`, with `deprecated/README.md` explaining why.
- `tools/layout_sheet.py`, `README.md` and `docs/where_we_are.html` now read `schema/block_fields.json`.
- New `tests/test_block_fields.py`: shape (169 blocks / 1932 fields / 0 problems), no bit overlap per block,
  0x0FFB byte 20 + byte 21 spot values, 0x0049 head, extent fits fleet payloads.
- `pip install pyserial` on this box lets `tests/test_rcmp_and_kvl.py` run (it `sys.exit`s on import otherwise).
- `pytest`: 518 passed, 19 subtests.

Next: name fields (ids → CPS dialog/string resources).

## Eighth addendum (2026-12-15) — Claude Code (Opus): mobile programmer extracted; emulator order bug fixed

- Unpacked `ASTRO_25_MOBILE_DEPOT_R15.00.00.zip` (Python `zipfile`; no cabinets, `PatMobDepot.exe` is loose)
  to `~/mobile_depot/zip`. Same 32 field-layout imports as PatPort, so the emulator applies unchanged.
- `patport_block_map.py` now detects the dispatcher (`find_dispatch`) and generic builder from the binary
  (`-o` for output). PatPort: `0x7d6dd8` / `0xc47ac2`, output byte-identical to before. Mobile: `0x7d4aa4` /
  `0xc98c1b` → `schema/block_type_map_mobile.json` (193 registrations, 191 distinct; 0x001f and 0x0025 are
  registered twice). Partitions: 0x80 + 0x81 only (no 0x85).
- **Bug fixed in `patport_field_emu.py`:** one unicorn instance reused across blocks leaked state even with
  memory/registers reset, so results depended on order (0x003c, 0x0fe7, 0x0ffd came out empty; 0x003d got 4
  fields instead of 6). Now a fresh emulator per block (0.07 s). Spot-checked: single-block runs match the
  full run, both programs.
- Portable now 169 blocks / 2,106 fields / 17 empty; gates fits=138 too_long=0 overlap=0 unseen=14.
  Mobile `schema/block_fields_mobile.json`: 191 blocks / 2,518 fields, 0 overlaps (no mobile backups to
  check extent).
- `tools/diff_block_fields.py`: 125 blocks identical, 28 changed (fields added/dropped; only 4044/4201 in
  0x0021/0x0023 move, into a nested layout), 16 portable-only, 38 mobile-only (0x006a = 180 fields).
- Binary comparison (SHA-256) of the mobile package vs portable installs: fhAdk10c, UdcDrIsh10c, udcIsh10c,
  Rdb50c, pip50c, Prn50c, adkGen10c, udcDrXAdk10c identical; cgIsh10c, Rud50c, Rui50c, ruiX50c, udcXAdk10c,
  SECURITYLIB rebuilt; PatMobDepot, patmhopt_a/b, scpw32/scpw32a, SysKeyAdmin mobile-only.
- Tests: `tests/test_block_fields.py` covers mobile + the diff + an order-independence regression. 712 passed.

Next: name fields (ids are shared keys across both programs, so one naming pass covers both).

## Ninth addendum (2026-12-15) — fields named

Field id == the programmer's RT_STRING resource id for that field's label. `tools/name_fields.py` copies
the label into each field's `name`: portable 2,103/2,106, mobile 2,514/2,518 (unnamed ids 8356, 10009,
10010, 14526). Shared ids carry the same label in both programs (1,767/1,768; 8247 differs). Examples:
0x0FFB byte 5 bit 7 "Receive Only Personality", 0x0FFD field 0 "Personality Type". Correction: 0x003c is
the Dynamic Adjacent Site list, not a button table. `layout_sheet.py` prints names. 713 tests pass.

Next: value names for enum fields (dropdown options), then the schema-driven editor.

## Tenth addendum (2026-12-15) — field VALUES: work in progress (`tools/patport_value_emu.py`)

Not finished; tool committed so another agent/machine can continue. What is established:

- Three id spaces. Layout field id (block_fields.json) -> UI database slot id via
  `CudcIshDbCgXchg::Add(field_id, slot_id, layout, block[, transform])` (udcIsh10c; both ids immediates; 2,255
  sites; 1,919 first args are known field ids). Slot -> type via `Am_Object::Add_Part(slot, typeObj, bool)` chains
  in big init functions. Types: `CDbListInfo::Make(Am_Value_List, int, name)` (labels = string literals + ints),
  `CDbRange::Make(min,max,step,..)`, or rdkBool/Int/String/Long prototypes.
- Emulator: fake Amulet toolkit (handles), callee-pop sizes from the real DLLs' `ret N` (`--dlls` dir with
  pip50c/Rdb50c/udcIsh10c, e.g. depot_tree/RDK_DLL_s), prologue-filtered function starts, 256-byte stub heap.
- Last full result before the heap fix: 2,106 fields -> 803 typed (149 range, 120 list, 263 bool, 100 int, 52
  string ...), 1,194 slot-but-no-type, 207 no slot link. Examples verified: "Language Selection" (4 bits) =
  English/Français/Español/Português; "Time format" = Disabled/12 hr/24 hr; "Date Format" = 3 formats.
- Gap being closed: most untyped slots are in init functions that died on heap exhaustion (now fixed; rerun
  pending). Range values come back as raw Am_Value (type word, int) — decode still to do.

Run: `python -P tools/patport_value_emu.py --dlls <RDK dll dir> -o scratch/fv_raw.json`, then join with
`links` + `objs[*].parts` (see scratch/join_values.py pattern). Output schema/field_values.json not written yet.

## Eleventh addendum (2026-12-15) — field values extracted: `schema/field_values.json`

Finishes the Tenth addendum's work in progress. `python -P tools/patport_value_emu.py --dlls <RDK dll dir>
-o scratch/fv_raw.json` then `python tools/build_field_values.py scratch/fv_raw.json` (writes
`schema/field_values.json`). Emulator fixes that took it from 803 to 1,275 typed fields, 0 errors:

- Fake toolkit now iterates lists (`Start/Next/Last/Get`). The stubbed `Last()` returned a heap pointer, so
  `while(!l.Last())` loops in helpers like 0x119d341 never ended and the biggest init functions ran 0 of their
  `Add_Part` calls (0x10dc903: 0 -> 248).
- Null page 0..0xFFFF mapped read/write, no exec: run-time context globals are null in emulation and
  `[null+0x4a4]` must read 0 rather than end the function.
- `Am_Value_List` wrapper conversion uses the +4 data word; `Am_Object(const Am_Value&)` reads value at +4.
- List entries that are objects (rdkStringObj with label in slot 0x395) resolve to their label.

Result over 2,106 portable fields: list 252, range 290, bool 524, int 121, string 61, long 15, other/char 12;
624 have a UI slot whose type was not recovered; 207 have no UI slot (hidden/derived). Range order is (min, max,
default, step) in display units: e.g. XL Scan Unsquelch Duration 0..6375 default 875 step 25 in an 8-bit field.
Checks: every list is resolved strings; lists fit field width except 0x0fe7 Trunking Coverage Type (5 options, 2
bits; filtered at run time); 230/234 integer ranges fit width, the 4 others are 0x000a keypress durations split
over two nibbles. Tests: `tests/test_field_values.py`. Mobile run and the 624 untyped slots are next.

## Twelfth addendum (2026-12-15) — mobile values; slot defaults; record references

- Mobile run: `python -P tools/patport_value_emu.py <PatMobDepot.exe> --dlls <mobile depot dir> -o
  scratch/fv_raw_mobile.json`, then `build_field_values.py scratch/fv_raw_mobile.json
  schema/block_fields_mobile.json -o schema/field_values_mobile.json`. 0 errors; every mobile init function runs
  all its static Add_Part calls (checked per function), so the remaining gap was not emulation coverage.
- Most "slot but no type" fields are plain value slots: record objects get `Am_Object::Set(slot, value)` with no
  type object. The Set overload's value type is the field type and the value its default (`"from": "slot
  default"`). 534 portable / 852 mobile fields typed this way.
- 51/53 slots are set up by `dbRdkSetUpReferenceFromRecordToAnotherRecord(rec, rec, slot, int, name)`: the field
  is an index into another record list (e.g. 0x0ffa "DVRS Private Call Key Select"). Type `ref`; static scan
  `ref_slots()`; target list not yet named (the record sets are passed in registers).
- Totals: portable 1,848/2,106 typed (51 slot-untyped, 207 no UI slot); mobile 2,240/2,518 (71, 207).
- Portable vs mobile on shared fields: 1,559 identical, 72 differ. Examples: keypress durations max 6200 ms
  portable (two nibbles) vs 750 ms mobile (one nibble); keypad option 0 "No Keypad" vs "Limited Keypad".

## Thirteenth addendum (2026-12-15) — UI layout: sheet > page > group > label per field

`tools/ui_layout.py` (static) -> `schema/ui_layout.json` (+ `_mobile`). The programmer builds its UI as a tree of
"rep" objects in code; constructor immediates (reversed push order = argument order):
`CUiPsRep(?, ?, caption_sid, ?)` sheet; `CUiPageRep(?, dialog_id, caption_sid, parent)` / `CUiDlgRep` page;
`CUiGrpCtrlRep(caption_sid, GRPTYPE, ctrl, win, parent, frame_ctrl)`; `CUiSCtrlRep(CTRLTYPE, ctrl, label_sid, win,
grp, label_ctrl, ., .)`; `CUiTblColumnCtrlRep(col, header_sid, width, win, .)`; `udSetCtrlRepSlot(obj, slot, mask,
ctrl, dialog_id)` binds a UI slot to a control.

Two joins: field -> slot (xchg links) -> udSetCtrlRepSlot -> dialog -> page/sheet (806 slots); and, because a
field id is its label's string id, a control / column / group whose label sid equals a field id places that field
directly (590 placements, all 590 labels equal the field name). Portable: 1,116 of 1,899 UI-linked fields placed,
30 sheets, 182 pages; mobile 1,189. Dead ends noted: `CDbFieldAccess(slot, objAccess, 0, fmt)` is database-level,
not UI; `Am_Value_List::Add(int)` runs of slot ids are a record's slot list. Remaining 783 unplaced are mostly
table-view blocks (0x1005, 0x003a) where the column binding goes through registers.

## Fourteenth addendum (2026-12-15) — no-UI fields classified; every UI field typed; slot names

- **207 fields with no UI slot** now carry a class in `field_values.json` `unlinked` (rule-based, by layout kind
  and name): nested list 77, hidden setting 94, block pointer 19, opaque 12 (stored password parts: copy as-is),
  count 5 (list lengths). Mobile: 104 / 83 / 19 / 0 / 1. Editor rule: never offer these as free inputs.
- **Last 51 untyped portable fields** are references by name (OTAC / Mode Steering zone+channel pairs, scan
  members, Key Select, list-item names, Recref, block pointers): typed `ref` with `"from": "name rule"`.
  Portable now 1,899/1,899 UI-linked fields typed; mobile 2,291 (20 left).
- **Slot names:** `Am_Register_Slot_Key(slot, LoadString(sid))` — the name argument is the string-resource helper
  called just before (`push 0; push sid; call`). `ui_layout.slot_names()` recovers 3,153. They name record sets
  ("Secure KMF Profile", "Zone Channel Assignment"), not individual fields.
- **Reference targets: not solved.** The target is `CDbRecSet(root.Get_Part(slot))`. Taking the nearest
  `Get_Part` immediate within 200 bytes gives candidates (`ref_targets()`, marked "candidate"); widening to the
  whole function gave wrong answers ("Revert Ag Key Sel" -> Zone Channel Assignment) and was reverted. Needs
  run-time state: model `Get_Part` and keep the root object across init functions in the value emulator.

## Fifteenth addendum (2026-12-15) — field rules, tree order, table columns

- **Field rules** (`tools/field_rules.py` -> `schema/field_rules.json` + `_mobile`). The toolkit's constraint
  formulas: a global `Am_Formula(fn, "conName")`, attached by `G.operator Am_Constraint*(); push property;
  obj.Get_Object(owner_slot) -> Set(property, constraint)`; `fn` reads other slots with `Get(cc, slot)` /
  `Get_Part`. 1,791 formulas; 330 attach to a field (owner slot -> field via xchg links); 130 read other fields.
  Property slots named from the formulas that target them: 0x321 enabled (504 formulas "...IsEnabled", 436 of
  504 match enable-like words, the rest are gating conditions), 0x320 valid, 0x322 editable, 0xfa3 applicable,
  0x395/0x394 value. Correction: 0x395 is the value slot, not a label (formulas there are "...Value").
  Examples: Secure Type enabled <- Secure Hardware Equipped; Tone C Frequency <- Call Format; ARS Mode valid <-
  DVRS Operation Enable.
- **Tree** (`ui_layout.json` "tree"): `CudTreeRecSetNodeInfo(template, menu, label_sid, root_slot, ...)` /
  `CudTreeNonRecNodeInfo(template, menu, root_slot, ...)` in creation order = the left-hand tree. Labels from slot
  names (string ids and slot ids share numbers, so editors use slot names only). 50 portable / 66 mobile nodes;
  mobile adds 11 "Hand Held Control Head" button editors. List nodes give each list's root slot (Secure Multikey
  19031, Zone Channel Assignment 7500), which is what reference fields point at.
- **Table columns:** `CUiTblColumnCtrlRep(col, slot, width, win, .)` — the 2nd argument is the UI slot, not a
  string id. 78 more fields placed as table columns; page left null (one function builds many tables and the
  last page leaked in). Tried and reverted: matching by header text (ambiguous across tables) and by slot-id
  labels (0 of 83 names matched).
- **Parsing fix:** `call_args` assumed a 6-byte `call [iat]`; direct 5-byte calls to thunks failed to parse.
- **Mobile button fields** (20, 0x0021/0x0023): no type object or default in mobile; options are filled per
  control head at run time. Left untyped; portable's list not copied (tokens differ by family, lesson §15).

## Sixteenth addendum (2026-12-15) — reference targets (measured)

Value emulator now models `Get_Part/Get_Object/Get_Sibling` as tagged handles ("part `slot` of object X") and
records `dbRdkSetUpReferenceFromRecordToAnotherRecord(from, to, slot, ...)`: the slot that produced the "to"
record set is the target list's root slot, named by the tree's list roots (`ui_layout.json` tree) or slot names
(`ui_layout.json` "slot_names", 3,153). 9 functions, ~3 min each (`scratch/ref_emu.py` pattern; the full
emulator run now includes these functions and writes "ref_targets").

Portable: 51 reference slots, 40 resolve to a tree list. In `field_values.json` 32 of 39 measured ref fields
carry `target_slot` + `target`: every Key Select (DVRS, trunking, Revert AG/TG, Packet Data, Hardware Key
Reference) -> Secure Multikey; Revert/Emergency Revert zones -> Zone Channel Assignment; KMF Profile Index ->
Secure KMF Profile; Tone Signaling System -> Singletone System; Auto Access Code Select -> DTMF Code. Channel refs
have no list of their own: 24 pair with a same-numbered "Zone" field (channel within that zone; marked
`target_from: paired zone field (name rule)`). Supersedes the Fourteenth addendum's "not solved".

## Seventeenth addendum (2026-12-15) — mobile reference targets; schema status

Mobile reference run: 53 reference slots; `field_values_mobile.json` gets the same coverage as portable (32
measured targets, 24 channel refs paired with their zone). Schema recovery status, both programmers:
layouts, names, types (portable 1,899/1,899 UI fields; mobile 2,291, 20 control-head button fields filled at
run time), allowed values, no-UI classes, page layout (portable 1,194 placed incl. 78 table columns), tree
order, dependency rules (330 / 335 formulas on fields), reference targets (56 of 90). What is left is
structurally out of static reach (table pages, run-time button lists) or needs a mobile radio backup.

## Eighteenth addendum (2026-12-15) — build: schema loader (commit 197b2a5)

`open_astro.schema` decodes/encodes any block from the recovered schema (portable or mobile). Nested lists:
four framings measured on the fleet — `header` [u16][u16 entry_size][u16 max][u16 count] (161), `header6`
[u16][u16][u16 count] with entry size = rest/count (179; entries can carry trailing bytes no field covers,
0x0fd4 11 vs 5), `counted` by a preceding "Quantity" field (15; that field is marked `count_for`, derived), `fill`
(12); 22 lists stay raw. Fleet: 869 blocks, 14,428 values. Encoding patches bits into a copy, so every
untouched value round-trips byte for byte (tested on every block of the 4 backups). `CpgWriter.set_block_payload`
writes a block back (CRC + Strm_0), same length only, refuses partition 0x82.

Range storage is not settled: of 1,515 fleet values with a range, 893 fit both "stored = shown" and
"shown = min + stored*step", 358 only the second, 205 only the first, 59 neither. Editors show the stored
value with the range as a hint; no scaling until confirmed per field (bench readback).

Editor split to three workers: web API (`web/editor_api.py`), web UI (`static/editor.*`), CLI (`blocks`,
`block`, `set-field`).

## Nineteenth addendum (2026-12-15) — editor shipped (780041f); handoff for vendor-CPS diff tests

Web `/editor.html` + `/api/editor/*` and CLI `blocks` / `block` / `set-field` merged (769 tests). Open items split
in `docs/NEXT_AGENT_HANDOFF.md` (2026-12-15 section): Tasks A (range scaling samples -> `schema/range_scaling.json`),
B (list add/remove diffs -> `docs/findings/list_framing.md`), C (22 unframed lists) go to a GUI-capable agent;
emulator items (range conversion functions, unattached rules, untargeted references) stay with Claude.
