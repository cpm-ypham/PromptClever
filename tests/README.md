# PromptClever tests

`python tests/run.py` (from the core folder) runs every case of `fixtures/*.json` against the hooks, plus the installer
cases, in a throwaway project: its own copy of the core, its own `.claude/promptclever.json`, its own Claude Code
config dir (`CLAUDE_CONFIG_DIR`). No real transcript, credential or project file is read; the same run works on
Windows, Linux and macOS (CI: `.github/workflows/test.yml`).

Options: `--only <text>` · `--runs N` (timing runs, P95; default 5) · `--strict-latency` (a P95 over budget fails) ·
`--json <file>` (results, also read by `tools/pc_report.py --tests`).

`tools/pc_prompt` (also in CI): `python -m unittest discover -s tests -p "test_*.py"` (suggest server: Host, Origin,
token, Content-Type, endpoint `https://` rule, `/ping` proof) · `node tests/pc_prompt.test.js` (endpoint check of
`translate.js`; `claude-patch.js` on a fake Claude Code `extension.js` in a temp home: one-port CSP, `pts=` / `ptk=`,
idempotent, undo, removal of an earlier patch).

## A case

```json
{"name": "heredoc without terminator → deny", "hook": "hooks/pc_shell.py", "budget": "normal",
 "config": {}, "files": {"src/a.py": "…"}, "transcript": [{"type": "user", …}],
 "payload": {"tool_name": "Bash", "tool_input": {"command": "…"}},
 "expect": {"decision": "deny", "contains": ["<<PY"]}}
```

- `payload`: the hook's stdin; `{ROOT}` = the temp project path; `transcript` rows are written to a `.jsonl` (compact
  JSON, as Claude Code writes it) and set as `transcript_path`.
- `expect`: `exit` (default 0) · `decision` `deny` / `ask` / `null` · `silent` · `contains` / `not_contains` (stdout) ·
  `context` (additionalContext) · `files` {path: text it must contain}. Any Traceback or non-JSON `{…` stdout fails.
- Every deny rule gets both a case that must block (false negative guard) and one that must pass (false positive guard).

A subagent call: `"subagent": {"id", "rows", "via": "path" | "agent_id"}` writes its transcript under
`<transcript>/subagents/agent-<id>.jsonl`; the payload gets that path, or `agent_id` next to the session transcript.

## Real-transcript regression (`harvest.py`)

`python tests/harvest.py [--sessions 80] [--per 15] [--write]` takes the heredoc / here-string / declaration-grep
calls of the newest sessions, sanitizes them (heredoc bodies → `x`; paths → `p1.php`, `d1/`; every other word →
`n1` … except command names, option names and keywords; long numbers / hex removed; project root dropped), keeps a
case only when the current hook decides the sanitized call like the original, and writes
`fixtures/real_shell.json` (expected = today's decision). It also prints how the hook's decisions changed against the
ones recorded in the transcripts. Review the file before a commit: it is published with the core.

## Latency budgets (P95, ms)

| budget | ms | hooks |
|---|---|---|
| normal | 50 | pure input checks (pc_shell, pc_reminder, pc_edithint) |
| fs | 150 | reads files / the transcript tail (pc_scope, pc_budget, pc_router tool) |
| code | 300 | code lookups (where hint) |
| stop | 2000 | Stop / PreCompact (pc_tokens, pc_router stop, pc_handoff) |

Times include Python start-up (printed first; ~20-40 ms) and the runner `install/.claude/hooks/promptclever-run.py`
(env `PROMPTCLEVER_CORE` = this core), as Claude Code pays both on every hook. Override per project:
config `tests.budgets`. Over budget = `SLOW` in the output, a failure only with `--strict-latency`.

## Before editing a hook

`tools/pc_hooktest.py --save` (live regression on the project's own transcript) before, then `tests/run.py` and
`pc_hooktest.py` after. A new deny rule or option → add its block / pass cases here.
