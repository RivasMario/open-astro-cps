"""Batch-translate PatPort.exe / PatMobDepot.exe `Am_Formula` constraint callbacks
into clean-room structured descriptions & pseudo-expressions using an OpenAI-compatible
LLM endpoint (DeepSeek, DeepInfra `DeepSeek-V4.1-Flash` / `Kimi-K3.1-Pro`, Moonshot Kimi,
or local Ollama).

Reads `schema/field_rules[_mobile].json`, disassembles each selected formula with resolved
DLL import names, slot IDs (mapped to field/UI names), and `.rdata` constants, then sends
compact JSON-mode prompts with automatic resume/checkpointing (skips already-translated
formulas in the output JSON).

Examples:
    # Export annotated disassembly JSONL only (no API calls, $0):
    python -P tools/decompile_formulas.py --export-only -o scratch/formulas_dump.jsonl

    # Translate field-attached formulas via DeepInfra (DeepSeek-V4.1-Flash):
    set DEEPINFRA_API_KEY=...
    python -P tools/decompile_formulas.py --provider deepinfra --model deepseek-ai/DeepSeek-V3-0324 \\
        --categories field,field_option,dynamic_owner --concurrency 8 -o schema/formula_logic.json

    # Translate via DeepSeek API directly:
    set DEEPSEEK_API_KEY=...
    python -P tools/decompile_formulas.py --provider deepseek --model deepseek-chat \\
        -o schema/formula_logic.json

    # Translate via Moonshot Kimi API:
    set MOONSHOT_API_KEY=...
    python -P tools/decompile_formulas.py --provider kimi --model kimi-k2-0711-preview \\
        -o schema/formula_logic.json

    # Translate via local Ollama ($0):
    python -P tools/decompile_formulas.py --base-url http://100.81.194.15:30068/v1 \\
        --model qwen2.5-coder:14b --api-key ollama -o schema/formula_logic.json

Never commits raw disassembly into `schema/`; only structured clean-room semantics
(summary, property, expression, inputs, confidence).
"""
from __future__ import annotations

import argparse
import bisect
import concurrent.futures
import json
import os
import re
import struct
import sys
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

import capstone
import pefile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "tools"))
import patport_value_emu as ve  # noqa: E402

PROVIDERS = {
    "deepinfra": ("https://api.deepinfra.com/v1/openai", "DEEPINFRA_API_KEY"),
    "deepseek": ("https://api.deepseek.com/v1", "DEEPSEEK_API_KEY"),
    "kimi": ("https://api.moonshot.ai/v1", "MOONSHOT_API_KEY"),
    "openai": ("https://api.openai.com/v1", "OPENAI_API_KEY"),
}

SYSTEM_PROMPT = """You analyze clean-room constraint formulas from a Motorola ASTRO 25 codeplug programmer (MSVC6 x86-32, Amulet UI toolkit `Am_Object::Get(slot)` / `Am_Value`).
Given the annotated disassembly of ONE `Am_Formula` callback and its known metadata (name, target fields, property, slot-to-field map), return a STRICT JSON object with:
- "summary": concise 1-sentence plain-English rule describing what it checks or computes.
- "expr": compact Python-like boolean/numeric expression using `slot(N)` or `field(ID)` (or null if too complex/opaque).
- "returns": "bool" | "int" | "float" | "string" | "void" | "other".
- "inputs": list of {"slot": int, "role": str} actually read by the function.
- "confidence": "high" | "medium" | "low".
Do NOT include markdown fences, commentary, or raw assembly in the output.
Keep "expr" short (at most ~15 tokens); if the logic is too complex to express compactly, set "expr" to null. Never repeat a sub-expression."""


