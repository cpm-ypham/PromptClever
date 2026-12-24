"""Audit trail of PromptClever hook decisions: every deny / ask / warn / block a hook returns to Claude Code is one
JSON line in <project>/.tmp/promptclever-audit.jsonl, so a person can review what was blocked or flagged and why.

  import pc_audit                         (sys.path: .claude/promptclever/tools)
  pc_audit.log(hook, decision, payload, reason, **extra)
                                          append one row; never raises; config `audit: false` = off
  python .claude/promptclever/tools/pc_audit.py [--days 7] [--last 20] [--hook pc_shell] [--decision deny] [--json]
                                          counts per hook / decision / tool + the last rows (newest last)

Row: ts, hook, decision (deny | ask | warn | block), sid (8 chars), tool, input (≤ 300 chars), reason (≤ 500 chars),
plus the hook's own fields (e.g. mode, scope). Stdlib only; the hooks import it only on a decision (rare path).
"""
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import pc_config  # noqa: E402

FILE = os.path.join(pc_config.ROOT_S, '.tmp', 'promptclever-audit.jsonl')


def log(hook, decision, payload=None, reason='', **extra):
    if pc_config.get('audit', True) is False:
        return
    p = payload if isinstance(payload, dict) else {}
    ti = p.get('tool_input')
    row = {'ts': time.strftime('%Y-%m-%d %H:%M:%S'), 'hook': hook, 'decision': decision,
           'sid': str(p.get('session_id') or '')[:8], 'tool': p.get('tool_name') or '',
           'input': json.dumps(ti, ensure_ascii=False)[:300] if ti else '', 'reason': str(reason or '')[:500]}
    row.update(extra)
    try:
        os.makedirs(os.path.dirname(FILE), exist_ok=True)
        with open(FILE, 'a', encoding='utf-8') as f:
            f.write(json.dumps(row, ensure_ascii=False) + '\n')
    except (OSError, TypeError, ValueError):
        pass


def rows(days=7, hook=None, decision=None):
    since = time.strftime('%Y-%m-%d', time.localtime(time.time() - days * 86400))
    out = []
    try:
        with open(FILE, encoding='utf-8') as f:
            for line in f:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if (r.get('ts') or '') < since or (hook and r.get('hook') != hook) \
                        or (decision and r.get('decision') != decision):
                    continue
                out.append(r)
    except OSError:
        pass
    return out


def main(argv):
    if '-h' in argv or '--help' in argv:
        print(__doc__)
        return 0
    opt = lambda k, d: argv[argv.index(k) + 1] if k in argv and argv.index(k) + 1 < len(argv) else d  # noqa: E731
    days, last = int(opt('--days', 7)), int(opt('--last', 20))
    data = rows(days, opt('--hook', None), opt('--decision', None))
    if '--json' in argv:
        print(json.dumps(data[-last:] if last else data, ensure_ascii=False, indent=1))
        return 0
    rel = os.path.relpath(FILE, pc_config.ROOT_S).replace('\\', '/')
    if not data:
        print(f'No hook decision in the last {days} days ({rel}).')
        return 0
    count = {}
    for r in data:
        k = (r.get('hook', ''), r.get('decision', ''), r.get('tool', ''))
        count[k] = count.get(k, 0) + 1
    print(f'Hook decisions, last {days} days ({rel}): {len(data)}')
    print('| hook | decision | tool | n |\n|---|---|---|---:|')
    for (h, d, t), n in sorted(count.items(), key=lambda kv: -kv[1]):
        print(f'| {h} | {d} | {t or "—"} | {n} |')
    if last <= 0:
        return 0
    print(f'\nLast {min(last, len(data))}:')
    for r in data[-last:]:
        what = (r.get('input') or '').replace('\n', ' ')[:120]
        print(f"- {r.get('ts')} {r.get('hook')} {r.get('decision')} {r.get('tool') or ''} {what}\n"
              f"  why: {(r.get('reason') or '').splitlines()[0][:200] if r.get('reason') else ''}")
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
