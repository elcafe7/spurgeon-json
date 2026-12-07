#!/usr/bin/env python3
"""Write a short Markdown summary (for $GITHUB_STEP_SUMMARY) of an export, a job, or an import. No network, no secrets."""
import json
import sys
from pathlib import Path


def main(argv):
    kind, d = argv[1], Path(argv[2])
    out = []
    if kind == "export":
        e = json.loads((d / "estimate.json").read_text())
        man = json.loads((d / "manifest.json").read_text())
        out.append("### Pass B export (nothing sent yet)")
        out.append(f"- model: `{e['model']}`; {e['requests']} requests, {e['windows']} windows, {e['targets']} targets, {e['chars']:,} characters")
        t = e["tokens"]
        out.append(f"- tokens: {t['low']['input_tokens']:,}-{t['high']['input_tokens']:,} in, {t['low']['output_tokens']:,}-{t['high']['output_tokens']:,} out")
        if e.get("priced"):
            out.append(f"- estimated cost: **${e['low']['batch']:.2f}-${e['high']['batch']:.2f} with the Batch API** "
                       f"(standard ${e['low']['standard']:.2f}-${e['high']['standard']:.2f}); prices from https://ai.google.dev/gemini-api/docs/pricing")
        else:
            out.append("- no price on file for this model: token estimate only")
        out.append(f"- prompt version `{man['prompt_version']}`, base commit `{man['base_commit'][:8]}`")
    elif kind == "job":
        j = json.loads((d / "job.json").read_text())
        out.append("### Batch job created")
        out.append(f"- job: `{j['job']}` ({j['requests']} requests, model `{j['model']}`)")
        out.append(f"- display name: `{j['display_name']}`")
        out.append("- if the run ends before the job does, re-run this workflow with `dry_run=false` and `batch_job=" + j["job"] + "` (same volume/model/scenario) to collect it. Do not submit again: that would create and pay for a second job.")
    elif kind == "import":
        rep = (d / "import-report.txt").read_text().strip().splitlines()[-1] if (d / "import-report.txt").exists() else "(no report)"
        rows = [json.loads(l) for l in (d / "passB-rows.jsonl").read_text().splitlines() if l.strip()] if (d / "passB-rows.jsonl").exists() else []
        out.append("### Pass B import")
        out.append(f"- {len(rows)} rows: " + ", ".join(f"{k} {sum(1 for r in rows if r['status'] == k)}" for k in ("pending", "blocked")))
        out.append(f"- report: `{rep}`")
        out.append("- review: download the artifact, then `ocrpass.py review-html` on the pending rows. Nothing was committed anywhere.")
    print("\n".join(out))


if __name__ == "__main__":
    main(sys.argv)
