Public benchmark

12 synthetic controls submittals with planted errors and an answer key, built only from public formats and
synthetic content (SOURCES.md). Ten carry 3 to 5 planted errors each; two are fully clean. Every submittal
also carries clean look-alikes a good reviewer must not flag.

submittals\PBnn_<system>\   one submittal: the v1 drawing review files (drawings.pdf, points.xlsx,
                            sequence.txt) and the v2 specification files (spec.txt,
                            submittal_sequence.txt, submittal_points.csv, drawing_list.csv)
answer_key.json            every planted error with its category and the comment anchors that catch it,
                           and every clean look-alike with the answer it should get
manifest.json              SHA-256 of every submittal file; the Claude backend runs on these folders
                           without --allow-cloud only while they match
results\                   one JSON per backend and model: every comment, catch, miss and wrong comment
SCORECARD.md               the table, rebuilt from results\ after every run
spend_ledger.jsonl         every Claude call the benchmark made: model, tokens, request ID and cost
runs\                      full run folders with prompts and replies (ignored by git)

Error categories: tag_mismatch, io_count_mismatch, spare_io_low, index_mismatch,
sequence_point_missing, interlock_missing, sensor_count_wrong.

Build and check (no model is called):
  .venv\Scripts\python.exe tools\make_public_bench.py           rebuild and freeze
  .venv\Scripts\python.exe tools\make_public_bench.py --check   files match the generator, and every code
                                                                finding is a planted error or a look-alike

Run and score:
  .venv\Scripts\python.exe tools\run_public_bench.py --backend ollama
  .venv\Scripts\python.exe tools\run_public_bench.py --backend claude --model claude-sonnet-5-5
  .venv\Scripts\python.exe tools\run_public_bench.py --all          gemma3:4b, Haiku, Sonnet, Opus in order
  .venv\Scripts\python.exe tools\run_public_bench.py --score-only   rebuild SCORECARD.md

Scoring: a comment that points at a planted error catches it (the first one only; later comments on the
same error are duplicates, not wrong). Any other comment is wrong, and every comment on a clean submittal
is wrong. The v2 anchor rules come from tools\score_v2.py, which is imported unchanged.
