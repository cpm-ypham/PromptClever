"""Incremental structure map of a code base: one JSON per scope (file lines / bytes / mtime + parsed facts), rebuilt only
when the scope changed, parsing only the changed files. Generic core; a project plugs in its own scopes / parsers.

    python pc_codemap.py [scope ...] [--force] [--check] [--config <file.json>] [--root <dir>]

Project = --root, else CLAUDE_PROJECT_DIR, else cwd. Config: --config, else <root>/.claude/codemap.json, else automatic
(one scope per top-level dir, `.claude` as scope 'claude' with py / md outline, composer vendor/ per package dir).
No scope = the default scopes; 'vendor' = every vendor/<dir> + the vendor index; 'root' = the top index only.
--force rebuilds anyway, --check only lists stale scopes (exit 1 if any).

Output in <out> (default .claude/codebase): codebase.json (top index: one entry per scope + top files),
codebase-{scope}.json (dirs: files / bytes / ext counts; files: lines, bytes, mtime + parsed fields), codebase-vendor.json
(composer packages, versions, namespaces per vendor dir). Parsed fields (core): PHP namespace / classes (extends, methods) /
functions, Twig extends / blocks / includes, JS named functions; scopes with 'outline': py functions / classes + md headings
with exact [[name, start, end]] ranges (pc_blocks.py).

Config JSON: {"out": ".claude/codebase", "version": 1, "default": [scope …], "vendor": "vendor" | null,
  "scopes": {name: {"dir": "src", "skip_top": [..], "skip_files": [..], "only_ext": [..], "files": true, "max_depth": null,
                    "outline": false, "public_only": false}},
  "root_dirs": [[entry, scope] …], "root_optional": [[entry, scope] …], "top_files": [..]}

Plugin (Python): subclass CodeMap, override scope_def() / describe() and the refs hooks (refs_scopes, refs_wanted, file_refs,
refs_meta, refs_path) for per-file cross-reference facts written next to the map; call main(argv). Example: a project's
.claude/tools/codebase.py. Maps are for locating files only; the file itself is still Read for its content.
"""
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import pc_blocks as code_blocks  # noqa: E402  exact blocks per language (JS functions, py / md outline)

SKIP_DIRS = {'.git', 'node_modules', '__pycache__', '.svn'}
TEXT_EXT = {'php', 'html', 'twig', 'js', 'css', 'scss', 'less', 'json', 'md', 'txt', 'sql', 'py', 'xml',
            'yml', 'yaml', 'ini', 'sh', 'ps1', 'bat', 'htaccess', 'svg', 'csv', 'tpl', 'mjs', 'ts'}
PARSE_MAX = 600_000  # bytes; bigger text files get only line counts

STRIP_RE = re.compile(r"'(?:\\.|[^'\\])*'|\"(?:\\.|[^\"\\])*\"|/\*.*?\*/|//[^\n]*|#(?!\[)[^\n]*", re.S)
NS_RE = re.compile(r'^\s*namespace\s+([\w\\]+)', re.M)
CLASS_RE = re.compile(r'^\s*(?:(?:abstract|final|readonly)\s+)*(class|interface|trait|enum)\s+(\w+)'
                      r'(?:\s+extends\s+([\w\\]+))?')
FUNC_RE = re.compile(r'^\s*((?:(?:public|protected|private|static|abstract|final)\s+)*)function\s+&?(\w+)\s*\(')
TWIG_EXTENDS_RE = re.compile(r'{%-?\s*extends\s+[\'"]([^\'"]+)')
TWIG_BLOCK_RE = re.compile(r'{%-?\s*block\s+(\w+)')
TWIG_INCLUDE_RE = re.compile(r'(?:{%-?\s*include\s+|\binclude\(\s*)[\'"]([^\'"]+)')


def now_iso():
    return datetime.now().astimezone().isoformat(timespec='seconds')


def ext_of(name):
    if name.startswith('.') and name.count('.') == 1:
        return name[1:].lower()
    e = name.rsplit('.', 1)[-1].lower() if '.' in name else ''
    return e if re.fullmatch(r'[a-z][a-z0-9]{0,4}', e) else ''  # cache.x.1795889788 → no extension


