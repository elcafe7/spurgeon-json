"""Shared helpers: repo layout, volume IO (byte-exact), record addressing."""
import hashlib
import json
import re
import subprocess
from pathlib import Path

BASE_COMMIT = "7786ab15420d08213a8088dc435410c78de89bcf"
ROOT = Path(__file__).resolve().parents[2]

ST_DIR = "sword-and-the-trowel"
PULPIT_DIRS = ("new-park-street-pulpit", "metropolitan-tabernacle-pulpit")


def st_files(root=ROOT):
    return sorted((root / ST_DIR).glob("sword-and-the-trowel-*.json"))


def pulpit_files(root=ROOT):
    out = []
    for d in PULPIT_DIRS:
        out += sorted((root / d).glob("*.json"))
    return out


def rel(path, root=ROOT):
    return str(Path(path).resolve().relative_to(Path(root).resolve()))


def series_of(relpath):
    return "st" if relpath.startswith(ST_DIR + "/") else "pulpit"


def short_name(relpath):
    """st1865, np01, mt07 ... used inside edit ids."""
    name = Path(relpath).stem
    if name.startswith("sword-and-the-trowel-"):
        return "st" + name.rsplit("-", 1)[1]
    pre = "np" if name.startswith("new-park") else "mt"
    return pre + name.rsplit("-", 1)[1]


def read_volume(path):
    """Return (data, raw_text). Volumes must round-trip byte-exact at indent=1."""
    raw = Path(path).read_text(encoding="utf-8")
    data = json.loads(raw)
    if dump_volume(data) != raw:
        raise RuntimeError(f"{path}: not byte-exact at indent=1; refusing to touch it")
    return data, raw


def dump_volume(data):
    return json.dumps(data, ensure_ascii=False, indent=1)


def records(vol):
    """Yield (record_key, record) for every sermon/article. Keys are unique per file."""
    seen = set()
    if "articles" in vol:
        for a in vol["articles"]:
            k = f"article:{a['article_number']}"
            assert k not in seen, k
            seen.add(k)
            yield k, a
    else:
        for s in vol["sermons"]:
            k = f"sermon:{s['number_in_volume']}"
            assert k not in seen, k
            seen.add(k)
            yield k, s


def rec_short(key):
    kind, n = key.split(":")
    return ("a" if kind == "article" else "s") + n


def edit_id(pass_letter, relpath, rec_key, offset):
    return f"{pass_letter}-{short_name(relpath)}-{rec_short(rec_key)}-{offset}"


def git_blob(path, root=ROOT):
    """git blob id of the working-tree file."""
    out = subprocess.run(["git", "hash-object", str(path)], cwd=root,
                         capture_output=True, text=True, check=True)
    return out.stdout.strip()


def git_blob_at(commit, relpath, root=ROOT):
    out = subprocess.run(["git", "rev-parse", f"{commit}:{relpath}"], cwd=root,
                         capture_output=True, text=True)
    return out.stdout.strip() if out.returncode == 0 else None


def sha256_text(s):
    return hashlib.sha256(s.encode("utf-8")).hexdigest()
