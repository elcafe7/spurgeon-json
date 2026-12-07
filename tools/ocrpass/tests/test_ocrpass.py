import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import apply as apply_mod  # noqa: E402
import batch  # noqa: E402
import render  # noqa: E402
import ocrpass  # noqa: E402
import sidecar  # noqa: E402
import collate  # noqa: E402
import validate  # noqa: E402
from common import BASE_COMMIT, dump_volume  # noqa: E402


def row(**kw):
    base = dict(id="A-t-a1-0", **{"pass": "A"}, status="pending", file="v.json", record="article:1", field="text",
                offset=0, length=3, original="te~t", replacement="test", category="misread_letter", rule_id="dict-unique",
                rationale="r", confidence=0.97, context_before="", context_after="", base_commit=BASE_COMMIT, blob="x")
    base.update(kw)
    base["length"] = len(base["original"])
    return base


class Validator(unittest.TestCase):
    def test_underscore_and_dot_between_words(self):
        ok = lambda **kw: validate.check_row(row(**kw))
        self.assertEqual(ok(original="_a~tonished", replacement="astonished", category="misread_letter",
                            context_before="was ", context_after=" at"), [])
        self.assertEqual(ok(original="engaged•in", replacement="engaged in", category="spacing"), [])
        self.assertEqual(ok(original="engaged·in", replacement="engaged in", category="spacing"), [])
        self.assertTrue(ok(original="engaged•in", replacement="engagedin", category="spacing"))
        self.assertTrue(ok(original="engaged•in", replacement="engaged on", category="spacing"))
        self.assertTrue(ok(original="str_ength", replacement="stre_ngth", category="misread_letter"))
        self.assertTrue(ok(original="tbe", replacement="the_", category="misread_letter"))

    def ok(self, **kw):
        return validate.check_row(row(**kw))

    def test_good_edit(self):
        self.assertEqual(self.ok(original="te~t", replacement="test"), [])

    def test_alignment_blames_the_damaged_glyph(self):
        self.assertEqual(validate.changed_regions("fii·st", "first"), [("i·", "r")])
        self.assertEqual(validate.changed_regions("righteousne~s", "righteousness"), [("~", "s")])

    def test_real_letter_may_not_change(self):
        self.assertTrue(self.ok(original="tent", replacement="test"))

    def test_modernisation_denied(self):
        self.assertTrue(any("moderni" in p for p in self.ok(original="sh~w", replacement="show")) or
                        any("moderni" in p for p in validate.check_row(row(original="shew", replacement="show"))))

    def test_replacement_may_not_contain_damage(self):
        self.assertTrue(self.ok(original="te~t", replacement="te~s"))

    def test_interleave_never_accepted(self):
        self.assertTrue(validate.check_row(row(category="column_interleave", status="accepted", original="a- b", replacement="ab")))

    def test_distance_cap(self):
        self.assertTrue(self.ok(original="a~~~~~b", replacement="abcdefgh"))

    def test_hyphen_join_shape(self):
        good = row(category="hyphenation", rule_id="hyphen-join", original="Bi-\n\nble", replacement="Bible")
        self.assertEqual(validate.check_row(good), [])
        bad = row(category="hyphenation", rule_id="hyphen-join", original="Bi-\n\nble", replacement="Bibel")
        self.assertTrue(validate.check_row(bad))

    def test_span_and_context_checked_against_text(self):
        r = row(offset=2, original="te~t", replacement="test", context_before="x ", context_after=" y")
        self.assertEqual(validate.check_row(r, "x te~t y"), [])
        self.assertTrue(validate.check_row(r, "x te~u y"))
        self.assertTrue(validate.check_row(r, "z te~t y"))

    def test_overlap_detected(self):
        rows = [row(id="a", offset=0, original="te~t", replacement="test"), row(id="b", offset=2, original="~t", replacement="st")]
        probs = validate.validate_rows(rows, texts={("v.json", "article:1"): "te~t"})
        self.assertTrue(any("overlaps" in p for v in probs.values() for p in v))


