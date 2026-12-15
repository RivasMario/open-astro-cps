# Deprecated

Files kept for the record, not for use. Nothing in `src/`, `tools/`, `tests/` or `schema/` imports or
reads them, and pytest does not collect this folder (`testpaths = ["tests"]`).

## `field_ids_bit_reading/` (retired 2026-12-15)

The first attempt at recovering per-block field layouts from `PatPort.exe`.

| File | What it was |
|---|---|
| `patport_field_layouts.py` | Static sweep of every block builder's `AddField` call sites |
| `block_field_layouts.json` | Its output: per block, field `id` and a derived `bit` |
| `build_field_ids.py` | Split those ids into "per block" and "shared across blocks" |
| `field_ids.json` | Output of `build_field_ids.py` |
| `test_field_ids.py` | Tests pinning the two readings below |

**Why retired — both readings were wrong:**

1. *"A field id is a bit position: `bit = (id - 3176) * 8`."* `CcgIshDataLayout::AddField`
   (`cgIsh10c.dll` export `0x6640`) only files the field object into three MFC `CMap`s keyed by id.
   `shr id,4` is the stock `HashKey<UINT>` bucket; `+0xc` is the map's value slot, not a length.
   Byte offset, width and MSB live in the field-layout constructor arguments instead.
2. *"Ids are shared across blocks."* The generic builder `0xc47ac2` is a `switch` on block id. The
   linear sweep followed only the fall-through case (`0x0064`), so 38 blocks were given `0x0064`'s
   101 fields.

**Use instead:** `tools/patport_field_emu.py` (runs each builder under emulation) and its output
`schema/block_fields.json`, checked by `tools/check_block_fields.py` and `tests/test_block_fields.py`.
Full account: `docs/SESSION_LOG_20261214.md`, "Sixth addendum".

The scripts here use repo-relative paths from their old locations and will not run as-is.
