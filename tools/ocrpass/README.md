# ocrpass: traceable OCR-artifact purge for the Spurgeon JSON corpus

Pure standard-library Python 3 (the review-page smoke test also needs Playwright). Nothing here calls a network or
needs a key. The volumes are changed only by `ocrpass.py apply`, and only for rows a human marked `accepted`.

## Model

* **Sidecar, not in-place edits.** One JSONL row per proposed edit:
  `id, pass, status, file, record, field, offset, length, original, replacement, category, rule_id, rationale, confidence,
  context_before, context_after, base_commit, blob` (+ `model`, `prompt_version`, `decision_note` for Pass B).
  `offset`/`length` address the record's `text` string; `blob` is the git blob id of the volume it was made against.
* **Statuses:** `pending` (proposed), `accepted`, `rejected`, `applied`, `blocked` (failed the validator, or stale after an
  apply), `candidate` (unresolved spot, Pass B input; `replacement` is null).
* **Categories:** `misread_letter`, `stray_symbol`, `hyphenation`, `spacing`, `running_header`, `page_number`,
  `footnote_debris`, `punctuation`, `column_interleave`, `other`. Pass A only emits the first four.
* **Pass A (free, deterministic)** repairs OCR damage by series-local vocabulary: damaged glyphs (`~ · \ < > ^ |` ligature
  symbols, digits inside words) are replaced only when exactly one real word fits (`dict-unique`), one word is >=300x more
  frequent than the runner-up (`dict-dominant`), or the neighbouring words decide it (`dict-context`, confidence 0.85, the
  weakest tier: review it first). `title-mr` fixes `l\ir`, `111r`, `llr` -> `Mr`. Hyphen splits are joined only when the
  joined word is attested (`hyphen-join`) or the series spells it hyphenated (`hyphen-keep`, drops only the space).
  The vocabulary comes from the Sword and the Trowel text itself, because the Pulpit text is modernised.
* **Never auto-fixed:** column interleaves (most S&T `word- word` pairs; they need the page image), proper names the
  vocabulary cannot prove, tables of figures, bullet debris. These stay `candidate` rows.
* **No modernisation:** the validator denies period spellings turning modern (`shew`->`show`, `labour`->`labor`, `thy`->`your`) and
  rejects any edit whose changed characters are not OCR-suspect symbols.

## Validator (runs on scan, review, and again inside apply)

Exact span match against the pinned text plus 40 chars of context either side; per-category Levenshtein cap; each changed
region (optimal alignment that prefers blaming the damaged glyph) must contain a suspect symbol; no replacement may contain a
damage symbol; hyphenation must be exactly left+right; no overlapping edits; `column_interleave` can never be accepted;
base commit and blob must match the file on disk.

## Commands

```
python3 tools/ocrpass/ocrpass.py scan [--scope 1865-pulpit|all-st|all|st:1865,1866]
python3 tools/ocrpass/ocrpass.py validate | stats | list --rule dict-context | show ID
python3 tools/ocrpass/ocrpass.py accept --rule hyphen-join       # or --id A.. B.., --category, --min-conf 0.9, --all
python3 tools/ocrpass/ocrpass.py reject --id A-st1865-a156-707 --note "real word"
python3 tools/ocrpass/ocrpass.py review-html                    # writes edits/review.html (open it with file://)
python3 tools/ocrpass/ocrpass.py import-decisions decisions.jsonl   # exported by the page
python3 tools/ocrpass/ocrpass.py apply --dry-run ; ... apply
python3 tools/ocrpass/ocrpass.py dryrun --scope all-st --out report.json   # coverage + Pass B size/cost, writes nothing to the corpus
```

`--root DIR` points every command at another checkout (use a `git worktree` to rehearse). `apply` is all-or-nothing, writes each
volume byte-exact (`json.dumps(ensure_ascii=False, indent=1)`), shifts the pulpit `page_breaks` offsets with each splice (a
break inside a joined hyphen split stays on the first character of the right fragment), and splices the same words into the
trailing `full_text`, located by verbatim context (unique match only; unmatched rows are listed, never guessed). After an apply,
remaining unapplied rows in the touched files are marked `blocked: stale` because their offsets moved: re-run `scan`.
`git diff` of the volume is then the audit trail, and every changed word maps to a row id and a rule.

## Review page

`edits/review.html` is one self-contained file (data embedded, no server, no network, rendered with `textContent` only).
Filter by category, rule, status, confidence or text; `j`/`k` move, `a` accept, `r` reject, `u` undo; bulk accept/reject of the
filtered set; decisions persist in localStorage and leave as `decisions.jsonl`. A second tab lists the Pass B candidates read-only.

## Pass B as a Gemini Batch API job (not run; nothing here spends money)

```
passb-export --scenario core --out-dir passb-batch     # requests.jsonl + manifest.json
   (upload requests.jsonl with the Batch API, wait up to 24 h, download the results file)
passb-import results.jsonl --manifest passb-batch/manifest.json --out edits/passB-1865-pulpit.jsonl
```

