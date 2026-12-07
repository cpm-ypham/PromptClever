# Contributing

For users: [README.md](README.md). Numbers behind each default: [MEASUREMENTS.md](MEASUREMENTS.md).

## Layout

```
.claude-plugin/plugin.json   plugin manifest (skeleton)
hooks/                       hook scripts + README.md (what each does, how it was measured)
tools/                       self-measure and support tools + README.md (options, output); tools/pc_claude.py = the only
                             module reading Claude Code's own files (transcripts, credentials, usage API, hook JSON)
tests/                       run.py + fixtures/*.json: every hook in a temp project (no real data), result + P95 latency;
                             CI on Linux / macOS / Windows (.github/workflows/test.yml)
skills/<name>/               generic skills (SKILL.md + scripts/): the source; tools/pc_skills.py copies each SKILL.md
                             into the project's .claude/skills/<name>/ (SessionStart --sync), where Claude Code finds skills
install/<path>              every file PromptClever needs outside the core, at its project path (.claude/promptclever.json,
                             .claude/pc_prompt.json, .claude/hooks/promptclever-*.py): only what the core owns
                             first (its code, the schema of its config); tools/pc_setup.py puts them in place (json:
                             missing keys only; code: marked copy, updated). Project data written while working
                             (rules.json by /learn, reminders.json, skills/triggers.json) is never shipped: the core
                             runs without it and the writer creates it
tools/pc_scan.py         folder / file-type statistics (SQLite cache)
tools/pc_version.py      automatic SemVer patch + tag on every commit (0.1.1, 0.1.2 …)
tools/pc_autoclear/      VS Code extension: auto /clear in the same panel
tools/pc_prompt/         VS Code extension + CLI: Vietnamese prompt → English (endpoint set by the user, 0 AI token), reply → Vietnamese
```

## Naming

Every entry directly under `hooks/` and `tools/` (file or folder, except `README.md` and the plugin's `hooks/hooks.json`, a fixed name) is named `pc_<snake_case>`
(`pc_router.py`, `pc_handoff.py`, `pc_reminder.py`, `pc_autoclear/`): the prefix tells PromptClever apart
from a project's own hooks / tools, and one style for all keeps every script importable (a `-` cannot be imported).
VS Code extension ids (`local.claude-autoclear`) are not file names and keep their id.

The project's `verify` step warns (`pc-naming`) on a changed entry that does not match `pc_[a-z0-9_]+`.

## Status

Extracted from a real project (a PHP MVC app); the project still wires the hooks in its own
`.claude/settings.json` (`python -S "$CLAUDE_PROJECT_DIR/.claude/promptclever/hooks/<file>"`), and the project-specific parts
(code index, page checks, framework skills, rules) stay in that project's `.claude/` as an adapter.

Known: an installed plugin also lists its `skills/` (namespaced `promptclever:<name>`) next to the project copies.

Before a public release:

1. Done: project-specific values in one config file (`promptclever.json`): skill / verify script paths of
   `pc_router.py`, the schema-dump list of `pc_shell.py`, the transcript folder of `pc_rulesload.py`,
   the language of user-facing messages, correction / directive words per language (`tools/pc_words.py`).
2. Done: `hooks/hooks.json` (setup only; the other hooks run from settings.json, no double run), root from `CLAUDE_PROJECT_DIR` in `pc_setup.py`.
3. Ship the generic skills under `skills/` (done: `skill-report`, `token`, `tool`, `clean-tmp`, `learn`, `verify` with
   its project plugin from `.claude/promptclever.json` `verify.plugin`, `where` with its project provider), installed by
   `tools/pc_skills.py` (wired as a SessionStart hook: `--sync`). Project values of the moved skills: `tools/pc_config.py`.
4. Done: fixture tests `tests/run.py` (every hook in a temp project, false positive + false negative cases, installer
   install / rerun / broken JSON / rollback, P95 latency per hook vs budget), CI on Linux / macOS / Windows;
   installer preflight + backup + verify + rollback; Claude Code access behind `tools/pc_claude.py`; scope `mode: warn`;
   metrics + dashboard `tools/pc_report.py`; English messages of pc_tokens (project wording in config `tokens`);
   sanitized real-transcript regression fixtures (`tests/harvest.py` → `tests/fixtures/real_shell.json`); subagent
   calls checked by the scope guard. Left: a second project's numbers.
5. Done: versioning — every commit bumps the SemVer patch of `.claude-plugin/plugin.json` and is tagged `v<version>`
   (`tools/pc_version.py`; contributors run `python tools/pc_version.py --install-hook` once per clone, which also sets
   `push.followTags`, plus a commit-msg hook refusing an empty / "no message" message); the early "no message"
   commits are squashed. Left: move the experimental `tools/pc_prompt/` to its own repo (it patches the logged-in
   panel from this repo's files, see [PRIVACY.md](PRIVACY.md)).