class Disassembler:
    def __init__(self, exe_path: str, slot_names: Dict[int, str], field_names: Dict[int, str]):
        pe = pefile.PE(exe_path, fast_load=False)
        self.base = pe.OPTIONAL_HEADER.ImageBase
        self.img = bytearray(pe.OPTIONAL_HEADER.SizeOfImage)
        for s in pe.sections:
            d = s.get_data()
            self.img[s.VirtualAddress : s.VirtualAddress + len(d)] = d
        self.imps: Dict[int, str] = {}
        for d in pe.DIRECTORY_ENTRY_IMPORT:
            dn = d.dll.decode(errors="ignore")
            for i in d.imports:
                nm = i.name.decode(errors="replace") if i.name else f"{dn}!ord{i.ordinal}"
                self.imps[i.address] = nm
        self.starts = ve.function_starts(pe)
        self.md = capstone.Cs(capstone.CS_ARCH_X86, capstone.CS_MODE_32)
        self.slot_names = slot_names
        self.field_names = field_names

    def _resolve_call(self, op_str: str) -> str:
        m = re.match(r"0x([0-9a-f]+)$", op_str.strip())
        if not m:
            return ""
        va = int(m.group(1), 16)
        rva = va - self.base
        if 0 <= rva < len(self.img) - 6 and self.img[rva : rva + 2] == b"\xff\x25":
            slot = struct.unpack_from("<I", self.img, rva + 2)[0]
            if slot in self.imps:
                return f" ; -> {self.imps[slot]}"
        return ""

    def _resolve_imm_or_mem(self, mnem: str, op_str: str) -> str:
        for m in re.finditer(r"(qword|dword) ptr \[0x([0-9a-f]+)\]", op_str):
            kind, va = m.group(1), int(m.group(2), 16)
            if va in self.imps:
                return f" ; IAT {self.imps[va]}"
            rva = va - self.base
            if 0 <= rva < len(self.img) - 8:
                if kind == "qword":
                    dv = struct.unpack_from("<d", self.img, rva)[0]
                    return f" ; dbl={dv!r}"
                iv = struct.unpack_from("<I", self.img, rva)[0]
                return f" ; u32={iv:#x}"
        if mnem == "push":
            m = re.match(r"(?:0x([0-9a-f]+)|(\d+))$", op_str.strip())
            if m:
                v = int(m.group(1), 16) if m.group(1) else int(m.group(2))
                if v in self.slot_names:
                    return f" ; slot {v} ({self.slot_names[v]})"
        return ""

    def disasm_fn(self, va: int, max_bytes: int = 2400) -> Tuple[int, str]:
        idx = bisect.bisect_right(self.starts, va)
        end = self.starts[idx] if idx < len(self.starts) else va + 0x200
        size = max(16, min(end - va, max_bytes))
        rva = va - self.base
        if rva < 0 or rva + size > len(self.img):
            return 0, ""
        lines = []
        for x in self.md.disasm(bytes(self.img[rva : rva + size]), va):
            ann = self._resolve_call(x.op_str) if x.mnemonic in ("call", "jmp") else self._resolve_imm_or_mem(x.mnemonic, x.op_str)
            lines.append(f"{x.address:#x}: {x.mnemonic:7s} {x.op_str}{ann}")
        return size, "\n".join(lines)


def _repair_json(content: str) -> str:
    """Repair bare hex literals the model sometimes emits: `"slot": 0x394` and `"slot": 3a2`."""
    content = re.sub(r"(?<=[:\s\[,])0x([0-9a-fA-F]+)", lambda m: str(int(m.group(1), 16)), content)
    content = re.sub(r'("slot"\s*:\s*)([0-9a-fA-F]*[a-fA-F][0-9a-fA-F]*)\b', lambda m: m.group(1) + str(int(m.group(2), 16)), content)
    return content


def call_chat_api(base_url: str, api_key: str, model: str, user_prompt: str, timeout: int = 180,
                  num_ctx: Optional[int] = None, max_tokens: int = 700) -> Dict[str, Any]:
    url = base_url.rstrip("/") + "/chat/completions"
    payload: Dict[str, Any] = {
        "model": model,
        "temperature": 0.0,
        "max_tokens": max_tokens,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
    }
    if num_ctx:
        payload["options"] = {"num_ctx": num_ctx}
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
            "User-Agent": "open-astro-cps",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = json.loads(resp.read().decode("utf-8"))
    content = body["choices"][0]["message"]["content"].strip()
    if content.startswith("```"):
        content = re.sub(r"^```(?:json)?\s*|\s*```$", "", content, flags=re.S)
    try:
        return json.loads(content)
    except json.JSONDecodeError:
        try:
            return json.loads(_repair_json(content))
        except json.JSONDecodeError:
            recovered = _truncated_json(content)
            if recovered is not None:
                return recovered
            raise


