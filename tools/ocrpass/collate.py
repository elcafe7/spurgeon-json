"""Collate Pass B workflow artifacts into one sidecar per Sword and the Trowel volume.

Input: one or more downloaded workflow artifact folders (manifest.json, results.jsonl, candidates.jsonl and
passA-scan.jsonl). Later folders override earlier ones for the same target, so a re-run replaces the old Gemini row;
a later run that did not answer a target never erases an earlier answer.
Output: <out>/st-YYYY.jsonl.gz holding that volume's Pass A edits and Pass B rows (pending + blocked), pinned to the
base commit, plus <out>/passB-summary.json (per-volume counts) and <out>/passB-missing.txt (target ids nobody answered)."""
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

import batch
import sidecar
from common import BASE_COMMIT, ROOT

YEAR = re.compile(r"sword-and-the-trowel-(\d{4})\.json$")


def year_of(row):
    m = YEAR.search(row["file"])
    return m.group(1) if m else None


PRIOR_FILE_MAX_BYTES = 5 * 1024 * 1024     # passB-summary.json is ~6 KB and passB-missing.txt a few KB


def _read_capped(path, cap=None):
    """Read a small text file. Refuses symlinks and files over the cap (checked before reading and while reading)."""
    cap = PRIOR_FILE_MAX_BYTES if cap is None else cap
    path = Path(path)
    if path.is_symlink():
        raise ValueError(f"{path} is a symlink")
    if not path.is_file():
        raise ValueError(f"{path} is not a regular file")
    if path.stat().st_size > cap:
        raise ValueError(f"{path} is {path.stat().st_size} bytes; the cap is {cap}")
    with open(path, "rb") as f:
        data = f.read(cap + 1)
    if len(data) > cap:
        raise ValueError(f"{path} is over the {cap}-byte cap")
    return data.decode("utf-8")


def collate(run_dirs, out_dir, root=ROOT, prior_dir=None):
    out_dir = Path(out_dir); out_dir.mkdir(parents=True, exist_ok=True)
    a_rows = {}                                   # id -> Pass A edit row
    b_rows = {}                                   # candidate id -> Pass B row (pending/blocked)
    outcome = {}                                  # candidate id -> pending|blocked|null|unchanged|missing
    cand_year = {}
    summary_prior_extra = {}
    runs = defaultdict(set)
    if prior_dir is not None:
        # start from the sidecars already in the repository (written by an earlier collate) instead of old artifacts,
        # then let the new run(s) override the targets they answered
        prior_dir = Path(prior_dir)
        if prior_dir.is_symlink():
            raise ValueError(f"--prior folder {prior_dir} is a symlink")
        old = json.loads(_read_capped(prior_dir / "passB-summary.json"))
        for sc in sorted(prior_dir.glob("st-*.jsonl.gz")):
            if sc.is_symlink():
                print(f"skipping symlink {sc}", file=sys.stderr)
                continue
            for r in sidecar.read_rows(sc):
                y = year_of(r)
                if r["pass"] == "A":
                    a_rows[r["id"]] = r
                else:
                    cid = "C" + r["id"][1:]
                    b_rows[cid] = r
                    outcome[cid] = r["status"]
                    cand_year[cid] = y
        for line in _read_capped(prior_dir / "passB-missing.txt").splitlines():
            cid = line.strip()
            if cid:
                outcome.setdefault(cid, "missing")
                cand_year.setdefault(cid, cid.split("-")[1][-4:])
        for y, v in old["volumes"].items():
            runs[y].update(v.get("runs", []))
        for y, v in old["volumes"].items():          # targets that were answered null or unchanged leave no row: keep their counts
            summary_prior_extra[y] = (v["null"], v["unchanged"])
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
        if not isinstance(y, str) or not re.fullmatch(r"\d{4}", y):
            raise ValueError(f"refusing to write a sidecar for a volume name that is not four digits: {y!r}")
        sidecar.write_rows(out_dir / f"st-{y}.jsonl.gz", rows)
        cnt = defaultdict(int)
        for cid, o in outcome.items():
            if cand_year[cid] == y:
                cnt[o] += 1
        summary[y] = dict(passA_edits=sum(1 for r in rows if r["pass"] == "A"), targets=sum(cnt.values()), pending=cnt["pending"],
                          blocked=cnt["blocked"], null=cnt["null"], unchanged=cnt["unchanged"], missing=cnt["missing"],
                          runs=sorted(runs.get(y, [])))
        if y in summary_prior_extra:
            # prior sidecars do not store the null / unchanged targets; add the counts they were known to have
            for k, extra in zip(("null", "unchanged"), summary_prior_extra[y]):
                summary[y][k] += extra
            summary[y]["targets"] += sum(summary_prior_extra[y])
    tot = {k: sum(v[k] for v in summary.values()) for k in ("passA_edits", "targets", "pending", "blocked", "null", "unchanged", "missing")}
    (out_dir / "passB-summary.json").write_text(json.dumps(dict(base_commit=BASE_COMMIT, total=tot, volumes=summary), indent=1) + "\n", encoding="utf-8")
    missing = sorted(cid for cid, o in outcome.items() if o == "missing")
    (out_dir / "passB-missing.txt").write_text("".join(m + "\n" for m in missing), encoding="utf-8")
    return summary, tot