class Apply(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())
        t1 = "Hello te~t wor-\n\nld and so on."
        self.t1 = t1
        vol = {"series": "s", "sermons": [{"number_in_volume": "1", "title": "T", "text": t1,
                                           "page_breaks": [{"page": 2, "offset": t1.index("ld and")}, {"page": 3, "offset": len(t1) - 3}]}],
               "full_text": "X" + t1 + "Y"}
        (self.d / "v.json").write_text(dump_volume(vol), encoding="utf-8")
        blob = subprocess.check_output(["git", "hash-object", str(self.d / "v.json")], text=True).strip()
        a = t1.index("te~t")
        b = t1.index("wor-")
        self.rows = [
            row(id="A-1", file="v.json", record="sermon:1", offset=a, original="te~t", replacement="test", context_before=t1[a - 6:a], context_after=t1[a + 4:a + 10], blob=blob, status="accepted"),
            row(id="A-2", file="v.json", record="sermon:1", offset=b, original="wor-\n\nld", replacement="world", category="hyphenation", rule_id="hyphen-join",
                context_before=t1[b - 6:b], context_after=t1[b + 8:b + 14], blob=blob, status="accepted")]

    def test_roundtrip(self):
        rep = apply_mod.apply(self.rows, self.d)
        new = json.loads((self.d / "v.json").read_text())
        s = new["sermons"][0]
        self.assertEqual(s["text"], "Hello test world and so on.")
        self.assertEqual(new["full_text"], "X" + s["text"] + "Y")
        self.assertEqual(s["page_breaks"][0]["offset"], s["text"].index("ld and"))   # break stays at the right-hand fragment
        self.assertEqual(s["page_breaks"][1]["offset"], len(s["text"]) - 3)
        self.assertEqual(rep["applied"], 2)
        self.assertTrue(all(r["status"] == "applied" for r in self.rows))
        self.assertEqual((self.d / "v.json").read_text(), dump_volume(new))            # byte-exact writer

    def test_only_accepted_rows_apply(self):
        self.rows[0]["status"] = "rejected"
        apply_mod.apply(self.rows, self.d)
        self.assertIn("te~t", json.loads((self.d / "v.json").read_text())["sermons"][0]["text"])

    def test_all_or_nothing(self):
        self.rows[1]["original"] = "wor-\n\nlx"
        before = (self.d / "v.json").read_text()
        with self.assertRaises(apply_mod.ApplyError):
            apply_mod.apply(self.rows, self.d)
        self.assertEqual((self.d / "v.json").read_text(), before)

    def test_refuses_when_file_changed_since_pin(self):
        p = self.d / "v.json"
        p.write_text(p.read_text().replace("Hello", "Jello"))
        with self.assertRaises(apply_mod.ApplyError):
            apply_mod.apply(self.rows, self.d)

    def test_dry_run_writes_nothing(self):
        before = (self.d / "v.json").read_text()
        apply_mod.apply(self.rows, self.d, dry_run=True)
        self.assertEqual((self.d / "v.json").read_text(), before)
        self.assertTrue(all(r["status"] == "accepted" for r in self.rows))


