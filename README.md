# PromptClever

[![test](https://github.com/cpm-ypham/PromptClever/actions/workflows/test.yml/badge.svg)](https://github.com/cpm-ypham/PromptClever/actions/workflows/test.yml)
[![Measured latency](https://img.shields.io/badge/measured%20latency-0.65%20s%2Fprompt%20%28median%29-blue)](MEASUREMENTS.md#hook-latency)
[![Replay-tested](https://img.shields.io/badge/replay--tested-21k%20shell%20calls-brightgreen)](MEASUREMENTS.md#guards-replays-of-past-transcripts)
[![License: MIT](https://img.shields.io/badge/license-MIT-yellow)](LICENSE)
[![Python stdlib only](https://img.shields.io/badge/python-stdlib%20only-3776AB?logo=python&logoColor=white)](#quick-start)

**Guards every step of the Claude Code agent loop, and turns every correction into a rule that stays.**

Tiếng Việt: [README.vi.md](README.vi.md)

Most Claude Code setups are prompts: rules the model may or may not remember. PromptClever moves what must happen
into hooks that the harness runs, and measures whether they help.

## What it does

| When | What happens |
|---|---|
| Before a call | blocks shell commands that hang (broken heredocs) and searches an index answers better |
| After a call | flags wasted calls (re-reads, split edits) with their $ cost; nudges the right skill |
| On Stop | runs your verify step; shows tokens and $ of the turn and of the 5 h / weekly quota |
| Across sessions | hands off the session's directives after `/clear` or compaction |
| Offline | measures itself on past transcripts: cost, waste, hook time before / after a change |

## Philosophy: a self-improving loop

`/learn` turns each user correction into a checkable rule. With transcript analysis, every session starts from the
lessons of the previous ones:

```
AI does the work
  → hooks watch and record (audit log, tokens, wasted calls)
  → errors and waste are analysed (pc_waste, pc_costbench, pc_audit, /skill-report)
  → rules are created or adjusted (/learn → rules.json, rules, hooks, skill triggers)
  → the next session is more efficient
  ↺ continuous improvement
```

A change stays only if the next measurement shows it paid off ([MEASUREMENTS.md](MEASUREMENTS.md) lists the
features removed because they did not).

## Quick start

As a Claude Code plugin, from the project:

```
/plugin marketplace add cpm-ypham/promptclever
/plugin install promptclever@promptclever
/promptclever:setup          # wires the hooks (backup first; `rollback` undoes it)
```

Without the plugin system, from the project root:

```
git clone https://github.com/cpm-ypham/promptclever.git .claude/promptclever
python .claude/promptclever/tools/pc_setup.py              # dry run: lists what it would add
python .claude/promptclever/tools/pc_setup.py --install    # apply (backup first; --rollback undoes it)
```

Then open a new Claude Code session (hooks load at session start). Guards start in a safe mode (notes, logs): switch
one to `deny` in `.claude/promptclever.json` only after its log shows it helps.

Needs: Python 3 as `python` (standard library only), git. Optional: [ripgrep](https://github.com/BurntSushi/ripgrep)
for a faster `/where`, Node.js for the VS Code extensions.

## Measured cost and results

On one reference project ([MEASUREMENTS.md](MEASUREMENTS.md) has the method):

| Metric | Value |
|---|---|
| Hook time per prompt | median 0.65 s · P95 3.4 s |
| Hook time per tool call | median 136 ms · P95 878 ms |
| Heredoc guard replay | 16 204 past shell calls: 1 real hang denied, 0 false positives |
| Plain-name grep guard | 48 denied, each checked against a real `grep -rnF`: 0 missing lines |

## Is it for you?

**Yes** if you use Claude Code daily on one project, pay per token or hit the quota, keep repeating the same
corrections, and have a verify step (lint, tests) that should run before "done".

**No** (or use the tools without hooks) if you use Claude Code rarely, latency matters more than cost, your policy
forbids reading `~/.claude` transcripts, or you need a supported product: this is extracted from one project.

## Privacy in short

| Feature | Default | Leaves your machine |
|---|---|---|
| Hooks and tools | on | nothing: read local files, write under `.claude/` and `.tmp/` |
| Usage API (`tokens.usage_api`) | off | one call to Claude's usage endpoint with your login token |
| `tools/pc_prompt/` translate box | not installed | your prompts, to the endpoint you set; patches the Claude Code extension |
| `"offline": true` | off | forces no network and no credentials read |

Every deny / warn / block is logged with its reason in `.tmp/promptclever-audit.jsonl` (`tools/pc_audit.py`).
Full detail, read before installing: [PRIVACY.md](PRIVACY.md).

## Daily use

- **Hooks** run on their own; their hints explain themselves.
- **Skills**: `/verify` before reporting done · `/where <term>` where a name / table / route is used · `/learn` turn a
  correction into a checked rule · `/token` cost report · `/tool` tool usage · `/rule-prune` monthly A/B of each rule group · `/skill-report` skill router quality ·
  `/clean-tmp` clean `.tmp/`.
- **Tools** (`tools/`, `--help` on each): `pc_waste.py`, `pc_costbench.py`, `pc_grepbench.py` self-measure ·
  `pc_report.py --html` before / after dashboard · `pc_blocks.py <file> [name]` exact code blocks.
- **VS Code extensions** (optional): `tools/pc_prompt/` Vietnamese prompt → English (see [PRIVACY.md](PRIVACY.md)
  first) · `tools/pc_autoclear/` auto `/clear`; each folder explains its install.

## Configure, update, uninstall

- **Configure**: `.claude/promptclever.json`; its `_doc` key explains each value. Keys left out keep their default.
- **Check / update**: `pc_setup.py --check` (exit 1 when stale) · `git -C .claude/promptclever pull` then
  `pc_setup.py --install` · pin a release with `git checkout v<version>`. As a plugin:
  `/plugin marketplace update promptclever`, then `/promptclever:setup`.
- **Uninstall**: remove the hooks containing `promptclever` from `.claude/settings.json`, then delete
  `.claude/promptclever/`, `.claude/hooks/promptclever-*.py`, `.claude/promptclever.json`, `.claude/pc_prompt.json`
  and the skill copies in `.claude/skills/`.

## Troubleshooting

| Problem | Do |
|---|---|
| Slow | `tools/pc_hooktime.py --days 7` per hook; usual causes: `where.hint` on, a large tree (`shell.deny_name.max_files`), antivirus scanning `python.exe` |
| A hook does not run | open a new session; `pc_setup.py --check`; `pc_hooktest.py`; `/hooks` lists what is wired; guards in `log` mode only write their log |
| Denied / Stop blocked, reason unknown | `tools/pc_audit.py`; set the guard to `mode: "warn"` / `"log"`, or add `pc:grep-ok` to one command; `/verify` blocks Stop at most 2× |
| Conflict with another plugin | hooks of one event run in parallel and one `deny` wins: check the other plugin with `/hooks`; `--install` never overwrites another tool's keys, `--rollback` restores the backup |

## Docs

| Read | For |
|---|---|
| [hooks/README.md](hooks/README.md) | every hook: event, effect, default, config |
| [tools/README.md](tools/README.md) | options and output of every tool |
| [MEASUREMENTS.md](MEASUREMENTS.md) | the numbers behind the defaults |
| [PRIVACY.md](PRIVACY.md) | privacy and risks in full |
| [CONTRIBUTING.md](CONTRIBUTING.md) | layout, naming, release status |
| [tests/README.md](tests/README.md) · [CHANGELOG.md](CHANGELOG.md) | fixture tests, latency budgets · what changed |
