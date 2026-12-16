"use strict";
// Schema-driven codeplug editor client. Offline only: talks to /api/editor/*.

const $ = (id) => document.getElementById(id);
const state = { blocks: [], cur: null, pending: new Map(), curBlock: null };

function esc(s) {
  return String(s === null || s === undefined ? "" : s)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
}
// tag/partition may arrive as "0x000a" strings or numbers; keep raw for API calls.
function hex(n) { return "0x" + Number(n).toString(16).toUpperCase().padStart(4, "0").replace(/^0X/, ""); }
const isP82 = (p) => Number(p) === 0x82;

async function api(method, url, body) {
  const opts = { method, headers: { "Content-Type": "application/json" } };
  if (body !== undefined) opts.body = JSON.stringify(body);
  const res = await fetch(url, opts);
  let data;
  try { data = await res.json(); } catch (e) { data = { error: `HTTP ${res.status}` }; }
  if (!res.ok) {
    let d = data.detail !== undefined ? data.detail : data.error;
    if (d && typeof d !== "string") d = JSON.stringify(d);
    throw new Error(d || `HTTP ${res.status}`);
  }
  return data;
}

const qs = (o) => Object.entries(o).map(([k, v]) => `${k}=${encodeURIComponent(v)}`).join("&");
const cpgPath = () => $("edPath").value.trim();
const family = () => $("edFamily").value;

// ---- block list ----
async function loadBlocks() {
  $("edBlockList").textContent = "loading…";
  try {
    const d = await api("GET", "/api/editor/blocks?" + qs({ path: cpgPath(), family: family() }));
    state.blocks = d.blocks || [];
    renderBlockList();
  } catch (e) {
    $("edBlockList").innerHTML = `<div class="result-bad box">${esc(e.message)}</div>`;
  }
}

function renderBlockList() {
  const f = $("edFilter").value.trim().toLowerCase();
  const box = $("edBlockList");
  box.innerHTML = "";
  for (const b of state.blocks) {
    const text = `${b.label || ""} ${hex(b.tag)} ${b.tag}`.toLowerCase();
    if (f && !text.includes(f)) continue;
    const d = document.createElement("div");
    const isSel = state.cur && state.cur.tag === b.tag && state.cur.instance === b.instance;
    d.className = "block-item" + (isSel ? " sel" : "") + (isP82(b.partition) ? " p82" : "");
    d.innerHTML = `${esc(b.label || "(unnamed)")}<div class="tg">${hex(b.tag)} #${b.instance} · p${hex(b.partition).slice(2).replace(/^0+(?=.)/, "")} · ${b.length}B · ${b.field_count || 0} fields${b.known ? "" : " · unknown"}${Number(Array.isArray(b.problems) ? b.problems.length : b.problems) ? " · ⚠" + (Array.isArray(b.problems) ? b.problems.length : b.problems) : ""}</div>`;
    d.onclick = () => selectBlock(b);
    box.appendChild(d);
  }
  if (!box.children.length) box.textContent = "no blocks";
}

// ---- block view ----
async function selectBlock(b) {
  state.cur = b;
  renderBlockList();
  $("edTitle").textContent = `${b.label || "Block"} (${hex(b.tag)} #${b.instance})`;
  $("edMsg").textContent = "loading…";
  $("edFields").innerHTML = "";
  try {
    const d = await api("GET", "/api/editor/block?" +
      qs({ path: cpgPath(), tag: b.tag, instance: b.instance, family: family() }));
    state.curBlock = d;
    renderBlock(d);
  } catch (e) {
    $("edMsg").innerHTML = `<span style="color:var(--red)">${esc(e.message)}</span>`;
  }
}

function renderBlock(d) {
  const ro82 = isP82(d.partition);
  const banner = $("edBanner");
  banner.classList.toggle("hidden", !ro82);
  if (ro82) banner.textContent = "Partition 0x82 holds RF alignment calibration. This block is READ-ONLY and can never be edited here.";
  let msg = `partition ${hex(d.partition)} · ${d.length} bytes · ${d.known ? "known schema" : "unknown schema"}`;
  if (d.problems && d.problems.length) msg += " · problems: " + d.problems.join("; ");
  $("edMsg").textContent = msg;

  const root = $("edFields");
  root.innerHTML = "";
  const sheets = new Map(); // sheet -> page -> rows
  for (const r of d.fields || []) {
    const pl = (r.placement && r.placement[0]) || {};
    const sheet = pl.sheet || "Other", page = pl.page || "";
    if (!sheets.has(sheet)) sheets.set(sheet, new Map());
    const pages = sheets.get(sheet);
    if (!pages.has(page)) pages.set(page, []);
    pages.get(page).push(r);
  }
  for (const [sheet, pages] of sheets) {
    const s = document.createElement("div");
    s.className = "sheet";
    s.innerHTML = `<h3>${esc(sheet)}</h3>`;
    for (const [page, rows] of pages) {
      const p = document.createElement("div");
      p.className = "page";
      if (page) p.innerHTML = `<h4>${esc(page)}</h4>`;
      for (const r of rows) p.appendChild(r.kind === "list" ? renderList(d, r, ro82) : renderRow(d, r, ro82));
      s.appendChild(p);
    }
    root.appendChild(s);
  }
  if (!root.children.length) root.textContent = "no fields";
}