class Batch(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())
        t = "A" * 300 + " the righteou~ness of God " + "B" * 300
        vol = {"series": "s", "articles": [{"article_number": 1, "text": t}], "full_text": t}
        (self.d / "v.json").write_text(dump_volume(vol), encoding="utf-8")
        a = t.index("righteou~ness")
        self.cand = dict(id="C-t-a1-%d" % a, **{"pass": "A"}, status="candidate", file="v.json", record="article:1", field="text",
                         offset=a, length=13, original="righteou~ness", replacement=None, category="other", rule_id="unresolved-ambiguous",
                         rationale="x", confidence=None, context_before=t[a - 40:a], context_after=t[a + 13:a + 53],
                         base_commit=BASE_COMMIT, blob="x", cls="ambiguous", candidates=["righteousness"])

    def _results(self, answer):
        man = batch.export_requests([self.cand], self.d / "out", self.d)
        key = man["requests"][0]["key"]
        res = self.d / "results.jsonl"
        res.write_text(json.dumps({"key": key, "response": {"candidates": [{"content": {"parts": [{"text": answer if isinstance(answer, str) else json.dumps(answer)}]}}]}}) + "\n")
        return man, res

    def test_export_shape(self):
        man = batch.export_requests([self.cand], self.d / "out", self.d)
        line = json.loads((self.d / "out/requests.jsonl").read_text().splitlines()[0])
        self.assertEqual(set(line), {"key", "request"})
        text = line["request"]["contents"][0]["parts"][0]["text"]
        self.assertIn("[[#1:righteou~ness]]", text)
        self.assertNotIn(self.cand["id"], text)           # the model never sees (or has to copy) a long id
        self.assertEqual(line["request"]["generationConfig"]["responseMimeType"], "application/json")
        self.assertEqual(man["targets"], 1)
        self.assertEqual(man["requests"][0]["targets"], [self.cand["id"]])
        sysmsg = line["request"]["systemInstruction"]["parts"][0]["text"]
        for must in ("null", "NEVER modernise", "communion", "sentence"):
            self.assertIn(must, sysmsg)

    def test_numbers_are_unique_across_windows_of_a_request(self):
        t = self.d.joinpath("v.json")
        text = "A" * 300 + " the righteou~ness of God " + "B" * 700 + " and mo~e " + "C" * 300
        t.write_text(dump_volume({"series": "s", "articles": [{"article_number": 1, "text": text}], "full_text": text}), encoding="utf-8")
        cs = []
        for w in ("righteou~ness", "mo~e"):
            a = text.index(w)
            c = dict(self.cand, id="C-t-a1-%d" % a, offset=a, length=len(w), original=w, context_before=text[a - 40:a], context_after=text[a + len(w):a + len(w) + 40])
            cs.append(c)
        man = batch.export_requests(cs, self.d / "out2", self.d)
        self.assertEqual(len(man["requests"]), 1)
        ids = man["requests"][0]["targets"]
        self.assertEqual(len(ids), 2)
        body = (self.d / "out2/requests.jsonl").read_text()
        self.assertIn("[[#1:", body); self.assertIn("[[#2:", body)

    def test_import_maps_by_number_and_validates(self):
        man, res = self._results([{"n": 1, "replacement": "righteousness", "why": "ok", "confidence": 0.9}])
        rows, rep = batch.import_results(res, [self.cand], man, self.d)
        self.assertEqual((rep["pending"], rep["blocked"], rep["by_index"]), (1, 0, 1))
        self.assertEqual(rows[0]["status"], "pending")
        self.assertEqual(rows[0]["pass"], "B")
        self.assertEqual(rows[0]["category"], "misread_letter")      # derived by us, not asked of the model

    def test_import_accepts_old_id_answers_and_repairs_mangled_ids(self):
        cid = self.cand["id"]                                  # C-t-a1-300+
        off = cid.rsplit("-", 1)[1]
        for given, how in ((cid, "exact"), (f"C-t1-{off}", "remapped"), (f"C-x1999-a1-{off}", "remapped")):
            man, res = self._results([{"id": given, "replacement": "righteousness", "why": "ok", "confidence": 0.9}])
            rows, rep = batch.import_results(res, [self.cand], man, self.d)
            self.assertEqual((rep["pending"], rep[how]), (1, 1), (given, rep))

    def test_import_never_guesses_across_requests_or_for_bad_numbers(self):
        man, res = self._results([{"n": 7, "replacement": "x", "why": "", "confidence": 1}, {"id": "C-unknown", "replacement": "x"},
                                  {"n": "T1", "replacement": "x"}])
        rows, rep = batch.import_results(res, [self.cand], man, self.d)
        self.assertEqual((rows, rep["bad_index"], rep["unknown_id"], rep["missing"]), ([], 1, 2, 1))

    def test_conflicting_answers_for_one_target_are_dropped(self):
        man, res = self._results([{"n": 1, "replacement": "righteousness"}, {"n": 1, "replacement": "righteousnes"}])
        rows, rep = batch.import_results(res, [self.cand], man, self.d)
        self.assertEqual((rows, rep["conflict"], rep["missing"]), ([], 1, 1))
        man, res = self._results([{"n": 1, "replacement": "righteousness"}, {"n": 1, "replacement": "righteousness"}])
        rows, rep = batch.import_results(res, [self.cand], man, self.d)
        self.assertEqual((len(rows), rep["duplicate"]), (1, 1))

    def test_import_blocks_unsafe_answers(self):
        man, res = self._results([{"n": 1, "replacement": "wickedness and more", "why": "", "confidence": 0.9}])
        rows, rep = batch.import_results(res, [self.cand], man, self.d)
        self.assertEqual(rep["blocked"], 1)
        self.assertEqual(rows[0]["status"], "blocked")

    def test_null_answer_stays_candidate(self):
        man, res = self._results([{"n": 1, "replacement": None, "why": "", "confidence": 0}])
        rows, rep = batch.import_results(res, [self.cand], man, self.d)
        self.assertEqual((rows, rep["null"]), ([], 1))

    def test_truncated_output_keeps_complete_leading_answers(self):
        txt = '[{"n": 1, "replacement": "the"}, {"n": 2, "replacement": null}, {"n": 3, "replacement": "wh'
        ans, cut = batch.parse_answers(txt)
        self.assertEqual((cut, [a["n"] for a in ans]), (True, [1, 2]))
        self.assertEqual(batch.parse_answers('[{"n": 1, "replacement": "The", "why": "The word fits. The wor')[0], None)
        self.assertEqual(batch.parse_answers('[{"n": 1, "replacement": "a"}]'), ([{"n": 1, "replacement": "a"}], False))
        man, res = self._results(txt.replace('"n": 3, "replacement": "wh', '"n": 1, "replacement": "righteousness'))
        rows, rep = batch.import_results(res, [self.cand], man, self.d)

    def test_request_is_bounded(self):
        man = batch.export_requests([self.cand], self.d / "out3", self.d)
        g = json.loads((self.d / "out3/requests.jsonl").read_text())["request"]["generationConfig"]
        self.assertEqual(g["maxOutputTokens"], batch.MAX_OUTPUT_TOKENS)
        self.assertEqual(set(g["responseSchema"]["items"]["properties"]), {"n", "replacement"})

    def _export_cli(self, cp, only):
        return subprocess.run([sys.executable, str(Path(batch.__file__).parent / "ocrpass.py"), "--root", str(self.d), "--cands", str(cp), "passb-export",
                               "--out-dir", str(self.d / "o"), "--only-ids", only], capture_output=True, text=True)

    def test_only_ids_filters_the_export_cli(self):
        cp = self.d / "c.jsonl"; sidecar.write_rows(cp, [self.cand])
        (self.d / "edits/st").mkdir(parents=True)
        ids = self.d / "edits/st/ids.txt"; ids.write_text(self.cand["id"] + "\nC-elsewhere-1\n")
        r = self._export_cli(cp, "edits/st/ids.txt")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("1 of 2 ids", r.stdout)
        ids.write_text("C-elsewhere-1\n")
        self.assertNotEqual(self._export_cli(cp, "edits/st/ids.txt").returncode, 0)

    def test_only_ids_refuses_symlinks_escapes_and_oversize(self):
        cp = self.d / "c.jsonl"; sidecar.write_rows(cp, [self.cand])
        st = self.d / "edits/st"; st.mkdir(parents=True)
        outside = self.d / "secret.txt"; outside.write_text(self.cand["id"] + "\n")
        (st / "link.txt").symlink_to(outside)
        (st / "dir.txt").mkdir()
        (st / "ok.txt").write_text(self.cand["id"] + "\n")
        self.assertEqual(self._export_cli(cp, "edits/st/ok.txt").returncode, 0)
        for bad in ("edits/st/link.txt", "edits/st/dir.txt", "edits/st/../secret.txt", "secret.txt", str(outside), "edits/st/x.txt; id", "edits/st/nope.txt"):
            r = self._export_cli(cp, bad)
            self.assertNotEqual(r.returncode, 0, bad)
        # a symlinked edits/st directory is refused too
        real_dir = self.d / "real-st"; st.rename(real_dir)
        st.symlink_to(real_dir, target_is_directory=True)
        self.assertNotEqual(self._export_cli(cp, "edits/st/ok.txt").returncode, 0)
        st.unlink(); real_dir.rename(st)
        import ocrpass
        old = ocrpass.IDS_FILE_MAX_BYTES
        try:
            ocrpass.IDS_FILE_MAX_BYTES = 4
            with self.assertRaises(SystemExit):
                ocrpass.read_only_ids("edits/st/ok.txt", self.d)
        finally:
            ocrpass.IDS_FILE_MAX_BYTES = old

    def test_derive_category(self):
        self.assertEqual(batch.derive_category("engaged•in", "engaged in"), "spacing")
        self.assertEqual(batch.derive_category("_a~tonished", "astonished"), "misread_letter")
        self.assertEqual(batch.derive_category("the~", "the"), "stray_symbol")
        self.assertEqual(batch.derive_category("tbe", "the"), "misread_letter")

    def test_estimate_batch_is_half(self):
        e = batch.estimate(1000, 500000, 3000)
        for m, c in e["costs"].items():
            self.assertAlmostEqual(c["low"]["batch"] * 2, c["low"]["standard"], delta=0.02)


