"""Pass B as a Gemini *Batch API* job: one JSONL request file in, one JSONL results file out.

Nothing in this module calls the network. `export_requests` writes the request file + a manifest,
`import_results` maps the results file back to sidecar rows by candidate id and pushes every proposed
replacement through the same validator as Pass A, so a model can only ever produce a *pending* edit that
a human still accepts or rejects. Nothing is spent until someone uploads the file.

Request line (Batch API JSONL):  {"key": "<request id>", "request": {contents, systemInstruction, generationConfig}}
(a GenerateContentRequest in the REST field spelling: camelCase, as in
https://ai.google.dev/api/batch-mode and the JSONL examples at https://ai.google.dev/gemini-api/docs/batch-api)
Result line:                     {"key": "<request id>", "response": {...candidates[0].content.parts[0].text...}}
Each request carries several windows; each window carries several targets; each target has the candidate id
("C-st1865-a156-707"), which is also the key inside the model's JSON answer.
"""
import json
import math
import re
from collections import defaultdict
from pathlib import Path

from common import BASE_COMMIT, ROOT, read_volume, records
import passa
import validate

PROMPT_VERSION = "ocrB-1"
WINDOWS_PER_REQUEST = 40

SYSTEM_PROMPT = """You repair OCR damage in a scan of Spurgeon's Victorian prose. You are shown passages with marked TARGET spans. For each target return the exact characters that should replace it, or null if you cannot tell.
Rules:
1. Change only the damaged characters inside the TARGET. Never modernise: keep period spellings (shew, to-day, labour, thee, thy), capitalisation style, punctuation and archaic words.
2. A replacement is the corrected form of the TARGET text only, not the whole passage. Edits are minimal: replace glyph noise (~ . \\ < > ^ | { } digits inside words, ligature symbols) with the letters it stands for.
3. If the target is page furniture (running header, page number) or footnote debris, answer category 'running_header', 'page_number' or 'footnote_debris' with replacement "" only when you are certain; otherwise null.
4. If the passage looks like two interleaved columns or the correct reading is not recoverable from context, answer null with category 'column_interleave' or 'other'. Do not guess.
5. Confidence is 0..1, how sure you are the replacement is what the printed page said.
Answer with JSON only: a list of {"id": <target id>, "replacement": <string or null>, "category": <one of misread_letter, stray_symbol, hyphenation, spacing, running_header, page_number, footnote_debris, column_interleave, other>, "rationale": <short reason>, "confidence": <number>}."""

RESPONSE_SCHEMA = {
    "type": "ARRAY",
    "items": {
        "type": "OBJECT",
        "properties": {
            "id": {"type": "STRING"},
            "replacement": {"type": "STRING", "nullable": True},
            "category": {"type": "STRING", "enum": ["misread_letter", "stray_symbol", "hyphenation", "spacing",
                                                     "running_header", "page_number", "footnote_debris",
                                                     "column_interleave", "other"]},
            "rationale": {"type": "STRING"},
            "confidence": {"type": "NUMBER"},
        },
        "required": ["id", "replacement", "category", "rationale", "confidence"],
    },
}


def _window_text(text, a, b, targets):
    """Passage with targets wrapped as [[T<n>: ...]] so the model sees exactly which span to repair."""
    out, last = [], a
    for n, t in enumerate(sorted(targets, key=lambda x: x["offset"]), 1):
        s, e = t["offset"], t["offset"] + t["length"]
        out.append(text[last:s]); out.append(f"[[T{n}:{text[s:e]}]]")
        last = e
    out.append(text[last:b])
    return "".join(out)


def build_windows(cands, root=ROOT, classes=None):
    """Group candidate rows into windows. Returns [{file, record, a, b, text, targets: [rows]}]."""
    classes = classes or passa.CLASSES_CORE
    sel = defaultdict(list)
    for c in cands:
        if c.get("status") == "candidate" and c.get("cls") in classes:
            sel[(c["file"], c["record"])].append(c)
    cache, wins = {}, []
    for (f, rk), cs in sorted(sel.items()):
        if f not in cache:
            data, _ = read_volume(root / f)
            cache[f] = dict(records(data))
        text = cache[f][rk]["text"]
        for a, b, _ in passa.windows(text, [(c["offset"], c["offset"] + c["length"]) for c in cs]):
            tg = [c for c in cs if a <= c["offset"] and c["offset"] + c["length"] <= b]
            wins.append(dict(file=f, record=rk, a=a, b=b, passage=_window_text(text, a, b, tg), targets=tg))
    return wins