function rulesBadges(r) {
  const wrap = document.createElement("span");
  for (const rule of r.rules || []) {
    const b = document.createElement("span");
    b.className = "badge";
    b.textContent = rule.kind || "rule";
    const deps = (rule.depends_on_fields || []).join(", ");
    b.title = `${rule.name || rule.kind}${deps ? " — enabled by: " + deps : ""}`;
    wrap.appendChild(b);
  }
  return wrap;
}

const pkey = (d, r) => JSON.stringify([d.tag, d.instance, r.id, r.path || []]);

function recordEdit(d, r, value, el) {
  const k = pkey(d, r);
  const same = value === r.value || (typeof value !== "string" && Number(value) === Number(r.value));
  if (value === null || same) state.pending.delete(k);
  else state.pending.set(k, { tag: d.tag, instance: d.instance, field: r.id, path: r.path || [], value, old: r.value, name: r.name });
  if (el) el.closest(".frow, td") && el.closest(".frow, td").classList.toggle("dirty", !same && value !== null);
  renderPending();
}

// Build the input control for one field row. Returns {el, note}.
function makeControl(d, r, forceRO) {
  const info = r.info || {};
  const type = info.type || "int";
  const ro = forceRO || r.editable === false || r.missing || type === "hidden";
  let el, note = "";
  const options = info.options || (info.list && info.list.options) || null;

  if (type === "list" && Array.isArray(options)) {
    el = document.createElement("select");
    const v = Number(r.value);
    options.forEach((o, i) => el.add(new Option(`${i}: ${typeof o === "object" ? (o.label || o.name || JSON.stringify(o)) : o}`, i)));
    if (!(v >= 0 && v < options.length)) el.add(new Option(`raw ${r.value}`, r.value));
    el.value = String(r.value);
    el.onchange = () => recordEdit(d, r, Number(el.value), el);
  } else if (type === "bool") {
    el = document.createElement("input");
    el.type = "checkbox";
    el.checked = !!Number(r.value) || r.value === true;
    el.onchange = () => {
      const nv = typeof r.value === "boolean" ? el.checked : (el.checked ? 1 : 0);
      recordEdit(d, r, nv, el);
    };
  } else if (type === "string" || r.kind === "str" || r.kind === "name" || r.kind === "char" && typeof r.value === "string") {
    el = document.createElement("input");
    el.type = "text";
    el.value = r.value === null || r.value === undefined ? "" : r.value;
    const nb = r.bytes || (info.length) ;
    if (nb) { el.maxLength = Math.max(0, nb - 1); note = `max ${nb - 1} chars`; }
    el.oninput = () => recordEdit(d, r, el.value, el);
  } else {
    el = document.createElement("input");
    el.type = "number";
    el.value = r.value === null || r.value === undefined ? "" : r.value;
    const rg = info.range;
    if (rg) {
      if (rg.min !== undefined) el.min = rg.min;
      if (rg.max !== undefined) el.max = rg.max;
      if (rg.step) el.step = rg.step;
      note = `range ${rg.min}..${rg.max}${rg.step ? " step " + rg.step : ""}${rg.default !== undefined ? " def " + rg.default : ""}`;
    }
    if (type === "range" || type === "int" || type === "long") note += (note ? " · " : "") + "stored value (display scaling unconfirmed)";
    if (type === "ref") note = `-> ${info.target !== undefined ? info.target : "?"}`;
    el.oninput = () => {
      if (el.value === "") return recordEdit(d, r, null, el);
      recordEdit(d, r, Number(el.value), el);
    };
  }
  if (ro) {
    el.disabled = true;
    el.classList.add("ro");
    if (type === "hidden") note = "hidden";
    else if (r.missing) note = "missing in this file";
  }
  if (r.option_label !== undefined && r.option_label !== null && type !== "list") note += (note ? " · " : "") + r.option_label;
  return { el, note };
}

