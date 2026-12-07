---
name: tool
description: Count how often each Claude Code tool (Bash, Read, Edit, Grep, Write, Agent, Skill …) was used in this project and what it cost — calls, errors, tool time (total / median / p90 / slowest calls), tokens each call adds to the context, tokens carried by later calls, API-equivalent $ — per tool and per label (command, file, skill), main agent + subagents. Use when asked "tool stats", "which tool costs most", "how often is each tool used", "tool time / tokens", or to check a hook / habit change on tool use.
---

# /tool

```bash
PYTHONIOENCODING=utf-8 python .claude/promptclever/skills/tool/scripts/tool.py [--days 7 | --from YYYY-MM-DD [--to YYYY-MM-DD]] [--session current|<id>] [--tool Bash] [--top 10] [--json]
```

Reads the transcripts of this project (no cache, ~2 s for a week). Prints three tables; read them once, then report.

| Column | Meaning |
|---|---|
| `calls` / `err` / `sub` | tool calls, failed results (`is_error`, incl. denied), of which by subagents |
| `time` / `med` / `p90` | tool_use → tool_result time. Includes waiting for a permission prompt (high `Edit` / `AskUserQuestion` time = the user, not the tool); parallel calls overlap |
| `tok/call` | tokens a call adds to the context: arguments + result + hook text it triggered. Measured from the context growth to the next API call (split by result size in a parallel batch); `measured %` in the header, the rest chars / 4 |
| `carried` | those tokens × every later API call of the thread until /clear or compaction — the real cost of a big result |
| `$` / `%$` | arguments as output + result cache write (1 h) + cache reads while carried; API list price, not the plan bill |

Labels: `Read <file>`, `Bash <first 2 words>` (leading `cd` / env assignments dropped), `Grep <pattern>`, `Skill <name>`, `Agent <type>`.

## Report (≤ 25 lines)

1. One line: calls, sessions, errors, tool time, $ (scope).
2. Small table of the top 5 tools by $ (calls, time, tok/call, $, %).
3. 2–4 findings ranked by $ or time, each with the number and the action, e.g. a label with high `carried`
   (big output kept for many calls → `head` / `offset/limit` / `/where`), many errors of one command, a slow command,
   many `sed -n` / `grep -n` reads where `/where` or Read with offset answers. Use `/token` for overall levers (context length, idle, quota).
4. Do not count permission waits as tool slowness; do not list every row.
