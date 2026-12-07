#!/usr/bin/env python3
"""Minimal Gemini Batch API client for Pass B. Standard library only, so the workflow installs nothing.

  check    validate a requests.jsonl against the Batch API request shape (no network, no key)
  submit   upload requests.jsonl (File API) and create ONE batch job; writes job.json immediately
  wait     poll the job until it reaches a terminal state or the deadline
  fetch    download the results file of a succeeded job

Wire format (checked against the REST reference https://ai.google.dev/api/batch-mode and by recording the
official google-genai SDK against a local server, so the paths below are what the SDK itself sends):
  POST /upload/v1beta/files                         resumable start; reply header x-goog-upload-url
  POST <x-goog-upload-url>                          "upload, finalize", offset 0, body = the JSONL bytes
  POST /v1beta/models/{model}:batchGenerateContent  {"batch": {"displayName", "inputConfig": {"fileName"}}}
  GET  /v1beta/batches/{id}                         operation: metadata.state, metadata.output.responsesFile
  GET  /v1beta/files/{id}:download?alt=media        the results JSONL

The API key is read from the environment variable GEMINI_API_KEY and sent only in the x-goog-api-key header to
https://generativelanguage.googleapis.com. It is never printed, never put in a URL, and redirects off Google
hosts are refused. Creating a batch is not idempotent, so `submit` never retries the create call.
"""
import argparse
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

BASE = "https://generativelanguage.googleapis.com"
HARD_MAX_REQUESTS = 100            # default ceiling for one submit
LARGE_MAX_REQUESTS = 600           # only with --allow-large (the workflow's explicit confirm_full_run)
MAX_UPLOAD_BYTES = 50 * 1024 * 1024
MAX_DOWNLOAD_BYTES = 200 * 1024 * 1024
TERMINAL = {"SUCCEEDED", "FAILED", "CANCELLED", "EXPIRED"}
MODEL_RE = re.compile(r"^[a-z0-9][a-z0-9.\-]{2,63}$")


class BatchError(Exception):
    pass


# ---- request-shape check (offline) -----------------------------------------------------------------
_SCHEMA_TYPES = {"STRING", "NUMBER", "INTEGER", "BOOLEAN", "ARRAY", "OBJECT"}
_ALLOWED_REQ = {"contents", "systemInstruction", "generationConfig"}
_ALLOWED_GEN = {"temperature", "responseMimeType", "responseSchema", "maxOutputTokens", "thinkingConfig"}


def _check_schema(s, path="responseSchema"):
    bad = []
    if not isinstance(s, dict) or s.get("type") not in _SCHEMA_TYPES:
        return [f"{path}: bad or missing type"]
    if s["type"] == "ARRAY":
        bad += _check_schema(s.get("items"), path + ".items")
    if s["type"] == "OBJECT":
        props = s.get("properties") or {}
        for k, v in props.items():
            bad += _check_schema(v, f"{path}.properties.{k}")
        for r in s.get("required", []):
            if r not in props:
                bad.append(f"{path}: required {r!r} not in properties")
    return bad


def ceiling(allow_large=False):
    return LARGE_MAX_REQUESTS if allow_large else HARD_MAX_REQUESTS


