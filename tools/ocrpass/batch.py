"""Pass B as a Gemini *Batch API* job: one JSONL request file in, one JSONL results file out.

Nothing in this module calls the network. `export_requests` writes the request file + a manifest,
`import_results` maps the results file back to sidecar rows by candidate id and pushes every proposed
replacement through the same validator as Pass A, so a model can only ever produce a *pending* edit that
a human still accepts or rejects. Nothing is spent until someone uploads the file.

Request line (Batch API JSONL):  {"key": "<request id>", "request": {contents, systemInstruction, generationConfig}}
(a GenerateContentRequest in the REST field spelling: camelCase, as in
https://ai.google.dev/api/batch-mode and the JSONL examples at https://ai.google.dev/gemini-api/docs/batch-api)
Result line:                     {"key": "<request id>", "response": {...candidates[0].content.parts[0].text...}}
Each request carries several windows; each window carries several targets. Targets are numbered #1..#N inside the
request; the model answers by number and the manifest holds the number -> candidate id table (so the model never has to
copy a long id). Older result files that echo ids are still accepted (exact or repaired within their own request).
"""
import json
import math
import re
from collections import defaultdict
from pathlib import Path

from common import BASE_COMMIT, ROOT, read_volume, records
import passa
import validate

PROMPT_VERSION = "ocrB-3"
WINDOWS_PER_REQUEST = 40
MAX_OUTPUT_TOKENS = 16384        # a request needs ~5k; a runaway (live run 47894216192: 4 of 22 requests looped to 65k) is cut off early

SYSTEM_PROMPT = """You repair OCR damage in a scan of C. H. Spurgeon's Victorian magazine, The Sword and the Trowel. You are shown passages in which damaged words are marked [[#N:damaged text]], and below each passage a list of targets "#N text=... (possible words ...)". Answer for every target number N.

How to decide
1. Read the whole sentence and choose the word that makes the best sense there. The "possible words" are only hints taken from the volume's vocabulary; they may be wrong or may leave out the right word.
2. Be most careful with short or ambiguous words (to/so/no/do, in/on/an, by/my, and/end/find, he/we/be, the/thy). Decide by the grammar and meaning of the sentence. If you are not sure, answer null. A null is always better than a wrong word.
3. Change only the damaged characters. Replace glyph noise (~ _ . : ; , digits, braces, backslashes, middle dots) with the letters it stands for; keep every correct letter. Keep real punctuation that belongs to the text (a trailing comma, full stop, quote or bracket stays in your replacement).
4. NEVER modernise or Americanise. Keep period and British spelling and grammar (shew, to-day, labour, honour, behaviour, Saviour, favour, thee, thou, hath, doth, whilst) and keep the capital letters the page would have. Do not turn an old word into a modern one.
5. Keep the period, Baptist and theological vocabulary. Words such as communion, strict communion, open communion, baptism, immersion, believer's baptism, paedobaptist, dissenter, nonconformist, antinomian, Calvinism, atonement, sanctification, covenant, redemption are normal here: do not replace them with look-alikes (for example communion is not communism).
6. If a target is two words joined by a middle dot or bullet (engaged.in), answer the two words with a single space. If the target is page furniture, a table, a running header or hopeless garbage, answer null.
7. A replacement is the corrected text of that target only, never the surrounding passage.

Output: JSON only, a list with one object per target: {"n": <the target number, exactly as shown>, "replacement": <string or null>}. No other keys and no explanations. Never invent or change numbers; every n must be one of the shown targets."""

RESPONSE_SCHEMA = {
    "type": "ARRAY",
    "items": {
        "type": "OBJECT",
        "properties": {
            "n": {"type": "INTEGER"},
            "replacement": {"type": "STRING", "nullable": True},
        },
        "required": ["n", "replacement"],
    },
}


def _window_text(text, a, b, targets, first_n):
    """Passage with targets wrapped as [[#n:...]] (n unique within the request) so the model sees which span to repair."""
    out, last = [], a
    for k, t in enumerate(targets):
        s, e = t["offset"], t["offset"] + t["length"]
        out.append(text[last:s]); out.append(f"[[#{first_n + k}:{text[s:e]}]]")
        last = e
    out.append(text[last:b])
    return "".join(out)


def build_windows(cands, root=ROOT, classes=None):
    """Group candidate rows into windows. Returns [{file, record, a, b, targets: [rows sorted by offset]}]."""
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
            tg = sorted((c for c in cs if a <= c["offset"] and c["offset"] + c["length"] <= b), key=lambda x: x["offset"])
            wins.append(dict(file=f, record=rk, a=a, b=b, text=text, targets=tg))
    return wins