def read_text(path):
    try:
        return path.read_text(encoding='utf-8', errors='replace')
    except OSError:
        return ''


def load(path):
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None


def strip_code(text):
    return STRIP_RE.sub(lambda m: '\n' * m.group(0).count('\n'), text)


def parse_php(text, public_only=False):
    """Namespace, classes (type, extends, methods) and top-level functions, by brace depth."""
    info = {}
    m = NS_RE.search(text)
    if m:
        info['namespace'] = m.group(1)
    code = strip_code(text)
    classes, functions, public = [], [], []
    depth, cls, cls_depth, pending = 0, None, -1, None
    for line in code.split('\n'):
        cm = CLASS_RE.match(line)
        if cm and not line.lstrip().startswith('new '):
            pending = {'name': cm.group(2), 'type': cm.group(1)}
            if cm.group(3):
                pending['extends'] = cm.group(3)
            pending['methods'] = []
        fm = FUNC_RE.match(line)
        if fm:
            mods, name = fm.group(1), fm.group(2)
            if cls is not None and depth == cls_depth + 1:
                hidden = 'private' in mods or 'protected' in mods
                if not (public_only and hidden):
                    cls['methods'].append(name)
                if not hidden and not name.startswith('__'):
                    public.append(name)
            elif cls is None and depth <= 1:
                functions.append(name)
        for ch in line:
            if ch == '{':
                if pending is not None:
                    cls, cls_depth, pending = pending, depth, None
                    classes.append(cls)
                depth += 1
            elif ch == '}':
                depth -= 1
                if cls is not None and depth == cls_depth:
                    cls, cls_depth = None, -1
    for c in classes:
        if not c['methods']:
            del c['methods']
    if classes:
        info['classes'] = classes
    if functions:
        info['functions'] = functions
    if public:
        info['public'] = public  # popped by describe(), handed to the plugin (e.g. controller actions)
    return info


def parse_twig(text):
    info = {}
    m = TWIG_EXTENDS_RE.search(text)
    if m:
        info['extends'] = m.group(1)
    blocks = list(dict.fromkeys(TWIG_BLOCK_RE.findall(text)))
    if blocks:
        info['blocks'] = blocks
    inc = list(dict.fromkeys(TWIG_INCLUDE_RE.findall(text)))
    if inc:
        info['includes'] = inc
    return info


def parse_js(text):
    """Named functions / methods (Container.name) from the JS lexer of pc_blocks.py; event handlers and anonymous
    callbacks are left out (they have no name to look up)."""
    names = [b['qual'] for b in code_blocks.parse_js(text)
             if b['kind'] in ('function', 'method') and re.fullmatch(r'[\w$]+(?:\.[\w$]+)*', b['qual'])]  # not 'x.==' / on(click)
    names = list(dict.fromkeys(names))
    return {'functions': names} if names else {}


def parse_outline(text, ext):
    """py → functions / classes (methods) + 'outline' [[qual, start, end]] (Class.method for methods);
    md → 'outline' of headings h1-h3. Exact ranges from pc_blocks.py (Python ast, md headings)."""
    blocks = code_blocks.parse_py(text) if ext == 'py' else code_blocks.parse_md(text)
    if not blocks:
        return {}
    info = {'outline': [[b['qual'], b['start'], b['end']] for b in blocks]}
    if ext == 'py':
        top = [b for b in blocks if not any(o is not b and o['start'] <= b['start'] and b['end'] <= o['end'] for o in blocks)]
        funcs = [b['name'] for b in top if b['kind'] == 'function']
        classes = [{'name': c['name'], 'type': 'class',
                    'methods': [b['name'] for b in blocks if b['kind'] == 'method' and b['qual'] == c['qual'] + '.' + b['name']]}
                   for c in top if c['kind'] == 'class']
        if funcs:
            info['functions'] = funcs
        if classes:
            info['classes'] = classes
    return info


