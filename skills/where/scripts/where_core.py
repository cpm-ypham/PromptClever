"""where.py core: paths, constants, run-time flags (FULL / ALL / IN / NOT / TEXT_FILES: set by where.main and providers
as where_core.X), the project plugin and helpers shared by every answer kind.

Project config (.claude/promptclever.json `where`, every key optional):
  plugin      .py of the project's map (index + answer kinds), see where.py; none = file refs, infra, text scan only
  text_roots  folders of the text scan (default: every top-level folder but dot / vendor / node_modules / media)
  css_roots   folders whose .css files join the text scan (CSS classes are in no index)
  show_roots  folders searched for a definition by `--show <name>` (default: text_roots + .claude)
  path_dirs   top folders a printed path may start with (--in / --not / --all filters; .claude always added)
  area_depth  {top folder: path parts of one area} (default 2: `system/engine`; e.g. app 3: `app/<module>/<kind>`)
  ref_skip    paths (from the root) a file-name search skips besides .git / .tmp / vendor / node_modules
"""
import importlib.util
import pathlib
import re
import shutil
import sys

sys.stdout.reconfigure(encoding='utf-8')
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[3] / 'tools'))  # .claude/promptclever/tools
import pc_config  # noqa: E402
import pc_blocks as code_blocks  # noqa: E402  exact blocks per language (--show, --outline, enclosing block)
SHARED = (code_blocks,)  # imported from here by where_show / where_text and project plugins

ROOT = pc_config.ROOT
CFG = pc_config.get('where', {}) or {}
_TOP_SKIP = {'vendor', 'node_modules', 'media'}
TEXT_ROOTS = tuple(CFG.get('text_roots') or sorted(d.name for d in ROOT.iterdir() if d.is_dir() and not d.name.startswith('.')
                                                     and d.name not in _TOP_SKIP))
CSS_ROOTS = tuple(CFG.get('css_roots', []))
SHOW_ROOTS = tuple(CFG.get('show_roots') or TEXT_ROOTS + ('.claude',))
AREA_DEPTH = CFG.get('area_depth', {})
CODE_EXT = ('.php', '.html', '.js', '.py', '.ts', '.tsx', '.jsx', '.vue', '.rb', '.go', '.java', '.cs', '.sql')
FULL = False  # --full: table lookup prints every model + its callers


def sources():
    """Files of the index / text scan as (area, path); a plugin replaces it with its index order."""
    for r in TEXT_ROOTS:
        for p in (ROOT / r).rglob('*'):
            if p.suffix in CODE_EXT and p.is_file() and '.min.' not in p.name \
                    and not {'vendor', 'node_modules', '.git', '.claude'} & set(p.relative_to(ROOT).parts):
                yield r, p


def is_source(rel):
    """Same file set as text_sources(), decided from the path alone (no tree walk)."""
    parts = rel.split('/')
    if '.min.' in parts[-1] or {'vendor', 'node_modules', '.git', '.claude'} & set(parts):
        return False
    if parts[0] in TEXT_ROOTS and rel.endswith(CODE_EXT) and not rel.endswith('.sql'):
        return True
    return rel.endswith('.css') and any(rel.startswith(c.rstrip('/') + '/') for c in CSS_ROOTS)


def load(force=False):
    """The project map ({} without a plugin); the plugin's load() replaces it."""
    return {}


def summary(locs, n=4):
    """'12 caller(s) (project 9, admin 3): a.php:1, b.php:2 …' — locs grouped by module; --all = every location."""
    note(locs)  # only n are printed, all are known → the text pass does not report the rest as missed
    if IN or NOT:  # filter BEFORE the cut: dropped / out-of-area callers never take the n shown places
        locs = [loc for loc in locs if kept(loc)]
    if ALL:
        n = len(locs)
    if not locs:
        return '0 caller(s)'
    by = {}
    for loc in locs:
        parts = loc.split('/')
        mod = parts[max(AREA_DEPTH.get(parts[0], 2) - 2, 0)]
        by[mod] = by.get(mod, 0) + 1
    groups = ', '.join(f'{k} {v}' for k, v in sorted(by.items(), key=lambda x: -x[1]))
    return f"{len(locs)} caller(s) ({groups}): " + ', '.join(locs[:n]) + (' …' if len(locs) > n else '')


TEXT_FILES = 12  # text fallback: files listed (most hits first), rest counted
ALL = False  # --all: no list is cut (callers, uses, column readers, config, text sections)
ALL_CAP = 100  # --all: a name in more files than this → area counts + narrowing hint (--all --all prints everything)
IN = ''  # --in <path prefix>: only lines (and list items) of files under it
NOT = []  # --not a,b: files / dirs dropped (funnel); their hits for the current term are counted in HIDDEN and printed
HIDDEN = {}  # path → hits of the current term in a file dropped by --not (reported by print_hidden, never silent)
PATH_RX = re.compile(r'(?<![\w/.-])((?:' + '|'.join(re.escape(d) for d in list(CFG.get('path_dirs') or TEXT_ROOTS) + ['.claude'])
                     + r')/[\w./-]*\w)')
ALSO_FILES = 5  # text hits a structured answer missed: busiest files shown, the rest counted per area (--all = every file)


RG = shutil.which('rg')
KNOWN = set()  # files the structured answer covers (printed or only counted) → the text pass does not list them again


def note(locs):
    """Record `file:line …` locations (or bare files) the structured answer covers."""
    for loc in locs:
        KNOWN.add(str(loc).split(':', 1)[0].split(' ', 1)[0].lower())


def kept(path, count=1):
    """--in / --not filter of one `path[:line …]`: False when outside IN or dropped by NOT (then counted in HIDDEN)."""
    p = path.split(':', 1)[0].strip()
    if IN and not p.startswith(IN):
        return False
    if any(p == n or p.startswith(n + '/') or p.endswith('/' + n) for n in NOT):
        HIDDEN[p] = HIDDEN.get(p, 0) + count
        return False
    return True


def area(rel):
    parts = rel.split('/')
    return '/'.join(parts[:AREA_DEPTH.get(parts[0], 2)])  # e.g. app/<module>/<controller|view|…>


FILE_RX = re.compile(r'[\w./-]*\w\.(?:sql|php|py|md|json|html|js|css|txt|sh|ps1|ya?ml|xml|xlsx?|csv)', re.I)

P = None  # the project plugin module (config where.plugin), installed by plugin() — where.py calls it at import


def plugin():
    """Import the plugin once (its folder on sys.path, so its own modules import each other) and let its
    sources / is_source / load replace the defaults above (read as where_core.X by every module)."""
    global P, sources, is_source, load
    rel = CFG.get('plugin')
    if P is not None or not rel or not (ROOT / rel).is_file():
        return P
    path = ROOT / rel
    sys.path.insert(0, str(path.parent))
    spec = importlib.util.spec_from_file_location(path.stem, path)
    P = importlib.util.module_from_spec(spec)
    sys.modules[path.stem] = P
    spec.loader.exec_module(P)
    sources = getattr(P, 'sources', sources)
    is_source = getattr(P, 'is_source', is_source)
    load = getattr(P, 'load', load)
    return P
