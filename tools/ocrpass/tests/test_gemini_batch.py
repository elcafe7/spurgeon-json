import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import batch  # noqa: E402
import gemini_batch as gb  # noqa: E402
from common import BASE_COMMIT, dump_volume  # noqa: E402
from fake_gemini import KEY, Fake  # noqa: E402


class Env:
    def __init__(self, fake, key=KEY):
        self.fake, self.key = fake, key

    def __enter__(self):
        self.old = {k: os.environ.get(k) for k in ("GEMINI_API_KEY", "GEMINI_API_BASE")}
        os.environ["GEMINI_API_BASE"] = f"http://127.0.0.1:{self.fake.port}"
        if self.key is None:
            os.environ.pop("GEMINI_API_KEY", None)
        else:
            os.environ["GEMINI_API_KEY"] = self.key

    def __exit__(self, *a):
        for k, v in self.old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def fixture():
    d = Path(tempfile.mkdtemp())
    t = "A" * 300 + " the righteou~ness of God " + "B" * 300
    (d / "v.json").write_text(dump_volume({"series": "s", "articles": [{"article_number": 1, "text": t}], "full_text": t}), encoding="utf-8")
    a = t.index("righteou~ness")
    cand = dict(id=f"C-t-a1-{a}", **{"pass": "A"}, status="candidate", file="v.json", record="article:1", field="text", offset=a, length=13,
                original="righteou~ness", replacement=None, category="other", rule_id="unresolved-ambiguous", rationale="x", confidence=None,
                context_before=t[a - 40:a], context_after=t[a + 13:a + 53], base_commit=BASE_COMMIT, blob="x", cls="ambiguous",
                candidates=["righteousness"])
    man = batch.export_requests([cand], d / "out", d)
    return d, cand, man


class Check(unittest.TestCase):
    def test_exported_file_passes(self):
        d, _, _ = fixture()
        n, probs = gb.check_requests(d / "out/requests.jsonl", 5)
        self.assertEqual((n, probs), (1, []))

    def test_snake_case_and_extras_flagged(self):
        d, _, _ = fixture()
        line = json.loads((d / "out/requests.jsonl").read_text())
        line["request"]["generation_config"] = line["request"].pop("generationConfig")
        p = d / "bad.jsonl"
        p.write_text(json.dumps(line) + "\n")
        self.assertTrue(any("unknown request fields" in x for x in gb.check_requests(p)[1]))

    def test_cap_and_duplicates(self):
        d, _, _ = fixture()
        l = (d / "out/requests.jsonl").read_text()
        p = d / "two.jsonl"
        p.write_text(l + l)
        probs = gb.check_requests(p, 1)[1]
        self.assertTrue(any("exceeds the cap" in x for x in probs) and any("duplicate key" in x for x in probs))

    def test_large_runs_need_the_explicit_flag(self):
        d, _, _ = fixture()
        l = json.loads((d / "out/requests.jsonl").read_text())
        p = d / "many.jsonl"
        p.write_text("".join(json.dumps(dict(l, key=f"k{i:04d}")) + "\n" for i in range(150)))
        self.assertTrue(any("needs confirm_full_run" in x for x in gb.check_requests(p, 600)[1]))
        self.assertEqual(gb.check_requests(p, 600, allow_large=True)[1], [])
        self.assertTrue(any("exceeds the cap of 100" in x for x in gb.check_requests(p, 100, allow_large=True)[1]))
        p.write_text("".join(json.dumps(dict(l, key=f"k{i:04d}")) + "\n" for i in range(601)))
        self.assertTrue(any("exceeds the cap of 600" in x for x in gb.check_requests(p, 600, allow_large=True)[1]))
        self.assertNotEqual(gb.main(["check", str(p), "--max-requests", "600"]), 0)

    def test_bad_schema_flagged(self):
        d, _, _ = fixture()
        line = json.loads((d / "out/requests.jsonl").read_text())
        line["request"]["generationConfig"]["responseSchema"]["items"]["properties"]["n"]["type"] = "string"
        p = d / "bad.jsonl"
        p.write_text(json.dumps(line) + "\n")
        self.assertTrue(gb.check_requests(p)[1])