function renderRow(d, r, forceRO) {
  const div = document.createElement("div");
  div.className = "frow";
  const nameCell = document.createElement("div");
  nameCell.className = "fname";
  nameCell.innerHTML = `${esc(r.name || r.id)}<small>id ${esc(r.id)} · @${esc(r.offset)}${r.bits ? " · " + esc(r.bits) + "b" : ""}</small>`;
  const { el, note } = makeControl(d, r, forceRO);
  const ctl = document.createElement("div");
  ctl.appendChild(el);
  const nt = document.createElement("div");
  nt.className = "note";
  nt.textContent = note;
  nt.appendChild(rulesBadges(r));
  div.append(nameCell, ctl, nt);
  const pend = state.pending.get(pkey(d, r));
  if (pend) { div.classList.add("dirty"); applyPending(el, pend.value); }
  return div;
}

function applyPending(el, v) {
  if (el.type === "checkbox") el.checked = !!Number(v) || v === true;
  else el.value = v;
}

function renderList(d, r, forceRO) {
  const wrap = document.createElement("div");
  const entries = r.entries || [];
  wrap.innerHTML = `<h4 class="note" style="margin-top:8px">${esc(r.name || r.id)} · ${esc(r.count !== undefined ? r.count : entries.length)} entries × ${esc(r.entry_size || "?")}B</h4>`;
  if (!entries.length) return wrap;
  const tw = document.createElement("div");
  tw.className = "tbl-wrap";
  const t = document.createElement("table");
  const head = entries[0] || [];
  t.innerHTML = "<thead><tr><th>#</th>" + head.map((c) => `<th>${esc(c.name || c.id)}</th>`).join("") + "</tr></thead>";
  const tb = document.createElement("tbody");
  entries.forEach((row, i) => {
    const tr = document.createElement("tr");
    tr.innerHTML = `<td>${i}</td>`;
    for (const c of row) {
      const td = document.createElement("td");
      if (c.kind === "list") { td.textContent = "(nested list)"; tr.appendChild(td); continue; }
      const { el } = makeControl(d, c, forceRO);
      td.appendChild(el);
      td.title = (c.rules || []).map((x) => x.name).join(", ");
      const pend = state.pending.get(pkey(d, c));
      if (pend) { td.classList.add("dirty"); applyPending(el, pend.value); }
      tr.appendChild(td);
    }
    tb.appendChild(tr);
  });
  t.appendChild(tb);
  tw.appendChild(t);
  wrap.appendChild(tw);
  return wrap;
}

// ---- pending / apply ----
function renderPending() {
  const box = $("edPending");
  box.innerHTML = "";
  for (const [k, e] of state.pending) {
    const d = document.createElement("div");
    d.className = "pend-item";
    d.innerHTML = `<button class="btn-sec" data-k="${esc(k)}">x</button>${hex(e.tag)}#${e.instance} ${esc(e.name || e.field)}${e.path.length ? " [" + esc(e.path.join(",")) + "]" : ""}<br>${esc(e.old)} &rarr; ${esc(e.value)}`;
    d.querySelector("button").onclick = () => {
      state.pending.delete(k);
      renderPending();
      if (state.curBlock) renderBlock(state.curBlock);
    };
    box.appendChild(d);
  }
  $("edCount").textContent = state.pending.size;
  $("edApply").disabled = state.pending.size === 0;
}

async function applyEdits() {
  const res = $("edResult");
  const edits = [...state.pending.values()].map((e) => ({ tag: e.tag, instance: e.instance, field: e.field, path: e.path, value: e.value }));
  if (!edits.length) return;
  const body = { path: cpgPath(), family: family(), edits };
  const out = $("edOut").value.trim();
  if (out) body.out_path = out;
  $("edApply").disabled = true;
  res.innerHTML = "applying…";
  try {
    const d = await api("POST", "/api/editor/apply", body);
    res.innerHTML = `<div class="box result-ok">Wrote <b>${esc(d.out_path)}</b><br>${(d.applied || []).length} edit(s) applied</div>`;
    state.pending.clear();
    renderPending();
    if (state.cur) selectBlock(state.cur);
  } catch (e) {
    res.innerHTML = `<div class="box result-bad">${esc(e.message)}</div>`;
    $("edApply").disabled = false;
  }
}

$("edLoad").onclick = loadBlocks;
$("edFilter").oninput = renderBlockList;
$("edApply").onclick = applyEdits;
$("edClear").onclick = () => { state.pending.clear(); renderPending(); if (state.curBlock) renderBlock(state.curBlock); };
$("edPath").addEventListener("keydown", (e) => { if (e.key === "Enter") loadBlocks(); });
renderPending();
loadBlocks();
