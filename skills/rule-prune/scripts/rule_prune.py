"""Monthly rule pruning: one rule group at a time, A/B of `on` (every rule) vs that group removed, via pc_abbench.

  python .claude/promptclever/skills/rule-prune/scripts/rule_prune.py list
  python .claude/promptclever/skills/rule-prune/scripts/rule_prune.py next
  python .claude/promptclever/skills/rule-prune/scripts/rule_prune.py run [GROUP] [--reps 2] [--model sonnet] [--budget 1.5]
                                                                         [--jobs 2] [--dry]

Groups: each `.claude/rules/<name>.md` (arm `norule:<name>`) + each CLAUDE.md mark `<!-- ab:<id> -->` (arm `nomd:<id>`).
Covering tasks (abbench tasks): rule without `paths` / CLAUDE.md mark → every task; rule with `paths` → tasks whose
`copy` paths hold a file matching one of its globs. A group no task covers cannot be judged: listed as `no task`.
list   group, KB, covering tasks, last test (date, verdict).
next   the group to test: covered, never tested first, then the oldest test; tie → the largest file.
run    GROUP (default: `next`) → pc_abbench run --arms on,<arm> --task <covering tasks> --reps N; then the verdict:
         KEEP  score rate without the group < with it (the rule helps), or $ without it > +10% (the rule saves $)
         DROP? score rate not lower and $ not more than +10% (candidate; confirm with a second run, --reps 3)
       Appends the result to config `rule_prune.state` (default `.claude/rule-prune.json`) and moves the
       `.claude/reminders.json` entry `rule-prune` 30 days on (created when missing). --dry = plan only, nothing saved.
Never deletes a rule: a DROP? confirmed twice is proposed to the user.
"""
import datetime
import json
import os
import re
import sys
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[3] / 'tools'
sys.path.insert(0, str(TOOLS))
import pc_abbench  # noqa: E402
import pc_config  # noqa: E402

sys.stdout.reconfigure(encoding='utf-8', errors='replace')
ROOT = pc_config.ROOT
STATE = ROOT / pc_config.get('rule_prune.state', '.claude/rule-prune.json')
REMINDERS = ROOT / '.claude' / 'reminders.json'
COST_TOL = 1.10
DAYS = 30


def glob_re(glob):
    """`**` = any depth (incl. none), `*` = one path part."""
    out, i = '', 0
    while i < len(glob):
        if glob.startswith('**/', i):
            out, i = out + '(?:.*/)?', i + 3
        elif glob.startswith('**', i):
            out, i = out + '.*', i + 2
        elif glob[i] == '*':
            out, i = out + '[^/]*', i + 1
        else:
            out, i = out + re.escape(glob[i]), i + 1
    return re.compile(out + r'\Z')


def rule_paths(path):
    """`paths` of the frontmatter (JSON list, may wrap lines); None = always loaded."""
    text = path.read_text(encoding='utf-8')
    m = re.match(r'---\n(.*?)\n---', text, re.S)
    p = m and re.search(r'^paths:\s*(\[.*?\])', m.group(1), re.S | re.M)
    return json.loads(p.group(1).replace('\n', ' ')) if p else None


def task_files(task, cache={}):
    key = task['id']
    if key not in cache:
        files = []
        for rel in task.get('copy') or []:
            src = ROOT / rel
            if src.is_file():
                files.append(rel)
            for d, _, names in os.walk(src):
                files += [Path(d, n).relative_to(ROOT).as_posix() for n in names]
        cache[key] = files
    return cache[key]


def groups():
    tasks, _ = pc_abbench.load_tasks()
    out = []
    for f in sorted((ROOT / '.claude' / 'rules').glob('*.md')):
        globs = rule_paths(f)
        if globs is None:
            cover = [t['id'] for t in tasks]
        else:
            res = [glob_re(g) for g in globs]
            cover = [t['id'] for t in tasks if any(r.match(x) for x in task_files(t) for r in res)]
        out.append({'group': f.stem, 'arm': f'norule:{f.stem}', 'kb': round(f.stat().st_size / 1024, 1), 'tasks': cover})
    md = ROOT / 'CLAUDE.md'
    if md.is_file():
        lines = md.read_text(encoding='utf-8').splitlines(True)
        for mid in sorted(set(re.findall(r'<!-- ab:([\w-]+) -->', ''.join(lines)))):
            size = sum(len(x.encode()) for x in lines if f'<!-- ab:{mid} -->' in x)
            out.append({'group': f'md:{mid}', 'arm': f'nomd:{mid}', 'kb': round(size / 1024, 1),
                        'tasks': [t['id'] for t in tasks]})
    return out


def load_state():
    return json.loads(STATE.read_text(encoding='utf-8')) if STATE.is_file() else []


def last_tests():
    last = {}
    for r in load_state():
        last[r['group']] = r
    return last


def pick(gs, last):
    cands = [g for g in gs if g['tasks']]
    cands.sort(key=lambda g: (last.get(g['group'], {}).get('date', ''), -g['kb']))
    return cands[0] if cands else None


