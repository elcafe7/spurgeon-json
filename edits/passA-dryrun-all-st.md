# Pass A dry run: all 28 Sword and the Trowel volumes (no edits applied)

Base commit `7786ab15420d08213a8088dc435410c78de89bcf`. 10,824,197 tokens scanned in 29.0 s, $0.

## Coverage of the 148,093 dirty tokens

| Outcome | Tokens | Share of all dirty |
|---|---:|---:|
| fixed: unique vocabulary fit | 19,700 | 13.3% |
| fixed: neighbour-word tiebreak | 4,254 | 2.9% |
| fixed: dominant fit (>=300x runner-up) | 1,219 | 0.8% |
| fixed: Mr/Mrs title family | 1,112 | 0.8% |
| fixed: hyphen join/keep | 374 | 0.3% |
| left: digits / several damaged symbols | 31,097 | 21.0% |
| left: no vocabulary word fits | 23,471 | 15.8% |
| left: several words fit | 7,824 | 5.3% |
| left: looks like a proper name | 447 | 0.3% |
| left: donation list / figures | 26,485 | 17.9% |
| left: bullet/punctuation debris | 18,301 | 12.4% |
| left: intact word + trailing mark | 13,809 | 9.3% |
| **Fixed with confidence** | **26,659** | **18.0%** (29.8% of the 89,498 that are not tables/debris/trailing marks) |

Hyphen+space pairs in S&T: 178 fixed, 14,437 left (almost all two-column interleaves; never auto-fixed).

## Pass B leftovers (windows = +-250 chars around each target, merged)

| Scenario | Windows | Targets | Chars | Requests | Input tokens (low-high) | Output tokens (low-high) |
|---|---:|---:|---:|---:|---:|---:|
| core | 23,005 | 62,839 | 17,527,522 | 576 | 5,912,086 - 7,372,713 | 3,141,950 - 6,592,700 |
| core+marks | 26,251 | 76,648 | 20,971,817 | 657 | 7,058,088 - 8,805,740 | 3,832,400 - 7,770,050 |
| everything | 27,665 | 135,871 | 28,674,272 | 692 | 9,852,542 - 12,242,065 | 6,793,550 - 10,943,300 |

`core` = ambiguous + no-word + complex + names; `core+marks` adds trailing marks; `everything` adds debris, tables and hyphen pairs.

Assumptions: low = 4.0 chars/token and no thinking tokens; high = 3.0 chars/token plus 150 thinking tokens per window; 50 output tokens per target; 650-token system prompt per request; 40 windows per request.

## Cost (USD), core scenario, low - high

Prices: <https://ai.google.dev/gemini-api/docs/pricing>. Batch API (50% of standard, 24 h target): <https://ai.google.dev/gemini-api/docs/batch-api>.

| Model | in / out per 1M (standard) | Standard | Batch |
|---|---|---:|---:|
| gemini-4-hydrogen | $1.50 / $7.50 | $32.43 - $60.50 | $16.22 - $30.25 |
| gemini-3.8-flash (to 31 Dec 2026) | $0.75 / $3.75 | $16.22 - $30.25 | $8.11 - $15.13 |
| gemini-3.8-flash (from 1 Jan 2027) | $1.50 / $7.50 | $32.43 - $60.50 | $16.22 - $30.25 |
| gemini-3.5-flash-lite | $0.30 / $2.50 | $9.63 - $18.69 | $4.81 - $9.35 |
| gemini-3.1-flash-lite | $0.25 / $1.50 | $6.19 - $11.73 | $3.10 - $5.87 |
| gemini-2.5-flash-lite | $0.10 / $0.40 | $1.85 - $3.37 | $0.92 - $1.69 |

### core+marks

| Model | Standard | Batch |
|---|---:|---:|
| gemini-4-hydrogen | $39.33 - $71.48 | $19.67 - $35.74 |
| gemini-3.8-flash (to 31 Dec 2026) | $19.67 - $35.74 | $9.83 - $17.87 |
| gemini-3.8-flash (from 1 Jan 2027) | $39.33 - $71.48 | $19.67 - $35.74 |
| gemini-3.5-flash-lite | $11.70 - $22.07 | $5.85 - $11.03 |
| gemini-3.1-flash-lite | $7.51 - $13.86 | $3.76 - $6.93 |
| gemini-2.5-flash-lite | $2.24 - $3.99 | $1.12 - $1.99 |

### everything

| Model | Standard | Batch |
|---|---:|---:|
| gemini-4-hydrogen | $65.73 - $100.44 | $32.87 - $50.22 |
| gemini-3.8-flash (to 31 Dec 2026) | $32.87 - $50.22 | $16.43 - $25.11 |
| gemini-3.8-flash (from 1 Jan 2027) | $65.73 - $100.44 | $32.87 - $50.22 |
| gemini-3.5-flash-lite | $19.94 - $31.03 | $9.97 - $15.52 |
| gemini-3.1-flash-lite | $12.65 - $19.48 | $6.33 - $9.74 |
| gemini-2.5-flash-lite | $3.70 - $5.60 | $1.85 - $2.80 |
