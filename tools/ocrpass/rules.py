"""Pass A: deterministic OCR-artifact rules. No model calls. Nothing here writes to a volume.

analyze(text, series, vocab) -> Analysis with
  edits       confident proposals  (span, replacement, category, rule_id, rationale, confidence)
  unresolved  spots we refuse to guess, each with a class and candidates (these are Pass B inputs)
  dirty       one record per whitespace token holding a DIRTY glyph, with its outcome class

Principles: preserve wording and archaic spelling; a repair must validate against the series' own
clean-token vocabulary and be unique or dominant; column interleaves and tables are never auto-fixed.
"""
import itertools
import re
from dataclasses import dataclass, field

from vocab import ARCHAIC, DIRTY, strip_edges

# ---- thresholds (quoted in the report) -------------------------------------------------
MIN_UNIQUE_COUNT = 20       # a unique candidate must be at least this common in the series
MIN_DOMINANT_COUNT = 50
DOMINANCE_RATIO = 300       # best must beat the runner-up by this factor
MAX_SLOTS_PROPOSE = 2       # tokens with more damaged symbols go to Pass B
NAME_GUARD_BELOW = 500      # capitalised mid-sentence + rare candidate = possible name
TILDE_LETTERS = "abcdefghijklmnopqrstuvwxyz"
FUNCTION_WORDS = set("""a an the to of in on at by as is it be or he we me my us so no do go if up and but for nor yet not
are was were his her its our you your they them their this that with from have has had who whom which when then than
also into upon unto all any one two out off how why now""".split())

HYPH = re.compile(r"(?<![A-Za-z])([A-Za-z][A-Za-z']*)-([·•∙]?)(\s+)([A-Za-z][A-Za-z']*)")
TITLE_BS = re.compile(r"^[A-Za-z1:;'|!]\\[A-Za-z1|!]r(s?)$")       # J\lr  1\fr  l\frs ...
TITLE_PL = re.compile(r"^[IJl1i:]{2,4}r(s?)$")                      # Illr  Jllrs  lllr
R_GLYPH = re.compile(r"[1iIl!,][·•∙]")                               # 'r' printed as 1· i· l· ,·
SENT_END = ".!?:"
BAD_CORE = re.compile(r"[^A-Za-z~·•∙<\\1iIl!,'’]")


@dataclass
class Analysis:
    edits: list = field(default_factory=list)
    unresolved: list = field(default_factory=list)
    dirty: list = field(default_factory=list)


def _sentence_start(text, pos):
    i = pos - 1
    while i >= 0 and text[i] in " \t\"'“‘([":
        i -= 1
    return i < 0 or text[i] in SENT_END or text[i] == "\n"


def _table_zone(text, a, b):
    seg = text[max(0, a - 120): b + 120]
    n = 0
    for t in seg.split():
        c = t.strip(".,;:'\"")
        if "£" in t or (c and len(c) <= 4 and (any(ch.isdigit() for ch in c) or c in ("l", "O", "o", "I"))):
            n += 1
    return n >= 6


def _mk_edit(a, b, text, repl, category, rule_id, why, conf):
    return dict(offset=a, length=b - a, original=text[a:b], replacement=repl, category=category,
                rule_id=rule_id, rationale=why, confidence=conf)


# ---- hyphen / line-break splits ---------------------------------------------------------
def _join_ok(series, vocab, joined):
    if vocab.cp[joined] >= 3:
        return True
    return series == "st" and vocab.cs[joined] >= 30 and joined not in vocab.suspect


def hyphen_pass(text, series, vocab, an, taken):
    cnt = vocab.cs if series == "st" else vocab.cp
    hyp = vocab.hs if series == "st" else vocab.hp
    for m in HYPH.finditer(text):
        l, ws, r = m.group(1), m.group(3), m.group(4)
        a, b = m.start(), m.end()

        def punt(cls, why):
            an.unresolved.append(dict(start=a, end=b, token=text[a:b], cls=cls, candidates=[], reason=why))
            taken.append((a, b))

        if not r[0].islower() or (l.isupper() and len(l) > 1):
            continue                                   # "Pro- Testant", "RES- the": not a plain break
        joined, hy = (l + r).lower(), f"{l}-{r}".lower()
        H, J = hyp[hy], cnt[joined]
        if len(l) >= 2 and (series == "pulpit" or r.lower() not in FUNCTION_WORDS) and _join_ok(series, vocab, joined) and J >= H:
            repl, cat, rid = l + r, "hyphenation", "hyphen-join"
            brk = " across a paragraph/page break" if "\n" in ws else ""
            why = f"line-break hyphen{brk}: '{l}-' + '{r}' -> '{l + r}' ({J}x as one word in this series, {H}x hyphenated)"
            conf = 0.97 if J >= 20 else 0.9
        elif H >= 2 and H > J and r.lower() not in FUNCTION_WORDS:
            repl, cat, rid = f"{l}-{r}", "spacing", "hyphen-keep"
            why = f"'{l}-{r}' is this series' own spelling ({H}x hyphenated vs {J}x joined); only the stray space goes"
            conf = 0.95
        else:
            punt("hyphen_ambiguous", "no safe join; possible column interleave (never auto-fixed)")
            continue
        an.edits.append(_mk_edit(a, b, text, repl, cat, rid, why, conf))
        taken.append((a, b))


