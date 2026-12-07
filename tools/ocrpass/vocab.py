"""Vocabulary and style evidence built from the corpus itself (no external lists).

* cs / hs : Sword and the Trowel clean-token counts and hyphenated-compound counts
* cp / hp : Pulpit clean-token counts and hyphenated-compound counts
* cap_mid / low_mid : capitalised vs lower-case use away from sentence starts (proper-noun evidence)

The Pulpit text is a lightly modernised re-typeset (no "honour", "thy" x4), so S&T
validity is judged from S&T's own clean tokens; the Pulpit only vouches for words.
"""
import collections
import pickle
import re
from pathlib import Path

from common import BASE_COMMIT, ROOT, pulpit_files, read_volume, records, st_files

DIRTY = set("~·∙•⋅‧\\<>¬�^|ﬁﬂﬀﬃﬄ½¼¾{}®µ¥€□■►«»±")
LEAD = "\"'“‘([*"
TRAIL = "\"'”’)].,;:!?*"
ALPHA = re.compile(r"^[A-Za-z]+(?:['’][A-Za-z]+)?$")
COMPOUND = re.compile(r"^[A-Za-z]+(?:-[A-Za-z]+)+$")
ARCHAIC = set("""thou thee thy thine ye unto hath doth dost art wilt shalt hast canst didst hadst wast wert
shew shewed shewn whilst amongst wouldst couldst shouldst mayest mightest knowest seest sayest goest
cometh goeth maketh saith spake yea nay verily behold lo""".split())

CACHE_DIR = Path.home() / ".cache" / "ocrpass"


def strip_edges(tok):
    a, b = 0, len(tok)
    while a < b and tok[a] in LEAD:
        a += 1
    while b > a and tok[b - 1] in TRAIL:
        b -= 1
    return a, b


class Vocab:
    def __init__(self):
        self.cs = collections.Counter()
        self.cp = collections.Counter()
        self.hs = collections.Counter()
        self.hp = collections.Counter()
        self.cap_mid = collections.Counter()
        self.low_mid = collections.Counter()
        self.suspect = set()

    # -- validity -------------------------------------------------------------
    def valid_st(self, w):
        return (self.cs[w] >= 3 and w not in self.suspect) or self.cp[w] >= 3 or w in ARCHAIC

    def cap_ratio(self, w):
        c, l = self.cap_mid[w], self.low_mid[w]
        return c / (c + l) if (c + l) >= 3 else 0.0

    # -- build ----------------------------------------------------------------
    def _count(self, text, cnt, hyph, with_case):
        prev_end = True
        for tok in text.split():
            a, b = strip_edges(tok)
            core = tok[a:b]
            ok = bool(ALPHA.match(core))
            if ok:
                lw = core.lower().replace("’", "'")
                cnt[lw] += 1
                if with_case:
                    if not prev_end:
                        if core[0].isupper():
                            self.cap_mid[lw] += 1
                        else:
                            self.low_mid[lw] += 1
            elif COMPOUND.match(core):
                hyph[core.lower()] += 1
            prev_end = bool(tok) and (tok[-1] in ".!?:" or tok.endswith(('."', '?"', '!"', ".”", "?”", "!”")))

    def build(self, root=ROOT):
        for p in st_files(root):
            data, _ = read_volume(p)
            for _, r in records(data):
                self._count(r.get("text") or "", self.cs, self.hs, True)
        for p in pulpit_files(root):
            data, _ = read_volume(p)
            for _, r in records(data):
                self._count(r.get("text") or "", self.cp, self.hp, False)
        self._suspects()
        return self

    def _suspects(self):
        """S&T-only tokens that are one edit away from a vastly commoner pulpit word are OCR junk
        (tbe, aud, wbich ...) and must never validate a repair."""
        letters = "abcdefghijklmnopqrstuvwxyz"
        for w, n in list(self.cs.items()):
            if n < 3 or self.cp[w] >= 1 or w in ARCHAIC:
                continue
            neigh = set()
            for i in range(len(w)):
                neigh.add(w[:i] + w[i + 1:])
                for c in letters:
                    neigh.add(w[:i] + c + w[i + 1:])
            for i in range(len(w) + 1):
                for c in letters:
                    neigh.add(w[:i] + c + w[i:])
            neigh.discard(w)
            for x in neigh:
                if self.cp[x] >= 3 and self.cs[x] >= 30 * n:
                    self.suspect.add(w)
                    break


def load_vocab(root=ROOT, use_cache=True):
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    f = CACHE_DIR / f"vocab-{BASE_COMMIT[:8]}.pkl"
    if use_cache and f.exists():
        return pickle.loads(f.read_bytes())
    v = Vocab().build(root)
    f.write_bytes(pickle.dumps(v))
    return v