def walk(base, max_depth=None, skip_top=()):
    """{rel_dir: [(rel, path, stat)]} with dirs deeper than max_depth folded into their ancestor."""
    # os.scandir, not os.walk + Path.stat(): on Windows DirEntry.stat() comes with the directory listing (no extra
    # syscall per file), ~3× faster on the freshness check every where.py / hint call runs. Same order as os.walk:
    # files of a dir in listing order, sub-dirs sorted, depth first.
    groups = {}
    stack = [(str(base), '')]
    while stack:
        dirpath, rel = stack.pop()
        key = rel
        if max_depth is not None and rel:
            parts = rel.split('/')
            if len(parts) > max_depth:
                key = '/'.join(parts[:max_depth])
        bucket = groups.setdefault(key, [])
        subdirs = []
        try:
            it = os.scandir(dirpath)
        except OSError:
            continue
        with it:
            for e in it:
                try:
                    if e.is_dir():  # a link to a dir: listed as a dir, not entered (os.walk followlinks=False)
                        if not e.is_symlink() and e.name not in SKIP_DIRS and (rel or e.name not in skip_top):
                            subdirs.append(e.name)
                        continue
                    st = e.stat()
                except OSError:
                    continue
                bucket.append(((rel + '/' + e.name) if rel else e.name, Path(e.path), st))
        for d in sorted(subdirs, reverse=True):
            stack.append((os.path.join(dirpath, d), (rel + '/' + d) if rel else d))
    return groups


def signature(groups):
    """[count, size, newest mtime, hash of the sorted paths]: the hash catches a rename / move (same count, size, mtime)."""
    import hashlib  # lazy: only scope builds need it
    count = size = newest = 0
    paths = []
    for items in groups.values():
        for rel, _, st in items:
            count += 1
            size += st.st_size
            newest = max(newest, int(st.st_mtime))
            paths.append(rel)
    return [count, size, newest, hashlib.md5('\n'.join(sorted(paths)).encode('utf-8')).hexdigest()[:16]]


def dump(path, data, line_maps=('dirs', 'files', 'entries', 'packages')):
    """Pretty top level; one line per entry of the big maps (grep-friendly)."""
    parts = []
    for k, v in data.items():
        if k in line_maps and isinstance(v, dict) and v:
            rows = ',\n'.join('  ' + json.dumps(rk, ensure_ascii=False) + ': ' + json.dumps(rv, ensure_ascii=False)
                              for rk, rv in v.items())
            parts.append(' ' + json.dumps(k) + ': {\n' + rows + '\n }')
        else:
            parts.append(' ' + json.dumps(k) + ': ' + json.dumps(v, ensure_ascii=False))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{\n' + ',\n'.join(parts) + '\n}\n', encoding='utf-8')


