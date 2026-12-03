# Public benchmark scorecard

12 synthetic submittals (2 fully clean), 42 planted errors, 154 clean look-alikes. Each submittal is run through the v1 drawing review and the v2 specification review with the same model; their comments are scored together against answer_key.json.

Caught: planted errors that got a comment. Wrong: comments that match no planted error (every comment on a clean submittal is wrong). Time and dollars are per submittal, averaged over the submittals run.

| Model | Caught | Wrong comments | Wrong on clean submittals | Misses by category | Seconds per submittal | Dollars per submittal |
|---|---|---|---|---|---|---|
| gemma3:4b | 30 of 42 | 69 | 20 | seq point 2, interlock 8, sensor count 2 | 134.5 | $0.0000 |

Caught by category (caught of planted):

| Model | tag | IO count | spare IO | index | seq point | interlock | sensor count |
|---|---|---|---|---|---|---|---|
| gemma3:4b | 8 of 8 | 4 of 4 | 5 of 5 | 5 of 5 | 2 of 4 | 2 of 10 | 4 of 6 |

Benchmark spend on Claude: $0.0000 (every call is in spend_ledger.jsonl). Prices from the Anthropic pricing page, checked 2026-12-03.

Run details, every comment and every miss: results/<backend>-<model>.json. Rebuild this file with tools/run_public_bench.py --score-only.
