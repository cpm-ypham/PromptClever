"""Measure what path-scoped rules (.claude/rules/*.md `paths`) cost per session, on real transcripts.

Replays every Read / Edit / Write file path of the last N main sessions against the CURRENT rule globs: a rule
loads once per session, at the first matching file, then rides in every later API call (cache read).
Run it before and after changing rule `paths` → before / after on the same history.

  python .claude/promptclever/tools/pc_rulesload.py                 # last 20 sessions, totals + top rules + top triggers
  python .claude/promptclever/tools/pc_rulesload.py --last 50 --json

Columns: KB loaded (sum of rule sizes) · carried k = KB x later API calls / 4 (tokens re-sent, estimate).
Always-loaded rules (no `paths`) are excluded: they cost the same whatever is read.
"""
import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import pc_config  # noqa: E402
ROOT = pc_config.ROOT
RULES = ROOT / '.claude' / 'rules'
FM_RE = re.compile(r'\A---\n(.*?)\n---\n', re.S)
TOUCH = {'Read', 'Edit', 'Write', 'MultiEdit', 'NotebookEdit'}


def glob_re(glob):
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


def load_rules():
    rules = {}
    for path in sorted(RULES.glob('*.md')):
        text = path.read_text(encoding='utf-8')
        match = FM_RE.match(text)
        if not match:
            continue  # always loaded
        paths = next((json.loads(line.split(':', 1)[1]) for line in match.group(1).splitlines()
                      if line.startswith('paths:')), None)
        if paths:
            rules[path.name] = (len(text.encode('utf-8')), [glob_re(g) for g in paths])
    return rules


def rel(file_path):
    p = file_path.replace('\\', '/')
    root = str(ROOT).replace('\\', '/')
    return p[len(root) + 1:] if p.lower().startswith(root.lower() + '/') else None


def session(path, rules):
    """→ {rule: (size, later_calls, trigger)} for one transcript."""
    touches, calls = [], 0  # (call index, relative file)
    for line in open(path, 'rb'):
        if b'"type":"assistant"' not in line:
            continue  # cheap pre-filter: only assistant rows count (type re-checked below)
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if row.get('isSidechain') or row.get('type') != 'assistant':
            continue
        calls += 1
        for block in (row.get('message') or {}).get('content') or []:
            if isinstance(block, dict) and block.get('type') == 'tool_use' and block.get('name') in TOUCH:
                f = rel((block.get('input') or {}).get('file_path', ''))
                if f:
                    touches.append((calls, f))
    loaded = {}
    for idx, f in touches:
        for name, (size, globs) in rules.items():
            if name not in loaded and any(g.match(f) for g in globs):
                loaded[name] = (size, calls - idx, f)
    return loaded


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--last', type=int, default=20)
    ap.add_argument('--dir', default=None)
    ap.add_argument('--json', action='store_true')
    args = ap.parse_args()
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from pc_config import projects_dir
    folder = Path(args.dir) if args.dir else projects_dir()
    files = sorted(folder.glob('*.jsonl'), key=lambda p: p.stat().st_mtime, reverse=True)[:args.last]
    rules = load_rules()
    per_rule, triggers, rows = Counter(), Counter(), []
    for path in files:
        loaded = session(path, rules)
        kb = sum(s for s, _, _ in loaded.values()) / 1024
        carried = sum(s * later for s, later, _ in loaded.values()) / 4 / 1000
        rows.append({'session': path.stem[:8], 'rules': len(loaded), 'kb': round(kb, 1), 'carried_k': round(carried)})
        for name, (size, later, trig) in loaded.items():
            per_rule[name] += size * later / 4 / 1000
            triggers['/'.join(trig.split('/')[:3])] += size / 1024
    if args.json:
        print(json.dumps({'sessions': rows, 'per_rule_k': dict(per_rule)}, indent=1))
        return
    total = sum(r['carried_k'] for r in rows)
    print(f"{len(rows)} sessions  rules KB loaded {sum(r['kb'] for r in rows):.0f}  carried ≈ {total:.0f}k tokens"
          f"  (avg {total / max(len(rows), 1):.0f}k / session)")
    print('top rules (carried k): ' + ', '.join(f'{n} {v:.0f}' for n, v in per_rule.most_common(8)))
    print('top triggers (KB loaded): ' + ', '.join(f'{n} {v:.0f}' for n, v in triggers.most_common(6)))


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8')
    main()