def check_requests(path, max_requests=HARD_MAX_REQUESTS, allow_large=False):
    """Return (count, problems) for a Batch API input file."""
    problems, keys, n = [], set(), 0
    raw = Path(path).read_bytes()
    if len(raw) > MAX_UPLOAD_BYTES:
        problems.append(f"file is {len(raw)} bytes; cap is {MAX_UPLOAD_BYTES}")
    for i, line in enumerate(raw.decode("utf-8").splitlines(), 1):
        if not line.strip():
            problems.append(f"line {i}: blank line")
            continue
        n += 1
        try:
            obj = json.loads(line)
        except ValueError as e:
            problems.append(f"line {i}: not JSON ({e})")
            continue
        if set(obj) != {"key", "request"}:
            problems.append(f"line {i}: top-level keys must be exactly key, request (got {sorted(obj)})")
            continue
        k = obj["key"]
        if not isinstance(k, str) or not re.fullmatch(r"[A-Za-z0-9_.\-]{1,64}", k):
            problems.append(f"line {i}: bad key {k!r}")
        elif k in keys:
            problems.append(f"line {i}: duplicate key {k}")
        keys.add(k)
        r = obj["request"]
        extra = set(r) - _ALLOWED_REQ
        if extra:
            problems.append(f"line {i}: unknown request fields {sorted(extra)} (REST spelling is camelCase)")
        c = r.get("contents")
        if not (isinstance(c, list) and c and all(isinstance(x, dict) and isinstance(x.get("parts"), list) and x["parts"]
                                                  and all(isinstance(p.get("text"), str) and p["text"] for p in x["parts"]) for x in c)):
            problems.append(f"line {i}: contents must be a non-empty list of {{parts:[{{text}}]}}")
        si = r.get("systemInstruction")
        if si is not None and not (isinstance(si.get("parts"), list) and si["parts"] and isinstance(si["parts"][0].get("text"), str)):
            problems.append(f"line {i}: systemInstruction must be {{parts:[{{text}}]}}")
        g = r.get("generationConfig") or {}
        if set(g) - _ALLOWED_GEN:
            problems.append(f"line {i}: unknown generationConfig fields {sorted(set(g) - _ALLOWED_GEN)}")
        if g.get("responseSchema") is not None:
            if g.get("responseMimeType") != "application/json":
                problems.append(f"line {i}: responseSchema needs responseMimeType application/json")
            problems += [f"line {i}: {p}" for p in _check_schema(g["responseSchema"])]
    if n == 0:
        problems.append("no requests")
    cap = min(max_requests, ceiling(allow_large))
    if n > cap:
        why = "" if max_requests <= ceiling(allow_large) else f" (the ceiling is {ceiling(allow_large)})"
        if n > HARD_MAX_REQUESTS and not allow_large:
            why += f"; more than {HARD_MAX_REQUESTS} requests needs confirm_full_run"
        problems.append(f"{n} requests exceeds the cap of {cap}{why}")
    return n, problems


# ---- HTTP ------------------------------------------------------------------------------------------
class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def _base():
    b = os.environ.get("GEMINI_API_BASE")
    if b:
        if not re.match(r"^http://127\.0\.0\.1:\d+$", b):
            raise BatchError("GEMINI_API_BASE may only point at http://127.0.0.1:PORT (tests)")
        return b
    return BASE


def _key():
    k = os.environ.get("GEMINI_API_KEY", "")
    if not k:
        raise BatchError("GEMINI_API_KEY is not set (add it as the repository Actions secret GEMINI_API_KEY)")
    return k


def _redact(text):
    k = os.environ.get("GEMINI_API_KEY", "")
    return text.replace(k, "***") if k else text


def _allowed(url):
    p = urllib.parse.urlparse(url)
    if p.scheme == "http" and p.hostname == "127.0.0.1" and os.environ.get("GEMINI_API_BASE"):
        return True
    return p.scheme == "https" and p.hostname == "generativelanguage.googleapis.com" and not p.username


def _call(method, url, body=None, headers=None, retries=0, limit=None):
    """One authenticated request. Returns (status, response_headers, bytes). Retries 429/5xx/network only when asked."""
    if not _allowed(url):
        raise BatchError(f"refusing to send the key to {urllib.parse.urlparse(url).hostname}")
    h = {"x-goog-api-key": _key(), **(headers or {})}
    delay = 2
    for attempt in range(retries + 1):
        req = urllib.request.Request(url, data=body, method=method, headers=h)
        try:
            with _OPENER.open(req, timeout=120) as r:
                data = r.read(limit + 1) if limit else r.read()
                if limit and len(data) > limit:
                    raise BatchError(f"response larger than {limit} bytes")
                return r.status, dict((k.lower(), v) for k, v in r.getheaders()), data
        except urllib.error.HTTPError as e:
            loc = e.headers.get("Location") if e.code in (301, 302, 303, 307, 308) and method == "GET" else None
            if loc:
                p = urllib.parse.urlparse(urllib.parse.urljoin(url, loc))
                if p.scheme == "https" and p.hostname and p.hostname.endswith((".googleapis.com", ".googleusercontent.com")) and not p.username:
                    # signed storage URL: follow it WITHOUT the API key
                    with _OPENER.open(urllib.request.Request(p.geturl(), method="GET"), timeout=120) as r:
                        data = r.read(limit + 1) if limit else r.read()
                        if limit and len(data) > limit:
                            raise BatchError(f"response larger than {limit} bytes")
                        return r.status, dict((k.lower(), v) for k, v in r.getheaders()), data
                raise BatchError(f"refusing redirect to {p.hostname}")
            if e.code in (429, 500, 502, 503, 504) and attempt < retries:
                time.sleep(delay); delay = min(delay * 2, 60); continue
            msg = _redact(e.read(500).decode("utf-8", "replace"))
            raise BatchError(f"{method} {urllib.parse.urlparse(url).path} -> HTTP {e.code}: {msg}") from None
        except urllib.error.URLError as e:
            if attempt < retries:
                time.sleep(delay); delay = min(delay * 2, 60); continue
            raise BatchError(f"{method} {urllib.parse.urlparse(url).path} failed: {_redact(str(e.reason))}") from None
    raise BatchError("unreachable")