class Render(unittest.TestCase):
    def test_script_breaking_text_is_escaped(self):
        d = Path(tempfile.mkdtemp())
        r = row(original="</script><b>", replacement="x", context_before="a\u2028b")
        render.render([r], [], d / "r.html")
        html = (d / "r.html").read_text(encoding="utf-8")
        self.assertEqual(html.count("</script>"), 1)
        self.assertNotIn("\u2028", html)


    def test_gemini_source_filter_and_badge(self):
        d = Path(tempfile.mkdtemp())
        a = row(id="A-1", original="te~t", replacement="test")
        b = row(id="B-1", **{"pass": "B"}, original="va1·iable", replacement="variable", rule_id="gemini-batch", model="gemini-2.5-flash-lite")
        render.render([a, b], [], d / "r.html", title="OCR purge review")
        html = (d / "r.html").read_text(encoding="utf-8")
        self.assertIn('id="fSrc"', html)
        self.assertIn("Gemini Pass B", html)
        self.assertIn("gemini-2.5-flash-lite", html)
        self.assertIn("Pass A (deterministic)", html)


class Collate(unittest.TestCase):
    """passb-collate: per-volume sidecars, later runs replace earlier Gemini rows, missing targets are listed."""

    def setUp(self):
        import collate
        self.collate = collate
        self.d = Path(tempfile.mkdtemp())
        vol = self.d / "sword-and-the-trowel"
        vol.mkdir()
        t = "A" * 300 + " the righteou~ness of God " + "B" * 300 + " and mo~e " + "C" * 300
        (vol / "sword-and-the-trowel-1999.json").write_text(dump_volume({"series": "s", "articles": [{"article_number": 1, "text": t}], "full_text": t}), encoding="utf-8")
        self.cands = []
        for w in ("righteou~ness", "mo~e"):
            a = t.index(w)
            self.cands.append(dict(id="C-st1999-a1-%d" % a, **{"pass": "A"}, status="candidate", file="sword-and-the-trowel/sword-and-the-trowel-1999.json",
                                   record="article:1", field="text", offset=a, length=len(w), original=w, replacement=None, category="other",
                                   rule_id="unresolved-ambiguous", rationale="x", confidence=None, context_before=t[a - 40:a],
                                   context_after=t[a + len(w):a + len(w) + 40], base_commit=BASE_COMMIT, blob="x", cls="ambiguous", candidates=[]))

    def run_dir(self, name, answers):
        d = self.d / name
        sidecar.write_rows(d / "candidates.jsonl", self.cands) if d.mkdir() is None else None
        man = batch.export_requests(self.cands, d, self.d)
        sidecar.write_rows(d / "passA-scan.jsonl", [])
        lines = [json.dumps({"key": man["requests"][0]["key"], "response": {"candidates": [{"content": {"parts": [{"text": json.dumps(answers)}]}}]}})]
        (d / "results.jsonl").write_text("\n".join(lines) + "\n")
        return d

    def test_later_run_replaces_and_missing_is_listed(self):
        r1 = self.run_dir("r1", [{"n": 1, "replacement": "righteousness"}])          # n=2 never answered
        out = self.d / "out"
        summary, tot = self.collate.collate([r1], out, self.d)
        self.assertEqual((summary["1999"]["pending"], summary["1999"]["missing"]), (1, 1))
        self.assertEqual((out / "passB-missing.txt").read_text().split(), [self.cands[1]["id"]])
        r2 = self.run_dir("r2", [{"n": 1, "replacement": "righteousnes"}, {"n": 2, "replacement": "more"}])
        summary, tot = self.collate.collate([r1, r2], out, self.d)
        rows = sidecar.read_rows(out / "st-1999.jsonl.gz")
        self.assertEqual(sorted(r["replacement"] for r in rows), ["more", "righteousnes"])      # r2 replaced r1's row
        self.assertEqual((tot["missing"], (out / "passB-missing.txt").read_text()), (0, ""))
        # a later run that misses a target never erases an earlier answer
        r3 = self.run_dir("r3", [{"n": 2, "replacement": "more"}])
        summary, tot = self.collate.collate([r2, r3], out, self.d)
        self.assertEqual(tot["missing"], 0)
        self.assertEqual(len(sidecar.read_rows(out / "st-1999.jsonl.gz")), 2)

    def test_gz_sidecar_is_deterministic_and_site_renders(self):
        out = self.d / "out"
        r1 = self.run_dir("r1", [{"n": 1, "replacement": "righteousness"}, {"n": 2, "replacement": "more"}])
        self.collate.collate([r1], out, self.d)
        first = (out / "st-1999.jsonl.gz").read_bytes()
        self.collate.collate([r1], out, self.d)
        self.assertEqual(first, (out / "st-1999.jsonl.gz").read_bytes())
        summ = json.loads((out / "passB-summary.json").read_text())
        render.render_site(sorted(out.glob("st-*.jsonl.gz")), self.d / "site", summ, BASE_COMMIT)
        idx = (self.d / "site/index.html").read_text()
        self.assertIn('href="st-1999.html"', idx)
        page = (self.d / "site/st-1999.html").read_text()
        self.assertIn("all volumes", page)
        self.assertEqual(page.count("</script>"), 1)

    def test_prior_sidecars_are_kept_and_new_run_fills_missing(self):
        r1 = self.run_dir("r1", [{"n": 1, "replacement": "righteousness"}])          # n=2 never answered
        out = self.d / "out"
        self.collate.collate([r1], out, self.d)
        before = {r["id"]: r for r in sidecar.read_rows(out / "st-1999.jsonl.gz")}
        r2 = self.run_dir("r2", [{"n": 2, "replacement": "more"}])
        summary, tot = self.collate.collate([r2], self.d / "out2", self.d, out)
        after = {r["id"]: r for r in sidecar.read_rows(self.d / "out2/st-1999.jsonl.gz")}
        self.assertEqual(set(before) <= set(after), True)
        self.assertEqual((tot["pending"], tot["missing"]), (2, 0))
        self.assertEqual((self.d / "out2/passB-missing.txt").read_text(), "")


    def test_prior_symlink_folder_and_symlink_sidecars_and_caps(self):
        import collate
        r1 = self.run_dir("r1", [{"n": 1, "replacement": "righteousness"}])
        out = self.d / "out"
        self.collate.collate([r1], out, self.d)
        link = self.d / "prior-link"; link.symlink_to(out, target_is_directory=True)
        with self.assertRaises(ValueError):
            self.collate.collate([], self.d / "o1", self.d, link)
        # a symlinked sidecar inside the prior folder is skipped, not read
        real = out / "st-1999.jsonl.gz"
        moved = self.d / "elsewhere.jsonl.gz"; moved.write_bytes(real.read_bytes())
        real.unlink(); real.symlink_to(moved)
        summary, tot = self.collate.collate([], self.d / "o2", self.d, out)
        self.assertEqual(tot["pending"], 0)
        real.unlink(); real.write_bytes(moved.read_bytes())
        # caps on summary and missing files
        old = collate.PRIOR_FILE_MAX_BYTES
        try:
            collate.PRIOR_FILE_MAX_BYTES = 10
            with self.assertRaises(ValueError):
                self.collate.collate([], self.d / "o3", self.d, out)
        finally:
            collate.PRIOR_FILE_MAX_BYTES = old
        (out / "passB-summary.json").unlink(); (out / "passB-summary.json").symlink_to(moved)
        with self.assertRaises(ValueError):
            self.collate.collate([], self.d / "o4", self.d, out)

    def test_output_volume_name_must_be_four_digits(self):
        r1 = self.run_dir("r1", [{"n": 1, "replacement": "righteousness"}])
        out = self.d / "out"
        self.collate.collate([r1], out, self.d)
        # a missing-target id whose year part is not four digits must not become an output file name
        (out / "passB-missing.txt").write_text("C-st../../x-a1-1\n")
        with self.assertRaises(ValueError):
            self.collate.collate([], self.d / "o5", self.d, out)
        self.assertFalse((self.d / "o5" / "st-../../x.jsonl.gz").exists())
        self.assertFalse((self.d.parent / "x.jsonl.gz").exists())

