---
name: verify
description: Checks before reporting a change as done — forbidden patterns of .claude/rules.json on the added lines of every changed file (root repo + nested repos), BOM, tools index, docs-sync, stale paths, plus the project's own checks (config verify.plugin). Use at the end of every code change and as the last step of any skill that edits code.
---

# /verify

```bash
PYTHONIOENCODING=utf-8 python .claude/promptclever/skills/verify/scripts/verify.py            # all changed files (root + config verify.repos)
PYTHONIOENCODING=utf-8 python .claude/promptclever/skills/verify/scripts/verify.py <file> …   # only these files (every line checked)
```

- `E` = must fix before reporting done; `W` = read the line: fix it when it is new code, ignore when the line was only moved.
- Only ADDED lines are checked for patterns (old code in a touched file is not reported). Untracked files = every line.
- Paths matching config `verify.skip` skip the code checks; `.claude/` files (except `.claude/codebase/`) still get the BOM check, the rules whose `scope` names `.claude` and docs-sync.
- Core checks (each message names the command that fixes it): rule patterns of `.claude/rules.json` (`use: verify`); BOM (`verify.bom_suffixes`);
  `tools index` E = a tool in `.claude/promptclever/tools/` or a `verify.tools_dirs` folder named neither in CLAUDE.md, a `.claude/rules/` rule nor its folder's `README.md`, or a skill script not named in its skill;
  `docs-sync` W = a changed hook / tool / skill script / agent named by docs (CLAUDE.md, CLAUDE-ABOUT.md, READMEs, SKILL.md) none of which changed → update what the change made wrong (the Stop hook blocks once for it);
  `pc-naming` W (one line) = changed entries directly under `.claude/promptclever/{hooks,tools}/` not named `pc_<snake_case>` (file or folder) → rename (PromptClever README § Naming);
  `stale-path` W = a file git sees deleted / renamed away (any repo) still named in CLAUDE*.md / `.claude/**` (lines listed, + the same-name new file as "moved to …?"),
  or an added line of a changed CLAUDE*.md / `.claude` file naming a repo path (`.claude/` or a `verify.path_dirs` folder + extension) that does not exist → `claude/promptclever/kills/where/scripts/where.py <name>`.
- Project checks: config `verify.plugin` (a .py: `init` / `pre` / `per_file` / `after_files` / `post`), called at fixed points so their lines keep their place in the output.
- The script cannot open pages. After it passes, still run ≥ 2 test cases (happy path + edge); name them in the reply only when one fails.

Patterns come from `.claude/rules.json` (`use: verify`; other skills read their own `use`) — one source, each rule with `bad` / `good` examples
checked by `python .claude/promptclever/skills/verify/scripts/rules_lib.py --selftest` (also run by verify.py). New rule → `/learn`.
