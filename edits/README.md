# Pass A proposals: Sword and the Trowel 1865 + Pulpit hyphen splits

Everything here is **proposed, status `pending`, pinned to commit `7786ab1`**. No volume file is changed by this PR.

| File | What |
|---|---|
| `passA-1865-pulpit.jsonl` | the proposed edits (1,392 rows) |
| `passB-candidates-1865-pulpit.jsonl` | spots Pass A would not guess (4,354 rows, `status: candidate`, `replacement: null`) |
| `review.html` | open from disk, accept/reject, export `decisions.jsonl` |
| `passA-dryrun-all-st.{md,json}` | coverage and Pass B size/cost across all 28 S&T volumes |
| `passB-batch-example/` | first 2 Batch API request lines + manifest from the 1865+Pulpit export |

Workflow: open `review.html` -> decide -> Export -> `python3 tools/ocrpass/ocrpass.py import-decisions decisions.jsonl` ->
`apply --dry-run` -> `apply` -> commit the volume diff. See `tools/ocrpass/README.md`.

| `passB-1865-flash-lite.jsonl` | Gemini 2.5 Flash-Lite Pass B proposals for S&T 1865 leftovers (pending + blocked). From Actions run 47886987388. |
| `passB-1865-flash-lite.md` | Counts, tokens, and cost for that run. |

`review.html` includes Pass A pending edits **and** the pending Gemini Pass B rows (badge + Source filter). Blocked Pass B rows stay in the sidecar only. Accept/reject either kind the same way; `import-decisions` / `apply` still go through the validator.
