# OCR purge proposals

Everything here is **proposed**, pinned to base commit `7786ab1`. No volume file is changed by anything in this folder.

## Sword and the Trowel, all 28 volumes (1865-1892): `edits/st/` and `edits/review/`

| Path | What |
|---|---|
| `review/index.html` | start here: per-volume counts and links (open from disk, no server) |
| `review/st-YYYY.html` | one review page per volume: Pass A (deterministic) and Gemini Pass B rows together, with Source / Category / Rule / Status filters. Blocked Gemini rows (the validator said no) are shown dimmed and cannot be accepted. |
| `st/st-YYYY.jsonl.gz` | the sidecar for that volume (Pass A edits + Pass B pending/blocked rows). The `ocrpass.py` tools read and write `.jsonl.gz` directly. |
| `st/passB-summary.json` | per-volume counts: Pass A edits, Gemini pending / blocked / answered null / unchanged / missing |
| `st/passB-missing.txt` | candidate ids Gemini never answered (for a missing-only re-run) |

Gemini rows come from model `gemini-2.5-flash-lite` (Batch API), prompt `ocrB-3`, via the manual workflow `ocr-passb-batch.yml`. Run links and token counts are in the PR description.

Workflow for one volume:

1. Open `review/st-1866.html`, accept or reject, **Export decisions.jsonl**.
2. `python3 tools/ocrpass/ocrpass.py --edits edits/st/st-1866.jsonl.gz import-decisions decisions.jsonl`
3. `python3 tools/ocrpass/ocrpass.py --edits edits/st/st-1866.jsonl.gz apply --dry-run`, then `apply`, then commit the volume diff.

Rebuild everything from downloaded workflow artifacts: `ocrpass.py passb-collate --run <artifact dir> [--run ...] --out-dir edits/st`. To fold a later run (for example the missing-only re-run) into the sidecars already committed: `ocrpass.py passb-collate --prior edits/st --run <new artifact dir> --out-dir edits/st`, then `ocrpass.py review-site --sidecars edits/st --out-dir edits/review`.

## Earlier Pass A proposals: S&T 1865 + Pulpit hyphen splits

| File | What |
|---|---|
| `passA-1865-pulpit.jsonl` | the proposed edits (1,392 rows) |
| `passB-candidates-1865-pulpit.jsonl` | spots Pass A would not guess (4,354 rows, `status: candidate`, `replacement: null`) |
| `review.html` | open from disk, accept/reject, export `decisions.jsonl` |
| `passA-dryrun-all-st.{md,json}` | coverage and Pass B size/cost across all 28 S&T volumes |
| `passB-batch-example/` | first 2 Batch API request lines + manifest from the 1865+Pulpit export |
