"""Run the REAL `run:` blocks of .github/workflows/ocr-passb-batch.yml locally, against the fake Gemini server.

Everything except the GitHub-hosted parts (actions/checkout, setup-python, upload-artifact, ${{ }} evaluation, `if:`
conditions, which this driver mirrors by hand) is exercised: the input checks, scan, export, request-shape check, cap,
submit, wait, fetch, import and the summaries. usage: python3 simulate_workflow.py   (needs PyYAML; ~1 minute)"""
import json
import os
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from fake_gemini import KEY, Fake  # noqa: E402

REPO = HERE.parents[2]
WF = yaml.safe_load((REPO / ".github/workflows/ocr-passb-batch.yml").read_text())
JOB = WF["jobs"]["run"]
STEPS = {s["name"]: s for s in JOB["steps"] if "run" in s}
PY312 = os.environ.get("PY312", str(Path.home() / ".local/share/uv/python/cpython-3.12-linux-x86_64-gnu/bin/python3.12"))


def run_workflow(fake, **inp):
    inputs = dict(volumes="1865", confirm_full_run="false", only_ids="", model="gemini-2.5-flash-lite", scenario="core", dry_run="true", max_requests="30",
                  windows_per_request="40", batch_job="", poll_minutes="5", have_key=True)
    inputs.update(inp)
    tmp = Path(tempfile.mkdtemp())
    (tmp / "bin").mkdir()
    py = PY312 if Path(PY312).exists() else sys.executable
    (tmp / "bin/python3").symlink_to(py)
    out_dir = tmp / "passb-out"
    summary, gh_out, gh_env = tmp / "summary.md", tmp / "gh_output", tmp / "gh_env"
    summary.touch(); gh_out.touch(); gh_env.touch()
    base = dict(os.environ, PATH=f"{tmp / 'bin'}:{os.environ['PATH']}", GITHUB_STEP_SUMMARY=str(summary), GITHUB_OUTPUT=str(gh_out), GITHUB_ENV=str(gh_env),
                GITHUB_RUN_ID="4242", OUT=str(out_dir), GEMINI_API_BASE=f"http://127.0.0.1:{fake.port}", PYTHONDONTWRITEBYTECODE="1")
    for k in ("GEMINI_API_KEY",):
        base.pop(k, None)
    base.update(VOLUMES=inputs["volumes"], CONFIRM_FULL_RUN=inputs["confirm_full_run"], ONLY_IDS=inputs["only_ids"], MODEL=inputs["model"], SCENARIO=inputs["scenario"], DRY_RUN=inputs["dry_run"],
                MAX_REQUESTS=inputs["max_requests"], PER_REQUEST=inputs["windows_per_request"], BATCH_JOB=inputs["batch_job"],
                POLL_MINUTES=inputs["poll_minutes"])
    outputs = {}

    def step(name, extra=None):
        s = STEPS[name]
        env = dict(base, **(extra or {}))
        for k, v in (s.get("env") or {}).items():
            if "secrets.GEMINI_API_KEY" in str(v) and k == "GEMINI_API_KEY":
                env[k] = KEY if inputs["have_key"] else ""
            elif k == "HAVE_KEY":
                env[k] = "yes" if inputs["have_key"] else "no"
            elif k == "JOB":
                env[k] = outputs.get("submit.job") or outputs.get("wait.job") or inputs["batch_job"]
            elif k == "STATE":
                env[k] = outputs.get("wait.state", "")
        p = subprocess.run(["bash", "-e", "-o", "pipefail", "-c", s["run"]], cwd=REPO, env=env, capture_output=True, text=True)
        for line in gh_out.read_text().splitlines():
            k, _, v = line.partition("=")
            outputs[f"{name_ids.get(name, name)}.{k}"] = v
        for line in gh_env.read_text().splitlines():      # what the runner does with $GITHUB_ENV between steps
            k, _, v = line.partition("=")
            base[k] = v
        return p

    name_ids = {n: s.get("id") for n, s in STEPS.items() if s.get("id")}
    log = []
    live = inputs["dry_run"] == "false"
    seq = ["Check inputs", "Scan volume and export Pass B requests (offline, no key)", "Check request shape and the request cap (offline)"]
    for n in seq:
        p = step(n); log.append((n, p.returncode, p.stdout[-600:] + p.stderr[-600:]))
        if p.returncode:
            return dict(ok=False, failed=n, log=log, outputs=outputs, summary=summary.read_text(), out=out_dir)
    if live and inputs["batch_job"] == "":
        n = "Submit the batch job (the only step that creates anything at Google)"
        p = step(n); log.append((n, p.returncode, p.stdout[-400:] + p.stderr[-400:]))
        if p.returncode:
            return dict(ok=False, failed=n, log=log, outputs=outputs, summary=summary.read_text(), out=out_dir)
    if live:
        n = "Wait for the job"
        p = step(n); log.append((n, p.returncode, p.stdout[-400:] + p.stderr[-400:]))
        if p.returncode:
            return dict(ok=False, failed=n, log=log, outputs=outputs, summary=summary.read_text(), out=out_dir)
        if outputs.get("wait.state") != "SUCCEEDED":
            n = "Job did not finish cleanly"
            p = step(n); log.append((n, p.returncode, p.stdout[-300:] + p.stderr[-300:]))
            return dict(ok=p.returncode == 0, failed=None if p.returncode == 0 else n, log=log, outputs=outputs, summary=summary.read_text(), out=out_dir)
        for n in ("Download the results", "Import results into pending/blocked sidecar rows (offline, no key)"):
            p = step(n); log.append((n, p.returncode, p.stdout[-400:] + p.stderr[-400:]))
            if p.returncode:
                return dict(ok=False, failed=n, log=log, outputs=outputs, summary=summary.read_text(), out=out_dir)
    return dict(ok=True, failed=None, log=log, outputs=outputs, summary=summary.read_text(), out=out_dir)


