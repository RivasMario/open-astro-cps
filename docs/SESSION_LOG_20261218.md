# Session Log — 2026-12-18

Agent: Claude Code (DeepSeek-V4.1-Flash via ccr). Scope: **constraint-formula translation**
(local Ollama `qwen3-hl` 8B on TrueNAS), advisory formula evaluator, trunking band-plan
scaling, block-scoped evaluator. **100% offline — zero radio writes, partition `0x82` untouched.**

---

## 1. Formula translation (`tools/decompile_formulas.py`, `schema/formula_logic*.json`)

- **907 portable + 909 mobile `Am_Formula` constraint callbacks** translated to structured JSON
  (`summary`, `expr`, `returns`, `inputs`, `confidence`) with local `qwen3-hl:latest` (8B, $0)
  via `http://localhost:30068/v1` (WSL Fedora Python TCP forwarder → TrueNAS `100.81.194.15:30068`).
  - **Portable** (`schema/formula_logic.json`): **907 / 907**, `_source: PatPort.exe`, 0 errors
    (586 high / 320 medium / 1 low confidence).
  - **Mobile** (`schema/formula_logic_mobile.json`): **909 / 909**, `_source: PatMobDepot.exe`,
    0 errors (682 high / 217 medium / 7 low; 3 truncated to summary).
  - **Critical catch:** the first mobile pass used `PatPort.exe` (default exe) — addresses
    disassembled as garbage. Output discarded to `scratch/formula_logic_mobile_WRONG_patport.json`;
    full rerun against `C:/Users/v-mariorivas/mobile_depot/zip/PatMobDepot.exe`.
- **Tool fixes** (all in `tools/decompile_formulas.py`):
  - `_repair_json()` — bare-hex literals the 8B emits (`"slot": 0x394`, `"slot": 3a2`) → int
    before `json.loads` (fixes `Expecting ',' delimiter`).
  - `max_tokens: 700` cap + prompt line "keep expr short, never repeat" — the 4 hardest portable
    formulas were looping `slot(917) ? (slot(906) ? ...` forever until timeout; cap returns in ~5 s.
  - `_truncated_json()` — if capped mid-JSON, keep `summary`/`returns`/`confidence` and null the cut field.
  - `--timeout` (doubles for prompts > 6000 chars), `--attempts`, `--num-ctx` flags; default 180 s.
  - Manual write-up for the 2400 B-capped `conCreateDeleteFppChannelsAndPersonalities` (FPP enable:
    pad Zone Channel Assignment to 16 records, insert ConvPers block, sibling 7512 = 1; disable:
    confirmation, clear refs across ASTRO/MDC/Scan/Trunking, delete 16 FPP records, sibling = 0).
- **decomp-kit lesson** (`d3339ae`): `LESSONS.md` §17 + `LOCAL_AI.md` "Small-model JSON tasks:
  serialize and repair" — NUM_PARALLEL=1 serialization, JSON repair, size-driven timeouts,
  resume-by-name, summary-vs-expr trust, no domain LoRA.

## 2. Advisory formula evaluator (`src/open_astro/schema/formula_eval.py`)

- Safe AST-subset evaluator (no `eval`; `field(id)`/`slot(id)`, bool/bit ops, comparisons, arithmetic).
- `Schema` loads `formula_logic[_mobile].json`; CLI `open-astro validate-cpg <file>`
  (`--family`, `--show`, `--json`); API `GET /api/editor/validate`.
- **Block-scoped context (widen):** slots resolve inside the target block's slot namespace;
  slot 916 = field's own value; slot 917 = 1-based record index; per-row evaluation; `mixed` status.
- `205CFR2930.cpg`: **35 pass / 93 fail / 36 value / 393 unevaluable / 350 skipped** (was 31/75/26/425).
  Advisory only: LLM `expr` is a hint; `summary` + `inputs` are the usable artifact.

## 3. Trunking band-plan scaling (`tools/range_scaling.py`, `schema/range_scaling*.json`)

- `unpackRebanded800MHzFreq` / `unpackApcoCtrlChan` / `unpackObtControlOrFailsoftFreq` are now
  **`band_plan_freq`**: `shown = 851.0 + stored * 0.00625` MHz (verified 104 fleet values,
  all in 851.0..869.99375 MHz). 8 P / 7 M fields. Wired into `Schema.to_display` / `to_stored`.
- Multi-field CList entries now record `clist_fields` member ids (and `xform_field`/`xform_slot`).
  Per-field math for the 5 remaining CList groups (Man Down, Pretime, TxGain, ObtTable, mobile
  BandPlanMaxChanList / VrsSteering) is still not modeled.

## 4. Verification

- `python -m pytest -q`: **794 passed, 19 subtests passed** (0 failures; 3 new in
  `tests/test_formula_logic.py`).
- Dashboard `docs/decomp_progress.html` updated (formula translation meter 100% both families,
  open-items table, evaluator numbers).
- Commits: `9adb1a1`, `70d95ff`, `9a187eb`, `36d119c`, `4731c3b`, `2685436`, `09737d6`
  (open-astro-cps); `279931b` (homelab forwarder 30068); `d3339ae` (decomp-kit).

## 5. What's Left

- **Offline:** 5 CList multi-field transforms (per-field math); evaluator coverage beyond 164/907
  (needs object refs / context flags 8/12/16, 4100, 4500); mobile-only VRS steering / band-plan max.
- **Bench:** live `0x0107` wire capture (`WIRE_PROFILE_CONFIRMED`), WinXP CPS `0x0048` read-serving
  capture, OTA ADP decrypt + physical Scan press on `205CFR2930`.
- `RemoteProtocols01.dll` (legacy SB9600/SBEP) mapped by export only — not needed for XTS path.
