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


# Caps on what one sidecar may expand to (a per-volume file is a few MB uncompressed; the whole magazine is ~30 MB).
GZ_MAX_BYTES = 128 * 1024 * 1024
GZ_CHUNK = 1024 * 1024


def _read_text(p):
    if p.suffix == ".gz":
        parts, total = [], 0
        with gzip.open(p, "rb") as f:
            while True:
                chunk = f.read(GZ_CHUNK)          # read in chunks so a gzip bomb is stopped at the cap, not after it
                if not chunk:
                    break
                total += len(chunk)
                if total > GZ_MAX_BYTES:
                    raise ValueError(f"{p}: decompressed size is over the {GZ_MAX_BYTES}-byte cap")
                parts.append(chunk)
        return b"".join(parts).decode("utf-8")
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
