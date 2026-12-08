"""Find stale memories: names a memory quotes in backticks that no longer exist in the project.

Memory (~/.claude/projects/<project>/memory/*.md) reflects the time it was written; a file, function or flag it
names may be gone since. Checked, per memory file:
  path   `a/b.php`, `x.py`, `.claude/tools/…` → exists under the project root (or the user's home for `~/…`)
  ident  `snake_case` / `camelCase` / `CONST_NAME` / `fn()` (>= 5 chars) → appears as a word in some project file
Globs (`*`, `{}`), placeholders (`<x>`), URLs, commands with spaces and `.tmp/` scratch are skipped.
Not reported: a path git ignores (per-machine file such as a local config, may not exist on this machine) and
the old side of a recorded move `` `old` → `new` `` (or `->`) whose new side exists (history, not a stale pointer).
Cleanup checks (same run):
  due    a date after due / until / re-measure / hết hạn / deadline that is already past
  index  MEMORY.md line pointing to a missing file, memory file without a MEMORY.md line
Duplicates of CLAUDE.md / rules are NOT detected: word n-gram and TF-IDF overlap were measured (2026-12-08, 3 known
duplicates vs 33 others) and did not separate them (paraphrases score low, unique notes on shared terms score high);
judging a duplicate needs reading both texts.

  python .claude/promptclever/tools/pc_memcheck.py                   # every check
  python .claude/promptclever/tools/pc_memcheck.py --only due,index  # names | due | index
  python .claude/promptclever/tools/pc_memcheck.py --all             # also the memories that are fine
  python .claude/promptclever/tools/pc_memcheck.py [--dir D] --delete a b.md  # delete files + MEMORY.md lines, list [[links]] left
  --dir D = another memory folder (tests).
Flagged → fix or --delete.
"""
import re
import subprocess
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import pc_config  # noqa: E402
ROOT = pc_config.ROOT

MEMORY = pc_config.memory_dir()
MODULE_GLOBS = pc_config.get('memcheck.module_globs', [])  # folders a project path may also live under (e.g. app/*)
ROUTE_GLOBS = pc_config.get('memcheck.route_globs', [])  # folders of route files `dir/file` (e.g. app/*/controller)
SCAN_EXT = {'.php', '.py', '.js', '.html', '.twig', '.json', '.md', '.sql', '.css', '.mjs', '.ps1', '.sh'}
SKIP_DIRS = {'.git', 'node_modules', 'vendor', '.tmp', 'media', '__pycache__', 'storage'}
TICK = re.compile(r'`([^`\n]+)`')
MOVE = re.compile(r'`([^`\n]+)`\s*(?:→|->)\s*`([^`\n]+)`')
IDENT = re.compile(r'^[A-Za-z_]\w*(?:\(\))?$')
DUE = re.compile(r'(?:due|until|re-measure|hết hạn|deadline)\b[^\n\d]{0,20}(\d{4}-\d{2}-\d{2})', re.I | re.U)
LINK = re.compile(r'\]\(([^)\s]+\.md)\)')
PATHY = re.compile(r'[/\\]|\.(php|py|js|html|json|md|sql|css|jsonl|ps1|sh|txt)$')


def project_words():
    """Every identifier-like word of the project files (one pass, ~seconds)."""
    words = set()
    stack = [ROOT]
    while stack:
        d = stack.pop()
        try:
            entries = list(d.iterdir())
        except OSError:
            continue
        for p in entries:
            if p.is_dir():
                if p.name not in SKIP_DIRS and not p.is_symlink():
                    stack.append(p)
            elif p.suffix.lower() in SCAN_EXT:
                try:
                    if p.stat().st_size > 2_000_000:
                        continue
                    words.update(re.findall(r'[A-Za-z_]\w{4,}', p.read_text(encoding='utf-8', errors='replace')))
                except OSError:
                    pass
    return words


def kind(name):
    if any(c in name for c in '*{}<>|\'"') or ' ' in name.strip() or '://' in name or name.startswith(('.tmp/', '-', '$')) \
            or re.match(r'^/[\w-]+$', name):  # slash command (/clear)
        return ''
    if '\\' in name and not re.match(r'^[A-Za-z]:\\', name):  # PHP namespace, escape
        return ''
    if re.match(r'^[a-z_]+(/[a-z_]+)+$', name):
        return 'route'
    if PATHY.search(name) and re.search(r'\.(php|py|js|html|json|md|sql|css|jsonl|ps1|sh|txt)(:\d+)?$|/$', name):
        return 'path'
    if IDENT.match(name) and len(name.rstrip('()')) >= 5 and ('_' in name or re.search(r'[a-z][A-Z]', name) or name.endswith('()')):
        return 'ident'
    return ''


