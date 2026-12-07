"""Apply accepted sidecar rows to the volumes. The only code that writes volume files.

All-or-nothing per run: every accepted row is re-validated against the file as it is on disk; if anything
fails, nothing is written. Writes are byte-exact (json.dumps(ensure_ascii=False, indent=1)), so `git diff`
shows only the changed words. Beyond `text`, two things are kept consistent:
  * `page_breaks` offsets (pulpit sermons) are shifted with the splice; a break that falls inside a joined
    hyphen split stays on the first character of the right-hand fragment;
  * the trailing `full_text` copy of the volume is spliced at the same spot, found by its verbatim
    context (unique match only; unmatched rows are reported, never guessed).
"""
from collections import defaultdict

from common import ROOT, dump_volume, git_blob, read_volume, records
import validate


class ApplyError(Exception):
    pass


def _left_len(row):
    """For hyphen joins: characters of the left fragment (a page break inside the span lands after them)."""
    o = row["original"]
    if "-" not in o:
        return None
    if row["category"] == "hyphenation":
        return o.index("-")            # replacement = left + right
    if row["category"] == "spacing":
        return o.index("-") + 1        # replacement = left + "-" + right
    return None


def _map_offset(off, spans):
    """Shift one offset through non-overlapping spans [(a, b, repl_len, left_len)] (original coordinates)."""
    shift = 0
    for a, b, rl, ll in spans:
        if off <= a:
            break
        if off >= b:
            shift += rl - (b - a)
            continue
        # strictly inside the replaced span
        inner = a + shift + (ll if ll is not None else min(rl, off - a))
        return inner
    return off + shift


def plan(rows, root=ROOT):
    """Validate and compute the new volumes in memory. Returns (new_volumes, report)."""
    rows = [r for r in rows if r["status"] == "accepted"]
    problems = validate.validate_rows(rows, root, pinned=True)
    if problems:
        raise ApplyError("validation failed: " + "; ".join(f"{k}: {v[0]}" for k, v in list(problems.items())[:5]))
    by_file = defaultdict(list)
    for r in rows:
        by_file[r["file"]].append(r)
    new_vols, rep = {}, dict(applied=0, files={}, full_text_unsynced=[], page_breaks_moved=0)
    for f, frows in by_file.items():
        data, _ = read_volume(root / f)
        recs = dict(records(data))
        full = data.get("full_text")
        by_rec = defaultdict(list)
        for r in frows:
            by_rec[r["record"]].append(r)
        ft_edits = []
        for key, rr in by_rec.items():
            rec = recs[key]
            old = rec["text"]
            rr.sort(key=lambda x: x["offset"])
            new, spans, last = [], [], 0
            for r in rr:
                a, b = r["offset"], r["offset"] + r["length"]
                assert old[a:b] == r["original"]
                new.append(old[last:a]); new.append(r["replacement"])
                spans.append((a, b, len(r["replacement"]), _left_len(r)))
                last = b
                ft_edits.append(r)
            new.append(old[last:])
            rec["text"] = "".join(new)
            for pb in rec.get("page_breaks") or []:
                n = _map_offset(pb["offset"], spans)
                if n != pb["offset"]:
                    rep["page_breaks_moved"] += 1
                pb["offset"] = n
            pbs = [p["offset"] for p in rec.get("page_breaks") or []]
            if pbs != sorted(pbs) or (pbs and (pbs[0] < 0 or pbs[-1] > len(rec["text"]))):
                raise ApplyError(f"{f} {key}: page_breaks broken by the splice")
        if isinstance(full, str):
            hits = []
            for r in ft_edits:
                pos = None
                for ctx in (40, 25, 12):
                    needle = r["context_before"][-ctx:] + r["original"] + r["context_after"][:ctx]
                    if full.count(needle) == 1:
                        pos = full.index(needle) + len(r["context_before"][-ctx:])
                        break
                if pos is None:
                    rep["full_text_unsynced"].append(r["id"])
                else:
                    hits.append((pos, r))
            hits.sort(key=lambda x: x[0], reverse=True)
            for pos, r in hits:
                full = full[:pos] + r["replacement"] + full[pos + len(r["original"]):]
            data["full_text"] = full
        new_vols[f] = data
        rep["files"][f] = len(frows)
        rep["applied"] += len(frows)
    return new_vols, rep


def apply(rows, root=ROOT, dry_run=False):
    new_vols, rep = plan(rows, root)
    if dry_run:
        return rep
    for f, data in new_vols.items():
        (root / f).write_text(dump_volume(data), encoding="utf-8")
    stale = 0
    for r in rows:
        if r["file"] not in new_vols:
            continue
        if r["status"] == "accepted":
            r["status"] = "applied"
            r["blob_after"] = git_blob(root / r["file"], root)
        elif r["status"] in ("pending", "candidate"):
            # offsets in this file are no longer valid for the not-yet-applied rows
            r["status"] = "blocked" if r["status"] == "pending" else r["status"]
            r["decision_note"] = "stale: the file changed after this row was produced; re-run `scan` to regenerate"
            stale += 1
    rep["stale_rows"] = stale
    return rep
