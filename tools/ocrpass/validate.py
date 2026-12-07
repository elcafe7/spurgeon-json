"""Deterministic validator. Every sidecar row must pass before review, and again before apply.

Guards (all must hold):
  * exact span match against the pinned text (original == text[offset:offset+length]), plus context match
  * Levenshtein distance cap per category, and a relative cap
  * minimal-diff: after trimming the shared prefix/suffix, the changed region must contain an OCR-suspect
    symbol (glyph, digit, backslash) -- or be only a hyphen/space break -- so real letters never change
  * no modernisation: letters are untouched for hyphen/spacing edits, period spellings are denied
  * no new damage symbols, no empty replacement except stray-symbol/running-header/page-number deletions
  * no overlapping edits; column interleaves are never auto-acceptable
"""
import math
import re
from collections import defaultdict

from common import BASE_COMMIT, ROOT, git_blob, read_volume, records
from vocab import DIRTY

CATEGORIES = {"hyphenation", "spacing", "misread_letter", "stray_symbol", "running_header", "page_number",
              "footnote_debris", "punctuation", "column_interleave", "other"}
STATUSES = {"pending", "accepted", "rejected", "applied", "blocked", "candidate"}
AUTO_CATEGORIES = {"hyphenation", "spacing", "misread_letter", "stray_symbol"}   # Pass A may produce these
DELETE_OK = {"stray_symbol", "running_header", "page_number", "footnote_debris"}
DIST_CAP = {"hyphenation": 6, "spacing": 5, "misread_letter": 4, "stray_symbol": 2}
REQUIRED = ["id", "pass", "status", "file", "record", "field", "offset", "length", "original", "replacement",
            "category", "rule_id", "rationale", "confidence", "context_before", "context_after", "base_commit", "blob"]
SUSPECT = set(DIRTY) | set("0123456789") | {"_"}      # "_" is damage in this corpus (str_ength, tend_enc.l)
BAD_IN_REPLACEMENT = set(DIRTY) | {"_"}
DOT_BETWEEN_WORDS = re.compile(r"^([A-Za-z']+)[•·∙]([A-Za-z']+)$")
TITLE_CONF = set("IJlfi1:;|!'\\")
MODERN = {"shew": "show", "shewed": "showed", "shewn": "shown", "to-day": "today", "to-morrow": "tomorrow",
          "honour": "honor", "labour": "labor", "colour": "color", "favour": "favor", "thy": "your", "thee": "you"}


def lev(a, b):
    if a == b:
        return 0
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def changed_regions(o, r):
    """Optimal alignment -> [(orig_segment, new_segment)] per changed region.

    Costs prefer to consume OCR-suspect symbols, so among equally short alignments the one that blames
    the damaged glyph (not a real letter) is chosen."""
    def sub(a, b):
        return 0.0 if a == b else (1.0 if a in SUSPECT else 1.2)

    def dele(a):
        return 1.0 if a in SUSPECT else 1.3

    n, m = len(o), len(r)
    d = [[0.0] * (m + 1) for _ in range(n + 1)]
    for i in range(1, n + 1):
        d[i][0] = d[i - 1][0] + dele(o[i - 1])
    for j in range(1, m + 1):
        d[0][j] = d[0][j - 1] + 1.3
    for i in range(1, n + 1):
        for j in range(1, m + 1):
            d[i][j] = min(d[i - 1][j] + dele(o[i - 1]), d[i][j - 1] + 1.3, d[i - 1][j - 1] + sub(o[i - 1], r[j - 1]))
    i, j, steps = n, m, []
    eps = 1e-9
    while i > 0 or j > 0:
        if i > 0 and j > 0 and abs(d[i][j] - (d[i - 1][j - 1] + sub(o[i - 1], r[j - 1]))) < eps:
            steps.append(("=" if o[i - 1] == r[j - 1] else "x", o[i - 1], r[j - 1])); i -= 1; j -= 1
        elif i > 0 and abs(d[i][j] - (d[i - 1][j] + dele(o[i - 1]))) < eps:
            steps.append(("x", o[i - 1], "")); i -= 1
        else:
            steps.append(("x", "", r[j - 1])); j -= 1
    steps.reverse()
    regions, cur = [], None
    for kind, a, b in steps:
        if kind == "=":
            if cur:
                regions.append(tuple(cur)); cur = None
        else:
            cur = cur or ["", ""]
            cur[0] += a; cur[1] += b
    if cur:
        regions.append(tuple(cur))
    return regions


def diff_region(o, r):
    p = 0
    while p < min(len(o), len(r)) and o[p] == r[p]:
        p += 1
    s = 0
    while s < min(len(o), len(r)) - p and o[len(o) - 1 - s] == r[len(r) - 1 - s]:
        s += 1
    return o[p:len(o) - s], r[p:len(r) - s]


