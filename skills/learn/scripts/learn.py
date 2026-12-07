"""Add a machine-checkable rule to .claude/rules.json (skill /learn). Dry run by default.

  python .claude/promptclever/skills/learn/scripts/learn.py --id <kebab-id> --level E|W --regex '<py regex>' --msg '<fix hint>' \
      --bad '<line that must match>' [--bad …] --good '<line that must not match>' [--good …] \
      [--scope '<path regex>'] [--use verify,port] [--doc file.md] [--origin 'user YYYY-MM-DD'] [--write]
  python .claude/promptclever/skills/learn/scripts/learn.py --scan <id>       # current hits of an existing rule (whole files)

Steps: validate (regex compiles, every bad matches, no good matches, id unique) → count current hits in the project's code
(config .claude/promptclever.json `learn`: scan glob, suffixes, group_index = path part grouping the hits; a path containing
/.claude/ is never scanned) → with --write append to rules.json and re-run the selftest.
"""
import argparse
import json
import pathlib
import re
import sys

sys.stdout.reconfigure(encoding='utf-8')
CORE = pathlib.Path(__file__).resolve().parents[3]
sys.path.insert(0, str(CORE / 'tools'))
import pc_config  # noqa: E402  project root, .claude/promptclever.json
ROOT = pc_config.ROOT
RULES = ROOT / '.claude/rules.json'
SCAN = pc_config.get('learn.scan', '**/*')
SUFFIXES = tuple(pc_config.get('learn.suffixes', ['.py', '.php', '.js', '.ts', '.html']))
GROUP = pc_config.get('learn.group_index', 0)
sys.path.insert(0, str(CORE / 'skills/verify/scripts'))
from rules_lib import load_rules, rules_data, selftest  # noqa: E402


def scan(rule):
    rx, scope = re.compile(rule['regex']), re.compile(rule.get('scope') or '.')
    hits = {}
    for p in ROOT.glob(SCAN):
        if p.suffix not in SUFFIXES or not p.is_file():
            continue
        rel = p.relative_to(ROOT).as_posix()
        if '/.claude/' in rel or not scope.search(rel):
            continue
        n = sum(1 for line in p.read_text(encoding='utf-8', errors='replace').splitlines() if rx.search(line))
        if n:
            hits[rel] = n
    module = {}
    for rel, n in hits.items():
        group = rel.split('/')[GROUP] if len(rel.split('/')) > GROUP else rel
        module[group] = module.get(group, 0) + n
    print(f"current hits of [{rule['id']}]: {sum(hits.values())} line(s) in {len(hits)} file(s) — " + ', '.join(f'{m}: {n}' for m, n in sorted(module.items())))
    for rel, n in sorted(hits.items(), key=lambda x: -x[1])[:10]:
        print(f'  {n:4}  {rel}')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--scan')
    ap.add_argument('--id')
    ap.add_argument('--level', choices=['E', 'W'])
    ap.add_argument('--regex')
    ap.add_argument('--msg')
    ap.add_argument('--bad', action='append', default=[])
    ap.add_argument('--good', action='append', default=[])
    ap.add_argument('--scope', default=pc_config.get('learn.scope', ''))  # '' = every file
    use = pc_config.get('learn.use', ['verify'])
    ap.add_argument('--use', default=','.join(use) if isinstance(use, list) else use)
    ap.add_argument('--doc', default='-')
    ap.add_argument('--origin', default='')
    ap.add_argument('--write', action='store_true')
    a = ap.parse_args()

    if a.scan:
        rule = next((r for r in load_rules() if r['id'] == a.scan), None)
        sys.exit(scan(rule) if rule else f'no rule {a.scan}')
    missing = [k for k in ('id', 'level', 'regex', 'msg') if not getattr(a, k)]
    if missing or not a.bad:
        sys.exit('missing: ' + ', '.join(missing + ([] if a.bad else ['--bad'])))
    data = rules_data()
    if any(r['id'] == a.id for r in data['rules']):
        sys.exit(f'id {a.id} exists — edit it in .claude/rules.json')
    try:
        rx = re.compile(a.regex)
    except re.error as e:
        sys.exit(f'bad regex: {e}')
    errs = [f'bad not matched: {b}' for b in a.bad if not rx.search(b)] + [f'good matched: {g}' for g in a.good if rx.search(g)]
    if errs:
        sys.exit('\n'.join(errs))
    rule = {'id': a.id, 'level': a.level, 'use': [u.strip() for u in a.use.split(',') if u.strip()], 'scope': a.scope,
            'regex': a.regex, 'msg': a.msg, 'doc': a.doc, 'origin': a.origin or 'user', 'bad': a.bad, 'good': a.good}
    print(json.dumps(rule, ensure_ascii=False, indent=2))
    scan(rule)
    if not a.write:
        print('dry run: add --write')
        return
    # first rule of a project: the file is created here (rules.json is project data, never shipped by the core)
    text = RULES.read_text(encoding='utf-8').rstrip() if RULES.is_file() else '{\n  "rules": [\n  ]\n}'
    # append before the closing "]\n}" keeping the file's one-rule-per-block layout
    block = '    ' + json.dumps(rule, ensure_ascii=False).replace('", "', '", "') + '\n'
    idx = text.rfind(']')
    head = text[:idx].rstrip()
    text = head + ('\n' if head.endswith('[') else ',\n') + block + '  ]\n}\n'
    RULES.write_text(text, encoding='utf-8', newline='\n')
    errs = selftest()
    print('\n'.join(errs) or f'written; rules.json selftest OK ({len(load_rules())} rules)')
    sys.exit(1 if errs else 0)


if __name__ == '__main__':
    main()
