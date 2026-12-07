# Pass B test: S&T 1865 leftovers, gemini-2.5-flash-lite (Batch API)

- Run: https://github.com/elcafe7/spurgeon-json/actions/runs/47886987388 (success, 1:07–1:12 PM ET, 7 Dec 2026)
- Job: `batches/owrd8l6gkxbyoc35rv92bc4hn6hr1sy971j1` (22 requests, all 22 succeeded; not resubmitted)
- Model: `gemini-2.5-flash-lite`, scenario `core`, volume 1865, cap 30
- Sidecar: `passB-1865-flash-lite.jsonl` (pending + blocked). Review page shows **pending** rows only, marked Gemini Pass B.

## Counts
| | n |
|---|---:|
| Targets sent | 2,441 |
| Answers with a usable id (after remapping 139 truncated `C-st140-…` ids to `C-st1865-a140-…`; no new API call) | 2,147 non-null + 1 null |
| Still missing (almost all `T1`/`T2` labels instead of the real id) | 294 |
| **Pending (on the review page)** | **1,234** |
| Blocked by the validator (in this sidecar, not on the page) | 912 |

Of the 1,234 pending: complex 471+, noword 438+, ambiguous 248+, names 6 (see the quality note in the PR). No modernisation (`shew`/`labour`/`thy`) was proposed.

## Tokens and cost
From `usageMetadata` on all 22 responses: **277,274 input**, **221,212 output**, 498,486 total. No thinking tokens. `serviceTier` is reported as `SERVICE_TIER_STANDARD`, but the job was created with the Batch API, so the expected bill at Flash-Lite batch rates ($0.05 / $0.20 per 1M) is **about $0.06**. Standard rates would be about $0.12. Pre-run estimate was $0.04–$0.06 batch.