def check_row(row, text=None):
    """Return a list of problems for one row. `text` is the record text at the pinned commit."""
    bad = []
    for k in REQUIRED:
        if k not in row:
            bad.append(f"missing field {k}")
    if bad:
        return bad
    if row["status"] not in STATUSES:
        bad.append(f"bad status {row['status']}")
    if row["category"] not in CATEGORIES:
        bad.append(f"bad category {row['category']}")
    if not isinstance(row["confidence"], (int, float)) or not 0 <= row["confidence"] <= 1:
        if row["status"] != "candidate":
            bad.append("confidence must be 0..1")
    if row["status"] == "candidate":
        return bad
    o, r = row["original"], row["replacement"]
    if not isinstance(r, str):
        return bad + ["replacement must be a string"]
    if not (isinstance(row["offset"], int) and isinstance(row["length"], int) and row["length"] == len(o) and row["length"] > 0):
        bad.append("offset/length inconsistent with original")
    if row["base_commit"] != BASE_COMMIT:
        bad.append("not pinned to the base commit")
    if text is not None and row["status"] != "applied":
        if text[row["offset"]:row["offset"] + row["length"]] != o:
            bad.append("span mismatch: original is not at offset")
        else:
            if text[max(0, row["offset"] - len(row["context_before"])):row["offset"]] != row["context_before"]:
                bad.append("context_before mismatch")
            end = row["offset"] + row["length"]
            if text[end:end + len(row["context_after"])] != row["context_after"]:
                bad.append("context_after mismatch")
    if r == o:
        bad.append("replacement equals original")
    cat = row["category"]
    if cat == "column_interleave" and row["status"] in ("accepted", "applied"):
        bad.append("column interleaves are never auto-applied (needs the page image)")
    if cat not in AUTO_CATEGORIES and row["pass"] == "A":
        bad.append(f"Pass A may not produce category {cat}")
    if r == "" and cat not in DELETE_OK:
        bad.append("empty replacement not allowed for this category")
    if any(c in BAD_IN_REPLACEMENT for c in r):
        bad.append("replacement contains an OCR-damage symbol")
    d = lev(o, r)
    if d > DIST_CAP.get(cat, 6):
        bad.append(f"edit distance {d} exceeds cap {DIST_CAP.get(cat, 6)}")
    if d > max(2, math.ceil(0.6 * len(o))) and cat in ("misread_letter", "stray_symbol") and not row["rule_id"].startswith("title-"):
        bad.append(f"edit distance {d} too large for a {len(o)}-char span")
    lo = o.lower().strip()
    if lo in MODERN and r.lower().strip() == MODERN[lo]:
        bad.append("modernisation (period spelling) is not allowed")
    if cat == "hyphenation":
        m = re.match(r"^([A-Za-z][A-Za-z']*)-[·•∙]?(\s+)([A-Za-z][A-Za-z']*)$", o)
        if not m or r != m.group(1) + m.group(3):
            bad.append("hyphenation must be exactly left-fragment + right-fragment")
    elif cat == "spacing":
        m = re.match(r"^([A-Za-z][A-Za-z']*)-[·•∙]?(\s+)([A-Za-z][A-Za-z']*)$", o)
        d = DOT_BETWEEN_WORDS.match(o)
        if m and r == f"{m.group(1)}-{m.group(3)}":
            pass                                     # drop the space after a kept hyphen
        elif d and r == f"{d.group(1)} {d.group(2)}":
            pass                                     # a middle dot / bullet between two words becomes one space
        else:
            bad.append("spacing may only drop the space after a kept hyphen, or turn a dot between two words into a space")
    elif cat in ("misread_letter", "stray_symbol"):
        ops = changed_regions(o, r)
        title = row["rule_id"].startswith("title-")
        if len(ops) > 3:
            bad.append("too many separate changed regions")
        for a, b in ops:
            title_ok = title and set(a) <= TITLE_CONF and b == "M"
            if not (any(c in SUSPECT for c in a) or title_ok):
                bad.append(f"changed region {a!r}->{b!r} holds no OCR-suspect symbol (a real letter would change)")
            if len(a) > 4 or len(b) > 3:
                bad.append(f"changed region {a!r}->{b!r} too large")
            if cat == "stray_symbol" and b != "":
                bad.append("stray_symbol edits must be pure deletions")
    return bad


def validate_rows(rows, root=ROOT, pinned=False, texts=None):
    """Validate a list of rows against the working tree. Returns {row_id: [problems]}."""
    problems = defaultdict(list)
    cache = {}

    def text_of(row):
        f = row["file"]
        if texts is not None:
            return texts.get((f, row["record"]))
        if f not in cache:
            data, _ = read_volume(root / f)
            cache[f] = {k: r for k, r in records(data)}
        rec = cache[f].get(row["record"])
        return rec.get(row["field"]) if rec else None

    seen = set()
    by_rec = defaultdict(list)
    for row in rows:
        rid = row.get("id", "?")
        if rid in seen:
            problems[rid].append("duplicate id")
        seen.add(rid)
        t = text_of(row) if all(k in row for k in ("file", "record", "field")) else None
        if t is None and row.get("status") not in ("candidate", "applied"):
            problems[rid].append("record not found")
        for p in check_row(row, t):
            problems[rid].append(p)
        if row.get("status") not in ("candidate",) and isinstance(row.get("offset"), int):
            by_rec[(row.get("file"), row.get("record"))].append(row)
    for _, lst in by_rec.items():
        lst.sort(key=lambda x: x["offset"])
        for p, q in zip(lst, lst[1:]):
            if p["offset"] + p["length"] > q["offset"]:
                problems[q["id"]].append(f"overlaps {p['id']}")
    if pinned:
        files = {r["file"] for r in rows if "file" in r}
        for f in files:
            want = {r["blob"] for r in rows if r.get("file") == f}
            if git_blob(root / f, root) not in want:
                for r in rows:
                    if r.get("file") == f and r.get("status") not in ("applied",):
                        problems[r["id"]].append("file differs from the pinned base blob")
    return dict(problems)
