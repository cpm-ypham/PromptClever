# Changelog

Numbers behind each decision: `MEASUREMENTS.md`.

## 2026-12-10

- **Removed `pc_budget.py` and `pc_scope.py`** (hooks, setup entries, tests, config `scope`). `pc_abbench` 7 Nov–10 Dec:
  hooks `off` 3.44 tool calls / 4.51 turns per task vs `on` 4.00 / 5.11, score 97.4 % vs 96.6 %; `-pc_budget` 3 calls
  vs `on` 4, score 100 %; pc_budget was the largest hook context (254k chars / 7 days). `pc_scope` ran in `log` mode
  only (no effect on the model). Past-turn waste analysis stays in `tools/pc_waste.py`.
- **pc_budget**: big-result note back to Bash / PowerShell only; the Read / Grep / Glob notes (2026-12-03) did not
  cut later big results of the same tool (replay 200 transcripts: Read 15/34 after the note vs 19/44 before).

## 2026-12-07

- **README less dense**: English only, tables instead of long bullets ("What it does", privacy summary,
  troubleshooting), philosophy section (self-improving loop); Vietnamese → `README.vi.md`, full privacy text →
  `PRIVACY.md`, layout / naming / release status → `CONTRIBUTING.md`.
- **Standard plugin install**: `.claude-plugin/marketplace.json` (`/plugin marketplace add cpm-ypham/promptclever`,
  `/plugin install promptclever@promptclever`), `plugin.json` with author / homepage / repository / license / keywords,
  command `/promptclever:setup [dry|check|rollback]` (`commands/setup.md`, runs `tools/pc_setup.py`); the session-start
  report of `pc_setup.py --auto` names it.
- **Review 6 (docs, privacy)**: README sections "When to use / when not to use" and "Troubleshooting" (latency, hook
  not running, unexplained denies, conflicts with other plugins), `MEASUREMENTS.md` linked first; offline / air-gapped
  mode (config `offline: true` or env `PROMPTCLEVER_OFFLINE=1`: no network, no credentials, this project's transcripts
  only, in `tools/pc_claude.py`); audit trail of every hook decision → `.tmp/promptclever-audit.jsonl`,
  report `tools/pc_audit.py`; usage API stays off by default, stated as the only network call.
- **Fixes (review 4)**: CI lint clean again (`pc_hooktime.py` unused import); `pc_setup.py` rolls back when
  `pc_skills.py --write` fails and checks the skill copies after a write; one install flag in every message
  (`--install`); the `/where` hint after a grep is opt-in (config `where.hint: true`, ~0.7 s per grep);
  `pc_version.py --install-hook` sets `push.followTags`, so tags reach the remote; core skill descriptions in English
  only (project trigger phrases go in a description-only `.claude/skills-extra/<name>.md`).

- **Fixes (review 3)**: `pc_autoclear/build.py` installs the extension on macOS / Linux (no `shell=True` with a list);
  `pc_router.py` catches the `/verify` timeout, so state and block count are saved; hooks run with the Python found
  (`python` or `python3`), not a fixed `python`; one shared root (`pc_config.ROOT`, `CLAUDE_PROJECT_DIR`) in every
  hook and tool; `pc_setup.py --rollback` also restores the skill copies of `pc_skills.py`.
- **Generic**: correction / directive words per language in config (`tools/pc_words.py`) for `pc_waste.py` and
  `pc_handoff.py`; `scan.py` moved to `tools/pc_scan.py`; generic `pc_hooktest.py` fixtures.
- **Versioning**: `tools/pc_version.py` bumps the patch of `plugin.json` on every commit (SemVer: 0.1.0 → 0.1.1 → 0.1.2 …)
  and tags it `v<version>`; latency per prompt in Quick start; plugin / hooks descriptions match the behaviour.
- **Docs**: README starts with Quick start and a map of the docs; `hooks/README.md` opens with a table of every hook
  (event, effect, default, config); numbers moved to `MEASUREMENTS.md`, history to this file.
- **Latency**: `tools/pc_hooktime.py` reports hook time per hook, per tool call and per prompt from the `durationMs`
  Claude Code records.
- **Generic core**: the reference project's names, table prefix and paths removed from code and docs; English output
  for `pc_costbench.py`, token `history.py`, `pc_reminder.py`; explicit imports instead of `from … import *` in the
  `/where` scripts; pyflakes clean, run in CI.
- **Risk notices**: README "Privacy and risks"; `pc_prompt/install.js` needs `--accept-risks`; the usage API call of
  `pc_tokens.py` is off unless `tokens.usage_api: true`.
- **Safer defaults**: `pc_setup.py --auto` (plugin SessionStart) only reports, writes only with
  `setup.auto_write: true`; `shell.deny_decl` defaults to `warn` (every hit logged to `.tmp/shell.log`); the HTTP
  `/where` route of `pc_prompt/suggest_server.py` removed.
- **Install safety**: backup before write, `--rollback`, preflight (JSON parses, targets writable), integrity check
  after the write; `pc_scope.py` gets a `warn` mode; `tools/pc_claude.py` is the only reader of Claude Code's files;
  fixture tests + latency per hook (`tests/run.py`), CI on Linux / macOS / Windows.
- Auto `/clear` off (`AUTO_CLEAR = False`); the "/clear NOW" warning stays.

## 2026-12-06

- First public version: core hooks (skill router, call budget, shell guard, script-edit hint, `/verify` on Stop,
  turn tokens, handoff, reminders, scope guard), self-measure tools, generic skills, plugin skeleton, `install/` files.

## 2026-12-03

- Removed `pc_what.py` (prompt suggestions on UserPromptSubmit): 7 of 103 suggestions followed.
