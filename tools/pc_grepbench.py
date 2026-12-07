"""Search calls (Grep / Glob / grep / find / ls) per code turn, before / after the codebase hint hook.

    python .claude/promptclever/tools/pc_grepbench.py
    python .claude/promptclever/tools/pc_grepbench.py --sessions 50   # where.py effectiveness, N most recent sessions

Cutoff = first hook output ("Codebase … of/for"); code turn = a turn that Reads a file of app/<module>, system, assets, vendor.
--sessions N (main transcripts, newest by mtime; subagents excluded): per where.py call its mode, errors, output size,
end marker (COMPLETE / ALSO / nothing found) and what the next tool call of the same turn did with it:
used = Read / Edit of a file named in the output · grep after = a Grep / grep / find next (fallback search) ·
where again = another where.py call · other / none. Plus code turns that used where.py vs not: search calls per code turn.
--replay (with --sessions): re-runs every past where.py call's arguments with the current where.py → old vs new end marker + crashes.
"""
import json, re, statistics, sys
from collections import Counter
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import pc_config  # noqa: E402

PROJ = pc_config.projects_dir()
HINT = re.compile(r'Codebase (?:map of this file|context of|lookup for)')
# Read of a file the codebase map covers (config grepbench.mapped: regex on the path; default: every top folder of where.text_roots)
MAPPED = re.compile(pc_config.get('grepbench.mapped') or r'[\\/](?:' + '|'.join(
    re.escape(d) for d in pc_config.get('where.text_roots', []) or ['vendor']) + r')[\\/]', re.I)
SHELL_SEARCH = re.compile(r'(?:^|[|;&\s(])(?:grep|rg|find|ls|Select-String|Get-ChildItem|gci|dir)\b')


def kind(name, inp):
    if name in ('Grep', 'Glob'):
        return 'search'
    if name in ('Bash', 'PowerShell'):
        cmd = inp.get('command', '')
        if 'where.py' in cmd:
            return 'where'
        return 'search' if SHELL_SEARCH.search(cmd) else None
    if name == 'Skill' and inp.get('skill') == 'where':
        return 'where'
    if name == 'Read':
        return 'read_mapped' if MAPPED.search(inp.get('file_path', '')) else 'read'
    return None


def ts(o):
    t = o.get('timestamp')
    return datetime.fromisoformat(t.replace('Z', '+00:00')) if t else None


def where_mode(name, inp):
    if name == 'Skill':
        return 'skill'
    cmd = inp.get('command', '')
    for m in ('--show', '--outline', '--all', '--and', '--not', '--in'):
        if m in cmd:
            return m
    return 'plain'


def result_text(x):
    c = x.get('content')
    if isinstance(c, list):
        c = ' '.join(y.get('text', '') for y in c if isinstance(y, dict))
    return c if isinstance(c, str) else ''


