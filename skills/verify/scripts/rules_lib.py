"""Loader of .claude/rules.json (one source for /verify and /port patterns).

  from rules_lib import load_rules, match_rules
  python .claude/promptclever/skills/verify/scripts/rules_lib.py --selftest   # every bad must match, every good must not; exit 1 otherwise
  python .claude/promptclever/skills/verify/scripts/rules_lib.py --list       # id, level, use, scope
"""
import json
import pathlib
import re
import sys

ROOT = next((p.parent for p in pathlib.Path(__file__).resolve().parents if p.name == '.claude'), pathlib.Path.cwd())
RULES = ROOT / '.claude/rules.json'


def rules_data():
    """Content of rules.json; no file yet (a new project before its first /learn) = no rules."""
    if not RULES.is_file():
        return {'rules': []}
    return json.loads(RULES.read_text(encoding='utf-8'))


def load_rules(use=None):
    data = rules_data()
    rules = []
    for r in data['rules']:
        if use and use not in r.get('use', []):
            continue
        r = dict(r)
        r['_re'] = re.compile(r['regex'])
        r['_scope'] = re.compile(r.get('scope') or '.')
        rules.append(r)
    return rules


def match_rules(rules, rel_path, line):
    """Rules (in scope of rel_path) whose regex matches the line."""
    return [r for r in rules if r['_scope'].search(rel_path) and r['_re'].search(line)]


def selftest():
    errors = []
    ids = set()
    for r in rules_data()['rules']:
        rid = r.get('id', '?')
        if rid in ids:
            errors.append(f'{rid}: duplicate id')
        ids.add(rid)
        for key in ('id', 'level', 'use', 'regex', 'msg', 'bad'):
            if not r.get(key):
                errors.append(f'{rid}: missing {key}')
        try:
            rx = re.compile(r['regex'])
        except (re.error, KeyError) as e:
            errors.append(f'{rid}: bad regex {e}')
            continue
        for b in r.get('bad', []):
            if not rx.search(b):
                errors.append(f'{rid}: bad example NOT matched: {b}')
        for g in r.get('good', []):
            if rx.search(g):
                errors.append(f'{rid}: good example matched: {g}')
        if r.get('level') not in ('E', 'W'):
            errors.append(f'{rid}: level must be E or W')
    return errors


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8')
    if '--list' in sys.argv:
        for r in load_rules():
            print(f"{r['level']} {r['id']:24} {','.join(r['use']):12} {r.get('scope', '')}")
        sys.exit(0)
    errs = selftest()
    print('\n'.join(errs) or f'rules.json: {len(load_rules())} rules OK')
    sys.exit(1 if errs else 0)
