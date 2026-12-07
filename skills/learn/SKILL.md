---
name: learn
description: Turn a user correction or a new project convention into something enforced — a checkable rule in .claude/rules.json (regex + bad / good examples, run by /verify and other skills reading rules.json), a prose rule in the project's rule files, or a memory note — and report where the codebase still breaks it. Use when the user corrects Claude ("that's wrong", "next time", "remember this rule", "always", "never", "let's agree on …") or states a new convention.
---

# /learn

## 1. Classify the correction (one or more)

| Kind | Goes to | Example |
|---|---|---|
| Code pattern a regex can see | `.claude/rules.json` (via `learn.py`; created by the first rule) | "never call eval()" → `no-eval` |
| Convention needing judgement / reasons | the project's prose rule file (project part below; none → `CLAUDE.md`) | a preferred function signature + why |
| Skill workflow change | that skill's `SKILL.md` / templates | a step the skill missed |
| How the user wants Claude to work (tone, scope, asking) | memory file + `MEMORY.md` line | "end replies with next step" |

A rule that exists only as memory but is checkable → also add it to `rules.json` (`origin: "memory <name>"`).

## 2. Checkable rule

```bash
PYTHONIOENCODING=utf-8 python .claude/promptclever/skills/learn/scripts/learn.py --id <kebab-id> --level E|W --regex '<regex>' \
  --msg '<what to write instead>' --bad '<the exact wrong line from this session>' --good '<the right line>' \
  [--scope '<path regex>'] [--use verify] [--doc <prose rule file>] [--origin 'user YYYY-MM-DD']   # dry run
… --write                                                                                    # append + selftest
python .claude/promptclever/skills/learn/scripts/learn.py --scan <id>                                     # where it is broken now
```

- Defaults: `--scope` = config `learn.scope` (none → every file), `--use` = config `learn.use` (none → `verify`).
- `E` only when every match is wrong; otherwise `W`. `--use verify` = added lines of changed files; other skills read their own `use`.
- At least one `--good` that looks close to the bad line (the regex must not catch correct code).
- Pick the scope narrow (one folder, one file type) — fewer false hits.

## 3. Report

Rule id + level, where it was written, and the `--scan` count (files / group of config `learn.group_index`). Existing violations
are NOT fixed in the same change unless the user asks — offer it as the next step.
