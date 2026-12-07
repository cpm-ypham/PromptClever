---
description: Install, check, update or roll back PromptClever in this project (config, hook runners, hooks in .claude/settings.json, skills). Backup + rollback built in.
argument-hint: "[check | dry | rollback]"
allowed-tools: Bash(python:*), Bash(python3:*)
---

Run the PromptClever installer of this plugin for the current project and report its output.

Script: `${CLAUDE_PLUGIN_ROOT}/tools/pc_setup.py` (if that placeholder was not replaced, use the path printed by the
`PromptClever setup:` line of this session's start, or `.claude/promptclever/tools/pc_setup.py` when the project has a
core copy). Interpreter: `python`, else `python3`. Run from the project root.

Argument `$ARGUMENTS`:

- empty → `pc_setup.py --install` (copies the core to `.claude/promptclever`, adds what is missing; existing values and
  project files are never overwritten; backup in `.tmp/pc_setup-backup/`)
- `dry` → `pc_setup.py` (lists what it would add, writes nothing)
- `check` → `pc_setup.py --check` (exit 1 when something is missing or stale)
- `rollback` → `pc_setup.py --rollback` (restores the latest backup)

Show the script output as is (one line per item). After an install that changed something, tell the user to start a
new Claude Code session: hooks load only at session start. On a `conflict:` or `error:` line, show it and stop; do not
edit the files yourself.
