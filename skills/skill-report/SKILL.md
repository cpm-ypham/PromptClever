---
name: skill-report
description: Report how well the PromptClever skill router works — per skill nudged (file touched) / used, hints followed, /verify blocks on Stop, misses with their prompts and files — and propose file triggers for .claude/skills/triggers.json. Use when asked "how are the skills doing", "skill report", "does the router nudge the right skill", or weekly to tune triggers.
---

# /skill-report

```bash
PYTHONIOENCODING=utf-8 python .claude/promptclever/skills/skill-report/scripts/report.py [--days 7]
```

Then propose (do not apply without the user's OK) changes to `.claude/skills/triggers.json`:
- **miss** (code edited, no skill nudged / used) → which skill should have fired, and the `edit` / `new_file` / `read` path
  (or `edit_content`) that would catch it; no skill fits that work → nothing to add (or `_miss_ignore` when it never will);
- skill nudged often but rarely used → path too wide: narrow it, or the skill does not fit that work (fix the skill);
- prompts are not scored (prompt router removed 2026-12-03): `suggest` / `near` rows are history only, never add prompt words;
- many `/verify` give-ups → errors outside the change: name them, or tighten `verify.py --touched`.

Data: `.tmp/skill-router/metrics.jsonl` (events `nudge`, `suggest` / `near` (before 2026-12-03), `use`, `pass`, `block`, `give_up`, `miss`), `.tmp/skill-router.log` (misses, router errors).
