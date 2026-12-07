#!/usr/bin/env python3
"""OCR-artifact purge, Pass A (free, deterministic) + the Pass B batch plumbing.

  scan            analyse volumes, write the edits sidecar and the Pass B candidate list
  dryrun          measure coverage and Pass B size over any scope (writes nothing to the corpus)
  validate        re-check every row against the files and the pinned base commit
  stats / list / show
  accept|reject|pending   by --id, --rule, --category, --min-conf, --all
  import-decisions        merge a decisions.jsonl exported by the review page
  review-html             write the static review page
  apply                   write accepted rows into the volumes (--dry-run to preview)
  passb-export / passb-import / passb-estimate   Gemini Batch API plumbing (never calls the network)

Every command takes --root (the checkout to operate on), default: this repo.
"""
import argparse
import collections
import json
import sys
import re
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import apply as apply_mod  # noqa: E402
import batch  # noqa: E402
import passa  # noqa: E402
import render  # noqa: E402
import sidecar  # noqa: E402
import validate  # noqa: E402
from common import BASE_COMMIT, ROOT, pulpit_files, st_files  # noqa: E402
from vocab import load_vocab  # noqa: E402

DEFAULT_EDITS = "edits/passA-1865-pulpit.jsonl"
DEFAULT_CANDS = "edits/passB-candidates-1865-pulpit.jsonl"


def scope_files(scope, root):
    if scope == "1865-pulpit":
        return [root / "sword-and-the-trowel/sword-and-the-trowel-1865.json"] + pulpit_files(root)
    if scope == "all-st":
        return st_files(root)
    if scope == "all":
        return st_files(root) + pulpit_files(root)
    if scope.startswith("st:"):
        return [root / f"sword-and-the-trowel/sword-and-the-trowel-{y}.json" for y in scope[3:].split(",")]
    raise SystemExit(f"unknown scope {scope}")


def paths(args):
    root = Path(args.root).resolve()
    return root, root / args.edits, root / getattr(args, "cands", DEFAULT_CANDS)


def load_rows(args):
    root, ep, _ = paths(args)
    return sidecar.read_rows(ep)


def cmd_scan(a):
    root, ep, cp = paths(a)
    an = passa.analyse_files(scope_files(a.scope, root), load_vocab(), root)
    edits, cands = passa.rows_from(an, root)
    bad = validate.validate_rows(edits, root, pinned=True)
    # A Pass A guess the validator rejects on judgement grounds (it would change a real letter, or is too far from the
    # damaged text) is not written as an edit: it goes to Pass B as an ordinary candidate, where the sentence decides.
    # Anything else (span/context/pin mismatch, overlaps, ...) is a real defect and still aborts the scan.
    judgement = ("changed region", "edit distance")
    hard = {k: v for k, v in bad.items() if not all(str(x).startswith(judgement) for x in v)}
    if hard:
        for k, v in list(hard.items())[:10]:
            print("INVALID", k, v, file=sys.stderr)
        raise SystemExit(f"{len(hard)} generated rows failed the validator; nothing written")
    demoted = 0
    if bad:
        keep = []
        for e in edits:
            if e["id"] in bad:
                cands.append(dict(e, id="C" + e["id"][1:], status="candidate", replacement=None, category="other",
                                  rule_id="demoted-" + e["rule_id"], rationale="Pass A guess failed the validator: " + "; ".join(bad[e["id"]])[:200],
                                  confidence=None, cls="ambiguous", candidates=[]))
                demoted += 1
            else:
                keep.append(e)
        edits = keep
        print(f"{demoted} Pass A guesses failed the validator and were sent to Pass B as candidates", file=sys.stderr)
    ep.parent.mkdir(parents=True, exist_ok=True)
    sidecar.write_rows(ep, edits)
    sidecar.write_rows(cp, cands)
    print(f"{len(edits)} edits -> {ep}\n{len(cands)} Pass B candidates -> {cp}")
    print(json.dumps(collections.Counter(e["category"] for e in edits)))


def fmt_pct(x, y):
    return f"{100 * x / y:.1f}%" if y else "n/a"