def _truncated_json(content: str) -> Optional[Dict[str, Any]]:
    """Recover a usable object when max_tokens cut the response off mid-field.

    Keeps whatever complete leading fields parsed (summary/returns/confidence) and
    nulls the cut field instead of discarding the whole answer."""
    out: Dict[str, Any] = {}
    for key in ("summary", "returns", "confidence"):
        m = re.search(rf'"{key}"\s*:\s*("(?:[^"\\]|\\.)*")', content)
        if m:
            try:
                out[key] = json.loads(m.group(1))
            except json.JSONDecodeError:
                pass
    out["expr"] = None
    out["inputs"] = []
    out["truncated"] = True
    return out if "summary" in out else None


def build_prompt(rule: Dict[str, Any], asm: str, slot_names: Dict[int, str], field_names: Dict[int, str]) -> str:
    tfields = [f"{fid} ({field_names.get(fid, '?')})" for fid in rule.get("target_fields", [])]
    rslots = [f"{s} ({slot_names.get(s, '?')})" for s in rule.get("reads_slots", [])]
    return (
        f"Formula: {rule['name']} @ {rule['fn']}\n"
        f"Category: {rule['category']} | Kind: {rule['kind']} | Property: {rule.get('property')}\n"
        f"Target fields: {', '.join(tfields) or 'none'}\n"
        f"Known read slots: {', '.join(rslots) or 'none'}\n\n"
        f"Disassembly:\n{asm}"
    )


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("exe", nargs="?", help="PatPort.exe or PatMobDepot.exe (default: patport via re_paths)")
    ap.add_argument("--rules", default=os.path.join(REPO, "schema", "field_rules.json"))
    ap.add_argument("--layout", default=os.path.join(REPO, "schema", "ui_layout.json"))
    ap.add_argument("--fields", default=os.path.join(REPO, "schema", "block_fields.json"))
    ap.add_argument("--categories", default="field,field_option,dynamic_owner,range_bound")
    ap.add_argument("--max-bytes", type=int, default=2400)
    ap.add_argument("--timeout", type=int, default=180, help="Per-call timeout (doubled for prompts > 6000 chars)")
    ap.add_argument("--attempts", type=int, default=3, help="Attempts per formula")
    ap.add_argument("--num-ctx", type=int, default=0, help="Pass options.num_ctx (e.g. 12288 for 14B on 10GB VRAM)")
    ap.add_argument("--limit", type=int, default=0, help="Stop after N formulas (0 = all)")
    ap.add_argument("--export-only", action="store_true", help="Write annotated JSONL dump without calling an LLM")
    ap.add_argument("--provider", choices=sorted(PROVIDERS), help="Preset OpenAI-compatible provider")
    ap.add_argument("--base-url", help="Override OpenAI-compatible base URL")
    ap.add_argument("--api-key", help="Override API key (prefer env var)")
    ap.add_argument("--model", help="Model name (e.g. deepseek-ai/DeepSeek-V3-0324, deepseek-chat, kimi-k2-0711-preview)")
    ap.add_argument("--concurrency", type=int, default=6)
    ap.add_argument("-o", "--output", required=True)
    args = ap.parse_args(argv)

    exe = args.exe
    if not exe:
        sys.path.insert(0, REPO)
        from tools.re_paths import get_binary
        exe = str(get_binary("patport"))

    rules_doc = json.load(open(args.rules, encoding="utf-8"))
    ul_doc = json.load(open(args.layout, encoding="utf-8")) if os.path.exists(args.layout) else {}
    bf_doc = json.load(open(args.fields, encoding="utf-8")) if os.path.exists(args.fields) else {}
    slot_names = {int(k): v for k, v in ul_doc.get("slot_names", {}).items()}
    field_names = {f["id"]: f.get("name", "?") for b in bf_doc.get("blocks", {}).values() for f in b["fields"]}

    cats = {c.strip() for c in args.categories.split(",") if c.strip()}
    selected = [r for r in rules_doc["rules"] if r.get("category") in cats and r.get("fn")]
    if args.limit > 0:
        selected = selected[: args.limit]
    print(f"[+] Selected {len(selected)} formulas (categories={sorted(cats)}) from {os.path.basename(args.rules)}", flush=True)

    dis = Disassembler(exe, slot_names, field_names)
    os.makedirs(os.path.dirname(os.path.abspath(args.output)), exist_ok=True)

    if args.export_only:
        with open(args.output, "w", encoding="utf-8") as fh:
            for r in selected:
                va = int(r["fn"], 16)
                sz, asm = dis.disasm_fn(va, max_bytes=args.max_bytes)
                fh.write(json.dumps({
                    "name": r["name"], "fn": r["fn"], "category": r["category"],
                    "property": r.get("property"), "size_bytes": sz,
                    "target_fields": r.get("target_fields", []),
                    "reads_slots": r.get("reads_slots", []),
                    "asm": asm,
                }) + "\n")
        print(f"[+] Exported {len(selected)} formulas -> {args.output}")
        return 0

    base_url = args.base_url
    api_key = args.api_key
    if args.provider:
        p_url, env_name = PROVIDERS[args.provider]
        base_url = base_url or p_url
        api_key = api_key or os.environ.get(env_name)
    if not base_url or not api_key or not args.model:
        ap.error("Provide --provider (with env key) or --base-url, --api-key, and --model (or use --export-only).")

    out_doc: Dict[str, Any] = {
        "_comment": "Clean-room semantic summaries of Am_Formula constraint callbacks (tools/decompile_formulas.py).",
        "_source": os.path.basename(exe),
        "_model": args.model,
        "formulas": {},
    }
    if os.path.exists(args.output):
        existing = json.load(open(args.output, encoding="utf-8"))
        out_doc["formulas"].update(existing.get("formulas", {}))
        print(f"[+] Resuming: {len(out_doc['formulas'])} already done", flush=True)

    todo = [r for r in selected if r["name"] not in out_doc["formulas"]]
    print(f"[+] Calling {args.model} @ {base_url} for {len(todo)} formulas (concurrency={args.concurrency})", flush=True)

    lock = threading.Lock()
    done = errs = 0

    def work(rule: Dict[str, Any]) -> None:
        nonlocal done, errs
        va = int(rule["fn"], 16)
        sz, asm = dis.disasm_fn(va, max_bytes=args.max_bytes)
        prompt = build_prompt(rule, asm, slot_names, field_names)
        timeout = args.timeout * 2 if len(prompt) > 6000 else args.timeout
        for attempt in range(args.attempts):
            try:
                parsed = call_chat_api(base_url, api_key, args.model, prompt, timeout=timeout,
                                       num_ctx=args.num_ctx or None)
                parsed["fn"] = rule["fn"]
                parsed["category"] = rule["category"]
                parsed["property"] = rule.get("property", [])
                parsed["target_fields"] = rule.get("target_fields", [])
                parsed["size_bytes"] = sz
                with lock:
                    out_doc["formulas"][rule["name"]] = parsed
                    done += 1
                    if done % 25 == 0:
                        json.dump(out_doc, open(args.output, "w", encoding="utf-8"), indent=1)
                        print(f"  progress: {done}/{len(todo)} (errs={errs})", flush=True)
                return
            except Exception as e:
                if attempt == 2:
                    with lock:
                        errs += 1
                        print(f"  [ERR] {rule['name']}: {e}", flush=True)
                else:
                    time.sleep(2.0 * (attempt + 1))

    with concurrent.futures.ThreadPoolExecutor(max_workers=args.concurrency) as ex:
        list(ex.map(work, todo))

    json.dump(out_doc, open(args.output, "w", encoding="utf-8"), indent=1)
    print(f"[+] Saved {len(out_doc['formulas'])} formulas ({errs} errors) -> {args.output}")
    return 0 if errs == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
