"""Static review page: one self-contained HTML file, opens from file:// with no server and no network.

Decisions live in localStorage (keyed by base commit) and leave the page as a `decisions.jsonl` download that
`ocrpass.py import-decisions` merges into the sidecar. Every string is rendered with textContent (no innerHTML),
so OCR text can never inject markup."""
import json
from pathlib import Path

KEEP = ["id", "pass", "status", "file", "record", "offset", "length", "original", "replacement", "category",
        "rule_id", "rationale", "confidence", "context_before", "context_after", "cls", "candidates", "decision_note",
        "model", "prompt_version"]


def _slim(row):
    return {k: row[k] for k in KEEP if k in row and row[k] is not None}


_Q = chr(39)
CSP_META = ('<meta http-equiv="Content-Security-Policy" content="default-src ' + _Q + 'none' + _Q + '; script-src ' + _Q + 'unsafe-inline' + _Q
            + '; style-src ' + _Q + 'unsafe-inline' + _Q + '">')


def render(edits, cands, out_path, title="OCR purge review", base_commit="", index_link=False):
    payload = json.dumps({"title": title, "base": base_commit, "edits": [_slim(r) for r in edits],
                          "cands": [_slim(r) for r in cands]}, ensure_ascii=False, separators=(",", ":"))
    payload = payload.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026") \
                     .replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
    html = TEMPLATE.replace("/*DATA*/", payload).replace("<!--CSP-->", CSP_META)
    if index_link:
        html = html.replace('<h1 id="ttl"></h1>', '<h1 id="ttl"></h1><div class="bar"><a href="index.html">&larr; all volumes</a></div>', 1)
    Path(out_path).write_text(html, encoding="utf-8")


