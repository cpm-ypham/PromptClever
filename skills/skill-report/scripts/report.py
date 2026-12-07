"""How well the skill router works (skill /skill-report). Reads .tmp/skill-router/metrics.jsonl + .tmp/skill-router.log.

  python .claude/promptclever/skills/skill-report/scripts/report.py [--days 7]

Per skill: nudged (file touched) / used, and used-after-hint rate; /verify on Stop: pass / block / give up;
misses (code edited, no skill nudged / used) with their prompts and files → a file trigger (edit / new_file / read) to add
to triggers.json. `suggest` / `near` = prompt scoring of pc_what.py, removed 2026-12-03: only older events have them.
"""
import argparse
import collections
import datetime
import json
import pathlib
import sys

sys.stdout.reconfigure(encoding='utf-8')
ROOT = next((p.parent for p in pathlib.Path(__file__).resolve().parents if p.name == '.claude'), pathlib.Path.cwd())
METRICS = ROOT / '.tmp/skill-router/metrics.jsonl'
LOG = ROOT / '.tmp/skill-router.log'


def read(path):
    if not path.is_file():
        return []
    rows = []
    for line in path.read_text(encoding='utf-8').splitlines():
        try:
            rows.append(json.loads(line))
        except ValueError:
            pass
    return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--days', type=int, default=7)
    a = ap.parse_args()
    since = (datetime.datetime.now() - datetime.timedelta(days=a.days)).isoformat(timespec='seconds')
    rows = [r for r in read(METRICS) if r.get('t', '') >= since]
    if not rows:
        print(f'no router metrics in the last {a.days} day(s) ({METRICS.relative_to(ROOT)})')
    count = collections.Counter((r['e'], r.get('s', '')) for r in rows)
    skills = sorted({r.get('s') for r in rows if r.get('s') and r['e'] in ('suggest', 'nudge', 'use', 'near')})
    print(f'== skill router, last {a.days} day(s): {len(rows)} event(s)')
    print(f"  {'skill':12} {'suggest':>7} {'nudge':>6} {'used':>5} {'used w/o hint':>13} {'near':>5}")
    for s in skills:
        used = [r for r in rows if r['e'] == 'use' and r.get('s') == s]
        print(f"  {s:12} {count[('suggest', s)]:>7} {count[('nudge', s)]:>6} {len(used):>5} "
              f"{sum(1 for r in used if not r.get('suggested')):>13} {count[('near', s)]:>5}")
    print(f"  /verify on Stop: pass {count[('pass', 'verify')]}, block {count[('block', 'verify')]}, give up {count[('give_up', 'verify')]}")
    hinted = count[('suggest', '')] + sum(count[('suggest', s)] + count[('nudge', s)] for s in skills)
    used_after = sum(1 for r in rows if r['e'] == 'use' and r.get('suggested'))
    if hinted:
        print(f'  hints followed: {used_after}/{hinted} ({100 * used_after // hinted}%) — low = noisy triggers or skills not fitting')

    near = [r for r in rows if r['e'] == 'near']
    if near:
        print('\n== near misses (prompt scoring, removed 2026-12-03: history only, nothing to add):')
        for r in near[-15:]:
            print(f"  {r['s']:12} {r.get('prompt', '')[:110]}")
    misses = [r for r in rows if r['e'] == 'miss'] or [r for r in read(LOG) if r.get('at', '') >= since and 'files' in r]
    if misses:
        print('\n== misses (code edited, no skill suggested / nudged / used):')
        for r in misses[-15:]:
            print(f"  {' / '.join(p[:80] for p in r.get('prompts', []))}\n      files: {', '.join(r.get('files', [])[:5])}")
    errors = [r for r in read(LOG) if 'error' in r]
    if errors:
        print('\n== router errors:')
        for r in errors[-5:]:
            print('  ' + r['error'])


if __name__ == '__main__':
    main()
