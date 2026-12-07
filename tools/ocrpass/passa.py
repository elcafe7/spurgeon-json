"""Pass A driver: run the deterministic rules over files and emit sidecar rows / measurements."""
import collections
import re

from common import (BASE_COMMIT, ROOT, edit_id, git_blob, pulpit_files, read_volume, records, rel, series_of,
                    st_files)
import context
import rules

BEFORE, AFTER = 40, 40


def _row(pass_letter, relpath, blob, rec_key, text, e, status="pending"):
    a, b = e["offset"], e["offset"] + e["length"]
    return dict(id=edit_id(pass_letter, relpath, rec_key, a), **{"pass": pass_letter}, status=status, file=relpath,
                record=rec_key, field="text", offset=a, length=e["length"], original=e["original"],
                replacement=e["replacement"], category=e["category"], rule_id=e["rule_id"],
                rationale=e["rationale"], confidence=e["confidence"],
                context_before=text[max(0, a - BEFORE):a], context_after=text[b:b + AFTER],
                base_commit=BASE_COMMIT, blob=blob)


def _cand_row(relpath, blob, rec_key, text, u):
    a, b = u["start"], u["end"]
    row = dict(id=edit_id("C", relpath, rec_key, a), **{"pass": "A"}, status="candidate", file=relpath,
               record=rec_key, field="text", offset=a, length=b - a, original=text[a:b], replacement=None,
               category="other", rule_id=f"unresolved-{u['cls']}", rationale=u["reason"], confidence=None,
               context_before=text[max(0, a - BEFORE):a], context_after=text[b:b + AFTER],
               base_commit=BASE_COMMIT, blob=blob, cls=u["cls"], candidates=u.get("candidates", []))
    return row


def analyse_files(files, vocab, root=ROOT, use_context=True, keep_text=True):
    """Analyse volumes. Returns dict relpath -> list of (rec_key, text, Analysis)."""
    out = {}
    for p in files:
        relpath = rel(p, root)
        series = series_of(relpath)
        data, _ = read_volume(p)
        recs = []
        for k, r in records(data):
            t = r.get("text") or ""
            an = rules.analyze(t, series, vocab, hyphens=True, tokens=(series == "st"))
            recs.append((k, t, an))
        out[relpath] = recs
    if use_context:
        _apply_context(out, root)
    return out


def _apply_context(out, root):
    items = [u for recs in out.values() for _, _, an in recs for u in an.unresolved if u["cls"] == "ambiguous"]
    items = [u for u in items if u["candidates"]]
    if not items:
        return
    need = context.needed_pairs(items)
    bg = context.count_bigrams("st", need, root)
    for relpath, recs in out.items():
        if not relpath.startswith("sword-and-the-trowel/"):
            continue
        for k, t, an in recs:
            keep = []
            dirty_by_core = {d["core"]: d for d in an.dirty if "core" in d}
            for u in an.unresolved:
                if u["cls"] == "ambiguous" and u["candidates"]:
                    res = context.decide(u, bg)
                    if res:
                        w, ev, ev2 = res
                        surface = u["surfaces"][w]
                        e = dict(offset=u["start"], length=u["end"] - u["start"], original=t[u["start"]:u["end"]],
                                 replacement=surface, category="misread_letter", rule_id="dict-context",
                                 rationale=(f"damaged glyph in '{u['token']}' -> '{surface}': neighbours "
                                            f"'{u.get('prev') or '_'} _ {u.get('next') or '_'}' favour it "
                                            f"({ev}x vs runner-up {ev2}x)"),
                                 confidence=0.85)
                        an.edits.append(e)
                        if u["start"] in dirty_by_core:
                            dirty_by_core[u["start"]]["cls"] = "fixed_context"
                        continue
                keep.append(u)
            an.unresolved = keep
            an.edits.sort(key=lambda e: e["offset"])


def rows_from(analysed, root=ROOT):
    edits, cands = [], []
    for relpath, recs in analysed.items():
        blob = git_blob(root / relpath, root)
        for k, t, an in recs:
            for e in an.edits:
                edits.append(_row("A", relpath, blob, k, t, e))
            for u in an.unresolved:
                cands.append(_cand_row(relpath, blob, k, t, u))
    return edits, cands


# ---- measurement over any set of files -------------------------------------------------------------
CLASSES_CORE = {"ambiguous", "noword", "complex", "name"}
CLASSES_MARKS = CLASSES_CORE | {"trailing_mark"}
CLASSES_ALL = CLASSES_MARKS | {"debris", "table", "hyphen_ambiguous", "hyphen_paragraph"}
SCENARIOS = {"core": CLASSES_CORE, "core+marks": CLASSES_MARKS, "everything": CLASSES_ALL}


def windows(text, targets, width=250, gap=100):
    """Merge +-width windows around target spans; returns [(a, b, n_targets)]."""
    spans = sorted((max(0, a - width), min(len(text), b + width), 1) for a, b in targets)
    merged = []
    for a, b, n in spans:
        if merged and a <= merged[-1][1] + gap:
            merged[-1][1] = max(merged[-1][1], b)
            merged[-1][2] += n
        else:
            merged.append([a, b, n])
    # snap to whitespace so words are not cut
    out = []
    for a, b, n in merged:
        while a > 0 and not text[a - 1].isspace():
            a -= 1
        while b < len(text) and not text[b].isspace():
            b += 1
        out.append((a, b, n))
    return out


def measure(analysed):
    """Aggregate coverage and Pass B window statistics from analyse_files() output."""
    dirty = collections.Counter()
    unresolved = collections.Counter()
    edits_by = collections.Counter()
    hyph_pairs = collections.Counter()
    win = {name: dict(windows=0, chars=0, targets=0) for name in SCENARIOS}
    n_tokens = 0
    for relpath, recs in analysed.items():
        for k, t, an in recs:
            n_tokens += len(t.split())
            for d in an.dirty:
                dirty[d["cls"]] += 1
            for u in an.unresolved:
                unresolved[u["cls"]] += 1
            for e in an.edits:
                edits_by[(e["category"], e["rule_id"])] += 1
                if e["rule_id"].startswith("hyphen"):
                    hyph_pairs["fixed"] += 1
            for u in an.unresolved:
                if u["cls"].startswith("hyphen"):
                    hyph_pairs[u["cls"]] += 1
            for name, cls in SCENARIOS.items():
                tg = [(u["start"], u["end"]) for u in an.unresolved if u["cls"] in cls]
                if tg:
                    ws = windows(t, tg)
                    win[name]["windows"] += len(ws)
                    win[name]["chars"] += sum(b - a for a, b, _ in ws)
                    win[name]["targets"] += len(tg)
    return dict(dirty=dict(dirty), unresolved=dict(unresolved),
                edits={f"{c}/{r}": n for (c, r), n in sorted(edits_by.items())},
                hyphen=dict(hyph_pairs), windows=win, tokens=n_tokens)