class CodeMap:
    """Generic engine. Class attributes / hooks below are the plugin surface."""
    version = 1           # bump when describe() / file_refs() output changes → every map is re-parsed once
    map_name = 'codebase'
    vendor = 'vendor'     # composer vendor dir (scope 'vendor/<dir>' per package dir), None = off
    scopes = {}           # name → {'dir': rel dir, + options of build_scope}
    default = []          # scopes built when none is given ('vendor' = every vendor dir)
    root_dirs = []        # [(entry, scope)] of the top index, always listed
    root_optional = []    # [(entry, scope)] listed only when that scope's map exists
    top_files = []        # files of the project root listed with lines / bytes / mtime
    refs_scopes = set()   # scopes with per-file cross-reference facts (file_refs)

    def __init__(self, root, out=None):
        self.root = Path(root).resolve()
        self.out = Path(out) if out else self.root / '.claude' / self.map_name

    # ---------------------------------------------------------------- plugin hooks
    def scope_def(self, name):
        """(source dir, options) of a scope; None when unknown. Options: skip_top, skip_files, only_ext, files, max_depth,
        outline (py / md outline), public_only (PHP: public methods only)."""
        if name in self.scopes:
            opt = dict(self.scopes[name])
            return self.root / opt.pop('dir'), opt
        if self.vendor and name.startswith(self.vendor + '/'):
            d = self.root / name
            return (d, {'only_ext': {'php'}, 'public_only': True}) if d.is_dir() else None
        return None

    def describe(self, scope, rel, ext, text, info, public):
        """Project fields of one text file, added to info in place (after the PHP facts, before Twig / JS / outline)."""

    def refs_wanted(self, scope, rel):
        return False

    def file_refs(self, scope, rel, text):
        return {}

    def refs_meta(self):
        """Extra keys stored in each refs file; a different value makes the refs stale."""
        return {}

    def refs_path(self, scope):
        return self.root / '.claude' / 'codeindex' / ('refs-' + scope.replace('/', '-') + '.json')

    # ---------------------------------------------------------------- engine
    def out_path(self, scope):
        if scope == 'root':
            return self.out / (self.map_name + '.json')
        return self.out / (self.map_name + '-' + scope.replace('/', '-') + '.json')

    def describe_file(self, scope, rel, ext, text, opt):
        info = {}
        if ext == 'php':
            info.update(parse_php(text, public_only=opt.get('public_only', False)))
        public = info.pop('public', None)
        self.describe(scope, rel, ext, text, info, public)
        if ext in ('html', 'twig') and ('{%' in text or '{{' in text):
            info.update(parse_twig(text))
        elif ext in ('js', 'mjs') and not rel.endswith('.min.js'):
            info.update(parse_js(text))
        if opt.get('outline') and ext in ('py', 'md'):
            info.update(parse_outline(text, ext))
        return info

    def build_scope(self, scope, force, check):
        """Return 'stale' / 'fresh' / 'built' / 'missing'."""
        d = self.scope_def(scope)
        if d is None or not d[0].is_dir():
            return 'missing'
        base, opt = d
        groups = walk(base, opt.get('max_depth'), opt.get('skip_top', ()))
        if opt.get('skip_files'):
            groups = {k: [it for it in v if it[0] not in opt['skip_files']] for k, v in groups.items()}
        sig = signature(groups)
        target = self.out_path(scope)
        with_refs = scope in self.refs_scopes
        stamp = self.fresh_stamp(scope, sig, with_refs)
        if not force and self.fresh_stamps().get(scope) == stamp:
            return 'fresh'  # same inputs as the last full check → no JSON parse of the map / refs files
        old = load(target)
        same_version = bool(old) and old.get('version') == self.version
        meta = self.refs_meta() if with_refs else {}
        old_refs = load(self.refs_path(scope)) if with_refs else None
        refs_ok = not with_refs or bool(old_refs) and old_refs.get('version') == self.version \
            and all(old_refs.get(k) == v for k, v in meta.items())
        if same_version and refs_ok and old.get('signature') == sig and not force:
            self.save_stamp(scope, stamp)
            return 'fresh'
        if check:
            return 'stale'
        reuse = same_version and not force
        old_files = old.get('files', {}) if reuse else {}
        old_ref_files = old_refs.get('files', {}) if reuse and refs_ok and old_refs else {}
        only_ext = opt.get('only_ext')
        base_rel = base.relative_to(self.root).as_posix() + '/'
        dirs, files, refs = {}, {}, {}
        lines_total = 0
        for key in sorted(groups):
            items = groups[key]
            exts = {}
            size = 0
            for rel, path, st in items:
                e = ext_of(path.name)
                exts[e or '-'] = exts.get(e or '-', 0) + 1
                size += st.st_size
                if not opt.get('files', True) or e not in TEXT_EXT or (only_ext and e not in only_ext):
                    continue
                mtime = int(st.st_mtime)
                prev = old_files.get(rel)
                want_refs = with_refs and self.refs_wanted(scope, base_rel + rel)
                if prev and prev.get('mtime') == mtime and prev.get('bytes') == st.st_size \
                        and (not want_refs or rel in old_ref_files):
                    files[rel] = prev
                    if want_refs:
                        refs[rel] = old_ref_files[rel]
                    lines_total += prev.get('lines', 0)
                    continue
                text = read_text(path)
                entry = {'lines': text.count('\n') + (1 if text and not text.endswith('\n') else 0),
                         'bytes': st.st_size, 'mtime': mtime}
                if st.st_size <= PARSE_MAX:
                    entry.update(self.describe_file(scope, rel, e, text, opt))
                files[rel] = entry
                if want_refs:
                    refs[rel] = self.file_refs(scope, base_rel + rel, text) or 0  # 0 = parsed, no refs
                lines_total += entry['lines']
            dirs[key or '.'] = {'files': len(items), 'bytes': size, 'ext': dict(sorted(exts.items()))}
        if with_refs:  # read by tools only, never by Claude → compact, no indentation
            rp = self.refs_path(scope)
            rp.parent.mkdir(parents=True, exist_ok=True)
            rp.write_text(json.dumps({'scope': scope, 'version': self.version, **meta, 'files': refs},
                                     ensure_ascii=False, separators=(',', ':')), encoding='utf-8')
        data = {
            'generated_at': now_iso(),
            'scope': scope,
            'root': base.relative_to(self.root).as_posix(),
            'version': self.version,
            'signature': sig,
            'stats': {'dirs': len(dirs), 'files': sig[0], 'bytes': sig[1], 'lines': lines_total},
            'dirs': dirs,
        }
        if opt.get('files', True):
            data['files'] = files
        dump(target, data)
        self.save_stamp(scope, self.fresh_stamp(scope, sig, with_refs))
        return 'built'

    def stamp_path(self):
        return self.root / '.tmp' / 'codemap-fresh.json'

    def fresh_stamp(self, scope, sig, with_refs):
        """What a fresh scope depends on: version, tree signature, refs meta, size + mtime_ns of its map and refs file.
        Equal to the stamp saved by the last full check → still fresh (a hand-edited / rewritten output changes its stat)."""
        def stat_of(p):
            try:
                st = p.stat()
                return [st.st_size, st.st_mtime_ns]
            except OSError:
                return None
        return [self.version, sig, self.refs_meta() if with_refs else {}, stat_of(self.out_path(scope)),
                stat_of(self.refs_path(scope)) if with_refs else None]

    def fresh_stamps(self):
        if not hasattr(self, '_stamps'):
            self._stamps = load(self.stamp_path()) or {}
        return self._stamps

    def save_stamp(self, scope, stamp):
        stamps = self.fresh_stamps()
        if stamps.get(scope) == stamp:
            return
        stamps[scope] = stamp
        try:
            p = self.stamp_path()
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps(stamps, separators=(',', ':')), encoding='utf-8')
        except OSError:
            pass

    def vendor_dirs(self):
        v = self.root / self.vendor if self.vendor else None
        return sorted(p.name for p in v.iterdir() if p.is_dir() and p.name not in SKIP_DIRS) if v and v.is_dir() else []

    def build_vendor_index(self):
        vendor = self.vendor
        installed = load(self.root / vendor / 'composer' / 'installed.json') or {}
        pkgs = installed.get('packages', installed if isinstance(installed, list) else [])
        by_dir = {}
        for p in pkgs:
            ipath = p.get('install-path')
            top = (Path(vendor + '/composer') / ipath).as_posix() if ipath else vendor + '/' + p.get('name', '')
            top = os.path.normpath(top).replace('\\', '/').split('/')
            top = top[1] if len(top) > 1 and top[0] == vendor else p.get('name', '').split('/')[0]
            ns = []
            for kind in ('psr-4', 'psr-0'):
                ns += [k.rstrip('\\') for k in (p.get('autoload', {}).get(kind) or {})]
            by_dir.setdefault(top, []).append({'name': p.get('name'), 'version': p.get('version'),
                                               **({'namespaces': ns} if ns else {})})
        entries = {}
        for d in self.vendor_dirs():
            sub = load(self.out_path(vendor + '/' + d)) or {}
            entries[d] = {'composer': d in by_dir, 'packages': by_dir.get(d, []),
                          'stats': sub.get('stats'), 'json': self.out_path(vendor + '/' + d).name,
                          'generated_at': sub.get('generated_at')}
        dump(self.out_path(vendor), {'generated_at': now_iso(), 'scope': vendor, 'root': vendor, 'entries': entries})

    def build_root(self):
        entries = {}
        for optional, pairs in ((False, self.root_dirs), (True, self.root_optional)):
            for key, scope in pairs:
                sub = load(self.out_path(scope))
                if optional and not sub:
                    continue
                sub = sub or {}
                stats = {'dirs': len(sub.get('entries', {}))} if scope == self.vendor else sub.get('stats')
                entries[key] = {'type': 'dir', 'json': self.out_path(scope).name, 'root': sub.get('root', key),
                                'generated_at': sub.get('generated_at'), 'stats': stats}
        for f in self.top_files:
            p = self.root / f
            if p.is_file():
                st = p.stat()
                entries[f] = {'type': 'file', 'lines': read_text(p).count('\n'), 'bytes': st.st_size,
                              'mtime': int(st.st_mtime)}
        dump(self.out_path('root'), {'generated_at': now_iso(), 'scope': 'root', 'root': '.', 'entries': entries})

    def main(self, argv):
        force = '--force' in argv
        check = '--check' in argv
        args = [a.rstrip('/') for a in argv if not a.startswith('--')]
        if not args:
            args = list(self.default)
        scopes, vendor_touched = [], False
        for a in args:
            if a == 'root':
                continue
            if self.vendor and a == self.vendor:
                scopes += [self.vendor + '/' + d for d in self.vendor_dirs()]
                vendor_touched = True
            else:
                scopes.append(a)
                vendor_touched |= bool(self.vendor) and a.startswith(self.vendor + '/')
        status = {}
        for s in scopes:
            status[s] = self.build_scope(s, force, check)
        bad = [s for s, v in status.items() if v == 'missing']
        if bad:
            print('unknown scope:', ', '.join(bad))
        if check:
            stale = [s for s, v in status.items() if v == 'stale']
            print('stale: ' + (', '.join(stale) if stale else 'none'))
            return 1 if stale else 0
        built = [s for s, v in status.items() if v == 'built']
        if vendor_touched and (built or not self.out_path(self.vendor).exists()):
            self.build_vendor_index()
        if built or not self.out_path('root').exists() or 'root' in args:
            self.build_root()
        print('built: ' + (', '.join(built) if built else 'none (all fresh)'))
        return 1 if bad else 0