def _json(method, path, body=None, retries=0):
    data = json.dumps(body).encode() if body is not None else None
    _, _, out = _call(method, _base() + path, data, {"content-type": "application/json"}, retries)
    return json.loads(out or b"{}")


# ---- operations ------------------------------------------------------------------------------------
def upload(path, display_name):
    raw = Path(path).read_bytes()
    meta = json.dumps({"file": {"display_name": display_name, "mime_type": "jsonl", "size_bytes": len(raw)}}).encode()
    _, hdr, _ = _call("POST", _base() + "/upload/v1beta/files", meta, {
        "content-type": "application/json", "x-goog-upload-protocol": "resumable", "x-goog-upload-command": "start",
        "x-goog-upload-header-content-length": str(len(raw)), "x-goog-upload-header-content-type": "jsonl",
        "x-goog-upload-file-name": Path(path).name}, retries=2)
    url = hdr.get("x-goog-upload-url")
    if not url:
        raise BatchError("upload start gave no x-goog-upload-url")
    _, _, out = _call("POST", url, raw, {
        "content-type": "application/json", "x-goog-upload-protocol": "resumable",
        "x-goog-upload-command": "upload, finalize", "x-goog-upload-offset": "0",
        "x-goog-upload-header-content-length": str(len(raw)), "x-goog-upload-header-content-type": "jsonl",
        "x-goog-upload-file-name": Path(path).name}, retries=2)
    name = (json.loads(out or b"{}").get("file") or {}).get("name")
    if not name or not name.startswith("files/"):
        raise BatchError("upload finished without a file name")
    return name


def create(model, file_name, display_name):
    """Create the batch job. NOT retried: a retry after an unseen success would create a second paid job."""
    if not MODEL_RE.match(model):
        raise BatchError(f"odd model name {model!r}")
    op = _json("POST", f"/v1beta/models/{model}:batchGenerateContent",
               {"batch": {"displayName": display_name, "inputConfig": {"fileName": file_name}}}, retries=0)
    name = op.get("name", "")
    if not re.fullmatch(r"batches/[A-Za-z0-9_\-]+", name):
        raise BatchError("create returned no batch name")
    return name, op


ALLOWED_STATES = frozenset({"PENDING", "RUNNING", "SUCCEEDED", "FAILED", "CANCELLED", "EXPIRED", "UNKNOWN"})


def allowlisted_state(s):
    """Return s if it is a known batch state, otherwise UNKNOWN. Never pass an unlisted string on."""
    return s if s in ALLOWED_STATES else "UNKNOWN"


def normalise_state(op):
    """Accept the operation form (metadata.state) or the bare resource form (state); BATCH_STATE_/JOB_STATE_ prefixes.

    The returned value is always one of ALLOWED_STATES, so it is safe to write to GITHUB_OUTPUT."""
    s = ((op.get("metadata") or {}).get("state")) or op.get("state") or ""
    return allowlisted_state(re.sub(r"^(BATCH_STATE_|JOB_STATE_)", "", s) or "UNKNOWN")


def responses_file(op):
    for node in (op.get("metadata") or {}, op.get("response") or {}, op):
        out = node.get("output") if isinstance(node.get("output"), dict) else node
        f = out.get("responsesFile")
        if f:
            return f
    return None


def stats(op):
    return (op.get("metadata") or {}).get("batchStats") or op.get("batchStats") or {}


def get_job(job):
    if not re.fullmatch(r"batches/[A-Za-z0-9_\-]+", job):
        raise BatchError(f"bad job name {job!r}")
    return _json("GET", f"/v1beta/{job}", retries=5)


