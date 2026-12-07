"""Collate Pass B workflow artifacts into one sidecar per Sword and the Trowel volume.

Input: one or more downloaded workflow artifact folders (manifest.json, results.jsonl, candidates.jsonl and
passA-scan.jsonl). Later folders override earlier ones for the same target, so a re-run replaces the old Gemini row;
a later run that did not answer a target never erases an earlier answer.
Output: <out>/st-YYYY.jsonl.gz holding that volume's Pass A edits and Pass B rows (pending + blocked), pinned to the
base commit, plus <out>/passB-summary.json (per-volume counts) and <out>/passB-missing.txt (target ids nobody answered)."""
import json
import re
from collections import defaultdict
from pathlib import Path

import batch
import sidecar
from common import BASE_COMMIT, ROOT

YEAR = re.compile(r"sword-and-the-trowel-(\d{4})\.json$")


def year_of(row):
    m = YEAR.search(row["file"])
    return m.group(1) if m else None


def collate(run_dirs, out_dir, root=ROOT):
    out_dir = Path(out_dir); out_dir.mkdir(parents=True, exist_ok=True)
    a_rows = {}                                   # id -> Pass A edit row
    b_rows = {}                                   # candidate id -> Pass B row (pending/blocked)
    outcome = {}                                  # candidate id -> pending|blocked|null|unchanged|missing
    cand_year = {}
    runs = defaultdict(set)
    for d in map(Path, run_dirs):
        man = json.loads((d / "manifest.json").read_text(encoding="utf-8"))
        cands = sidecar.read_rows(d / "candidates.jsonl")
        detail = {}
        rows, rep = batch.import_results(d / "results.jsonl", cands, man, root, detail)
        for r in sidecar.read_rows(d / "passA-scan.jsonl"):
            a_rows[r["id"]] = r
        for c in cands:
            cand_year[c["id"]] = year_of(c)
        for r in rows:
            cid = "C" + r["id"][1:]
            b_rows[cid] = r
            outcome[cid] = r["status"]
            runs[year_of(r)].add(d.name)
        for kind in ("null", "unchanged"):
            for cid in detail[kind]:
                outcome[cid] = kind
                b_rows.pop(cid, None)
        for cid in detail["missing"]:
            outcome.setdefault(cid, "missing")
        for t in man["requests"]:
            for cid in t["targets"]:
                runs[cand_year.get(cid)].add(d.name)
    per = defaultdict(lambda: defaultdict(list))
    for r in a_rows.values():
        per[year_of(r)]["rows"].append(r)
    for cid, r in b_rows.items():
        per[year_of(r)]["rows"].append(r)
    summary = {}
    for y in sorted(k for k in per.keys() | {cand_year[c] for c in outcome} if k):
        rows = per[y]["rows"]
        sidecar.write_rows(out_dir / f"st-{y}.jsonl.gz", rows)
        cnt = defaultdict(int)
        for cid, o in outcome.items():
            if cand_year[cid] == y:
                cnt[o] += 1
        summary[y] = dict(passA_edits=sum(1 for r in rows if r["pass"] == "A"), targets=sum(cnt.values()), pending=cnt["pending"],
                          blocked=cnt["blocked"], null=cnt["null"], unchanged=cnt["unchanged"], missing=cnt["missing"],
                          runs=sorted(runs.get(y, [])))
    tot = {k: sum(v[k] for v in summary.values()) for k in ("passA_edits", "targets", "pending", "blocked", "null", "unchanged", "missing")}
    (out_dir / "passB-summary.json").write_text(json.dumps(dict(base_commit=BASE_COMMIT, total=tot, volumes=summary), indent=1) + "\n", encoding="utf-8")
    missing = sorted(cid for cid, o in outcome.items() if o == "missing")
    (out_dir / "passB-missing.txt").write_text("".join(m + "\n" for m in missing), encoding="utf-8")
    return summary, tot