def from_config(root, cfg_path=None):
    """CodeMap of a project without a Python plugin: JSON config, else one scope per top-level dir."""
    root = Path(root).resolve()
    cfg_path = Path(cfg_path) if cfg_path else root / '.claude' / 'codemap.json'
    cfg = load(cfg_path) if cfg_path.is_file() else None
    cm = CodeMap(root, root / cfg['out'] if cfg and cfg.get('out') else None)
    if cfg:
        cm.version = cfg.get('version', cm.version)
        cm.vendor = cfg.get('vendor', cm.vendor)
        cm.scopes = {k: {o: set(v) if o in ('skip_top', 'skip_files', 'only_ext') else v for o, v in s.items()}
                     for k, s in cfg.get('scopes', {}).items()}
        cm.default = cfg.get('default') or list(cm.scopes) + ([cm.vendor] if cm.vendor else [])
        cm.root_dirs = [tuple(x) for x in cfg.get('root_dirs', [[s['dir'], k] for k, s in cfg.get('scopes', {}).items()])]
        cm.root_optional = [tuple(x) for x in cfg.get('root_optional', [])]
        cm.top_files = cfg.get('top_files', [])
        return cm
    out_rel = cm.out.relative_to(root).as_posix().split('/')
    for d in sorted(p.name for p in root.iterdir() if p.is_dir()):
        if d in SKIP_DIRS or d == cm.vendor and (root / d / 'composer').is_dir():
            continue
        if d == '.claude':
            cm.scopes['claude'] = {'dir': d, 'skip_top': {out_rel[1]} if out_rel[0] == '.claude' else set(),
                                   'skip_files': {'settings.local.json'}, 'outline': True}
        elif not d.startswith('.'):
            cm.scopes[d] = {'dir': d}
    if not (root / str(cm.vendor) / 'composer').is_dir():
        cm.vendor = None
    cm.default = list(cm.scopes) + ([cm.vendor] if cm.vendor else [])
    cm.root_dirs = [(s['dir'], k) for k, s in cm.scopes.items()] + ([(cm.vendor, cm.vendor)] if cm.vendor else [])
    cm.top_files = sorted(p.name for p in root.iterdir() if p.is_file() and ext_of(p.name) in TEXT_EXT)
    return cm


def cli(argv):
    def opt(name):
        if name in argv:
            i = argv.index(name)
            val = argv[i + 1] if i + 1 < len(argv) else None
            del argv[i:i + 2]
            return val
        return None
    cfg, root = opt('--config'), opt('--root')
    root = root or os.environ.get('CLAUDE_PROJECT_DIR') or os.getcwd()
    return from_config(root, cfg).main(argv)


if __name__ == '__main__':
    sys.exit(cli(sys.argv[1:]))