def where_bench(n):
    files = sorted(PROJ.glob('*.jsonl'), key=lambda p: p.stat().st_mtime, reverse=True)[:n]
    calls, code_turns = [], []
    for f in files:
        uses, results, turn = [], {}, -1
        tturns = []
        for line in open(f, encoding='utf-8', errors='replace'):
            try:
                o = json.loads(line)
            except ValueError:
                continue
            if o.get('isSidechain'):
                continue
            c = (o.get('message') or {}).get('content')
            if o.get('type') == 'user':
                if isinstance(c, str) or (isinstance(c, list) and not any(isinstance(x, dict) and x.get('type') == 'tool_result' for x in c)):
                    text = c if isinstance(c, str) else ' '.join(x.get('text', '') for x in c if isinstance(x, dict))
                    if not text.startswith('<command-') and 'Base directory for this skill' not in text:
                        turn += 1
                        tturns.append({'search': 0, 'where': 0, 'read_mapped': 0})
                if isinstance(c, list):
                    for x in c:
                        if isinstance(x, dict) and x.get('type') == 'tool_result':
                            results[x.get('tool_use_id')] = (result_text(x), bool(x.get('is_error')))
            elif o.get('type') == 'assistant' and isinstance(c, list) and turn >= 0:
                for x in c:
                    if isinstance(x, dict) and x.get('type') == 'tool_use':
                        uses.append((turn, x.get('id'), x.get('name'), x.get('input') or {}))
                        k = kind(x.get('name'), x.get('input') or {})
                        if k in tturns[turn]:
                            tturns[turn][k] += 1
        code_turns += [t for t in tturns if t['read_mapped']]
        for i, (t, uid, name, inp) in enumerate(uses):
            if kind(name, inp) != 'where':
                continue
            out, err = results.get(uid, ('', False))
            err = 'Traceback (most recent call last)' in out and 'where.py' in out  # where.py's own crash (hook denials / other commands of a chain excluded)
            nxt = next(((nm, ip) for (t2, _, nm, ip) in uses[i + 1:i + 2] if t2 == t), None)
            if name != 'Skill' and not where_last(inp.get('command', '')):
                follow = 'chained'  # where.py was one step of a longer command: the next call follows the other steps
            elif nxt is None:
                follow = 'none'
            else:
                nk = kind(*nxt)
                path = (nxt[1].get('file_path') or '').replace('\\', '/')
                base = path.rsplit('/', 1)[-1]
                if nk == 'where':
                    follow = 'where again'
                elif nk == 'search':
                    follow = 'grep after'
                elif nxt[0] in ('Read', 'Edit', 'Write') and base and base in out:
                    follow = 'used'
                else:
                    follow = 'other'
            calls.append({'mode': where_mode(name, inp), 'err': err, 'size': len(out), 'follow': follow, 'end': end_marker(out),
                          'file': f.name, 'args': where_args(inp.get('command', '')) if name != 'Skill' else None})

    print(f'where.py effectiveness — {len(files)} most recent sessions (main agent)')
    if not calls:
        return print('no where.py calls')
    sess = len({c['file'] for c in calls})
    sizes = sorted(c['size'] for c in calls)
    print(f"calls {len(calls)} in {sess}/{len(files)} sessions | errors {sum(c['err'] for c in calls)} "
          f"| output chars median {statistics.median(sizes):.0f}, p90 {sizes[int(len(sizes) * .9) - 1 if len(sizes) > 1 else 0]}, max {sizes[-1]}")

    def table(key):
        cnt = Counter(c[key] for c in calls)
        return ' · '.join(f'{k} {v} ({v * 100 // len(calls)}%)' for k, v in cnt.most_common())
    print('next call:', table('follow'))
    solo = [c for c in calls if c['follow'] != 'chained']
    if solo:
        f = Counter(c['follow'] for c in solo)
        print(f"  where.py last step ({len(solo)} calls): " + ' · '.join(f'{k} {v * 100 // len(solo)}%' for k, v in f.most_common()))
    print('end marker:', table('end'))
    print('mode:', table('mode'))
    for m in sorted({c['mode'] for c in calls}):
        cs = [c for c in calls if c['mode'] == m]
        f = Counter(c['follow'] for c in cs)
        print(f"  {m:10} {len(cs):4} calls | used {f['used'] * 100 // len(cs)}% | grep after {f['grep after'] * 100 // len(cs)}%"
              f" | where again {f['where again'] * 100 // len(cs)}% | err {sum(c['err'] for c in cs)}")
    w = [t for t in code_turns if t['where']]
    nw = [t for t in code_turns if not t['where']]
    def avg(rs):
        return sum(r['search'] for r in rs) / len(rs) if rs else 0
    print(f"code turns: {len(code_turns)} | with where.py {len(w)} → search/turn {avg(w):.2f} | without {len(nw)} → search/turn {avg(nw):.2f}")
    if '--replay' in sys.argv:
        replay([c for c in calls if c['args']])


def end_marker(out):
    if re.search(r'^COMPLETE ', out, re.M):
        return 'COMPLETE'
    if re.search(r'^ALSO ', out, re.M):
        return 'ALSO'
    if re.search(r'^END ', out, re.M):
        return 'END'
    if re.search(r'nothing named|no definition of|^no file ', out, re.I | re.M):
        return 'nothing found'
    if re.search(r'^\S+  \d+ lines, \d+ blocks', out, re.M):
        return 'outline'
    if re.search(r'^\S+:\d+-\d+  ', out, re.M):
        return 'code block'
    return '-'


def where_last(cmd):
    """True when where.py is the last real step of a shell command (later steps only cd / echo / pipes of where.py)."""
    steps = [s.strip() for s in re.split(r';|&&|\|\||\n', cmd) if s.strip()]
    last = max((j for j, s in enumerate(steps) if 'where.py' in s), default=-1)
    return all(re.match(r'(cd|echo|done|fi)\b', s) for s in steps[last + 1:])