def cmd_list(argv):
    gs, last = groups(), last_tests()
    print(f"{'group':<28}{'KB':>6}  {'last test':<24}tasks")
    for g in gs:
        t = last.get(g['group'])
        lt = f"{t['date']} {t['verdict']}" if t else '-'
        print(f"{g['group']:<28}{g['kb']:>6}  {lt:<24}{','.join(g['tasks']) if g['tasks'] else 'no task'}")
    return 0


def cmd_next(argv):
    g = pick(groups(), last_tests())
    print(f"{g['group']} ({g['kb']} KB, {len(g['tasks'])} task(s))" if g else 'no group with a covering task')
    return 0 if g else 1


def summarize(rows):
    rs = [r for r in rows if not (r['error'] and not r['cost'])]
    score, of = sum(r['score'] for r in rs), sum(r['of'] for r in rs)
    return {'runs': len(rs), 'rate': round(score / of, 3) if of else 0, 'score': f'{score}/{of}',
            'cost': round(sum(r['cost'] for r in rs), 2), 'turns_med': pc_abbench.med([r['turns'] for r in rs])}


def verdict(on, off):
    if not on['runs'] or not off['runs']:
        return 'NO DATA'
    if off['rate'] < on['rate'] or off['cost'] > on['cost'] * COST_TOL:
        return 'KEEP'
    return 'DROP?'


def move_reminder(today):
    items = json.loads(REMINDERS.read_text(encoding='utf-8')) if REMINDERS.is_file() else []
    due = (today + datetime.timedelta(days=DAYS)).isoformat()
    entry = next((x for x in items if x.get('id') == 'rule-prune'), None)
    if not entry:
        entry = {'id': 'rule-prune', 'say': 'Monthly rule pruning: run /rule-prune (A/B of the next rule group).',
                 'run': 'PYTHONIOENCODING=utf-8 python .claude/promptclever/skills/rule-prune/scripts/rule_prune.py run',
                 'then': 'the script moves this entry 30 days on; never remove it'}
        items.append(entry)
    entry['due'] = due
    REMINDERS.write_text(json.dumps(items, ensure_ascii=False, indent=1) + '\n', encoding='utf-8')
    return due


def cmd_run(argv):
    gs = groups()
    name = argv[0] if argv and not argv[0].startswith('--') else None
    g = next((x for x in gs if x['group'] == name), None) if name else pick(gs, last_tests())
    if not g:
        raise SystemExit(f'unknown group {name}' if name else 'no group with a covering task')
    if not g['tasks']:
        raise SystemExit(f"{g['group']}: no abbench task covers it → add one to the tasks file first")
    reps = pc_abbench.opt(argv, '--reps', '2')
    args = ['--arms', f"on,{g['arm']}", '--task', ','.join(g['tasks']), '--reps', reps]
    for o in ('--model', '--budget', '--jobs'):
        if pc_abbench.opt(argv, o):
            args += [o, pc_abbench.opt(argv, o)]
    past = {}
    for r in pc_abbench.read_jsonl('results.jsonl'):
        if r['arm'] == 'on' and r['cost']:
            past.setdefault(r['task'], []).append(r['cost'])
    est = sum(pc_abbench.med(past[t]) for t in g['tasks'] if t in past) * 2 * int(reps)
    unknown = [t for t in g['tasks'] if t not in past]
    print(f"group {g['group']} ({g['kb']} KB) → pc_abbench run {' '.join(args)}\nestimated ${est:.1f} "
          f"(median past `on` $ per task × 2 arms × {reps} reps){'; no past cost: ' + ','.join(unknown) if unknown else ''}")
    if '--dry' in argv:
        return pc_abbench.cmd_run(args + ['--dry'])
    before = {r.get('run') for r in pc_abbench.read_jsonl('results.jsonl')}
    pc_abbench.cmd_run(args)
    rows = [r for r in pc_abbench.read_jsonl('results.jsonl') if r.get('run') not in before]
    run_id = max((r['run'] for r in rows), default='')
    on, off = summarize([r for r in rows if r['arm'] == 'on']), summarize([r for r in rows if r['arm'] == g['arm']])
    v = verdict(on, off)
    today = datetime.date.today()
    state = load_state()
    state.append({'date': today.isoformat(), 'group': g['group'], 'arm': g['arm'], 'kb': g['kb'], 'run': run_id,
                  'reps': int(reps), 'tasks': g['tasks'], 'on': on, 'without': off, 'verdict': v})
    STATE.write_text(json.dumps(state, ensure_ascii=False, indent=1) + '\n', encoding='utf-8')
    due = move_reminder(today)
    prev = [r for r in state[:-1] if r['group'] == g['group']]
    print(f"\nverdict {g['group']}: {v}  (on score {on['score']} ${on['cost']} · without {off['score']} ${off['cost']})"
          f"{'  previous: ' + prev[-1]['date'] + ' ' + prev[-1]['verdict'] if prev else ''}")
    print(f'saved → {STATE.relative_to(ROOT).as_posix()}; next run due {due}')
    return 0


def main(argv):
    if not argv or argv[0] in ('-h', '--help'):
        print(__doc__)
        return 0
    return {'list': cmd_list, 'next': cmd_next, 'run': cmd_run}.get(argv[0], lambda a: print(__doc__) or 2)(argv[1:])


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
