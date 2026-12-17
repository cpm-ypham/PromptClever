---
name: token
description: Analyse the Claude Code token log of this project (last N days, main agent + subagents) and give a short report — where the money goes, 3–5 concrete actions ranked by $ saved (when to /clear, which files / commands bloat the context, idle breaks, output size, baseline context, subagents, wasted calls), trend vs the previous run, plan quota; plus a stored history table per day / week / month (sessions, prompts, calls, $ per token type). Use when asked "cost last week", "token stats per week / day / month", "number of sessions, prompts", "analyse tokens", "optimise tokens", "too many tokens", "cost report", "token log", or weekly.
---

# /token

```bash
PYTHONIOENCODING=utf-8 python .claude/promptclever/skills/token/scripts/analyze.py [--days 7]
```

The script prints a JSON digest (numbers already computed, API list price, not the plan bill) and saves the run to
`.tmp/token/last.json` (the next run shows it as `previous`). Read it once, then write the report — never paste the JSON.
Per-transcript facts are cached in `.tmp/token/files.json` (key: file size + mtime): only new / changed transcripts are parsed (≈ 0.3 s warm vs ≈ 3 s cold).

## History table (per day / week / month)

"cost last week", "compare weeks", "sessions / prompts count", "token stats per day / month" → no digest, print the stored table:

```bash
PYTHONIOENCODING=utf-8 python .claude/promptclever/skills/token/scripts/history.py [--by day|week|month] [--last N] [--week-start mon..sun]
  [--from YYYY-MM-DD --to YYYY-MM-DD] [--cols all|sessions,prompts,calls,…] [--refresh] [--json]
```

Finished days are stored in `.tmp/token/daily.json` (keep: transcripts are deleted after ~30 days, the store is the only history);
a run parses only transcripts changed since the last stored day (≈ 0.2 s). Columns: sessions (distinct), prompts (one Enter = one),
API calls, subagent calls / $, tool calls, active days, $ and tokens per type (cache read / write, input, output), $ per day / prompt,
calls per prompt, $ per model family — full list in `--help`. Show the table as printed (markdown), no report.

## Digest → meaning

| Key | What it measures | Action it points to |
|---|---|---|
| `money` | $ per token type. `cache_read` = context re-read by every call, `cache_write` = new content written (×2 for 1 h cache), `output` = answers + thinking + code written | the biggest type decides which lever matters |
| `levers.long_context` | cache read above a fresh session + handoff, on calls with context > 130k (upper bound of the saving) | `/clear` (handoff is automatic) when a task ends or context passes ~130k; one task per session |
| `levers.idle_rewarm` | cache re-written after a pause > 1 h (TTL) | before a long break: finish + `/clear` (cheap restart) instead of returning to a 130k+ context |
| `levers.carry` | big tool results (≥ 2.5k tokens) × calls that re-read them until /clear | the named file / command: Read with `offset/limit`, `Grep -n` + `head_limit`, `/where` instead of reading `project.sql` / big models, trim Bash output (`| head`, `tail`) |
| `levers.reread` | same file Read again without an edit in between | trust the earlier read |
| `levers.baseline` | context of the first call of a session (system prompt + CLAUDE.md + always-loaded rules + hooks) | trim always-loaded text; only the repo's share is cuttable (rest = Claude Code system prompt + tool schemas): saving = `pc_baseline.py` `unused` items (upper bound), path rules → `pc_rulesload.py` |
| `levers.output` | output $ and the longest turns | edits as diffs (Edit, not Write of a whole file), shorter replies, lower effort for simple tasks |
| `levers.subagents` | subagent $ vs the same work inline | subagents cheaper (`usd < inline_usd`) → keep using them for big reads; dearer → do it inline |
| `turn_stats.waste_tags` | `serial` read-only calls in a row, `error` failed calls, `reread`, `big`, `diag` (many calls, no edit) | batch independent reads in one call; detail per turn: `python .claude/promptclever/tools/pc_waste.py` |
| `top_turns` | costliest turns with prompt, calls, context at the end | name the pattern (one long session, huge output, many calls) |
| `quota` | plan, used %, `full_week_usd` (100% of the week ≈ $ API), `plan_ratio`, `fit_*` quota weights | translate the saving into quota %: saving $ / full_week_usd × 100 |

## Report (≤ 35 lines)

`token` without slash (+ `--` options) never reaches you: hook `pc_reminder.py` prints this script's output to the user.
`/token [question]` reaches you: run the script, then answer the question / analyse deeper with the digest and rules below.

Default: run `PYTHONIOENCODING=utf-8 python .claude/promptclever/skills/token/scripts/token_report.py [--days 7] [--weeks 6]`
(the whole report below, computed, Vietnamese; no digest read) and show its output as printed. Add at most 3 lines only for what
it cannot know (why a top turn was unusual). The rules below define what the script prints; use them by hand only when asked for a deeper analysis.

1. **Kết luận 1–2 câu**: total $ / ngày, **$ / lượt** (`turn_stats.avg_usd` — the user's key efficiency metric: cost grows with work, $ / lượt shows waste), % quota tuần, the single biggest cause (with its share).
2. **3–5 lời khuyên, xếp theo $ tiết kiệm**. Each one:
   - the evidence in numbers from the digest (e.g. "44 phiên vượt 150k, max 615k → $96 đọc lại ngữ cảnh"),
   - why it costs (one sentence, in plain words),
   - the concrete action: a habit at a moment ("khi …, làm …"), a command, or the file / setting to change,
   - estimated saving: $ / tuần and ≈ % quota tuần. Say "tối đa" for upper bounds (`long_context`).
3. **Xu hướng** (when `previous` exists): $ / ngày, $ / lượt (`previous.turn_avg_usd`) and each lever vs last run, one line.
   Then always the weekly table, as printed by
   `history.py --by week --last 6 --cols prompts,tok_pp,cr_pp,out_pp,calls_pp,per_prompt`, + 1–2 lines: trend of tokens / prompt and its cause (calls / prompt, cache read); flag a partial current week.
4. **Một việc tôi có thể làm ngay** (optional): a change to a hook threshold, a rule, a tool — only proposed; apply after the user's OK.

Rules:
- Skip a lever worth < $1 / week or < 2% of the total; never list every key.
- Besides the weekly table, one small table at most; no raw JSON, no list of timestamps.
- Advice must be actionable by the user or by me in this repo. Do not advise what a hook already does
  (auto `/clear` + handoff in `pc_tokens.py`) — instead say whether it fired
  enough (e.g. long sessions still exist → threshold too high, or the auto clear was held).
- Prompts in `top_turns` are the user's own: quote at most a few words to name the turn.
- Estimates are API-price based; when `quota.fit_*` exists, note whether cache read weighs less in the quota
  (then `long_context` savings in quota are smaller than in $).