def path_exists(name):
    name = name.strip().rstrip('/').split(':')[0] if not re.match(r'^[A-Za-z]:[\\/]', name) else name.strip()
    if name.startswith('~'):
        return (Path.home() / name[2:]).exists()
    p = Path(name)
    if p.is_absolute():
        return p.exists()
    if (ROOT / p).exists() or (ROOT / 'vendor' / p).exists() \
            or any(True for g in MODULE_GLOBS for _ in ROOT.glob(f'{g}/{p.as_posix()}')):
        return True
    # bare file name (`pc_tokens.py`) or a short path somewhere in the tree
    if len(p.parts) <= 2:
        return any(True for _ in ROOT.glob(f'**/{p.as_posix()}'))
    return any(True for _ in ROOT.glob(f'vendor/**/{p.as_posix()}'))  # tail of a library path


def route_exists(name):
    """`dir/file` route of some module (controller file or folder), or a folder under the root / a module."""
    return any(True for g in ROUTE_GLOBS for x in (f'{name}.php', name) for _ in ROOT.glob(f'{g}/{x}')) \
        or (ROOT / name).exists() or any(True for g in MODULE_GLOBS for _ in ROOT.glob(f'{g}/{name}'))


def git_ignored(name):
    """Relative path git ignores (per-machine file): its absence is not staleness."""
    if Path(name).is_absolute() or name.startswith('~'):
        return False
    try:
        return subprocess.run(['git', 'check-ignore', '-q', name.split(':')[0]], cwd=ROOT,
                              capture_output=True, timeout=10).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def moved_from(text):
    """Old sides of recorded moves `old` → `new` whose new side exists."""
    return {a for a, b in MOVE.findall(text) if kind(b) == 'path' and path_exists(b)}


def due_report(files):
    """Dates marked as a deadline / re-measure that are already past."""
    today = date.today().isoformat()
    found = {}
    for f in files:
        past = sorted({d for d in DUE.findall(f.read_text(encoding='utf-8', errors='replace')) if d < today})
        if past:
            found[f.name] = [f'past due {d}' for d in past]
    return found


def index_report(files):
    """MEMORY.md lines pointing to missing files; memory files without a line."""
    idx = MEMORY / 'MEMORY.md'
    linked = set(LINK.findall(idx.read_text(encoding='utf-8', errors='replace'))) if idx.is_file() else set()
    names = {f.name for f in files}
    out = [f'MEMORY.md links missing file {n}' for n in sorted(linked - names)]
    out += [f'{n} not in MEMORY.md' for n in sorted(names - linked)]
    return out


def delete(names):
    """Delete memory files + their MEMORY.md lines; report [[links]] left pointing at them."""
    idx = MEMORY / 'MEMORY.md'
    lines = idx.read_text(encoding='utf-8').splitlines(keepends=True) if idx.is_file() else []
    for n in names:
        n = n if n.endswith('.md') else n + '.md'
        p = MEMORY / n
        if p.is_file():
            p.unlink()
            print(f'deleted {n}')
        else:
            print(f'not found {n}')
        lines = [ln for ln in lines if f'({n})' not in ln]
        slug = n[:-3]
        for f in MEMORY.glob('*.md'):
            if f'[[{slug}]]' in f.read_text(encoding='utf-8', errors='replace'):
                print(f'  {f.name} still links [[{slug}]]')
    if idx.is_file():
        idx.write_text(''.join(lines), encoding='utf-8')


def main():
    global MEMORY
    sys.stdout.reconfigure(encoding='utf-8')
    if '--dir' in sys.argv:
        MEMORY = Path(sys.argv[sys.argv.index('--dir') + 1])
    if '--delete' in sys.argv:
        delete(sys.argv[sys.argv.index('--delete') + 1:])
        return
    show_all = '--all' in sys.argv
    only = sys.argv[sys.argv.index('--only') + 1].split(',') if '--only' in sys.argv else ['names', 'due', 'index']
    files = sorted(f for f in MEMORY.glob('*.md') if f.name != 'MEMORY.md')
    extra = {}
    if 'due' in only:
        for name, items in due_report(files).items():
            extra.setdefault(name, []).extend(items)
    index = index_report(files) if 'index' in only else []
    for line in index:
        print(f'index  {line}')
    words = None
    stale = 0
    for f in files:
        if 'names' not in only:
            if f.name in extra:
                stale += 1
                print(f.name)
                for m in extra[f.name]:
                    print(f'  {m}')
            continue
        missing = []
        text = f.read_text(encoding='utf-8', errors='replace')
        moved = moved_from(text)
        for name in dict.fromkeys(TICK.findall(text)):
            k = kind(name)
            if k == 'path' and name not in moved and not path_exists(name) and not git_ignored(name):
                missing.append(f'path  {name}')
            elif k == 'route' and not route_exists(name):
                missing.append(f'route {name}')
            elif k == 'ident':
                if words is None:
                    words = project_words()
                if name.rstrip('()') not in words:
                    missing.append(f'ident {name}')
        found = [f'missing {m}' for m in missing] + extra.get(f.name, [])
        if found:
            stale += 1
            print(f'{f.name}')
            for m in found:
                print(f'  {m}')
        elif show_all:
            print(f'{f.name}  ok')
    print(f'\n{len(files)} memories, {stale} flagged, {len(index)} index issues ({",".join(only)})'
          + (' → fix or --delete them' if stale or index else ''))


if __name__ == '__main__':
    main()