def wait(job, deadline_s, interval_s=60, log=print):
    start, state, n = time.time(), "UNKNOWN", 0
    while True:
        op = get_job(job)
        state = normalise_state(op)
        n += 1
        log(f"[{int(time.time() - start)}s] {job}: {state} {json.dumps(stats(op)) if stats(op) else ''}".rstrip())
        if state in TERMINAL:
            return state, op
        if time.time() - start + interval_s > deadline_s:
            return state, op
        time.sleep(min(interval_s * (1 + n // 10), 300))   # gently back off to 5 min


def fetch(job, out_path):
    op = get_job(job)
    state = normalise_state(op)
    if state != "SUCCEEDED":
        raise BatchError(f"job is {state}, not SUCCEEDED")
    f = responses_file(op)
    if not f or not re.fullmatch(r"files/[A-Za-z0-9_\-]+", f):
        raise BatchError("job succeeded but has no responses file")
    _, _, data = _call("GET", f"{_base()}/v1beta/{f}:download?alt=media", retries=5, limit=MAX_DOWNLOAD_BYTES)
    Path(out_path).write_bytes(data)
    lines = [l for l in data.decode("utf-8").splitlines() if l.strip()]
    bad = 0
    for l in lines:
        try:
            json.loads(l)
        except ValueError:
            bad += 1
    return dict(file=f, lines=len(lines), unparseable=bad, stats=stats(op))


# ---- CLI -------------------------------------------------------------------------------------------
# Only these keys, and only these exact values, may be appended to GITHUB_OUTPUT.
_OUTPUT_VALUES = {
    "state": re.compile(r"^(PENDING|RUNNING|SUCCEEDED|FAILED|CANCELLED|EXPIRED|UNKNOWN)$"),
    "job": re.compile(r"^batches/[A-Za-z0-9_\-]+$"),
}


def _emit(k, v):
    """Append one allowlisted key=value line to GITHUB_OUTPUT. Rejects newlines and unknown states/names."""
    pat = _OUTPUT_VALUES.get(k)
    if pat is None or not isinstance(v, str) or not pat.fullmatch(v):
        raise BatchError(f"refusing to write {k} to GITHUB_OUTPUT")
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a", encoding="utf-8") as fh:
            fh.write(f"{k}={v}\n")


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = p.add_subparsers(dest="cmd", required=True)
    s = sp.add_parser("check"); s.add_argument("requests"); s.add_argument("--max-requests", type=int, default=HARD_MAX_REQUESTS)
    s.add_argument("--allow-large", action="store_true", help=f"allow up to {LARGE_MAX_REQUESTS} requests (explicit full-run confirmation)")
    s = sp.add_parser("submit"); s.add_argument("requests"); s.add_argument("--model", required=True)
    s.add_argument("--display-name", required=True); s.add_argument("--max-requests", type=int, required=True)
    s.add_argument("--allow-large", action="store_true", help=f"allow up to {LARGE_MAX_REQUESTS} requests (explicit full-run confirmation)")
    s.add_argument("--out", default="job.json")
    s = sp.add_parser("wait"); s.add_argument("--job", required=True); s.add_argument("--timeout-minutes", type=float, default=330)
    s.add_argument("--interval-seconds", type=float, default=60)
    s = sp.add_parser("fetch"); s.add_argument("--job", required=True); s.add_argument("--out", default="results.jsonl")
    a = p.parse_args(argv)
    try:
        if a.cmd == "check":
            n, probs = check_requests(a.requests, a.max_requests, a.allow_large)
            for x in probs[:20]:
                print("PROBLEM", x)
            print(f"{n} requests, {len(probs)} problems")
            return 1 if probs else 0
        if a.cmd == "submit":
            n, probs = check_requests(a.requests, a.max_requests, a.allow_large)
            if probs:
                raise BatchError("request file failed the shape check: " + "; ".join(probs[:3]))
            if a.max_requests > ceiling(a.allow_large):
                raise BatchError(f"--max-requests may not exceed {ceiling(a.allow_large)}")
            sha = hashlib.sha256(Path(a.requests).read_bytes()).hexdigest()
            fname = upload(a.requests, a.display_name)
            job, _ = create(a.model, fname, a.display_name)
            Path(a.out).write_text(json.dumps(dict(job=job, model=a.model, display_name=a.display_name, input_file=fname,
                                                   requests=n, requests_sha256=sha, created_epoch=int(time.time())), indent=1))
            print(f"created {job} ({n} requests, model {a.model}); file {fname}")
            _emit("job", job)
            return 0
        if a.cmd == "wait":
            state, _ = wait(a.job, a.timeout_minutes * 60, a.interval_seconds)
            _emit("state", state)
            print(f"final state: {state}")
            return 0   # the workflow decides what each state means
        if a.cmd == "fetch":
            r = fetch(a.job, a.out)
            print(json.dumps(r))
            return 0
    except BatchError as e:
        print(f"ERROR: {_redact(str(e))}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
