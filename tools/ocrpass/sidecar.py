"""JSONL sidecar IO. One row per proposed edit; the volumes are never edited by anything but `apply`."""
import gzip
import json
from pathlib import Path

ORDER = ["id", "pass", "status", "file", "record", "field", "offset", "length", "original", "replacement",
         "category", "rule_id", "rationale", "confidence", "context_before", "context_after",
         "base_commit", "blob", "model", "prompt_version", "decision_note"]


def read_rows(path):
    p = Path(path)
    if not p.exists():
        return []
    return [json.loads(l) for l in _read_text(p).splitlines() if l.strip()]


def _read_text(p):
    if p.suffix == ".gz":
        with gzip.open(p, "rt", encoding="utf-8") as f:
            return f.read()
    return p.read_text(encoding="utf-8")


def _ordered(row):
    out = {k: row[k] for k in ORDER if k in row}
    for k in row:
        if k not in out:
            out[k] = row[k]
    return out


def write_rows(path, rows):
    rows = sorted(rows, key=lambda r: (r.get("file", ""), r.get("record", ""), r.get("offset", 0), r.get("id", "")))
    text = "".join(json.dumps(_ordered(r), ensure_ascii=False) + "\n" for r in rows)
    p = Path(path)
    if p.suffix == ".gz":      # deterministic bytes (no timestamp, no file name) so a re-run gives a clean git diff
        p.write_bytes(gzip.compress(text.encode("utf-8"), 9, mtime=0))
    else:
        p.write_text(text, encoding="utf-8")