def main():
    results = {}
    with Fake(polls_before_done=2) as fake:
        # 1. dry run (default): export + checks + estimate, no key, nothing sent
        r = run_workflow(fake, have_key=False)
        assert r["ok"], r["log"]
        assert not fake.requests, "dry run touched the network"
        assert "estimated cost" in r["summary"] and (r["out"] / "requests.jsonl").exists() and not (r["out"] / "job.json").exists()
        results["dry_run"] = "ok: %s" % r["summary"].splitlines()[1]
        first_ids = [t for q in json.loads((r["out"] / "manifest.json").read_text())["requests"] for t in q["targets"]]
        # 2. bad inputs are refused before anything runs
        for bad in (dict(volumes="1865; rm -rf /"), dict(volumes="1865,1865"), dict(volumes="1999"), dict(volumes="1865,"), dict(model="gemini x"), dict(max_requests="0"), dict(max_requests="500"), dict(max_requests="601", confirm_full_run="true"), dict(volumes="all", max_requests="600"), dict(only_ids="../etc/passwd"), dict(only_ids="edits/st/nope.txt"), dict(only_ids="edits/st/x.txt; id"), dict(batch_job="batches/../x"),
                    dict(scenario="all")):
            r = run_workflow(fake, **bad)
            assert not r["ok"] and r["failed"] == "Check inputs", (bad, r["log"])
        results["bad_inputs"] = "refused (14 cases)"
        # 2b. two volumes in one run, still under the plain cap
        r = run_workflow(fake, volumes="1865,1866", max_requests="100", have_key=False)
        assert r["ok"], r["log"]
        m = json.loads((r["out"] / "manifest.json").read_text())
        assert {t.split("-")[1] for q in m["requests"] for t in q["targets"]} == {"st1865", "st1866"}
        results["two_volumes"] = "ok: %d requests" % len(m["requests"])
        # 2c. re-run of chosen ids only: 3 ids out of the volume's targets
        idsf = REPO / "edits/st/_sim-ids.txt"
        idsf.parent.mkdir(exist_ok=True)
        try:
            idsf.write_text("".join(i + "\n" for i in first_ids[:3]) + "C-st1999-a1-1\n")
            r = run_workflow(fake, have_key=False, only_ids="edits/st/_sim-ids.txt")
            assert r["ok"], r["log"]
            m = json.loads((r["out"] / "manifest.json").read_text())
            assert m["targets"] == 3, m["targets"]
            results["only_ids"] = "ok: 3 targets, 1 foreign id ignored"
        finally:
            idsf.unlink(missing_ok=True)
            try:
                idsf.parent.rmdir()
            except OSError:
                pass
        # 2d. symlink and oversize ids files are refused before anything is exported
        idsf = REPO / "edits/st/_sim-link.txt"; idsf.parent.mkdir(exist_ok=True)
        big = REPO / "edits/st/_sim-big.txt"
        try:
            idsf.symlink_to(REPO / "edits/st/_sim-ids-target.txt")
            r = run_workflow(fake, have_key=False, only_ids="edits/st/_sim-link.txt")
            assert not r["ok"] and r["failed"] == "Check inputs", r["log"]
            idsf.unlink()
            with open(big, "wb") as f:
                f.truncate(6 * 1024 * 1024)
            r = run_workflow(fake, have_key=False, only_ids="edits/st/_sim-big.txt")
            assert not r["ok"] and r["failed"] == "Check inputs", r["log"]
            results["only_ids_hardening"] = "symlink and 6 MiB ids file refused in Check inputs"
        finally:
            idsf.unlink(missing_ok=True); big.unlink(missing_ok=True)
            try:
                idsf.parent.rmdir()
            except OSError:
                pass
        # 3. live run without the secret is refused
        r = run_workflow(fake, dry_run="false", have_key=False)
        assert not r["ok"] and r["failed"] == "Check inputs" and not fake.requests
        # 4. over the request cap: stops before any network call
        r = run_workflow(fake, dry_run="false", max_requests="3")
        assert not r["ok"] and "exceeds the cap" in r["log"][-1][2] and not fake.requests, r["log"][-1]
        results["cap"] = "stopped before sending (22 requests > cap 3)"
        # 5. full live flow against the fake
        r = run_workflow(fake, dry_run="false", poll_minutes="5")
        assert r["ok"], r["log"][-1]
        o = r["out"]
        files = sorted(p.name for p in o.iterdir())
        assert {"requests.jsonl", "results.jsonl", "passB-rows.jsonl", "job.json", "manifest.json", "candidates.jsonl"} <= set(files), files
        rows = [json.loads(l) for l in (o / "passB-rows.jsonl").read_text().splitlines()]
        creates = [q for q in fake.requests if q[1].endswith(":batchGenerateContent")]
        assert len(creates) == 1
        assert all(q[1].count(KEY) == 0 for q in fake.requests)
        results["live"] = f"{len(rows)} Pass B rows ({sum(1 for x in rows if x['status']=='pending')} pending, {sum(1 for x in rows if x['status']=='blocked')} blocked); artifacts {files}"
        assert all(x["pass"] == "B" and x["status"] in ("pending", "blocked") for x in rows)
        # 6. resume: collect the same job without submitting again
        n_creates = len(creates)
        r = run_workflow(fake, dry_run="false", batch_job="batches/job1")
        assert r["ok"], r["log"][-1]
        assert len([q for q in fake.requests if q[1].endswith(":batchGenerateContent")]) == n_creates, "resume created another job"
        assert (r["out"] / "passB-rows.jsonl").exists()
        results["resume"] = "collected batches/job1 without creating a second job"
    with Fake(polls_before_done=10**6) as fake:
        r = run_workflow(fake, dry_run="false", poll_minutes="1")
        # poll_minutes=1: wait step returns RUNNING at the deadline; run ends green with a warning
        assert r["ok"] and "still" in r["log"][-1][2].lower() or "re-run" in r["summary"].lower(), r["log"][-1]
        results["still_running"] = "green + instructions to re-run with batch_job"
    with Fake(polls_before_done=0, final_state="FAILED") as fake:
        r = run_workflow(fake, dry_run="false")
        assert not r["ok"] and r["failed"] == "Job did not finish cleanly", r["log"][-1]
        results["failed_job"] = "run fails with the job state"
    if os.environ.get("SIM_FULL"):
        with Fake(polls_before_done=0) as fake:
            r = run_workflow(fake, volumes="all", max_requests="600", confirm_full_run="true", have_key=False)
            assert r["ok"], r["log"]
            m = json.loads((r["out"] / "manifest.json").read_text())
            results["full_dry_run"] = "ok: %d requests, %d targets, %d bytes" % (len(m["requests"]), m["targets"], (r["out"] / "requests.jsonl").stat().st_size)
            assert not fake.requests
    print(json.dumps(results, indent=1))


if __name__ == "__main__":
    main()