# ---- glyph-damaged tokens ---------------------------------------------------------------
def _parse(core):
    """Split a core into literal chunks and damaged slots: [('lit','fo'),('slot',(tag,[opts]))...]"""
    out, i, n, lit = [], 0, len(core), ""

    def flush():
        nonlocal lit
        if lit:
            out.append(("lit", lit))
            lit = ""

    while i < n:
        c = core[i]
        nxt = core[i + 1] if i + 1 < n else ""
        if c == "~":
            flush(); out.append(("slot", ("~", list(TILDE_LETTERS)))); i += 1
        elif c == "\\" and nxt in "VYvy":
            flush(); out.append(("slot", ("\\" + nxt, ["W"] if (nxt in "VY" and not out) else ["w"]))); i += 2
        elif c in "1iIl!," and nxt in "·•∙" and (i > 0 or c == "1"):
            flush(); out.append(("slot", (c + nxt, ["r"]))); i += 2
        elif c == "<" and nxt == "l":
            flush(); out.append(("slot", ("<l", ["d"]))); i += 2
        elif c == "<":
            flush(); out.append(("slot", ("<", ["d"]))); i += 1
        elif c in "·•∙" and lit and i + 1 < n and core[i + 1].isalpha():
            flush(); out.append(("slot", (c, [""]))); i += 1      # stray mark inside a word: delete
        else:
            lit += c; i += 1
    flush()
    return out


def _assemble(parts, choice):
    letters = [c for k, v in parts if k == "lit" for c in v if c.isalpha()]
    caps = len(letters) >= 2 and all(c.isupper() for c in letters)
    out, ci = [], 0
    for k, v in parts:
        if k == "lit":
            out.append(v)
        else:
            ch = choice[ci]; ci += 1
            out.append(ch.upper() if (caps and ch) else ch)
    return "".join(out)


def _first_case(surface, parts, text, start, vocab, lower):
    """When the damaged slot is the first letter, capitalise at a sentence start or for name-like words."""
    if parts and parts[0][0] == "slot" and parts[0][1][0] not in ("\\V", "\\Y", "\\v", "\\y"):
        up = _sentence_start(text, start) or vocab.cap_ratio(lower) >= 0.8
        return (surface[:1].upper() if up else surface[:1].lower()) + surface[1:]
    return surface


def _quality(vocab, series, w):
    if series != "st":
        return vocab.cp[w] >= 3
    return vocab.cp[w] >= 3 or w in ARCHAIC or vocab.cs[w] >= 150


def _neighbour(text, a, b):
    """Clean lower-case neighbour words (None when the neighbour is itself damaged)."""
    def clean(tok):
        x, y = strip_edges(tok)
        c = tok[x:y]
        return c.lower() if re.match(r"^[A-Za-z]+$", c) else None
    pm = re.search(r"(\S+)\s+$", text[max(0, a - 60):a])
    nm = re.match(r"\s*(\S+)", text[b:b + 60])
    # a trailing mark glued to the token (comma, full stop) means the neighbour is across a clause break
    return (clean(pm.group(1)) if pm else None), (clean(nm.group(1)) if nm else None)


def _fix_token(text, a, b, series, vocab):
    core = text[a:b]
    if BAD_CORE.search(core):
        return "complex", None, {}
    parts = _parse(core)
    slot_idx = [i for i, (k, _) in enumerate(parts) if k == "slot"]
    if not slot_idx or len(slot_idx) > MAX_SLOTS_PROPOSE:
        return "complex", None, {}
    cnt = vocab.cs if series == "st" else vocab.cp
    found = {}
    for choice in itertools.product(*[parts[i][1][1] for i in slot_idx]):
        s = _assemble(parts, choice)
        lw = s.lower().replace("’", "'")
        if lw in found:
            continue
        if (series == "st" and vocab.valid_st(lw)) or (series != "st" and vocab.cp[lw] >= 3):
            found[lw] = s
    ranked = sorted(found, key=lambda w: -cnt[w])
    if not ranked:
        return "noword", None, {}
    top = ranked[0]
    if (parts[0][0] == "lit" and parts[0][1][:1].isupper() and not _sentence_start(text, a)
            and vocab.cap_ratio(top) < 0.5 and cnt[top] < NAME_GUARD_BELOW):
        return "name", None, {"candidates": ranked[:4]}
    n2 = cnt[ranked[1]] if len(ranked) > 1 else 0
    if len(ranked) == 1 and cnt[top] >= MIN_UNIQUE_COUNT and _quality(vocab, series, top):
        tier, conf = "unique", 0.97
    elif (len(ranked) > 1 and cnt[top] >= MIN_DOMINANT_COUNT and cnt[top] >= DOMINANCE_RATIO * max(n2, 1)
          and _quality(vocab, series, top)):
        tier, conf = "dominant", 0.9
    else:
        prev, nxt = _neighbour(text, a, b)
        cand = {w: _first_case(found[w], parts, text, a, vocab, w) for w in ranked[:6]}
        return "ambiguous", None, {"candidates": ranked[:6], "counts": [cnt[w] for w in ranked[:6]],
                                   "surfaces": cand, "prev": prev, "next": nxt}
    return "fixed", _first_case(found[top], parts, text, a, vocab, top), \
        {"tier": tier, "conf": conf, "n": cnt[top], "n2": n2}