def cmd_dryrun(a):
    root = Path(a.root).resolve()
    files = scope_files(a.scope, root)
    t0 = time.time()
    an = passa.analyse_files(files, load_vocab(), root)
    m = passa.measure(an)
    dirty = m["dirty"]
    total = sum(dirty.values())
    fixed = sum(n for c, n in dirty.items() if c.startswith("fixed"))
    unfixable = sum(dirty.get(c, 0) for c in ("debris", "table", "trailing_mark"))
    rep = dict(scope=a.scope, base_commit=BASE_COMMIT, volumes=len(files), tokens=m["tokens"], dirty_tokens=total,
               dirty_by_class=dirty, fixed_tokens=fixed, fixed_share_of_dirty=round(fixed / total, 4) if total else None,
               fixable_pool=total - unfixable,
               fixed_share_of_fixable=round(fixed / (total - unfixable), 4) if total - unfixable else None,
               edits_by_rule=m["edits"], hyphen=m["hyphen"], unresolved=m["unresolved"], scenarios={})
    for name, w in m["windows"].items():
        rep["scenarios"][name] = batch.estimate(w["windows"], w["chars"], w["targets"])
    rep["seconds"] = round(time.time() - t0, 1)
    rep["pricing"] = dict(sources=[batch.PRICING_URL, batch.BATCH_URL], prices=batch.PRICES,
                          assumptions=dict(system_tokens=batch.SYSTEM_TOKENS, per_target_in=batch.PER_TARGET_IN,
                                           per_window_in=batch.PER_WINDOW_IN, per_target_out=batch.PER_TARGET_OUT,
                                           think_per_window=batch.THINK_PER_WINDOW,
                                           windows_per_request=batch.WINDOWS_PER_REQUEST))
    out = json.dumps(rep, indent=1)
    if a.out:
        Path(a.out).write_text(out, encoding="utf-8")
    print(out if not a.out else f"wrote {a.out}")
    return rep


def cmd_validate(a):
    root, ep, _ = paths(a)
    rows = [r for r in sidecar.read_rows(ep) if r["status"] in ("pending", "accepted", "candidate")]
    bad = validate.validate_rows(rows, root, pinned=True)
    for k, v in list(bad.items())[:20]:
        print(k, v)
    print(f"{len(rows)} rows, {len(bad)} with problems")
    return 1 if bad else 0


def select(rows, a):
    out = []
    for r in rows:
        if r["status"] in ("applied", "candidate", "blocked"):
            continue
        if a.id and r["id"] not in set(a.id):
            continue
        if a.rule and r["rule_id"] != a.rule:
            continue
        if a.category and r["category"] != a.category:
            continue
        if a.min_conf is not None and (r["confidence"] or 0) < a.min_conf:
            continue
        if not (a.id or a.rule or a.category or a.min_conf is not None or a.all):
            raise SystemExit("give --id, --rule, --category, --min-conf or --all")
        out.append(r)
    return out


def cmd_setstatus(a):
    root, ep, _ = paths(a)
    rows = sidecar.read_rows(ep)
    sel = select(rows, a)
    for r in sel:
        r["status"] = a.cmd_status
        if a.note:
            r["decision_note"] = a.note
    sidecar.write_rows(ep, rows)
    print(f"{len(sel)} rows -> {a.cmd_status}")


def cmd_import_decisions(a):
    root, ep, _ = paths(a)
    rows = sidecar.read_rows(ep)
    idx = {r["id"]: r for r in rows}
    n = unk = 0
    for line in Path(a.file).read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        d = json.loads(line)
        r = idx.get(d.get("id"))
        if r is None or d.get("status") not in ("accepted", "rejected", "pending") or r["status"] in ("applied", "blocked", "candidate"):
            unk += 1
            continue
        r["status"] = d["status"]
        n += 1
    sidecar.write_rows(ep, rows)
    print(f"{n} decisions merged, {unk} ignored")


def cmd_stats(a):
    rows = load_rows(a)
    print(f"{len(rows)} rows")
    for key in ("status", "category", "rule_id"):
        print(key, dict(collections.Counter(r[key] for r in rows).most_common()))


def cmd_list(a):
    for r in load_rows(a):
        if (a.status and r["status"] != a.status) or (a.category and r["category"] != a.category) or (a.rule and r["rule_id"] != a.rule):
            continue
        print(f"{r['id']}\t{r['status']}\t{r['rule_id']}\t{r['original']!r} -> {r['replacement']!r}")


def cmd_show(a):
    for r in load_rows(a):
        if r["id"] == a.id[0]:
            print(json.dumps(r, indent=1, ensure_ascii=False))
            return
    raise SystemExit("no such id")


def cmd_review_html(a):
    root, ep, cp = paths(a)
    out = Path(a.out) if a.out else root / "edits/review.html"
    edits = sidecar.read_rows(ep)
    for extra in a.also:
        more = sidecar.read_rows(Path(extra) if Path(extra).is_absolute() else root / extra)
        # blocked/candidate rows stay in the sidecar for the record; only reviewable rows go on the page
        edits.extend(r for r in more if r.get("status") in ("pending", "accepted", "rejected"))
    render.render(edits, sidecar.read_rows(cp), out, base_commit=BASE_COMMIT)
    print(f"wrote {out} ({out.stat().st_size // 1024} KiB, {len(edits)} edits)")