def where_args(cmd):
    """Arguments of the where.py call inside a shell command (up to the next pipe / redirect / chain)."""
    m = re.search(r'where\.py((?:\s+(?:"[^"]*"|\'[^\']*\'|[^\s|;&>]+))*)', cmd)
    if not m:
        return None
    import shlex
    try:
        return [a for a in shlex.split(m.group(1)) if not a.startswith('2>')]
    except ValueError:
        return None


def replay(calls):
    """--replay: run the same where.py arguments again with the current where.py (from the project root) → old vs new."""
    import subprocess
    root = Path(__file__).resolve().parents[3]
    script = root / '.claude/promptclever/skills/where/scripts/where.py'
    old, new = Counter(), Counter()
    olderr = newerr = 0
    for c in calls:
        r = subprocess.run([sys.executable, str(script), *c['args']], cwd=root, capture_output=True, text=True,
                           encoding='utf-8', errors='replace', timeout=120, env={**__import__('os').environ, 'PYTHONIOENCODING': ''})
        out = r.stdout + r.stderr
        old[c['end']] += 1
        new[end_marker(out)] += 1
        olderr += c['err']
        newerr += r.returncode != 0 and 'Traceback (most recent call last)' in out  # a shown file may contain the word
    n = len(calls)
    fmt = lambda cnt: ' · '.join(f'{k} {v} ({v * 100 // n}%)' for k, v in cnt.most_common())  # noqa: E731
    print(f'\nreplay of {n} where.py calls with the current where.py (cwd = project root, no PYTHONIOENCODING):')
    print(f'  old end: {fmt(old)} | crashes {olderr}')
    print(f'  new end: {fmt(new)} | crashes {newerr}')


if '--sessions' in sys.argv:
    where_bench(int(sys.argv[sys.argv.index('--sessions') + 1]))
    sys.exit(0)

turns, cutoff = [], None
for f in sorted(PROJ.glob('*.jsonl')):
    cur = None
    for line in open(f, encoding='utf-8', errors='replace'):
        try:
            o = json.loads(line)
        except ValueError:
            continue
        msg = o.get('message') or {}
        c = msg.get('content')
        if o.get('type') == 'user':
            if isinstance(c, str) or (isinstance(c, list) and any(x.get('type') == 'text' for x in c if isinstance(x, dict))
                                      and not any(x.get('type') == 'tool_result' for x in c if isinstance(x, dict))):
                text = c if isinstance(c, str) else ' '.join(x.get('text', '') for x in c if isinstance(x, dict))
                if text.startswith('<command-') or 'Base directory for this skill' in text:
                    continue
                cur = {'t': ts(o), 'search': 0, 'where': 0, 'read': 0, 'read_mapped': 0, 'hint': 0, 'file': f.name}
                turns.append(cur)
        if cur is None:
            continue
        if HINT.search(line) and o.get('type') in ('attachment', 'user', 'system'):
            cur['hint'] += 1
            if cutoff is None or (ts(o) and ts(o) < cutoff):
                cutoff = cutoff or ts(o)
        if o.get('type') == 'assistant' and isinstance(c, list):
            for x in c:
                if isinstance(x, dict) and x.get('type') == 'tool_use':
                    k = kind(x.get('name'), x.get('input') or {})
                    if k:
                        cur[k] += 1

print('cutoff (first hook output):', cutoff)


def stats(rows, label):
    code = [r for r in rows if r['read_mapped']]  # turns that read code of a mapped scope
    def avg(rs, k):
        return sum(r[k] for r in rs) / len(rs) if rs else 0
    print(f"{label:28} turns {len(rows):5} | code turns {len(code):5} | search/code-turn {avg(code, 'search'):.2f}"
          f" (median {statistics.median([r['search'] for r in code]) if code else 0}) | where/code-turn {avg(code, 'where'):.2f}"
          f" | reads/code-turn {avg(code, 'read_mapped') + avg(code, 'read'):.2f} | search per mapped read "
          f"{sum(r['search'] for r in code) / max(1, sum(r['read_mapped'] for r in code)):.2f}")


before = [r for r in turns if r['t'] and cutoff and r['t'] < cutoff]
after = [r for r in turns if r['t'] and cutoff and r['t'] >= cutoff]
stats(before, 'before (all history)')
recent = [r for r in before if (cutoff - r['t']).days < 14]
stats(recent, 'before (last 14 days)')
stats(after, 'after')
stats([r for r in after if r['hint']], 'after, turns with a hint')
print('after sessions:', sorted({r['file'][:8] for r in after}))