class SidecarGz(unittest.TestCase):
    def test_chunked_gzip_read_and_decompressed_cap(self):
        d = Path(tempfile.mkdtemp())
        rows = [row(id=f"A-t-a1-{i}", offset=i) for i in range(50)]
        sidecar.write_rows(d / "s.jsonl.gz", rows)
        self.assertEqual(len(sidecar.read_rows(d / "s.jsonl.gz")), 50)
        old_chunk, old_cap = sidecar.GZ_CHUNK, sidecar.GZ_MAX_BYTES
        try:
            sidecar.GZ_CHUNK = 64                      # many chunks
            self.assertEqual(len(sidecar.read_rows(d / "s.jsonl.gz")), 50)
            sidecar.GZ_MAX_BYTES = 100
            with self.assertRaises(ValueError):
                sidecar.read_rows(d / "s.jsonl.gz")
        finally:
            sidecar.GZ_CHUNK, sidecar.GZ_MAX_BYTES = old_chunk, old_cap

    def test_largest_volume_sidecar_loads_under_the_128_mib_cap(self):
        self.assertEqual(sidecar.GZ_MAX_BYTES, 128 * 1024 * 1024)
        files = sorted(Path(collate.ROOT, "edits/st").glob("st-*.jsonl.gz"))
        if not files:
            self.skipTest("no committed sidecars")
        biggest = max(files, key=lambda f: f.stat().st_size)
        self.assertGreater(len(sidecar.read_rows(biggest)), 1000)

    def test_review_pages_have_csp(self):
        d = Path(tempfile.mkdtemp())
        render.render([row()], [], d / "r.html")
        html = (d / "r.html").read_text()
        self.assertIn("Content-Security-Policy", html)
        self.assertIn("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'", html)


if __name__ == "__main__":
    unittest.main()
