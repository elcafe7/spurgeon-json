"""Independent check of an apply run (does not import the apply code).

usage: verify_apply.py ROOT EDITS_JSONL
For every volume with applied rows: expected text = pinned text with the applied rows spliced right-to-left;
no other field changed; page_breaks keep their pages and still point at the same character; full_text
length changed by exactly the sum of the edit deltas; key order untouched."""
import collections
import json
import subprocess
import sys
from pathlib import Path

root, edits = Path(sys.argv[1]), Path(sys.argv[2])
rows = [json.loads(l) for l in edits.read_text(encoding="utf-8").splitlines() if l.strip()]
applied = [r for r in rows if r["status"] == "applied"]
base = applied[0]["base_commit"] if applied else None
by_file = collections.defaultdict(list)
for r in applied:
    by_file[r["file"]].append(r)
problems = 0
for f, rs in by_file.items():
    old = json.loads(subprocess.check_output(["git", "show", f"{base}:{f}"], cwd=root, text=True))
    new = json.loads((root / f).read_text(encoding="utf-8"))
    assert list(new) == list(old), "top-level keys changed"
    key = "articles" if "articles" in old else "sermons"
    assert len(old[key]) == len(new[key])
    for o, n in zip(old[key], new[key]):
        k = f"article:{o['article_number']}" if key == "articles" else f"sermon:{o['number_in_volume']}"
        t = o["text"]
        for r in sorted((r for r in rs if r["record"] == k), key=lambda r: -r["offset"]):
            assert t[r["offset"]:r["offset"] + r["length"]] == r["original"], r["id"]
            t = t[:r["offset"]] + r["replacement"] + t[r["offset"] + r["length"]:]
        if t != n["text"]:
            problems += 1; print("TEXT MISMATCH", f, k)
        for kk in o:
            if kk not in ("text", "page_breaks") and o[kk] != n[kk]:
                problems += 1; print("FIELD CHANGED", f, k, kk)
        for a, b in zip(o.get("page_breaks") or [], n.get("page_breaks") or []):
            same = a["page"] == b["page"] and o["text"][a["offset"]:a["offset"] + 1] == n["text"][b["offset"]:b["offset"] + 1]
            if not same:
                problems += 1; print("PAGE BREAK", f, k, a, b)
    want = len(old["full_text"]) + sum(len(r["replacement"]) - len(r["original"]) for r in rs)
    if want != len(new["full_text"]):
        problems += 1; print("FULL_TEXT LENGTH", f, want, len(new["full_text"]))
print(f"verified {len(applied)} applied rows in {len(by_file)} files, problems: {problems}")
sys.exit(1 if problems else 0)