Each JSONL line is `{"key": "ocrB-00007", "request": {contents, system_instruction, generation_config}}`; one request carries
~40 windows (about +-250 chars around each target, targets marked `[[#1:...]]`, dictionary candidates as hints). The model must
answer a JSON list `{n, replacement|null, why, confidence}`, where `n` is the target number. Import maps `n` back to the candidate id through `manifest.json`,
builds `pass: "B"` rows with `model` and `prompt_version`, and pushes every row through the same validator: valid -> `pending`
for human review, invalid -> `blocked` with the reasons, `null` -> stays a candidate. Batch pricing is 50% of standard
(<https://ai.google.dev/gemini-api/docs/batch-api>, prices at <https://ai.google.dev/gemini-api/docs/pricing>). Creation of a batch job is
not idempotent, so keep `manifest.json` and never re-submit a file that already has a job. Request/response shapes follow the
Batch API docs but have not been exercised against the live service.

## Tests

```
python3 -m unittest discover -s tools/ocrpass/tests -p "test_*.py"          # 21 unit tests
python3 tools/ocrpass/tests/verify_apply.py ROOT EDITS.jsonl                 # independent check of an apply run
python3 tools/ocrpass/tests/smoke_review_page.py edits/review.html            # headless Chromium over file://
```

## Running Pass B from GitHub Actions (manual, no commits)

`.github/workflows/ocr-passb-batch.yml` is `workflow_dispatch` only (no push, PR or schedule trigger), owner-only
(`github.event.sender.login` and `github.triggering_actor` must both be the repository owner, so a collaborator
re-run cannot start a second paid job), with `permissions: contents: read`, actions pinned by SHA, one run at a time,
and no step that commits, pushes or opens anything. The job uses the `gemini-batch` environment (deployment branch
policy: `main` only). The key is read only from `secrets.GEMINI_API_KEY` (add it as an *environment* secret on
`gemini-batch`; do not put it in the repo secrets), and only the three steps that talk to Google (submit, wait, fetch)
get it in their environment. Because of the branch policy, dispatch this workflow from `main`.

Inputs: `volumes` (default `1865`; one year, a comma list such as `1865,1866,1867`, or `all`), `model` (default `gemini-2.5-flash-lite`),
`scenario` (default `core`), **`dry_run` (default true)**, `max_requests` (hard cap, default 30, ceiling 100),
**`confirm_full_run`** (default false; needed for more than 100 requests, raises the ceiling to 600), `windows_per_request` (40),
`batch_job` (resume), `poll_minutes` (330), `only_ids` (optional: a repo file like `edits/st/passB-missing.txt` listing candidate ids; only those targets are exported, so a re-run of just the unanswered targets is a few requests; `volumes` must cover them). The whole magazine (`volumes=all`) is about 576 requests.

* **Dry run (default):** scans the volume, exports the requests, checks their shape and the cap, prints the cost estimate in the
  run summary. No key is used and nothing is sent.
* **Live run (`dry_run` off):** checks the secret exists, submits ONE batch job, polls until it finishes (up to `poll_minutes`),
  downloads the results, runs `passb-import` through the validator, and uploads `passb-out/` (requests, manifest, estimate, job.json,
  results, candidates, `passB-rows.jsonl` with `pending`/`blocked` rows) as an artifact named `ocr-passb-<run_id>`, kept 30 days.
* **Still exactly one paid submit per run**, whatever the volume list; create is never retried.
* **How the model is asked (prompt `ocrB-2`):** targets are numbered `#1..#N` inside each request and the model answers by number
  (`{"n","replacement","why","confidence"}`); the manifest holds the number to candidate-id table, so a long id is never copied
  by the model. Older id-echoing answers are still accepted: an exact id, or a mangled one (`C-st140-785`, wrong year) is
  repaired by its record+offset tail, only inside the same request and only when unique. Conflicting answers for one target
  are dropped. The category is derived by us from what changed, not taken from the model. The prompt says: decide by sentence
  meaning, answer null when unsure, keep period/Baptist/theological vocabulary (communion is not communism), never modernise.
* **Pass A guesses the validator rejects** (e.g. `g~al`->`gear` would change a real letter) are not written as edits; `scan` sends them
  to Pass B as candidates with no hint (`demoted-*` rule ids).
* **Job slower than the poll window:** the run ends green with a warning and the job name. Re-run with `dry_run` off and
  `batch_job=batches/...` (same volume/model/scenario): it only collects and imports and never submits again.

```
gh workflow run ocr-passb-batch.yml --repo elcafe7/spurgeon-json -f dry_run=true     # estimate only
gh workflow run ocr-passb-batch.yml --repo elcafe7/spurgeon-json -f dry_run=false    # the real 1865 test
gh workflow run ocr-passb-batch.yml --repo elcafe7/spurgeon-json -f dry_run=false -f volumes=all -f confirm_full_run=true -f max_requests=600
gh workflow run ocr-passb-batch.yml --repo elcafe7/spurgeon-json -f dry_run=false -f batch_job=batches/abc123   # collect
```

`tools/ocrpass/gemini_batch.py` is the stdlib-only client (`check`, `submit`, `wait`, `fetch`); `tests/fake_gemini.py` is a local stand-in for
the API (wire format recorded from the official google-genai SDK) used by `tests/test_gemini_batch.py` and by
`tests/simulate_workflow.py`, which runs the workflow's real `run:` blocks end to end without a key.

## Collating Pass B runs and the review site

`ocrpass.py passb-collate --run DIR [--run DIR ...] --out-dir edits/st` re-imports downloaded workflow artifacts (each DIR holds
`manifest.json`, `results.jsonl`, `candidates.jsonl`, `passA-scan.jsonl`) and writes one sidecar per volume, `st-YYYY.jsonl.gz`
(Pass A edits plus Pass B pending/blocked rows), `passB-summary.json` (per-volume counts) and `passB-missing.txt`. Later `--run`
folders replace earlier Gemini rows for the same target; a later run that did not answer a target never erases an earlier answer.
`.jsonl.gz` sidecars work with every command (`--edits edits/st/st-1866.jsonl.gz ...`) and are written deterministically.
`ocrpass.py review-site --sidecars edits/st --out-dir edits/review` writes one page per volume plus `index.html`.