def _prompt(group):
    parts = []
    for i, w in enumerate(group, 1):
        ids = []
        for n, t in enumerate(sorted(w["targets"], key=lambda x: x["offset"]), 1):
            hint = ""
            if t.get("candidates"):
                hint = f" (dictionary candidates: {', '.join(t['candidates'][:4])})"
            ids.append(f"  T{n} id={t['id']} text={t['original']!r}{hint}")
        parts.append(f"### Window {i}\n{w['passage']}\nTargets:\n" + "\n".join(ids))
    return "\n\n".join(parts)


def export_requests(cands, out_dir, root=ROOT, classes=None, per_request=WINDOWS_PER_REQUEST, model="gemini-4-hydrogen"):
    """Write requests.jsonl + manifest.json. Returns the manifest dict."""
    out_dir = Path(out_dir); out_dir.mkdir(parents=True, exist_ok=True)
    wins = build_windows(cands, root, classes)
    lines, manifest_reqs = [], []
    for i in range(0, len(wins), per_request):
        group = wins[i:i + per_request]
        key = f"ocrB-{i // per_request:05d}"
        req = {"contents": [{"role": "user", "parts": [{"text": _prompt(group)}]}],
               "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
               "generationConfig": {"temperature": 0, "responseMimeType": "application/json",
                                    "responseSchema": RESPONSE_SCHEMA}}
        lines.append(json.dumps({"key": key, "request": req}, ensure_ascii=False))
        manifest_reqs.append(dict(key=key, windows=len(group), targets=[t["id"] for w in group for t in w["targets"]],
                                  chars=sum(w["b"] - w["a"] for w in group)))
    (out_dir / "requests.jsonl").write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    manifest = dict(prompt_version=PROMPT_VERSION, base_commit=BASE_COMMIT, model=model, windows=len(wins),
                    requests=manifest_reqs, targets=sum(len(r["targets"]) for r in manifest_reqs))
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=1), encoding="utf-8")
    return manifest


def _answer_text(resp):
    try:
        return resp["response"]["candidates"][0]["content"]["parts"][0]["text"]
    except (KeyError, IndexError, TypeError):
        return None


def import_results(results_path, cands, manifest, root=ROOT):
    """Map a Batch results file back to sidecar rows. Returns (new_rows, report).

    A new row is status 'pending' only if it passes the validator; otherwise it is kept as 'blocked' with the
    reasons in decision_note, so nothing a model says is lost and nothing unchecked reaches review as valid."""
    by_id = {c["id"]: c for c in cands}
    expected = {t for r in manifest["requests"] for t in r["targets"]}
    rows, rep = [], dict(answered=0, null=0, pending=0, blocked=0, unknown_id=0, missing=0, bad_response=0)
    seen = set()
    texts = {}
    for line in Path(results_path).read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        item = json.loads(line)
        txt = _answer_text(item)
        try:
            answers = json.loads(txt) if txt else None
            assert isinstance(answers, list)
        except Exception:
            rep["bad_response"] += 1
            continue
        for ans in answers:
            cid = ans.get("id")
            c = by_id.get(cid)
            if c is None or cid not in expected:
                rep["unknown_id"] += 1
                continue
            seen.add(cid)
            rep["answered"] += 1
            repl = ans.get("replacement")
            if repl is None:
                rep["null"] += 1
                continue
            key = (c["file"], c["record"])
            if key not in texts:
                data, _ = read_volume(root / c["file"])
                texts[key] = dict(records(data))[c["record"]]["text"]
            conf = ans.get("confidence")
            row = dict(c)
            row.update({"id": "B" + c["id"][1:], "pass": "B", "status": "pending", "replacement": repl,
                        "category": ans.get("category") if ans.get("category") in validate.CATEGORIES else "other",
                        "rule_id": "gemini-batch", "rationale": str(ans.get("rationale", ""))[:300],
                        "confidence": conf if isinstance(conf, (int, float)) and 0 <= conf <= 1 else 0.5,
                        "model": manifest["model"], "prompt_version": manifest["prompt_version"]})
            for k in ("cls", "candidates"):
                row.pop(k, None)
            bad = validate.check_row(row, texts[key])
            if row["category"] in ("running_header", "page_number", "footnote_debris", "column_interleave", "other"):
                bad = bad or []
                if row["category"] in ("column_interleave", "other"):
                    bad.append("model declined to give a safe edit")
            if bad:
                row["status"] = "blocked"; row["decision_note"] = "; ".join(bad)
                rep["blocked"] += 1
            else:
                rep["pending"] += 1
            rows.append(row)
    rep["missing"] = len(expected - seen)
    return rows, rep