def cmd_apply(a):
    root, ep, _ = paths(a)
    rows = sidecar.read_rows(ep)
    rep = apply_mod.apply(rows, root, dry_run=a.dry_run)
    if not a.dry_run:
        sidecar.write_rows(ep, rows)
    print(json.dumps(rep, indent=1))


IDS_FILE_RE = re.compile(r"edits/st/[A-Za-z0-9._-]{1,60}\.txt")
IDS_FILE_MAX_BYTES = 5 * 1024 * 1024      # 305 missing ids are about 6 KB; anything near this cap is not an ids list


def read_only_ids(arg, root):
    """Read a candidate-id list for --only-ids. Returns a set of ids.

    Refuses: any path other than edits/st/<name>.txt (relative to `root`), a symlink anywhere on that path,
    a file that does not really resolve under <root>/edits/st/, a non-regular file, and a file over IDS_FILE_MAX_BYTES."""
    if not IDS_FILE_RE.fullmatch(arg):
        raise SystemExit(f"--only-ids must be a path like edits/st/passB-missing.txt (got {arg!r})")
    root = Path(root).resolve()
    p = root / arg
    for part in (root / "edits", root / "edits" / "st", p):
        if part.is_symlink():
            raise SystemExit(f"--only-ids: {part.relative_to(root)} is a symlink")
    base = (root / "edits" / "st").resolve()
    real = p.resolve()
    if real.parent != base:
        raise SystemExit(f"--only-ids: {arg} resolves outside edits/st/")
    if not real.is_file():
        raise SystemExit(f"--only-ids: not a regular file: {arg}")
    size = real.stat().st_size
    if size > IDS_FILE_MAX_BYTES:
        raise SystemExit(f"--only-ids: {arg} is {size} bytes; the cap is {IDS_FILE_MAX_BYTES}")
    with open(real, "r", encoding="utf-8") as f:
        data = f.read(IDS_FILE_MAX_BYTES + 1)
    if len(data.encode("utf-8")) > IDS_FILE_MAX_BYTES:
        raise SystemExit(f"--only-ids: {arg} is over the {IDS_FILE_MAX_BYTES}-byte cap")
    return {l.strip() for l in data.splitlines() if l.strip()}


def cmd_passb_export(a):
    root, _, cp = paths(a)
    cands = sidecar.read_rows(cp)
    classes = passa.SCENARIOS[a.scenario]
    if a.only_ids:
        # re-run only these candidate ids (e.g. targets a previous run left unanswered); ids from other volumes are ignored
        wanted = read_only_ids(a.only_ids, root)
        have = {c["id"] for c in cands}
        cands = [c for c in cands if c["id"] in wanted]
        if not cands:
            raise SystemExit(f"--only-ids: none of the {len(wanted)} ids is a candidate in this scope")
        print(f"--only-ids: {len(cands)} of {len(wanted)} ids are in this scope ({len(wanted - have)} belong elsewhere)")
    man = batch.export_requests(cands, a.out_dir, root, classes, a.per_request, a.model)
    print(f"{man['windows']} windows, {man['targets']} targets, {len(man['requests'])} requests -> {a.out_dir}/requests.jsonl")
    est = batch.estimate_for_manifest(man, a.model)
    (Path(a.out_dir) / "estimate.json").write_text(json.dumps(est, indent=1), encoding="utf-8")
    if est.get("priced"):
        print(f"estimate for {a.model}: {est['tokens']['low']['input_tokens']:,}-{est['tokens']['high']['input_tokens']:,} input tokens, "
              f"{est['tokens']['low']['output_tokens']:,}-{est['tokens']['high']['output_tokens']:,} output tokens; "
              f"batch ${est['low']['batch']:.2f}-${est['high']['batch']:.2f} (standard ${est['low']['standard']:.2f}-${est['high']['standard']:.2f})")
    else:
        print(f"no price on file for {a.model}; token estimate only (estimate.json)")


def cmd_passb_import(a):
    root, ep, cp = paths(a)
    cands = sidecar.read_rows(cp)
    man = json.loads(Path(a.manifest).read_text(encoding="utf-8"))
    new, rep = batch.import_results(a.results, cands, man, root)
    out = Path(a.out) if a.out else root / "edits/passB-1865-pulpit.jsonl"
    sidecar.write_rows(out, new)
    print(json.dumps(rep), f"-> {out}")


