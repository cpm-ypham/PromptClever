---
name: clean-tmp
description: Clean the .tmp/ scratch dir of this project — delete old caches, outputs, one-shot scripts and backups already covered by a commit in every repo, rotate the skill-router logs, keep everything a rule / skill / memory / settings names, and flag tools that live in .tmp but should move to .claude/tools/. Use when asked "dọn .tmp", "clean tmp", ".tmp đầy", "cleanup", or when .tmp grows past a few hundred MB.
---

# /clean-tmp

```bash
PYTHONIOENCODING=utf-8 python .claude/promptclever/skills/clean-tmp/scripts/clean.py [--days 7]            # dry run: report only
PYTHONIOENCODING=utf-8 python .claude/promptclever/skills/clean-tmp/scripts/clean.py --write [--also a b]  # delete (permanent)
```

1. **Dry run first**, read the report: totals per category, largest entries, `ASK`, `keep` (with who references it), `W` tools inside `.tmp/`.
2. **`ASK`** — never deleted without `--also <name>`:
   - modified < 24 h (likely work in progress of this or another session) → leave;
   - `> 50 MB`, git dir copies (`*.git.bak`) → tell the user what it is, delete only on their OK;
   - unreferenced script run in ≥ 3 sessions (usage from the transcripts) → promote it (below) or delete it if obsolete
     (a newer copy under `.claude/` with the same name is detected automatically and deleted as `superseded`).
3. **`W` tools referenced inside `.tmp/`** → promote: move to `.claude/tools/` (generic) or `.claude/skills/<skill>/scripts/` (used by one skill),
   fix `__DIR__` / `dirname()` / `parents[]` depth inside it, update every reference (rules-src → `python .claude/sync-module-rules.py --write`, skills, CLAUDE.md, memory, settings), run it once.
4. `--write` only after the dry run looks right. Report freed size + what was asked / promoted.

Rules of the script (`clean.py` docstring): top-level entries only, links never followed, nothing outside `.tmp/`;
backups (`*backup*`, `bak*`, `*.orig`, archives) go only when every repo (root, core, config `repos`) has a commit after the backup date;
a file named only by a script (its output path) is not a reference. Cache of the usage scan: `.tmp/clean-tmp/`.