# ---- pricing and cost estimate ---------------------------------------------------------------------
PRICING_URL = "https://ai.google.dev/gemini-api/docs/pricing"
BATCH_URL = "https://ai.google.dev/gemini-api/docs/batch-api"
# USD per 1M tokens (standard input, standard output); Batch API is 50% of standard.
PRICES = {
    "gemini-4-hydrogen": dict(inp=1.50, out=7.50, note="Gemini 4 Hydrogen"),
    "gemini-3.8-flash (to 31 Dec 2026)": dict(inp=0.75, out=3.75, note="introductory price"),
    "gemini-3.8-flash (from 1 Jan 2027)": dict(inp=1.50, out=7.50, note="list price"),
    "gemini-3.5-flash-lite": dict(inp=0.30, out=2.50, note="current Flash-Lite"),
    "gemini-3.1-flash-lite": dict(inp=0.25, out=1.50, note="previous Flash-Lite"),
    "gemini-2.5-flash-lite": dict(inp=0.10, out=0.40, note="cheapest listed, older generation"),
}
SYSTEM_TOKENS = 650          # system prompt + schema per request
PER_TARGET_IN = 14           # target line (id, text, hint) in tokens
PER_WINDOW_IN = 12           # '### Window n' framing + 'Targets:' lines
PER_TARGET_OUT = 50          # one JSON answer object
THINK_PER_WINDOW = 150       # thinking allowance if the model cannot switch it off


def price_for(model, when="2026-12"):
    """Price row for a model name (None when unknown). gemini-3.8-flash uses the price in force at `when`."""
    if model in PRICES:
        return PRICES[model]
    for k, p in PRICES.items():
        if k.split(" ")[0] == model:
            if "to 31 Dec 2026" in k and when > "2026-12":
                continue
            if "from 1 Jan 2027" in k and when <= "2026-12":
                continue
            return p
    return None


def estimate_for_manifest(manifest, model, when="2026-12"):
    """Cost range (standard and batch) for an exported manifest, or None for an unpriced model."""
    p = price_for(model, when)
    chars = sum(r["chars"] for r in manifest["requests"])
    e = estimate(manifest["windows"], chars, manifest["targets"], per_request=max(1, round(manifest["windows"] / max(1, len(manifest["requests"])))))
    if p is None:
        return dict(e, model=model, priced=False)
    out = dict(model=model, priced=True, requests=e["requests"], windows=e["windows"], targets=e["targets"], chars=chars, tokens=e["tokens"])
    for label in ("low", "high"):
        t = e["tokens"][label]
        std = (t["input_tokens"] * p["inp"] + t["output_tokens"] * p["out"]) / 1e6
        out[label] = dict(standard=round(std, 2), batch=round(std / 2, 2))
    return out


def estimate(windows, chars, targets, per_request=WINDOWS_PER_REQUEST):
    """Token + cost range for one scenario. Low = 4.0 chars/token and no thinking; high = 3.0 chars/token + thinking."""
    reqs = math.ceil(windows / per_request) if windows else 0
    res = {}
    for label, cpt, think in (("low", 4.0, 0), ("high", 3.0, THINK_PER_WINDOW)):
        tin = chars / cpt + targets * PER_TARGET_IN + windows * PER_WINDOW_IN + reqs * SYSTEM_TOKENS
        tout = targets * PER_TARGET_OUT + windows * think
        res[label] = dict(input_tokens=round(tin), output_tokens=round(tout))
    costs = {}
    for m, p in PRICES.items():
        row = {}
        for label in ("low", "high"):
            std = (res[label]["input_tokens"] * p["inp"] + res[label]["output_tokens"] * p["out"]) / 1e6
            row[label] = dict(standard=round(std, 2), batch=round(std / 2, 2))
        costs[m] = row
    return dict(requests=reqs, windows=windows, chars=chars, targets=targets, tokens=res, costs=costs)