def _make_fix_edit(core_a, core_b, text, core, surface, tier, conf, n, n2):
    cat = "stray_symbol" if all(k == "lit" or v[1] == [""] for k, v in _parse(core)) else "misread_letter"
    if tier == "unique":
        why = f"damaged glyph(s) in '{core}' -> '{surface}': the only vocabulary word that fits ({n}x in series)"
    elif tier == "dominant":
        why = f"damaged glyph(s) in '{core}' -> '{surface}': dominant fit ({n}x vs runner-up {n2}x)"
    else:
        why = f"damaged glyph(s) in '{core}' -> '{surface}': neighbouring words decide ({tier})"
    return _mk_edit(core_a, core_b, text, surface, cat, f"dict-{tier}" if tier in ("unique", "dominant") else "dict-context", why, conf)


def token_pass(text, series, vocab, an, taken):
    taken = sorted(taken)
    ti = 0
    for m in re.finditer(r"\S+", text):
        a0, b0 = m.start(), m.end()
        tok = m.group()
        dirty = any(c in DIRTY for c in tok)
        la, lb = strip_edges(tok)
        core_a, core_b = a0 + la, a0 + lb
        core = text[core_a:core_b]
        is_title_pl = bool(TITLE_PL.match(core))
        if not dirty and not is_title_pl:
            continue
        while ti < len(taken) and taken[ti][1] <= a0:
            ti += 1
        if ti < len(taken) and taken[ti][0] < b0 and taken[ti][1] > a0:
            if dirty:
                an.dirty.append(dict(start=a0, end=b0, cls="fixed_hyphen"))
            continue
        tm = TITLE_BS.match(core) or TITLE_PL.match(core)
        if tm:
            s = "s" if tm.group(1) else ""
            if core != "Mr" + s:
                an.edits.append(_mk_edit(core_a, core_b, text, "Mr" + s, "misread_letter", "title-mr",
                                         f"honorific 'M' misread in '{core}' (pattern-only; it cannot be another word)", 0.95))
            if dirty:
                an.dirty.append(dict(start=a0, end=b0, cls="fixed_title"))
            continue
        if not dirty:
            continue

        def punt(cls, reason, cands=()):
            an.dirty.append(dict(start=a0, end=b0, core=core_a, cls=cls))
            an.unresolved.append(dict(start=core_a, end=core_b, token=core, cls=cls, candidates=list(cands), reason=reason))

        if not any(c.isalpha() for c in core):
            punt("debris", "no letters; punctuation or bullet debris")
            continue
        m2 = re.match(r"^([A-Za-z]+(?:['’][A-Za-z]+)?)([·•∙~]+)$", core)
        if m2 and vocab.valid_st(m2.group(1).lower()):
            punt("trailing_mark", "word is intact; the trailing mark may be a lost comma or full stop", [m2.group(1)])
            continue
        if _table_zone(text, core_a, core_b):
            punt("table", "donation list / figures: not provable without the page image")
            continue
        cls, surface, info = _fix_token(text, core_a, core_b, series, vocab)
        if cls == "fixed":
            if surface != core:
                an.edits.append(_make_fix_edit(core_a, core_b, text, core, surface, info["tier"], info["conf"], info["n"], info["n2"]))
            an.dirty.append(dict(start=a0, end=b0, core=core_a, cls=f"fixed_{info['tier']}"))
        else:
            reason = {"ambiguous": "several vocabulary words fit; context decides",
                      "noword": "no vocabulary word fits a one-symbol repair",
                      "complex": "digits, several damaged symbols or internal punctuation",
                      "name": "looks like a proper name; the vocabulary cannot prove it"}[cls]
            an.dirty.append(dict(start=a0, end=b0, core=core_a, cls=cls))
            u = dict(start=core_a, end=core_b, token=core, cls=cls, candidates=info.get("candidates", []), reason=reason)
            for k in ("counts", "surfaces", "prev", "next"):
                if k in info:
                    u[k] = info[k]
            an.unresolved.append(u)


def analyze(text, series, vocab, hyphens=True, tokens=True):
    an = Analysis()
    taken = []
    if hyphens:
        hyphen_pass(text, series, vocab, an, taken)
    if tokens:
        token_pass(text, series, vocab, an, taken)
    an.edits.sort(key=lambda e: e["offset"])
    an.unresolved.sort(key=lambda u: u["start"])
    return an