class Flow(unittest.TestCase):
    def test_end_to_end_against_fake(self):
        d, cand, man = fixture()
        with Fake(polls_before_done=2) as f, Env(f):
            rc = gb.main(["submit", str(d / "out/requests.jsonl"), "--model", "gemini-2.5-flash-lite", "--display-name", "ocrpass-test",
                          "--max-requests", "5", "--out", str(d / "job.json")])
            self.assertEqual(rc, 0)
            job = json.loads((d / "job.json").read_text())
            self.assertEqual((job["job"], job["requests"], job["model"]), ("batches/job1", 1, "gemini-2.5-flash-lite"))
            state, _ = gb.wait(job["job"], 60, 0.01, log=lambda *_: None)
            self.assertEqual(state, "SUCCEEDED")
            info = gb.fetch(job["job"], d / "results.jsonl")
            self.assertEqual((info["lines"], info["unparseable"]), (1, 0))
            # every call carried the key header only, never in the URL
            self.assertTrue(all(KEY not in r[1] for r in f.requests))
            creates = [r for r in f.requests if r[1].endswith(":batchGenerateContent")]
            self.assertEqual(len(creates), 1)
        rows, rep = batch.import_results(d / "results.jsonl", [cand], man, d)
        self.assertEqual((rep["pending"], rep["blocked"], rep["missing"]), (1, 0, 0))
        self.assertEqual(rows[0]["replacement"], "righteousness")
        self.assertEqual((rows[0]["pass"], rows[0]["status"], rows[0]["model"]), ("B", "pending", "gemini-4-hydrogen"))

    def test_failed_job_does_not_fetch(self):
        d, _, _ = fixture()
        with Fake(polls_before_done=0, final_state="FAILED") as f, Env(f):
            gb.main(["submit", str(d / "out/requests.jsonl"), "--model", "gemini-2.5-flash-lite", "--display-name", "x", "--max-requests", "5", "--out", str(d / "job.json")])
            state, _ = gb.wait("batches/job1", 30, 0.01, log=lambda *_: None)
            self.assertEqual(state, "FAILED")
            with self.assertRaises(gb.BatchError):
                gb.fetch("batches/job1", d / "r.jsonl")

    def test_wait_returns_running_at_deadline(self):
        with Fake(polls_before_done=10**6) as f, Env(f):
            state, _ = gb.wait("batches/job1", 0.05, 0.01, log=lambda *_: None)
            self.assertIn(state, ("PENDING", "RUNNING"))

    def test_missing_key_is_a_clear_error(self):
        d, _, _ = fixture()
        with Fake() as f, Env(f, key=None):
            self.assertEqual(gb.main(["submit", str(d / "out/requests.jsonl"), "--model", "m-x-y", "--display-name", "x", "--max-requests", "5", "--out", str(d / "j.json")]), 2)
            self.assertFalse(f.requests)

    def test_over_cap_never_touches_the_network(self):
        d, _, _ = fixture()
        l = (d / "out/requests.jsonl").read_text().strip()
        (d / "many.jsonl").write_text("\n".join(l.replace("ocrB-00000", f"ocrB-{i:05d}") for i in range(4)) + "\n")
        with Fake() as f, Env(f):
            rc = gb.main(["submit", str(d / "many.jsonl"), "--model", "gemini-2.5-flash-lite", "--display-name", "x", "--max-requests", "3", "--out", str(d / "j.json")])
            self.assertEqual(rc, 2)
            self.assertFalse(f.requests)

    def test_error_text_never_contains_the_key(self):
        d, _, _ = fixture()
        with Fake(leak_key_in_error=True) as f, Env(f, key="wrong-key-SECRET-999"):
            with self.assertRaises(gb.BatchError) as cm:
                gb.get_job("batches/job1")
            self.assertNotIn("wrong-key-SECRET-999", str(cm.exception))
            self.assertIn("***", gb._redact("x wrong-key-SECRET-999 y"))

    def test_redirect_off_google_is_refused_and_key_not_forwarded(self):
        d, _, _ = fixture()
        with Fake(polls_before_done=0, redirect_download="https://evil.example/steal") as f, Env(f):
            gb.main(["submit", str(d / "out/requests.jsonl"), "--model", "gemini-2.5-flash-lite", "--display-name", "x", "--max-requests", "5", "--out", str(d / "j.json")])
            with self.assertRaises(gb.BatchError) as cm:
                gb.fetch("batches/job1", d / "r.jsonl")
            self.assertIn("refusing redirect", str(cm.exception))

    def test_base_override_only_for_localhost(self):
        old = os.environ.get("GEMINI_API_BASE")
        os.environ["GEMINI_API_BASE"] = "https://evil.example"
        try:
            with self.assertRaises(gb.BatchError):
                gb._base()
        finally:
            if old is None:
                os.environ.pop("GEMINI_API_BASE")
            else:
                os.environ["GEMINI_API_BASE"] = old

    def test_state_forms(self):
        self.assertEqual(gb.normalise_state({"metadata": {"state": "BATCH_STATE_RUNNING"}}), "RUNNING")
        self.assertEqual(gb.normalise_state({"state": "JOB_STATE_SUCCEEDED"}), "SUCCEEDED")
        self.assertEqual(gb.responses_file({"metadata": {"output": {"responsesFile": "files/a"}}}), "files/a")
        self.assertEqual(gb.responses_file({"response": {"responsesFile": "files/b"}}), "files/b")

    def test_unknown_or_injected_state_becomes_unknown(self):
        self.assertEqual(gb.allowlisted_state("SUCCEEDED"), "SUCCEEDED")
        self.assertEqual(gb.allowlisted_state("succeeded"), "UNKNOWN")
        self.assertEqual(gb.normalise_state({"state": "JOB_STATE_HACKED"}), "UNKNOWN")
        self.assertEqual(gb.normalise_state({"metadata": {"state": "BATCH_STATE_SUCCEEDED\nfoo=bar"}}), "UNKNOWN")
        self.assertEqual(gb.normalise_state({"state": ""}), "UNKNOWN")

    def test_emit_allowlists_state_and_job(self):
        d = Path(tempfile.mkdtemp())
        out = d / "gh_output"
        out.touch()
        os.environ["GITHUB_OUTPUT"] = str(out)
        try:
            gb._emit("state", "SUCCEEDED")
            gb._emit("job", "batches/job1")
            self.assertEqual(out.read_text().splitlines(), ["state=SUCCEEDED", "job=batches/job1"])
            out.write_text("")
            for bad in (("state", "SUCCEEDED\nfoo=bar"), ("state", "HACKED"), ("job", "batches/job1\nfoo=bar"),
                        ("job", "files/out1"), ("other", "SUCCEEDED"), ("state", "PENDING ")):
                with self.assertRaises(gb.BatchError):
                    gb._emit(*bad)
            self.assertEqual(out.read_text(), "")
        finally:
            os.environ.pop("GITHUB_OUTPUT", None)


if __name__ == "__main__":
    unittest.main()
