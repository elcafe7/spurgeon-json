"""Neighbour-word tiebreak for ambiguous glyph repairs ('~he' -> the/she; 'f~r' -> for/far/fur).

Bigram counts come from the same series' clean text and only for the pairs we actually need, so the
pass is cheap and deterministic. A repair is proposed only when one candidate's bigram evidence beats
every other by a wide margin; otherwise the spot stays a Pass B candidate.
"""
import collections
import re

from common import read_volume, records, st_files, pulpit_files
from vocab import strip_edges

MIN_EVIDENCE = 8        # bigram hits needed for the winner
RATIO = 15              # winner must beat runner-up by this factor (smoothed)


def needed_pairs(items):
    need = set()
    for u in items:
        for w in u["candidates"]:
            if u.get("prev"):
                need.add((u["prev"], w))
            if u.get("next"):
                need.add((w, u["next"]))
    return need


def count_bigrams(series, need, root):
    files = st_files(root) if series == "st" else pulpit_files(root)
    cnt = collections.Counter()
    firsts = {p[0] for p in need}
    for p in files:
        data, _ = read_volume(p)
        for _, r in records(data):
            prev = None
            for tok in (r.get("text") or "").split():
                a, b = strip_edges(tok)
                c = tok[a:b]
                w = c.lower() if re.match(r"^[A-Za-z]+$", c) else None
                if prev is not None and w is not None and (prev, w) in need:
                    cnt[(prev, w)] += 1
                # a glued trailing mark (clause break) invalidates adjacency; keep simple: still adjacent
                prev = w
    return cnt


def decide(u, bg):
    """Return the winning candidate word or None."""
    scores = {}
    for w in u["candidates"]:
        s = 0
        if u.get("prev"):
            s += bg[(u["prev"], w)]
        if u.get("next"):
            s += bg[(w, u["next"])]
        scores[w] = s
    ranked = sorted(scores, key=lambda w: -scores[w])
    best = ranked[0]
    second = scores[ranked[1]] if len(ranked) > 1 else 0
    if scores[best] >= MIN_EVIDENCE and (scores[best] + 1) >= RATIO * (second + 1):
        return best, scores[best], second
    return None