def _prompt(group):
    """Build one request's text. Returns (text, [candidate ids in target-number order]); target n = position + 1."""
    parts, order = [], []
    for i, w in enumerate(group, 1):
        first = len(order) + 1
        lines = []
        for k, t in enumerate(w["targets"]):
            hint = ""
            if t.get("candidates"):
                hint = f" (possible words: {', '.join(t['candidates'][:4])})"
            lines.append(f"  #{first + k} text={t['original']!r}{hint}")
            order.append(t["id"])
        parts.append(f"### Passage {i}\n{_window_text(w['text'], w['a'], w['b'], w['targets'], first)}\nTargets:\n" + "\n".join(lines))
    return "\n\n".join(parts), order


def export_requests(cands, out_dir, root=ROOT, classes=None, per_request=WINDOWS_PER_REQUEST, model="gemini-4-hydrogen"):
    """Write requests.jsonl + manifest.json. Returns the manifest dict.

    The model only ever sees short numbers #1..#N; the manifest keeps the number -> candidate id table
    (requests[].targets, in number order), so the mapping back is done on our side."""
    out_dir = Path(out_dir); out_dir.mkdir(parents=True, exist_ok=True)
    wins = build_windows(cands, root, classes)
    lines, manifest_reqs = [], []
    for i in range(0, len(wins), per_request):
        group = wins[i:i + per_request]
        key = f"ocrB-{i // per_request:05d}"
        prompt, order = _prompt(group)
        req = {"contents": [{"role": "user", "parts": [{"text": prompt}]}],
               "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
               "generationConfig": {"temperature": 0, "maxOutputTokens": MAX_OUTPUT_TOKENS, "responseMimeType": "application/json",
                                    "responseSchema": RESPONSE_SCHEMA}}
        lines.append(json.dumps({"key": key, "request": req}, ensure_ascii=False))
        manifest_reqs.append(dict(key=key, windows=len(group), targets=order, chars=sum(w["b"] - w["a"] for w in group)))
    (out_dir / "requests.jsonl").write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    manifest = dict(prompt_version=PROMPT_VERSION, base_commit=BASE_COMMIT, model=model, windows=len(wins),
                    requests=manifest_reqs, targets=sum(len(r["targets"]) for r in manifest_reqs))
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=1), encoding="utf-8")
    return manifest


def parse_answers(txt):
    """Parse the model's JSON list. If the output was cut off (token limit) keep every complete leading object.
    Returns (answers, truncated)."""
    try:
        v = json.loads(txt)
        return (v, False) if isinstance(v, list) else (None, False)
    except Exception:
        pass
    dec, i, out = json.JSONDecoder(), (txt or "").find("[") + 1, []
    if i == 0:
        return None, True
    while True:
        while i < len(txt) and txt[i] in " \n\r\t,":
            i += 1
        try:
            obj, i = dec.raw_decode(txt, i)
        except Exception:
            break
        if isinstance(obj, dict) and "n" in obj:
            out.append(obj)
        else:
            break
    return (out or None), True


def _answer_text(resp):
    try:
        return resp["response"]["candidates"][0]["content"]["parts"][0]["text"]
    except (KeyError, IndexError, TypeError):
        return None


_TAIL = re.compile(r"(\d+)-(\d+)$")


def resolve_target(ans, targets):
    """Map one model answer to a candidate id of ITS OWN request. Returns (id|None, how).

    how: 'index' (answer n -> manifest table), 'exact' (answer echoed the full id), 'remapped' (a mangled id such as
    C-st140-785 or one with the wrong year, matched by its record+offset tail, only if that is unique in this request),
    or a reason string when there is no safe match. Never guesses across requests."""
    n = ans.get("n")
    if isinstance(n, str) and n.strip().lstrip("#").isdigit():
        n = int(n.strip().lstrip("#"))
    if isinstance(n, bool):
        n = None
    if isinstance(n, int):
        return (targets[n - 1], "index") if 1 <= n <= len(targets) else (None, "bad_index")
    cid = ans.get("id")
    if isinstance(cid, str):
        if cid in targets:
            return cid, "exact"
        m = _TAIL.search(cid)
        if m:
            tail_a, tail_b = m.groups()
            hits = [t for t in targets if re.search(rf"(?:^|-)[a-z]?{tail_a}-{tail_b}$", t)]
            if len(hits) == 1:
                return hits[0], "remapped"
            return None, "ambiguous_id" if hits else "unknown_id"
    return None, "unknown_id"


