# Measurements

Numbers behind the defaults. They come from one reference project (a PHP MVC code base, one user, Windows,
Claude Code 2.x) and are not a benchmark of other projects: re-measure on yours with the commands given.
How each rule works: `hooks/README.md`. History of changes: `CHANGELOG.md`.

## Hook latency

What the hooks add to a turn, as Claude Code recorded it (`durationMs` of each hook run in the transcripts):
`python .claude/promptclever/tools/pc_hooktime.py [--days N] [--all]`.

Reference project, 2026-12-07 (15 prompts, 103 tool calls with timings):

| | mean | median | P95 |
|---|---:|---:|---:|
| per tool call (PreToolUse + PostToolUse groups) | 270 ms | 168 ms | 1 033 ms |
| per prompt (every PromptClever hook of the turn) | 2.4 s | 2.2 s | 3.6 s |

| hook | event | median | P95 |
|---|---|---:|---:|
| `promptclever-where-hint.py` | PostToolUse (grep) | 669 ms | 1 545 ms |
| `pc_tokens.py` | Stop | 474 ms | 1 213 ms |
| `pc_budget.py` | PostToolUse | 166 ms | 309 ms |
| `pc_shell.py` | PreToolUse | 138 ms | 174 ms |
| `pc_edithint.py` | PostToolUse | 108 ms | 131 ms |

Limits: Claude Code records a hook run only when the hook printed something, so the fast silent path is missing
(per-hook numbers lean slow, sums lean low). Hooks of one event run in parallel: a call waits for the slowest of its
group, not the sum. The silent path is in `tests/run.py` (P95 per hook on fixtures, budget 50 ms for the plain
PreToolUse / PostToolUse hooks; Python start-up alone is ~20 ms).
A single dispatcher process for all hooks of an event was tried (2026-11-30): same wall time (1 845 → 1 926 ms over
8 cases), so it is not used.

## Guards (replays of past transcripts)

| rule | replay | result |
|---|---|---|
| shell guard: broken heredoc / here-string | all transcripts to 2026-11-30, 16 204 shell calls | 1 denied (the real hang), 0 false positives |
| `shell.deny_search` (schema dumps) | 2026-11-30, 18 444 calls | 138 denied, all table / column greps of the dumps |
| `shell.deny_decl` (declaration greps) | all transcripts to 2026-12-07, 21 030 calls | 2 898 matched (≈ 14 %); default is now `warn`, `deny` only per project |
| `shell.deny_name` (plain-name greps) | 2026-12-03 → 07, 2 556 distinct calls | 48 denied, each checked against a real `grep -rnF`: 0 missing lines |
| script-edit hint | 7 days to 2026-12-01, 4 385 shell calls | 368 warned (8.4 %); sample of 14: 12 real, 2 partly |
| call budget `split` note | 60 sessions / 430 edit messages | 35 notes; single-Edit note 6 right / 2 noise |

Replay commands: `pc_budget.py --replay`, `pc_edithint.py --replay`, `tests/harvest.py` (real calls → anonymised
fixtures), `pc_grepbench.py`.

## Removed after measuring

| feature | measured | decision |
|---|---|---|
| `pc_what.py` prompt suggestions (UserPromptSubmit) | 2026-11-26 → 12-03: 7 of 103 suggestions followed; lookup on 14 % of 300 prompts, 16 % of hinted files used, no search saved | removed 2026-12-03 |
| trimmed context | 17/20 correct vs 20/20, × 2 tokens | rejected |
| prompt → file ranking (BM25) | loses to popularity / session-carry baselines | rejected |
| auto `/clear` | off since 2026-12-07 (`AUTO_CLEAR = False` in `pc_tokens.py`) | the "/clear NOW" warning stays |
