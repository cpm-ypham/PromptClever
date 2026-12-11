---
name: rule-prune
description: Monthly rule pruning — A/B benchmark (pc_abbench, real `claude -p` runs) of all rules vs one rule group removed (a `.claude/rules/<name>.md` file or a CLAUDE.md `<!-- ab:<id> -->` group), rotating through the groups; verdict KEEP / DROP? saved to a history, reminder moved 30 days on. Use when the `rule-prune` reminder is due, or when asked "prune rules", "is rule X still needed", "monthly rule bench".
---

# /rule-prune

```bash
S=.claude/promptclever/skills/rule-prune/scripts/rule_prune.py
PYTHONIOENCODING=utf-8 python $S list            # groups, KB, covering tasks, last verdict
PYTHONIOENCODING=utf-8 python $S run --dry       # plan of the next group (no cost)
PYTHONIOENCODING=utf-8 python $S run [GROUP] [--reps 2]   # paid: tasks × 2 arms × reps runs
```

1. `run --dry`, then `run` (no group = next: never tested first, then the oldest). Paid `claude -p` runs; unasked only when the reminder is due.
2. `KEEP` → report. `DROP?` → rerun the same group with `--reps 3`; still `DROP?` → propose the removal to the user (group, KB, both scores and $). Never delete or edit a rule yourself.
3. `no task` groups cannot be judged: list them; propose an abbench task only when asked.
4. Report ≤ 5 lines: group, verdict, score / $ on vs without, previous verdict, next due.