def cmd_review_site(a):
    root = Path(a.root).resolve()
    src = Path(a.sidecars)
    summ = json.loads((src / "passB-summary.json").read_text(encoding="utf-8"))
    files = sorted(src.glob("st-*.jsonl.gz"))
    render.render_site(files, a.out_dir, summ, BASE_COMMIT)
    print(f"wrote {len(files)} volume pages + index.html to {a.out_dir}")


def cmd_passb_collate(a):
    import collate
    summary, tot = collate.collate(a.run, a.out_dir, Path(a.root).resolve(), a.prior)
    for y, v in summary.items():
        print(y, json.dumps({k: v[k] for k in v if k != "runs"}))
    print("total", json.dumps(tot))


def cmd_passb_estimate(a):
    root = Path(a.root).resolve()
    an = passa.analyse_files(scope_files(a.scope, root), load_vocab(), root)
    m = passa.measure(an)
    for name, w in m["windows"].items():
        e = batch.estimate(w["windows"], w["chars"], w["targets"])
        print(name, json.dumps({k: e[k] for k in ("requests", "windows", "chars", "targets", "tokens")}))


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--root", default=str(ROOT))
    p.add_argument("--edits", default=DEFAULT_EDITS)
    p.add_argument("--cands", default=DEFAULT_CANDS)
    sp = p.add_subparsers(dest="cmd", required=True)

    s = sp.add_parser("scan"); s.add_argument("--scope", default="1865-pulpit"); s.set_defaults(fn=cmd_scan)
    s = sp.add_parser("dryrun"); s.add_argument("--scope", default="all-st"); s.add_argument("--out"); s.set_defaults(fn=cmd_dryrun)
    s = sp.add_parser("validate"); s.set_defaults(fn=cmd_validate)
    s = sp.add_parser("stats"); s.set_defaults(fn=cmd_stats)
    s = sp.add_parser("list"); s.add_argument("--status"); s.add_argument("--category"); s.add_argument("--rule"); s.set_defaults(fn=cmd_list)
    s = sp.add_parser("show"); s.add_argument("id", nargs=1); s.set_defaults(fn=cmd_show)
    for name, status in (("accept", "accepted"), ("reject", "rejected"), ("pending", "pending")):
        s = sp.add_parser(name)
        s.add_argument("--id", nargs="*"); s.add_argument("--rule"); s.add_argument("--category")
        s.add_argument("--min-conf", type=float); s.add_argument("--all", action="store_true"); s.add_argument("--note")
        s.set_defaults(fn=cmd_setstatus, cmd_status=status)
    s = sp.add_parser("import-decisions"); s.add_argument("file"); s.set_defaults(fn=cmd_import_decisions)
    s = sp.add_parser("review-html"); s.add_argument("--out"); s.add_argument("--also", nargs="*", default=[], help="extra sidecar files (e.g. Pass B rows) to include in the edits tab"); s.set_defaults(fn=cmd_review_html)
    s = sp.add_parser("apply"); s.add_argument("--dry-run", action="store_true"); s.set_defaults(fn=cmd_apply)
    s = sp.add_parser("passb-export"); s.add_argument("--only-ids", help="text file of candidate ids; export only those"); s.add_argument("--out-dir", default="passb-batch")
    s.add_argument("--scenario", default="core", choices=list(passa.SCENARIOS)); s.add_argument("--per-request", type=int, default=batch.WINDOWS_PER_REQUEST)
    s.add_argument("--model", default="gemini-4-hydrogen"); s.set_defaults(fn=cmd_passb_export)
    s = sp.add_parser("passb-import"); s.add_argument("results"); s.add_argument("--manifest", required=True); s.add_argument("--out"); s.set_defaults(fn=cmd_passb_import)
    s = sp.add_parser("review-site"); s.add_argument("--sidecars", required=True, help="folder written by passb-collate"); s.add_argument("--out-dir", required=True); s.set_defaults(fn=cmd_review_site)
    s = sp.add_parser("passb-collate"); s.add_argument("--run", action="append", default=[], help="downloaded workflow artifact folder (repeat; later overrides earlier)")
    s.add_argument("--out-dir", required=True); s.add_argument("--prior", help="folder of sidecars from an earlier collate (e.g. edits/st) to start from"); s.set_defaults(fn=cmd_passb_collate)
    s = sp.add_parser("passb-estimate"); s.add_argument("--scope", default="all-st"); s.set_defaults(fn=cmd_passb_estimate)

    a = p.parse_args(argv)
    return a.fn(a) or 0


if __name__ == "__main__":
    sys.exit(main())