TEMPLATE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<!--CSP-->
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>OCR purge review</title>
<style>
:root{--bg:#faf8f3;--fg:#1d1b17;--mut:#6b665c;--line:#d9d3c5;--acc:#1b5e8c;--ok:#1a7a3a;--no:#a3261f;--del:#fbd5d1;--ins:#cdeccf}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:16px/1.5 Georgia,serif}
header{position:sticky;top:0;z-index:5;background:#fff;border-bottom:1px solid var(--line);padding:.6rem 1rem}
h1{font-size:1.1rem;margin:0 0 .4rem}
.bar{display:flex;flex-wrap:wrap;gap:.5rem;align-items:center;font:14px system-ui,sans-serif}
.bar select,.bar input,.bar button{font:inherit;padding:.3rem .5rem;border:1px solid var(--line);border-radius:6px;background:#fff;min-height:36px}
button{cursor:pointer}button:focus-visible,select:focus-visible,input:focus-visible,.card:focus-visible{outline:3px solid var(--acc);outline-offset:1px}
.tabs button[aria-selected=true]{background:var(--acc);color:#fff;border-color:var(--acc)}
.count{color:var(--mut)}
main{max-width:980px;margin:0 auto;padding:1rem}
.card{background:#fff;border:1px solid var(--line);border-left:6px solid var(--line);border-radius:8px;padding:.7rem .9rem;margin:.6rem 0}
.card.blocked{border-left-color:#b08900;opacity:.7}.card.accepted{border-left-color:var(--ok)}.card.rejected{border-left-color:var(--no);opacity:.75}
.card.sel{box-shadow:0 0 0 2px var(--acc)}
.meta{font:13px system-ui,sans-serif;color:var(--mut);display:flex;flex-wrap:wrap;gap:.2rem .9rem}
.diff{font:15px/1.6 ui-monospace,Menlo,Consolas,monospace;white-space:pre-wrap;word-break:break-word;margin:.4rem 0}
.del{background:var(--del);text-decoration:line-through}.ins{background:var(--ins)}.nl{color:var(--mut)}
.why{font:14px system-ui,sans-serif}
.acts{display:flex;gap:.4rem;margin-top:.3rem}
.acts button.on-a{background:var(--ok);color:#fff;border-color:var(--ok)}.acts button.on-r{background:var(--no);color:#fff;border-color:var(--no)}
.hint{font:13px system-ui,sans-serif;color:var(--mut);margin:.4rem 0}
.pill{border:1px solid var(--line);border-radius:999px;padding:0 .5rem;font:12px system-ui,sans-serif}
.src{font:12px system-ui,sans-serif;border-radius:999px;padding:0 .45rem;border:1px solid var(--line)}
.src-a{background:#eef3f7;color:#1b5e8c}.src-b{background:#f3efe4;color:#6a4a00}
@media (max-width:640px){header{position:static}main{padding:.5rem}.bar>*{flex:1 1 140px}}
</style></head><body>
<header>
<h1 id="ttl"></h1>
<div class="bar tabs" role="tablist"><button role="tab" id="tabE" aria-selected="true">Edits</button><button role="tab" id="tabC" aria-selected="false">Pass B candidates</button>
<span class="count" id="cnt" aria-live="polite"></span></div>
<div class="bar">
<label>Source <select id="fSrc"><option value="">all</option><option value="A">Pass A (deterministic)</option><option value="B">Gemini Pass B</option></select></label>
<label>Category <select id="fCat"><option value="">all</option></select></label>
<label>Rule <select id="fRule"><option value="">all</option></select></label>
<label>Status <select id="fSt"><option value="">all</option><option>pending</option><option>accepted</option><option>rejected</option><option value="blocked">blocked (validator said no)</option></select></label>
<label>Min confidence <input id="fConf" type="number" min="0" max="1" step="0.01" value="0" style="width:5.5rem"></label>
<label>Search <input id="fQ" type="search" placeholder="text or id"></label>
<button id="bAccAll" title="Accept every pending edit that matches the filters">Accept shown</button>
<button id="bRejAll" title="Reject every pending edit that matches the filters">Reject shown</button>
<button id="bExp">Export decisions.jsonl</button>
<label class="pill">Import <input id="fImp" type="file" accept=".jsonl,.json" style="border:0;padding:0;min-height:0;width:7rem"></label>
</div>
<div class="hint">Pass A is the deterministic OCR purge; <span class="src src-b">Gemini Pass B</span> rows are model proposals (still pending — accept or reject them the same way). Keys: <b>j</b>/<b>k</b> next/previous, <b>a</b> accept, <b>r</b> reject, <b>u</b> undo. Export writes decisions.jsonl for <code>ocrpass.py import-decisions</code>.</div>
</header>
<main id="list"></main>
<nav class="bar" style="justify-content:center;padding:1rem"><button id="prev">Previous</button><span id="pg" class="count"></span><button id="next">Next</button></nav>
<script>
"use strict";
const D = /*DATA*/;
const PAGE = 100, KEY = "ocrpass:" + D.base;
let tab = "E", page = 0, sel = 0, view = [];
let dec = {};
try { dec = JSON.parse(localStorage.getItem(KEY) || "{}"); } catch (e) { dec = {}; }
const $ = id => document.getElementById(id);
const save = () => { try { localStorage.setItem(KEY, JSON.stringify(dec)); } catch (e) {} };
const st = r => (dec[r.id] && dec[r.id].status) || r.status;
document.title = D.title; $("ttl").textContent = D.title + "  (base " + (D.base || "").slice(0, 8) + ")";
function fillSel(el, vals){ [...new Set(vals)].sort().forEach(v => { const o = document.createElement("option"); o.value = v; o.textContent = v; el.appendChild(o); }); }
fillSel($("fCat"), D.edits.map(r => r.category)); fillSel($("fRule"), D.edits.map(r => r.rule_id));
function vis(s){ return s.replace(/\n/g, "\u21b5\n"); }
function span(cls, txt){ const e = document.createElement("span"); if (cls) e.className = cls; e.textContent = txt; return e; }
function pieces(parent, txt){ // show newlines as a visible mark
  txt.split("\n").forEach((t, i, a) => { parent.appendChild(document.createTextNode(t)); if (i < a.length - 1) { parent.appendChild(span("nl", "\u21b5")); parent.appendChild(document.createTextNode("\n")); } }); }
function filtered(){
  const rows = tab === "E" ? D.edits : D.cands;
  const src = $("fSrc").value, c = $("fCat").value, ru = $("fRule").value, s = $("fSt").value, mc = parseFloat($("fConf").value) || 0, q = $("fQ").value.toLowerCase();
  return rows.filter(r => (!src || (r.pass || "A") === src) && (!c || r.category === c) && (!ru || r.rule_id === ru) && (tab === "C" || !s || st(r) === s) &&
    (tab === "C" || (r.confidence || 0) >= mc) &&
    (!q || (r.id + " " + r.original + " " + (r.replacement || "") + " " + r.context_before + " " + r.context_after).toLowerCase().includes(q)));
}
function card(r, i){
  const d = document.createElement("article"); d.className = "card " + (tab === "E" ? st(r) : "") + (i === sel ? " sel" : ""); d.tabIndex = 0; d.dataset.i = i;
  const m = document.createElement("div"); m.className = "meta";
  const badge = span("src " + ((r.pass || "A") === "B" ? "src-b" : "src-a"), (r.pass || "A") === "B" ? ("Gemini Pass B" + (r.model ? " · " + r.model : "")) : "Pass A");
  m.appendChild(badge);
  [r.id, r.file.split("/").pop(), r.record + " @" + r.offset, r.category, r.rule_id, tab === "E" ? "conf " + r.confidence : "class " + r.cls].forEach(t => m.appendChild(span("", t)));
  d.appendChild(m);
  const df = document.createElement("div"); df.className = "diff";
  pieces(df, r.context_before); df.appendChild(span("del", "")); pieces(df.lastChild, r.original);
  if (tab === "E") { if (r.replacement === "") df.appendChild(span("ins", "\u2205")); else { df.appendChild(span("ins", "")); pieces(df.lastChild, r.replacement); } }
  pieces(df, r.context_after); d.appendChild(df);
  const w = document.createElement("div"); w.className = "why";
  w.textContent = r.rationale + (r.candidates && r.candidates.length ? "  Candidates: " + r.candidates.join(", ") : "") + (r.decision_note ? "  Note: " + r.decision_note : "");
  d.appendChild(w);
  if (tab === "E" && st(r) !== "blocked") {
    const a = document.createElement("div"); a.className = "acts";
    [["Accept", "accepted", "on-a"], ["Reject", "rejected", "on-r"], ["Undo", "pending", ""]].forEach(([lab, s, cls]) => {
      const b = document.createElement("button"); b.textContent = lab; if (st(r) === s && cls) b.className = cls;
      b.addEventListener("click", () => { set(r, s); render(); }); a.appendChild(b); });
    d.appendChild(a);
  }
  d.addEventListener("focus", () => { sel = i; });
  return d;
}
function set(r, s){ if (r.status === "blocked") return; if (s === "pending") delete dec[r.id]; else dec[r.id] = {status: s}; save(); }
function render(){
  view = filtered(); const pages = Math.max(1, Math.ceil(view.length / PAGE)); page = Math.min(page, pages - 1);
  const list = $("list"); list.textContent = "";
  view.slice(page * PAGE, page * PAGE + PAGE).forEach((r, i) => list.appendChild(card(r, i)));
  $("pg").textContent = "page " + (page + 1) + " of " + pages;
  const n = {accepted: 0, rejected: 0, pending: 0}; D.edits.forEach(r => n[st(r)] = (n[st(r)] || 0) + 1);
  const nA = D.edits.filter(r => (r.pass || "A") === "A").length, nB = D.edits.filter(r => r.pass === "B").length;
  $("cnt").textContent = (tab === "E" ? view.length + " shown | " : view.length + " candidates shown | ") + nA + " Pass A + " + nB + " Gemini Pass B; " + n.accepted + " accepted, " + n.rejected + " rejected, " + n.pending + " pending";
  $("tabE").setAttribute("aria-selected", tab === "E"); $("tabC").setAttribute("aria-selected", tab === "C");
  ["bAccAll", "bRejAll", "fSt", "fConf"].forEach(id => $(id).disabled = tab === "C");
}
function focusSel(){ const c = $("list").children[sel]; if (c) { c.focus(); c.scrollIntoView({block: "nearest"}); } }
document.addEventListener("keydown", e => {
  if (/INPUT|SELECT|TEXTAREA/.test(document.activeElement.tagName) || e.ctrlKey || e.metaKey || e.altKey) return;
  const k = e.key, n = Math.min(PAGE, view.length - page * PAGE);
  if (k === "j") { sel = Math.min(sel + 1, n - 1); focusSel(); }
  else if (k === "k") { sel = Math.max(sel - 1, 0); focusSel(); }
  else if (tab === "E" && "aru".includes(k)) { const r = view[page * PAGE + sel]; if (r) { set(r, k === "a" ? "accepted" : k === "r" ? "rejected" : "pending"); render(); focusSel(); } }
});
["fSrc", "fCat", "fRule", "fSt", "fConf", "fQ"].forEach(id => $(id).addEventListener("input", () => { page = 0; sel = 0; render(); }));
$("tabE").addEventListener("click", () => { tab = "E"; page = 0; sel = 0; render(); });
$("tabC").addEventListener("click", () => { tab = "C"; page = 0; sel = 0; render(); });
$("prev").addEventListener("click", () => { page = Math.max(0, page - 1); sel = 0; render(); window.scrollTo(0, 0); });
$("next").addEventListener("click", () => { page++; sel = 0; render(); window.scrollTo(0, 0); });
function bulk(s){ const rows = filtered().filter(r => st(r) === "pending"); if (!rows.length) return;
  if (!confirm(s + " " + rows.length + " pending edits that match the current filters?")) return; rows.forEach(r => set(r, s)); render(); }
$("bAccAll").addEventListener("click", () => bulk("accepted")); $("bRejAll").addEventListener("click", () => bulk("rejected"));
$("bExp").addEventListener("click", () => {
  const lines = D.edits.filter(r => st(r) !== r.status || dec[r.id]).map(r => JSON.stringify({id: r.id, status: st(r)}));
  const blob = new Blob([lines.join("\n") + (lines.length ? "\n" : "")], {type: "application/x-ndjson"});
  const a = document.createElement("a"); a.href = URL.createObjectURL(blob); a.download = "decisions.jsonl"; document.body.appendChild(a); a.click(); a.remove();
});
$("fImp").addEventListener("change", ev => { const f = ev.target.files[0]; if (!f) return; f.text().then(t => {
  t.split("\n").filter(Boolean).forEach(l => { try { const o = JSON.parse(l); if (o.id && ["accepted", "rejected", "pending"].includes(o.status)) { if (o.status === "pending") delete dec[o.id]; else dec[o.id] = {status: o.status}; } } catch (e) {} });
  save(); render(); }); });
if (!D.cands.length) $("tabC").style.display = "none";
render();
</script></body></html>
"""


def render_site(sidecars, out_dir, summary, base_commit=""):
    """One page per volume (rows come from the per-volume sidecar), plus an index with the counts and links."""
    import html as _h
    from sidecar import read_rows
    out_dir = Path(out_dir); out_dir.mkdir(parents=True, exist_ok=True)
    for sc in sorted(sidecars):
        rows = read_rows(sc)
        y = Path(sc).name.split(".")[0].split("-")[-1]
        render(rows, [], out_dir / f"st-{y}.html", title=f"Sword and the Trowel {y}: OCR review (Pass A + Gemini Pass B)",
               base_commit=base_commit, index_link=True)
    cols = ["passA_edits", "pending", "blocked", "null", "unchanged", "missing"]
    heads = ["Pass A edits", "Gemini pending", "Gemini blocked", "answered null", "unchanged", "missing"]
    tr = "".join(
        f'<tr><td><a href="st-{_h.escape(y)}.html">{_h.escape(y)}</a></td>' + "".join(f"<td>{v[c]:,}</td>" for c in cols) + "</tr>"
        for y, v in sorted(summary["volumes"].items()))
    tot = "<tr><th>Total</th>" + "".join(f"<th>{summary['total'][c]:,}</th>" for c in cols) + "</tr>"
    page = (
        '<!doctype html><html lang="en"><head><meta charset="utf-8"><!--CSP--><meta name="viewport" content="width=device-width,initial-scale=1">'
        "<title>OCR review: Sword and the Trowel</title><style>body{font:16px/1.5 Georgia,serif;background:#faf8f3;color:#1d1b17;max-width:980px;margin:1rem auto;padding:0 1rem}"
        "table{border-collapse:collapse;width:100%;font:15px system-ui,sans-serif}th,td{border-bottom:1px solid #d9d3c5;padding:.35rem .5rem;text-align:right}"
        "th:first-child,td:first-child{text-align:left}a{color:#1b5e8c}</style></head><body>"
        "<h1>Sword and the Trowel: OCR purge review</h1>"
        "<p>One page per volume, Pass A (deterministic) and Gemini Pass B rows together. Open a volume, accept or reject, export "
        "<code>decisions.jsonl</code>, then <code>ocrpass.py --edits edits/st/st-YYYY.jsonl.gz import-decisions decisions.jsonl</code>. Nothing here changes a volume until <code>apply</code>.</p>"
        "<table><thead><tr><th>Volume</th>" + "".join(f"<th>{h}</th>" for h in heads) + "</tr></thead><tbody>" + tr + "</tbody><tfoot>" + tot + "</tfoot></table>"
        f"<p>Base commit {_h.escape(base_commit[:8])}. Pass B counts are per target; &ldquo;missing&rdquo; targets got no usable answer.</p></body></html>")
    (out_dir / "index.html").write_text(page.replace("<!--CSP-->", CSP_META), encoding="utf-8")