def derive_category(original, replacement):
    """Category for a model edit, decided by us from what actually changed (the model is not asked)."""
    if re.fullmatch(r"[A-Za-z']+[•·∙][A-Za-z']+", original) and replacement == re.sub(r"[•·∙]", " ", original):
        return "spacing"
    it = iter(original)
    if all(ch in it for ch in replacement) and all(c in validate.SUSPECT for c in _deleted(original, replacement)):
        return "stray_symbol"
    return "misread_letter"


def _deleted(original, replacement):
    """Characters of `original` skipped when matching `replacement` as a subsequence (greedy)."""
    out, j = [], 0
    for ch in original:
        if j < len(replacement) and ch == replacement[j]:
            j += 1
        else:
            out.append(ch)
    return out


def import_results(results_path, cands, manifest, root=ROOT, detail=None):
    """Map a Batch results file back to sidecar rows. Returns (new_rows, report).

    A new row is status 'pending' only if it passes the validator; otherwise it is kept as 'blocked' with the
    reasons in decision_note, so nothing a model says is lost and nothing unchecked reaches review as valid.
    Answers are matched to targets inside their own request (by number, or by a repaired id for older result files);
    two different answers for the same target are both dropped and counted as conflicts.
    If `detail` is a dict it is filled with the id lists behind the counts: missing, null, unchanged."""
    detail = detail if detail is not None else {}
    detail.update(missing=[], null=[], unchanged=[])
    by_id = {c["id"]: c for c in cands}
    by_key = {r["key"]: r["targets"] for r in manifest["requests"]}
    expected = {t for r in manifest["requests"] for t in r["targets"]}
    rows, rep = [], dict(answered=0, null=0, pending=0, blocked=0, unknown_id=0, missing=0, bad_response=0, by_index=0, exact=0,
                         remapped=0, conflict=0, duplicate=0, unchanged=0, bad_index=0, ambiguous_id=0, truncated=0)
    texts, got = {}, {}
    for line in Path(results_path).read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        item = json.loads(line)
        targets = by_key.get(item.get("key"))
        txt = _answer_text(item)
        answers, cut = parse_answers(txt) if txt else (None, False)
        if cut:
            rep["truncated"] += 1
        if not isinstance(answers, list) or targets is None:
            rep["bad_response"] += 1
            continue
        for ans in answers:
            if not isinstance(ans, dict):
                rep["bad_response"] += 1
                continue
            cid, how = resolve_target(ans, targets)
            if cid is None:
                rep[how if how in rep else "unknown_id"] += 1
                continue
            rep[{"index": "by_index", "exact": "exact", "remapped": "remapped"}[how]] += 1
            repl = ans.get("replacement")
            if cid in got:
                if got[cid] is Ellipsis or got[cid][0] == repl:
                    rep["duplicate"] += 1
                else:
                    got[cid] = Ellipsis      # conflicting answers for one target: drop it
                    rep["conflict"] += 1
                continue
            got[cid] = (repl, ans)
    for cid, val in got.items():
        if val is Ellipsis:
            continue
        repl, ans = val
        c = by_id[cid]
        rep["answered"] += 1
        if repl is None:
            rep["null"] += 1
            detail["null"].append(cid)
            continue
        if not isinstance(repl, str) or repl == c["original"]:
            rep["unchanged"] += 1
            detail["unchanged"].append(cid)
            continue
        key = (c["file"], c["record"])
        if key not in texts:
            data, _ = read_volume(root / c["file"])
            texts[key] = dict(records(data))[c["record"]]["text"]
        conf = ans.get("confidence")
        row = dict(c)
        row.update({"id": "B" + c["id"][1:], "pass": "B", "status": "pending", "replacement": repl,
                    "category": derive_category(c["original"], repl),
                    "rule_id": "gemini-batch", "rationale": str(ans.get("why") or ans.get("rationale") or "Gemini choice from the sentence")[:300],
                    "confidence": conf if isinstance(conf, (int, float)) and not isinstance(conf, bool) and 0 <= conf <= 1 else 0.5,
                    "model": manifest["model"], "prompt_version": manifest["prompt_version"]})
        for k in ("cls", "candidates"):
            row.pop(k, None)
        bad = validate.check_row(row, texts[key])
        if bad:
            row["status"] = "blocked"; row["decision_note"] = "; ".join(bad)
            rep["blocked"] += 1
        else:
            rep["pending"] += 1
        rows.append(row)
    detail["missing"] = sorted(expected - {c for c, v in got.items() if v is not Ellipsis})
    rep["missing"] = len(detail["missing"])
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
