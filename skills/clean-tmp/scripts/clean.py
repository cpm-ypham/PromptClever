"""Clean .tmp/ (scratch dir, gitignored) — skill /clean-tmp. Dry run by default.

  python .claude/promptclever/skills/clean-tmp/scripts/clean.py                 # report what would go
  python .claude/promptclever/skills/clean-tmp/scripts/clean.py --write         # delete (permanent) + rotate router logs
  python .claude/promptclever/skills/clean-tmp/scripts/clean.py --days 14       # age threshold (default 7)
  python .claude/promptclever/skills/clean-tmp/scripts/clean.py --also a b      # also delete these top-level "ask" entries
  python .claude/promptclever/skills/clean-tmp/scripts/clean.py --no-usage      # skip the transcript usage scan

Works on the top-level entries of .tmp/ only. Never follows links, never leaves .tmp/.
  keep    : named as `.tmp/<entry>` in .claude/**, CLAUDE.md, config clean_tmp.keep_sources, memory, settings*.json
            (glob mentions like `.tmp/*_test.php` are notes, not references)
  ask     : modified < 24 h, > 50 MB, a git dir copy, or an unreferenced script run in >= 3 sessions (promote it)
  delete  : older than --days; backups also need a commit in EVERY repo after the backup date
  rotate  : .tmp/skill-router.log + skill-router/metrics.jsonl lines and skill-router/<session>.json older than 30 days
"""
import argparse, datetime, glob, json, os, re, shutil, stat, subprocess, sys, time
from collections import Counter, defaultdict
from pathlib import Path

sys.stdout.reconfigure(encoding='utf-8')
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / 'tools'))
import pc_config  # noqa: E402  project root, .claude/promptclever.json, repos
ROOT = pc_config.ROOT
TMP = ROOT / '.tmp'
MEMORY = pc_config.memory_dir()
TRANSCRIPTS = MEMORY.parent
STATE = TMP / 'clean-tmp'          # own cache (usage counts per transcript)
PROTECT = {'clean-tmp', '.gitignore'}
ROTATE_DAYS = 30
BIG = 50 * 2**20
SCRIPT = re.compile(r'\.(php|py|js|mjs|sh|ps1)$', re.I)
BACKUP = re.compile(r'backup|(^|[-_.])bak|before|\.orig$|\.(tar|tgz|zip|gz|7z)$', re.I)
CACHE = re.compile(r'cache|__pycache__|^bench_|^opc', re.I)
OUTPUT = re.compile(r'(^|[-_])out([-_.]|$)|\.(html?|txt|log|json|jsonl|csv|xlsx|png|jpe?g|pdf|br|bin|err)$', re.I)
DATE = re.compile(r'(20\d\d)-?(\d\d)-?(\d\d)')
REF = re.compile(r'\.tmp[/\\]([A-Za-z0-9_.\-*]+)')
RUN = re.compile(r'(?:php(?:\.exe)?"?|python3?|node|bash|sh)\s+(?:-I\s+)?["\']?[^\s"\']*\.tmp[/\\]([A-Za-z0-9_.\-]+)')


def human(n):
    for u in ('B', 'KB', 'MB', 'GB'):
        if n < 1024 or u == 'GB':
            return f'{n:.0f} {u}' if u == 'B' else f'{n:.1f} {u}'
        n /= 1024


def walk(p):
    """(size, newest mtime) of a file or dir, links not followed."""
    if p.is_symlink() or not p.is_dir():
        st = p.lstat()
        return st.st_size, st.st_mtime
    size, newest = 0, p.lstat().st_mtime
    for dp, dn, fn in os.walk(p, followlinks=False):
        for f in fn:
            try:
                st = os.lstat(os.path.join(dp, f))
            except OSError:
                continue
            size += st.st_size
            newest = max(newest, st.st_mtime)
    return size, newest


def references():
    """top-level .tmp entry → files naming it."""
    srcs = [ROOT / 'CLAUDE.md', *[p for g in pc_config.get('clean_tmp.keep_sources', []) for p in sorted(ROOT.glob(g))],
            *MEMORY.glob('*.md')]
    srcs += [p for p in (ROOT / '.claude').rglob('*') if p.is_file() and '__pycache__' not in p.parts
             and p.suffix in ('.md', '.json', '.py', '.php', '.txt', '.tpl')]
    refs = defaultdict(set)
    for s in srcs:
        try:
            text = s.read_text(encoding='utf-8', errors='replace')
        except OSError:
            continue
        for m in REF.finditer(text):
            name = m.group(1).rstrip('.')
            if '*' in name or not name:
                continue
            where = s.relative_to(ROOT) if s.is_relative_to(ROOT) else Path('memory') / s.name
            refs[name].add(str(where).replace('\\', '/'))
    return refs


