# Measurements

Numbers behind the defaults. They come from one reference project (a PHP MVC code base, one user, Windows,
Claude Code 2.x) and are not a benchmark of other projects: re-measure on yours with the commands given.
How each rule works: `hooks/README.md`. History of changes: `CHANGELOG.md`.

## Hook latency

What the hooks add to a turn, as Claude Code recorded it (`durationMs` of each hook run in the transcripts):
`python .claude/promptclever/tools/pc_hooktime.py [--days N] [--all]`.

Reference project, 2026-12-08 → 10 (109 prompts, 287 tool calls with timings; `pc_shell.py` row from 2026-12-07):

| | mean | median | P95 |
|---|---:|---:|---:|
| per tool call (PreToolUse + PostToolUse groups) | 277 ms | 136 ms | 878 ms |
| per prompt (every PromptClever hook of the turn) | 1.0 s | 0.65 s | 3.4 s |

| hook | event | median | P95 |
|---|---|---:|---:|
| `promptclever-where-hint.py` | PostToolUse (grep) | 637 ms | 3 729 ms |
| `pc_tokens.py` | Stop | 282 ms | 454 ms |
| `pc_budget.py` | PostToolUse | 127 ms | 264 ms |
| `pc_shell.py` | PreToolUse | 138 ms | 174 ms |
| `pc_edithint.py` | PostToolUse | 113 ms | 139 ms |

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

## Latency changes 2026-12-07 (bench, same machine, median of 7 runs)

Each hook run as Claude Code calls it (one `python -S` process, hook JSON on stdin; Windows, Python 3.14);
before = the commit before, after = this change. Real per-prompt numbers above are re-measured with `pc_hooktime.py`
once enough prompts exist (reminder `latency-2026-12-07`).

| hook / step | before | after | change |
|---|---:|---:|---|
| where hint, term in the map (`getSetting`) | 498 ms | 378 ms | where.py in the hook process (no 2nd interpreter) |
| where hint, route (`setting/tool/log`) | 453 ms | 331 ms | same |
| where hint, unknown name (text pass only) | 566 ms | 455 ms | same |
| freshness check of the map (7 scopes, ~4 200 files) | 196 ms | 56 ms | `os.scandir` stat (Windows: no syscall per file) + stamp file instead of parsing 14 JSON files |
| `pc_tokens.py` Stop, usage fetch due | 1-2 s (real P95 1 213 ms) | 197 ms | `/api/oauth/usage` in a detached child; result shown next turn |
| `pc_tokens.py` Stop, no fetch | 183 ms | 178 ms | window sums compare ISO strings (identical totals on 9 572 calls) |
| `pc_handoff.py` Stop | 115 ms in the Stop group | 0 (background) | `"async": true` (writes a file, prints nothing) |

Not changed: a `pc_budget.py` matcher (the tools it skips are 2.5 % of 14 672 calls in 7 days); per-call hooks run
~20-75 ms in-process, the rest of the ~150 ms Claude Code records is process start-up by Claude Code on Windows.

Replay commands: `pc_budget.py --replay`, `pc_edithint.py --replay`, `tests/harvest.py` (real calls → anonymised
fixtures), `pc_grepbench.py`.

## where.py changes 2026-12-07 (bench, same machine, median of 7 runs)

`where.py <args>` as a CLI process; before = git HEAD of the core and the project plugin, after = this change.
Output identical in every case except `.ra--v1`, whose old output varied from run to run (see the last row).

| case | before | after | change |
|---|---:|---:|---|
| file name `project.sql` | 4.02 s | 0.62 s | `rg -l` finds the files holding the name (walk keeps order and skips); name regex only on the run of path chars around each hit, not on whole 4 MB one-line JSON files |
| path `app/project/model/setting/setting.php` | 6.42 s | 0.59 s | same |
| file name `aisle.css` | 0.73 s | 0.51 s | same |
| `--registry` | 4.47 s | 0.34 s | PHP blocks of all 76 `App::set()` sites in one PHP process (was one per site) |
| `--and store_id visit` | 1.74 s | 0.41 s | enclosing blocks only for the printed files (was every hit file of every term) |
| `--and setting store_id --in app/project` | 0.95 s | 0.35 s | same |
| `--rebuild` (map fresh) | 7.35 s | 0.42 s | merges the map only; full re-parse moved to `--rescan` (a scanner `VERSION` bump re-parses anyway) |
| table / column / model terms (`setting`, `store_id`, 3 terms in one call, `user_group`) | 0.15-0.45 s | 0.16-0.43 s | no change beyond noise (±0.07 s between two 15-run benches, sign flips) |
| `.ra--v1` (CSS class, text pass) | varied per run | stable | rg is multi-threaded: hit files now sorted by path before lists are cut |

## Removed after measuring

| feature | measured | decision |
|---|---|---|
| `pc_what.py` prompt suggestions (UserPromptSubmit) | 2026-11-26 → 12-03: 7 of 103 suggestions followed; lookup on 14 % of 300 prompts, 16 % of hinted files used, no search saved | removed 2026-12-03 |
| trimmed context | 17/20 correct vs 20/20, × 2 tokens | rejected |
| prompt → file ranking (BM25) | loses to popularity / session-carry baselines | rejected |
| resident where.py server (map kept in RAM, 127.0.0.1 socket) | 2026-12-07, 39 cases × 3 runs: median 0.268 → 0.202 s (−0.07 s / call), 39/39 same output, fresh after add / edit / delete; +50 MB resident, client 21 MB vs 45 MB per process; slow cases (file walk, text scan) not helped | rejected: gain ≪ a model turn, process lifecycle on Windows |
| auto `/clear` | off since 2026-12-07 (`AUTO_CLEAR = False` in `pc_tokens.py`) | the "/clear NOW" warning stays |