def is_contract(sources):
    """named by a doc / config (rule, skill, memory, settings), not only by a script writing its output there."""
    return any(not SCRIPT.search(s) for s in sources)


def superseded():
    """basename → path of the same tool under .claude/ (the .tmp copy is an old version)."""
    return {p.name: str(p.relative_to(ROOT)).replace('\\', '/') for p in (ROOT / '.claude').rglob('*')
            if p.is_file() and SCRIPT.search(p.name) and '__pycache__' not in p.parts}


def usage(enabled):
    """top-level .tmp entry → set of sessions whose Bash/PowerShell ran it (cached per transcript)."""
    if not enabled or not TRANSCRIPTS.is_dir():
        return {}
    cache_file = STATE / 'usage.json'
    try:
        cache = json.loads(cache_file.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        cache = {}
    out = defaultdict(set)
    fresh = {}
    for f in TRANSCRIPTS.glob('*.jsonl'):
        st = f.stat()
        key = f'{st.st_mtime_ns}:{st.st_size}'
        hit = cache.get(f.name)
        if hit and hit['key'] == key:
            names = hit['names']
        else:
            names = set()
            with open(f, encoding='utf-8', errors='replace') as fh:
                for line in fh:
                    if '.tmp' not in line or '"tool_use"' not in line:
                        continue
                    try:
                        content = (json.loads(line).get('message') or {}).get('content')
                    except ValueError:
                        continue
                    for c in content if isinstance(content, list) else []:
                        if c.get('type') == 'tool_use' and c.get('name') in ('Bash', 'PowerShell'):
                            names.update(m.group(1) for m in RUN.finditer((c.get('input') or {}).get('command', '')))
            names = sorted(names)
        fresh[f.name] = {'key': key, 'names': names}
        for n in names:
            out[n].add(f.stem)
    STATE.mkdir(exist_ok=True)
    cache_file.write_text(json.dumps(fresh), encoding='utf-8')
    return out


def repos_last_commit():
    """oldest 'last commit' time over the root repo, the core and every nested repo (config `repos`)."""
    times = []
    procs = [subprocess.Popen(['git', '-C', str(d), 'log', '-1', '--format=%ct'], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
             for d in pc_config.repos()]  # all repos at once
    for pr in procs:
        out = pr.communicate()[0]
        if out.strip().isdigit():
            times.append(int(out.strip()))
    return min(times) if times else 0


def backup_time(name, mtime):
    m = DATE.search(name)
    if m:
        try:
            return datetime.datetime(int(m[1]), int(m[2]), int(m[3])).timestamp()
        except ValueError:
            pass
    return mtime


def is_git_copy(p):
    return p.is_dir() and ((p / 'HEAD').is_file() and (p / 'objects').is_dir() or (p / '.git').exists())


def classify(p, refs, used, days, committed, moved):
    name = p.name
    size, newest = walk(p)
    age = (time.time() - newest) / 86400
    if name in PROTECT:
        return 'keep', 'own state', size
    if name in refs and is_contract(refs[name]):
        return 'keep', ', '.join(sorted(refs[name]))[:110], size
    if p.is_symlink() or (hasattr(os.path, 'isjunction') and os.path.isjunction(p)):
        return 'ask', 'link / junction (not followed)', size
    if age < 1:
        return 'ask', f'modified {age * 24:.0f} h ago', size
    if p.is_file() and name in moved:
        return 'script', f'superseded by {moved[name]}', size
    if is_git_copy(p):
        return 'ask', 'git dir copy', size
    if size > BIG:
        return 'ask', f'> {human(BIG)}', size
    if p.is_file() and SCRIPT.search(name) and len(used.get(name, ())) >= 3:
        return 'ask', f'run in {len(used[name])} sessions, unreferenced → promote to .claude/tools/ or delete', size
    if age < days:
        return 'keep', f'{age:.0f} d old (< {days})', size
    if BACKUP.search(name):
        if backup_time(name, newest) < committed:
            return 'backup', 'every repo committed since', size
        return 'keep', 'backup newer than the last commit of some repo', size
    if CACHE.search(name):
        return 'cache', '', size
    if p.is_file() and SCRIPT.search(name):
        return 'script', '', size
    if OUTPUT.search(name) or p.is_dir():
        return 'output', '', size
    return 'other', '', size


def rotate(write):
    """drop router events older than ROTATE_DAYS; returns lines / files dropped."""
    since = (datetime.datetime.now() - datetime.timedelta(days=ROTATE_DAYS)).isoformat(timespec='seconds')
    dropped = 0
    for f in (TMP / 'skill-router.log', TMP / 'skill-router/metrics.jsonl'):
        if not f.is_file():
            continue
        keep, lines = [], f.read_text(encoding='utf-8', errors='replace').splitlines(keepends=True)
        for line in lines:
            try:
                o = json.loads(line)
                at = o.get('t') or o.get('at') or ''
            except ValueError:
                at = ''          # continuation / non-JSON lines stay
            if at and at < since:
                dropped += 1
            else:
                keep.append(line)
        if write and len(keep) != len(lines):
            f.write_text(''.join(keep), encoding='utf-8')
    limit = time.time() - ROTATE_DAYS * 86400
    for f in (TMP / 'skill-router').glob('*.json'):
        if f.stat().st_mtime < limit:
            dropped += 1
            if write:
                f.unlink()
    return dropped


def remove(p):
    def onerror(func, path, _):
        os.chmod(path, stat.S_IWRITE)    # read-only files (git objects)
        func(path)
    if p.is_symlink() or not p.is_dir():
        p.unlink()
    else:
        shutil.rmtree(p, onerror=onerror)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--days', type=int, default=7)
    ap.add_argument('--write', action='store_true')
    ap.add_argument('--also', nargs='*', default=[], help='top-level "ask" entries to delete too')
    ap.add_argument('--no-usage', action='store_true')
    a = ap.parse_args()
    if not TMP.is_dir():
        sys.exit('no .tmp/')
    refs = references()
    used = usage(not a.no_usage)
    committed = repos_last_commit()
    moved = superseded()

    groups = defaultdict(list)
    for p in sorted(TMP.iterdir(), key=lambda x: x.name.lower()):
        cat, why, size = classify(p, refs, used, a.days, committed, moved)
        if cat == 'ask' and p.name in a.also:
            cat, why = 'also', 'asked with --also'
        groups[cat].append((p, why, size))

    delete = [c for c in ('cache', 'output', 'backup', 'script', 'other', 'also') if groups[c]]
    total = sum(s for c in delete for _, _, s in groups[c])
    allsize = sum(s for g in groups.values() for _, _, s in g)
    print(f'.tmp: {sum(map(len, groups.values()))} entries, {human(allsize)} — {"DELETE" if a.write else "dry run"}, '
          f'--days {a.days}, backups before {datetime.datetime.fromtimestamp(committed):%Y-%m-%d %H:%M}\n')
    for cat in delete:
        g = groups[cat]
        print(f'{cat:7s} {len(g):4d}  {human(sum(s for _, _, s in g)):>9s}')
    print(f'{"= free":7s} {sum(len(groups[c]) for c in delete):4d}  {human(total):>9s}\n')

    big = sorted((x for c in delete for x in groups[c]), key=lambda x: -x[2])[:10]
    if big:
        print('largest to delete:')
        for p, _, s in big:
            print(f'  {human(s):>9s}  {p.name}{"/" if p.is_dir() else ""}')
    for cat, title in (('ask', 'ASK (not deleted; --also <name> to delete):'), ('keep', 'keep:')):
        if groups[cat]:
            print(f'\n{title}')
            for p, why, s in groups[cat]:
                print(f'  {p.name}{"/" if p.is_dir() else ""}  [{human(s)}]  {why}')

    promote = [n for n in refs if SCRIPT.search(n) and (TMP / n).is_file() and is_contract(refs[n])]
    if promote:
        print('\nW tools referenced inside .tmp/ (move to .claude/tools/ or the skill scripts/, fix the references):')
        for n in sorted(promote):
            print(f'  .tmp/{n}  ← {", ".join(sorted(refs[n]))}')

    rotated = rotate(a.write)
    print(f'\nrouter logs: {rotated} event(s) / session file(s) older than {ROTATE_DAYS} d {"dropped" if a.write else "to drop"}')
    if a.write:
        tmp = TMP.resolve()
        for cat in delete:
            for p, _, _ in groups[cat]:
                if p.resolve().parent != tmp and not p.is_symlink():
                    print(f'E skip {p}: outside .tmp/')
                    continue
                try:
                    remove(p)
                except OSError as e:
                    print(f'E {p.name}: {e}')
        print(f'deleted {sum(len(groups[c]) for c in delete)} entries, {human(total)}')
    elif delete:
        print('dry run — rerun with --write to delete')


if __name__ == '__main__':
    main()
