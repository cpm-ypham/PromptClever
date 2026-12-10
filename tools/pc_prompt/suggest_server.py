#!/usr/bin/env python3
"""Workspace search server of the Prompt Translate "Suggest" box (pc_prompt).

extension.js starts one per VS Code window: python suggest_server.py --root <workspace> --port <n>
(the port is a hash of the workspace path; inject.js reads it from the `pts=` query that claude-patch.js adds to
the panel's webview/index.js URL). Binds 127.0.0.1 only; a browser request is answered only for a VS Code webview
origin; exits when its stdin closes (the extension host is gone). The SessionStart hook tools/pc_suggest_start.py
also starts it (same port + token) when none listens, with --detach: no stdin watch, it runs until killed / reboot.
Token (env PC_PROMPT_TOKEN, set by extension.js = claude-patch.js ptq('token'); the panel gets it as `ptk=`): every route
but /ping needs header X-PT-Token = token, a POST needs Content-Type application/json (never a CORS "simple" request),
POST /translate-config and /pc-config also an Origin (the panel only). No token in env -> a random one: nothing but /ping answers.

  GET  /ping[?n=<nonce>]  -> {"ok", "root", "ready", "files", "symbols", "providers"[, "proof": HMAC-SHA256(token, nonce)]}
  POST /suggest  {"text"} -> {"text": "<lines for the prompt>", "items": [...], "ms", "ready", "pending"}
  GET  /translate-config  -> {"endpoint", "timeout", "on", "file"}  (the "Dịch" switch: ../../pc_prompt-translate.json)
  POST /translate-config {"endpoint", "timeout"} -> saved config (https:// URL, http:// only to 127.0.0.1 / localhost,
                          timeout 1-5 s) or 400 {"error"}
  GET  /pc-config         -> {"text", "file"}  (the panel's ⚙ button: <root>/.claude/promptclever.json as text)
  POST /pc-config {"text"} -> written as typed when it parses as a JSON object, else 400 {"error"}
  POST /translate {"q": [...], "sl", "tl"} -> {"body": <response of the configured endpoint>} (never a caller URL)
  GET  /usage             -> {"enabled", "windows": {"five_hour"|"seven_day": {"pct", "resets_at"}} | null} (the usage row
                          below Claude's toolbar row;pc_claude.usage(), cached USAGE_TTL s; enabled only with tokens.usage_api = true)
(no HTTP route runs provider commands with caller-given arguments: the CLI --where below is the only way)

Only exact names from the text are looked up, never prose words: paths / file names (`a/b/c`, `x.php`, route-like
`setting/item`), code-shaped identifiers (snake_case, camelCase, `$var`, `name(`, `A::b`, `a->b`) and anything in
backticks (or a one-word quote). Each name -> its definitions (file:line) or the files / folders it names.

Providers (project adapters, `.claude/pc_prompt.json` {"providers": ["path/to/module.py", …]}): loaded in-process, index
kept in memory; each name also goes to them and their answer replaces the generic line (e.g. where.py). They run on one
worker thread (cached per name until a workspace file changes; names dropped from the prompt are cancelled); /suggest waits
at most BUDGET s, then returns what it has with "pending": n and the client asks again.

Step mode (first word = a scope keyword of `.claude/pc_prompt.json` "scopes" {word: folder}, and / or `|` segments
`{scope} {route|file} | {task} | {expect} | {test}`): ≤ 5 lines, one step each, only the detected ones, no header —
`scope: folder` · `file: <context lines joined, file lines first>` · `task:` · `expect:` (segments 2, 3; typed
without `|`: the English text minus scope word / names / test data, cut at an expected-result marker → / result: /
so that / should / must / kết quả / sao cho / phải) · `test:` (segment 4+, else URL / `/code/` / `x_id=n` / date in the prompt). The scope also sends route-like names to providers as `<folder name>:<name>` and keeps
generic hits inside the folder when there are any.

CLI test: python suggest_server.py --root . --query "fix renderReply in inject.js"   (--where "<args>": a provider command)
"""
import argparse
import hmac
import importlib.util
import json
import os
import re
import secrets
import shlex
import subprocess
import sys
import threading
import time
from concurrent.futures import CancelledError, ThreadPoolExecutor, wait
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, quote, urlencode, urlsplit
from urllib.request import Request, urlopen

if os.name == 'nt':
    # Run detached (pc_suggest_start.py: no console), every console child (git, rg, php / python of the providers) would
    # open its own window on each keystroke: default every Popen of this process to CREATE_NO_WINDOW.
    _popen_init = subprocess.Popen.__init__

    def _popen_no_window(self, *args, **kw):
        if not kw.get('creationflags'):
            kw['creationflags'] = subprocess.CREATE_NO_WINDOW
        _popen_init(self, *args, **kw)

    subprocess.Popen.__init__ = _popen_no_window

SKIP_DIRS = {'.git', 'node_modules', 'vendor', 'dist', 'build', '__pycache__', '.tmp', '.venv', 'venv',
             'cache', 'storage', '.idea', '.vscode'}
CODE_EXT = {'.php', '.js', '.mjs', '.cjs', '.ts', '.tsx', '.jsx', '.py', '.java', '.go', '.rb', '.cs', '.rs', '.kt',
            '.swift', '.c', '.h', '.cpp', '.hpp'}
FILE_EXT = CODE_EXT | {'.html', '.twig', '.css', '.scss', '.less', '.md', '.json', '.sql', '.yml', '.yaml', '.xml',
                       '.txt', '.ini', '.sh', '.ps1', '.bat', '.vue', '.svelte', '.env', '.lock', '.toml', '.csv'}
MAX_BYTES = 400_000
REFRESH = 20  # s: a request after this re-lists files and re-parses changed ones (in the background)
PER_TERM = 4
MAX_LINES = 10  # names looked up per suggestion
OUT_LINES = 5  # lines of the suggestion, header included: the overflow becomes one "more" line
OUT_WIDTH = 160  # chars per line: parts past it are dropped whole (… marks the cut), never a path cut in half
BUDGET = 0.9  # s a /suggest request waits for provider answers (the client's timeout is 1.5 s); the rest: "pending"
CHAIN_SKIP = ('this', '$this', 'self', 'parent', 'static')
NOT_FOUND = ('nothing named', ': not found')  # provider answers that only list close names: dropped when the index found it
# Step mode: first word of the prompt = a scope keyword (`.claude/pc_prompt.json` "scopes": {word: folder}) and / or `|`
# segments `{0} {1} | {2} | {3} | {4}` -> ≤ 5 lines, one step each, no numbers: scope, file, task, expect, test (detected only)
SCOPE_RX = re.compile(r'\s*([A-Za-z][\w-]*):?(?=\s|$)')
TEST_RES = [re.compile(r'https?://\S+'), re.compile(r'(?<![\w/.:])/[a-z][\w-]*/(?![\w/])'),
            re.compile(r'\b\w*id=\d+\b', re.I), re.compile(r'\b\d{4}-\d{2}-\d{2}\b')]
NAME_RX = re.compile(r'[?&]?\broute=\S+|`[^`]*`|\S+\.[A-Za-z]{1,5}\b|[\w.$-]+(?:/[\w.$-]+)+')  # routes / files / paths: step 1
# expected result inside free text: from the marker on (separators `→` / `expected:` / `kết quả:` dropped, words kept)
TEST_TAIL_RX = re.compile(r'(?:[\s,;:]*\b(?:test(?:ed)?(?: on| with| at)?|kiểm tra|chạy thử|thử)\b)+[\s,;:]*$', re.I)  # left by step 4 data
EXPECT_RX = re.compile(r'(?:→|=>|\bexpected\b:?|\bresult\b:|\bkết quả\b:?|\bmong muốn\b:?)|\b(?:so that|should|must|sao cho|phải)\b', re.I)

try:  # exact block ranges (promptclever core, sibling folder); missing (copied alone) -> start lines only
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
    import pc_blocks
except Exception:  # noqa: BLE001
    pc_blocks = None


def fit(line, width=OUT_WIDTH):
    """One line within width: cut after the last whole part (' · ' / ', ' separated) that fits, marked with …"""
    line = ' '.join(line.split())
    if len(line) <= width:
        return line
    cut = max(line.rfind(' · ', 0, width - 2), line.rfind(', ', 0, width - 2))
    return (line[:cut] if cut > width // 3 else line[:width - 2]) + ' …'

DEF_RE = re.compile(r'''^[ \t]*(?:export[ \t]+)?(?:default[ \t]+)?
    (?:(?:abstract|final|public|protected|private|static|async|readonly|pub)[ \t]+)*
    (?:(function|class|interface|trait|enum|def|func|fn|struct)[ \t]+&?\*?[ \t]*([A-Za-z_$][\w$]*)
      |(?:const|let|var)[ \t]+([A-Za-z_$][\w$]*)[ \t]*=[ \t]*(?:async[ \t]+)?(?:function\b|\([^)\n]*\)[ \t]*=>|[\w$]+[ \t]*=>)
      |(?:const[ \t]+|define\([ \t]*['"])?([A-Z][A-Z0-9_]{2,})['"]?[ \t]*(?:=(?!=)|,))''',
                    re.M | re.X)
TOKEN_RE = re.compile(r'(?:[A-Za-z0-9_$.\\/:]|-(?!>))+(?:(?:->|::)[A-Za-z0-9_$]+)*(\()?')  # `-` but not `->`: $this->a->b is one token
QUOTED_RE = re.compile(r'`([^`\n]{2,120})`|"([^"\n]{2,120})"|\'([^\'\n]{2,120})\'')
IDENT_RE = re.compile(r'[A-Za-z_$][\w$]{2,}')
# Error / stack-trace locations: `x.php on line 40` (PHP), `x.php(40)` (PHP trace), `File "x.py", line 40` (Python), `x.js:40[:7]`.
_LOC_PATH = r'(?:[A-Za-z]:)?[\w.$~\\/-]*[\w$~-]\.[A-Za-z]{1,5}'
LOC_RES = [re.compile(r'(?P<p>' + _LOC_PATH + r')\s+on\s+line\s+(?P<n>\d+)'),
           re.compile(r'File\s+"(?P<p>[^"\n]+)",\s+line\s+(?P<n>\d+)'),
           re.compile(r'(?P<p>' + _LOC_PATH + r')\((?P<n>\d+)\)'),
           re.compile(r'(?P<p>' + _LOC_PATH + r'):(?P<n>\d+)\b')]
MAX_LOCS = 3  # first frames of a trace: the most relevant


def code_shaped(word, called=False):
    return called or '_' in word.strip('_') or word.startswith('$') or bool(re.search(r'[a-z][A-Z]', word)) \
        or bool(re.search(r'[A-Za-z]\d|\d[A-Za-z]', word))


class Index:
    def __init__(self, root):
        self.root = os.path.abspath(root)
        self.files = []  # relative paths, '/'
        self.defs = {}  # name -> [(path, line, kind)]
        self.defs_ci = {}  # lower name -> same lists
        self.meta = {}  # path -> (mtime, size, [(name, line, kind)])
        self.stamps = {}  # path -> (mtime_ns, size) of every listed file: a change bumps gen
        self.gen = 0
        self.built = 0.0
        self.ready = False
        self.lock = threading.Lock()
        self.busy = threading.Lock()
        self.providers = []  # [(module, info)]
        self.pinfo = []  # [{"name", "ready", "error"}] for /ping
        self.scopes = {}  # scope keyword -> folder (`.claude/pc_prompt.json` "scopes")
        self.pool = ThreadPoolExecutor(max_workers=1)  # providers are not thread-safe: one worker, FIFO
        self.jobs = {}  # (gen, name) -> Future of the provider answer (the cache)
        self.blocks = {}  # (path, mtime) -> pc_blocks blocks (ranges of generic definitions)
        self.wanted = set()  # keys of the latest request: queued jobs outside it are cancelled

    # ---- providers ----
    def start_providers(self):
        """Queue the provider setup first, so every answer job runs after it."""
        try:
            with open(os.path.join(self.root, '.claude', 'pc_prompt.json'), encoding='utf-8') as f:
                cfg = json.load(f)
                names = cfg.get('providers', [])
                self.scopes = {k.lower(): v.rstrip('/') + '/' for k, v in (cfg.get('scopes') or {}).items()}
        except (OSError, ValueError, AttributeError):
            return
        if names:
            self.pool.submit(self._setup, names)

    def _setup(self, names):
        for i, rel in enumerate(names):
            info = {'name': rel, 'ready': False, 'error': ''}
            self.pinfo.append(info)
            path = os.path.join(self.root, rel)
            try:
                sys.path.insert(0, os.path.dirname(path))
                spec = importlib.util.spec_from_file_location(f'pc_provider_{i}', path)
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                if hasattr(mod, 'setup'):
                    mod.setup(self.root)
                self.providers.append((mod, info))
                info['ready'] = True
            except Exception as e:  # noqa: BLE001  a broken adapter must not stop the generic search
                info['error'] = f'{type(e).__name__}: {e}'[:300]

    def _refresh_providers(self):
        for mod, info in self.providers:
            try:
                if hasattr(mod, 'refresh'):
                    mod.refresh()
            except Exception as e:  # noqa: BLE001
                info['error'] = f'refresh: {type(e).__name__}: {e}'[:300]

    def _answer(self, key):
        if key not in self.wanted:  # the prompt no longer names it (typing): skip, asked again if it comes back
            raise CancelledError()
        for mod, info in self.providers:
            try:  # brief(name): the condensed one-line answer; answer(name): the full one (older providers)
                out = (mod.brief if hasattr(mod, 'brief') else mod.answer)(key[1])
            except Exception as e:  # noqa: BLE001
                info['error'] = f'answer {key[1]}: {type(e).__name__}: {e}'[:300]
                continue
            if out:
                return out
        return ''

    def _context(self, key):
        if key not in self.wanted:
            raise CancelledError()
        for mod, info in self.providers:
            if hasattr(mod, 'context'):
                try:
                    return mod.context(list(key[2]), key[3], key[4])
                except Exception as e:  # noqa: BLE001
                    info['error'] = f'context: {type(e).__name__}: {e}'[:300]
        return {}

    def _extra_terms(self, text):
        res = []
        for mod, _ in self.providers:
            try:
                res += mod.terms(text) if hasattr(mod, 'terms') else []
            except Exception:  # noqa: BLE001
                pass
        return res

    def run(self, args, timeout=60):
        """A provider's full command line (where.py --show / --outline / --and …), on the worker."""
        def go():
            for mod, _ in self.providers:
                if hasattr(mod, 'run'):
                    return mod.run(args)
            return 'no provider with run()'
        return self.pool.submit(go).result(timeout)

    # git ls-files per repo (gitignore respected); a nested repo / submodule is listed by its own git.
    def _git(self, base, rel):
        # Two listings per repo, started at once (each git call ~60-100 ms): -co = tracked + untracked files;
        # -oi --directory = ignored folders (collapsed), to find a nested repo the parent ignores (e.g.
        # .claude/promptclever). Nested repos are then listed in parallel threads, results kept in listing order.
        def start(*args):
            try:
                # stdin=DEVNULL: on Windows, inheriting the stdin pipe that watch_stdin() blocks on hangs CreateProcess.
                # CREATE_NO_WINDOW: the server may run detached (no console, pc_suggest_start.py); a console child
                # like git would then open a visible window per call.
                return subprocess.Popen(['git', '-C', base, 'ls-files', *args, '--exclude-standard', '-z'],
                                        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            except OSError:
                return None

        def collect(proc):
            if proc is None:
                return None
            try:
                out, _ = proc.communicate(timeout=30)
            except subprocess.SubprocessError:
                proc.kill()
                proc.communicate()
                return None
            return None if proc.returncode else out.decode('utf-8', 'replace').split('\0')

        co, oi = start('-co'), start('-oi', '--directory')
        listed, ignored = collect(co), collect(oi)
        if listed is None:
            return None
        res, subs = [], []
        for p in listed:
            if not p or any(s in SKIP_DIRS for s in p.rstrip('/').split('/')[:-1] + ([p.rstrip('/')] if p.endswith('/') else [])):
                continue
            if p.endswith('/') or os.path.isdir(os.path.join(base, p)):
                subs.append(p)
            else:
                res.append(rel + p)
        for p in ignored or []:
            if p.endswith('/') and not any(s in SKIP_DIRS for s in p.rstrip('/').split('/')) \
                    and os.path.exists(os.path.join(base, p, '.git')):
                subs.append(p)
        out = [None] * len(subs)

        def sub(i, p):
            out[i] = self._git(os.path.join(base, p), rel + p.rstrip('/') + '/')

        threads = [threading.Thread(target=sub, args=(i, p), daemon=True) for i, p in enumerate(subs)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        for r in out:
            res.extend(r or [])
        return res

    def _walk(self):
        res = []
        for d, dirs, files in os.walk(self.root):
            dirs[:] = [x for x in dirs if x not in SKIP_DIRS]
            rel = os.path.relpath(d, self.root).replace('\\', '/')
            res.extend((f if rel == '.' else rel + '/' + f) for f in files)
        return res

    def build(self):
        if not self.busy.acquire(blocking=False):
            return
        try:
            files = self._git(self.root, '') or self._walk()
            meta, stamps = {}, {}
            for p in files:
                full = os.path.join(self.root, p)
                try:
                    st = os.stat(full)
                except OSError:
                    continue
                stamps[p] = (st.st_mtime_ns, st.st_size)
                if os.path.splitext(p)[1].lower() not in CODE_EXT or '.min.' in p:
                    continue
                old = self.meta.get(p)
                if old and old[0] == st.st_mtime and old[1] == st.st_size:
                    meta[p] = old
                    continue
                syms = []
                if st.st_size <= MAX_BYTES:
                    try:
                        with open(full, encoding='utf-8', errors='replace') as f:
                            text = f.read()
                    except OSError:
                        text = ''
                    line, at = 1, 0
                    for m in DEF_RE.finditer(text):
                        line += text.count('\n', at, m.start())
                        at = m.start()
                        syms.append((m.group(2) or m.group(3) or m.group(4), line,
                                     m.group(1) or ('function' if m.group(3) else 'const')))
                meta[p] = (st.st_mtime, st.st_size, syms)
            defs, defs_ci = {}, {}
            for p, (_, _, syms) in meta.items():
                for name, line, kind in syms:
                    defs.setdefault(name, []).append((p, line, kind))
            for name, lst in defs.items():
                defs_ci.setdefault(name.lower(), []).extend(lst)
            with self.lock:
                changed = self.ready and stamps != self.stamps
                self.files, self.meta, self.defs, self.defs_ci, self.stamps = files, meta, defs, defs_ci, stamps
                self.built, self.ready = time.time(), True
                if changed:  # cached provider answers are stale: new generation, providers re-read first
                    self.gen += 1
                    self.jobs = {}
            if changed and self.providers:
                self.pool.submit(self._refresh_providers)
        finally:
            self.busy.release()

    def refresh(self):
        if time.time() - self.built > REFRESH:
            threading.Thread(target=self.build, daemon=True).start()

    # ---- query ----
    def locations(self, text):
        """[(text line no, workspace file, line)] of error / trace locations naming exactly one workspace file, prompt order."""
        res, keys = [], set()
        for rx in LOC_RES:
            for m in rx.finditer(text):
                t = self.rel(m.group('p')).lower()
                files = [p for p, _, k in self.find_path(t) if k == 'file' and (p.lower() == t or p.lower().endswith('/' + t))]
                key = (files[0], int(m.group('n'))) if len(files) == 1 else None
                if key and key not in keys:
                    keys.add(key)
                    res.append((m.start(), text.count('\n', 0, m.start())) + key)
        return [r[1:] for r in sorted(res)[:MAX_LOCS]]

    def terms(self, text):
        """[(term, kind, hint, name for the providers)] in prompt order, kind = 'loc' | 'path' | 'ident'; duplicates dropped.
        A location (`path:line`, first) also drops the quoted words of its line: an error message quotes values, not names."""
        out, seen = [], set()
        locs = self.locations(text)
        loc_lines = {ln for ln, _, _ in locs}
        for _, p, n in locs:
            seen.add(p.lower())
            out.append((f'{p}:{n}', 'loc', (), f'{p}:{n}'))

        def add(t, kind, hint=(), pt=None):
            t = t.rstrip('.,;:()[]{}<>!?\'"').lstrip('([{<\'"')  # a leading dot stays: .claude/…
            if len(t) >= 3 and t.lower() not in seen and not re.fullmatch(r'[\d.:/-]+', t):
                seen.add(t.lower())
                out.append((t, kind, tuple(h.lower() for h in hint if h and h.lower() not in CHAIN_SKIP + ('model',)), pt or t))

        def token(tok, called=False, force=False):
            if tok.lower().startswith(('http:', 'https:', 'www.')):
                return
            tok = re.sub(r'(?::\d+(?::\d+)?|\(\d+\))$', '', tok)  # x.php:40 / x.php(40): the file
            if '/' in tok or '\\' in tok or os.path.splitext(tok)[1].lower() in FILE_EXT:
                return add(self.rel(tok), 'path')
            parts = [p.strip(':-') for p in re.split(r'->|::|\.', tok)]
            w = parts[-1]  # a->b->fn: only fn is looked up; b, a rank its definitions in a / b paths first
            if IDENT_RE.fullmatch(w) and (force or code_shaped(w, called or len(parts) > 1)):
                chain = [p for p in parts if p and p.lower() not in CHAIN_SKIP]
                # $this->document->addScript / Document::addScript -> `document->addScript` (a service method for the
                # providers); a longer chain ($this->model->dir->file->fn) is a model call: the function name alone
                # a.b (table.column, obj.method): both names for the providers, which know which one it is
                pt = '->'.join(chain) if ('->' in tok or '::' in tok) and len(chain) == 2 else \
                    '.'.join(chain) if re.fullmatch(r'[A-Za-z_]\w*\.[A-Za-z_]\w*', tok) else None
                add(w, 'ident', parts[:-1], pt)
            elif force:  # quoted: every name in it
                for x in IDENT_RE.findall(tok):
                    add(x, 'ident')

        for m in QUOTED_RE.finditer(text):
            if text.count('\n', 0, m.start()) in loc_lines:
                continue
            q = next(g for g in m.groups() if g)
            toks = q.split()
            force = m.group(1) is not None or len(toks) == 1  # backticks / one quoted word: no shape test; quoted prose: code names only
            for tok in toks:
                tm = TOKEN_RE.fullmatch(tok.rstrip('.,;:')) or TOKEN_RE.match(tok)
                token((tm.group(0) if tm else tok).rstrip('(').rstrip('.,;:'), bool(tm and tm.group(1)), force)
        for m in TOKEN_RE.finditer(text):
            token(m.group(0).rstrip('(').rstrip('.,;:'), bool(m.group(1)))
        return out

    def rel(self, tok):
        t = tok.replace('\\', '/')
        root = self.root.replace('\\', '/').rstrip('/') + '/'
        if t.lower().startswith(root.lower()):
            t = t[len(root):]
        return re.sub(r'^\./', '', t).strip('/')

    def find_path(self, t):
        tl = t.lower()
        hits, dirs = [], {}
        for p in self.files:
            pl = p.lower()
            stem = os.path.splitext(pl)[0]
            if pl == tl or pl.endswith('/' + tl):
                hits.append((0, p))
            elif stem == tl or stem.endswith('/' + tl):
                hits.append((1, p))
            else:
                i = ('/' + pl).find('/' + tl + '/')
                if i >= 0:
                    d = p[:i + len(tl)]
                    dirs[d] = dirs.get(d, 0) + 1
        hits.sort(key=lambda h: (h[0], len(h[1]), h[1]))
        res = [(p, 0, 'file') for _, p in hits]
        res += [(d + '/', n, 'dir') for d, n in sorted(dirs.items(), key=lambda x: (len(x[0]), x[0]))]
        return res

    def find_ident(self, w, hint=()):
        res = self.defs.get(w) or self.defs_ci.get(w.lower(), [])
        res = sorted(res, key=lambda d: (-len(set(hint) & set(re.split(r'[/.]', d[0].lower()))), len(d[0]), d[0], d[1]))
        if not res:  # a file / folder named like it (pc_tokens -> pc_tokens.py)
            res = [r for r in self.find_path(w) if r[2] == 'dir' or os.path.splitext(os.path.basename(r[0]))[0].lower() == w.lower()]
        return res

    def block_end(self, path, name, line):
        """End line of the block named `name` starting at `line` (pc_blocks, cached per file version); 0 = unknown."""
        if pc_blocks is None:
            return 0
        meta = self.meta.get(path)
        key = (path, meta[0] if meta else 0)
        if key not in self.blocks:
            try:
                self.blocks[key] = pc_blocks.parse(__import__('pathlib').Path(self.root, path))[1] or []
            except Exception:  # noqa: BLE001
                self.blocks[key] = []
        # the parser's start includes a doc comment above the declaration: match by name + containing line
        hits = [b for b in self.blocks[key] if b.get('name') == name and b['start'] <= line <= b['end']]
        return min(hits, key=lambda b: b['end'] - b['start'])['end'] if hits else 0

    def suggest(self, text, budget=BUDGET, en=''):
        """budget = s to wait for provider answers (None = all of them: CLI). en = the English translation of a Vietnamese
        prompt: its plain words go to the providers' words() (prose lookup on the language the code is named in)."""
        t0 = time.time()
        self.refresh()
        terms = self.terms(text)
        seen = {t[0].lower() for t in terms}
        terms += [(w, 'ident', (), w) for w in self._extra_terms(text) if w.lower() not in seen]
        terms = terms[:MAX_LINES]
        sc = self.scope(text)
        if sc:  # a route-like name (no extension) goes to the providers as `<scope folder name>:<name>`
            base = os.path.basename(sc[1].rstrip('/'))
            terms = [x for x in terms if not (x[1] == 'path' and f'/{x[0]}/' in text and '/' not in x[0])]  # `/demo/` = test data
            terms = [(t, k, h, f'{base}:{p}' if k == 'path' and '.' not in t.rsplit('/', 1)[-1] else p) for t, k, h, p in terms]
        answers, pending = {}, 0
        if self.providers:
            with self.lock:
                keys = list(dict.fromkeys((self.gen, t[3]) for t in terms))
                self.wanted = set(keys)
                for k, f in self.jobs.items():
                    if k not in self.wanted:
                        f.cancel()  # queued only; a running answer finishes and stays cached
                for k in keys:
                    f = self.jobs.get(k)
                    if f is None or (f.done() and (f.cancelled() or f.exception())):
                        self.jobs[k] = self.pool.submit(self._answer, k)
                futs = {k: self.jobs[k] for k in keys}
            wait(list(futs.values()), timeout=budget)
            for k, f in futs.items():
                if f.done() and not f.cancelled() and not f.exception():
                    answers[k[1]] = f.result()
                else:
                    pending += 1
        # context(names, en, text) of a provider: the prompt as a whole (intent, relations between its names) -> {'lines':
        # {name: line, '' = drop}, 'extra': [lines]} ('extra' replaces words()); queued after the answers, same worker
        ctx = {}
        if any(hasattr(m, 'context') for m, _ in self.providers):
            ck = ('ctx', self.gen, tuple(t[3] for t in terms), en.strip(), text)
            with self.lock:
                self.wanted.add(ck)
                f = self.jobs.get(ck)
                if f is None or (f.done() and (f.cancelled() or f.exception())):
                    f = self.jobs[ck] = self.pool.submit(self._context, ck)
            wait([f], timeout=None if budget is None else max(0.05, budget - (time.time() - t0)))
            if f.done() and not f.cancelled() and not f.exception():
                ctx = f.result() or {}
            else:
                pending += 1
        rep = ctx.get('lines', {})
        with self.lock:
            # entries in prompt order: [names, kind, data]; kind 'text' = finished line(s), 'defs' = generic definitions
            # of one file (merged across names: `path: a() 10-40, b() 50-80`), 'path' = a file / folder the prompt names
            items, entries, by_file, shown = [], [], {}, set()
            for term, kind, hint, pt in terms:
                if rep.get(pt, None) == '':  # the provider's context says this name adds nothing
                    continue
                ans = rep.get(pt) or answers.get(pt, '')
                if kind == 'loc':  # provider answer, else the file + the nearest definition above the line
                    p, n = term.rsplit(':', 1)
                    near = max((s for s in self.meta.get(p, (0, 0, []))[2] if s[1] <= int(n)), key=lambda s: s[1], default=None)
                    entries.append([[pt], 'text', ans or f'- @{term}' + (f' in {near[2]} {near[0]}()' if near else '')])
                    continue
                found = self.find_path(term) if kind == 'path' else self.find_ident(term, hint)
                found = [f for f in found if (f[0], f[1]) not in shown]
                if sc:  # hits inside the scope folder only, when there are any
                    found = [f for f in found if f[0].startswith(sc[1])] or found
                if ans and found and any(x in ans.split('\n', 1)[0] for x in NOT_FOUND):  # close names only when nothing else
                    ans = ''
                if kind == 'path' and found and found[0][2] == 'file':  # a file: a short line, skipped if another line names it
                    entries.append([[pt], 'path', (found[0][0], ans)])
                    continue
                if ans:
                    entries.append([[pt], 'text', ans])
                    continue
                for f in found[:PER_TERM]:
                    shown.add((f[0], f[1]))
                    items.append({'term': term, 'path': f[0], 'line': f[1] if f[2] != 'dir' else 0, 'kind': f[2]})
                    if f[2] == 'dir':
                        entries.append([[pt], 'text', f'- {f[0]} ({f[1]} files)'])
                    elif f[2] == 'file':
                        entries.append([[pt], 'path', (f[0], '')])
                    else:
                        end = self.block_end(f[0], term, f[1])
                        ref = f'{term}() {f[1]}-{end}' if end > f[1] else f'{term}() :{f[1]}'
                        if f[0] in by_file:
                            by_file[f[0]][2][1].append(ref)
                            by_file[f[0]][0].append(pt)
                        else:
                            by_file[f[0]] = [[pt], 'defs', (f[0], [ref])]
                            entries.append(by_file[f[0]])
            if ctx:
                entries += [[[], 'text', x] for x in ctx.get('extra', [])]
            elif en.strip():  # plain English words naming a table / route folder: one short line each
                skip = {t[0].lower() for t in terms} | {t[3].lower() for t in terms}
                for mod, info in self.providers:
                    if hasattr(mod, 'words'):
                        try:
                            entries += [[[], 'text', x] for x in mod.words(en, skip)]
                        except Exception as e:  # noqa: BLE001
                            info['error'] = f'words: {type(e).__name__}: {e}'[:300]
        lines = []  # [(names, line)]
        for names, kind, data in entries:
            if kind == 'defs':
                lines.append((list(dict.fromkeys(names)), f'- {data[0]}: ' + ', '.join(dict.fromkeys(data[1]))))
            elif kind == 'text':
                lines += [(names, x) for x in data.splitlines() if x.strip()]
        texts = '\n'.join(x for _, x in lines)
        for names, kind, data in entries:  # a file another line already points into adds nothing
            if kind == 'path' and data[0] not in texts:
                lines += [(names, x) for x in (data[1] or f'- @{data[0]}').splitlines() if x.strip()]
        lines = [(n, fit(x)) for n, x in lines]
        src = en if '|' in en else text
        segs = [s.strip() for s in src.split('|')] if '|' in src else []
        if sc or segs:
            body = '\n'.join(self.steps(sc, segs, [x for _, x in lines], text, en))
            return {'text': body, 'items': items, 'ms': round((time.time() - t0) * 1000, 1), 'ready': self.ready, 'pending': pending}
        room = OUT_LINES - 1  # the header is a line
        if len(lines) > room:  # most relevant first (locations, then prompt order): the rest named on one line
            rest = list(dict.fromkeys(n for names, _ in lines[room - 1:] for n in names))
            hint = next((mod.more(rest) for mod, _ in self.providers if hasattr(mod, 'more') and rest), '')
            lines = lines[:room - 1] + [((), fit(hint or f'- +{len(lines) - room + 1} more lines'
                                                 + (f': {", ".join(dict.fromkeys(rest))}' if rest else '')))]
        body = ('Relevant Context:\n' + '\n'.join(x for _, x in lines)) if lines else ''
        return {'text': body, 'items': items, 'ms': round((time.time() - t0) * 1000, 1), 'ready': self.ready, 'pending': pending}

    def scope(self, text):
        """(keyword, folder) when the first word of the prompt is a scope keyword, else None."""
        m = SCOPE_RX.match(text)
        d = m and self.scopes.get(m.group(1).lower())
        return (m.group(1).lower(), d) if d else None

    def task_expect(self, src):
        """Free text (no `|`) -> (task, expect): the prompt without its scope word, names (step 1) and test data (step 4),
        cut at the first expected-result marker (EXPECT_RX); expect '' when there is none."""
        m = SCOPE_RX.match(src)
        s = src[m.end():] if m and m.group(1).lower() in self.scopes else src
        for rx in TEST_RES + [NAME_RX]:
            s = rx.sub(' ', s)
        s = ' '.join(w for w in s.split() if not code_shaped(w.strip('.,;:()')))  # identifiers belong to step 1
        e = EXPECT_RX.search(s)
        task = s[:e.start()] if e else s
        expect = s[e.start():].lstrip('→=>') if e else ''
        if e and e.group(0).lower().rstrip(':') in ('expected', 'result', 'kết quả', 'mong muốn'):
            expect = s[e.end():]
        return tuple(TEST_TAIL_RX.sub('', x).strip(' ,.;:-') for x in (task, expect))

    def steps(self, sc, segs, ctx, text, en=''):
        """Step mode, ≤ 5 lines, one step each, a step only when detected, no numbers: scope (keyword), file (the context lines
        joined, most relevant first), task / expect (`|` segments 2 and 3, else task_expect() of the English text,
        the Vietnamese one until it arrives), test (segment 4+, else test data in the prompt: URL, `/code/`, `x_id=n`, date)."""
        out = [f'scope: {sc[1]}'] if sc else []
        if ctx:  # file lines (`@path`, `a/b.ext`) first, then the rest in their order
            ctx = sorted((x.removeprefix('- ') for x in ctx), key=lambda x: not re.match(r'@|[\w.$-]+/\S*\.\w+', x))
            out.append(fit('file: ' + ' · '.join(ctx)))
        te = segs[1:3] if segs else self.task_expect(en.strip() or text)
        for i, label in ((0, 'task'), (1, 'expect')):
            if len(te) > i and te[i]:
                out.append(fit(f'{label}: {te[i]}'))
        test = ' · '.join(s for s in segs[3:] if s)
        if not test:
            found = []
            for rx in TEST_RES:
                found += [x for x in rx.findall(text) if not any(x in y for y in found)]
            test = ', '.join(dict.fromkeys(found))
        if test:
            out.append(fit(f'test: {test}'))
        return out[:OUT_LINES]


# Translation endpoint of the panel's "Dịch" switch (no default: the text leaves the machine; the user sets it in the popup).
# File in the PromptClever folder (gitignored), shared with translate.js (Node side reads it directly).
TRANSLATE_CONFIG = Path(__file__).resolve().parents[2] / 'pc_prompt-translate.json'
TIMEOUT_DEF, TIMEOUT_MIN, TIMEOUT_MAX = 3, 1, 5  # s, same as TIMEOUT of translate.js
# https:// only; http:// only to this machine: a prompt never crosses the network in plaintext (= ENDPOINT_RE of translate.js)
ENDPOINT_RE = re.compile(r'(https://\S+|http://(127\.0\.0\.1|localhost)(:\d+)?([/?#]\S*)?)', re.I)


def norm_translate_config(c):
    c = c if isinstance(c, dict) else {}
    endpoint = str(c.get('endpoint') or '').strip()
    try:
        timeout = float(c.get('timeout'))
    except (TypeError, ValueError):
        timeout = 0
    if not timeout > 0:
        timeout = TIMEOUT_DEF
    timeout = min(TIMEOUT_MAX, max(TIMEOUT_MIN, timeout))
    ok = ENDPOINT_RE.fullmatch(endpoint) and len(endpoint) <= 500
    return {'endpoint': endpoint if ok else '', 'timeout': int(timeout) if timeout == int(timeout) else timeout,
            'on': bool(ok and c.get('on'))}  # the "Dịch" switch state, kept across VS Code restarts


def translate_config():
    try:
        return norm_translate_config(json.loads(TRANSLATE_CONFIG.read_text(encoding='utf-8')))
    except (OSError, ValueError):
        return norm_translate_config(None)


def save_translate_config(body):
    """POST /translate-config {"endpoint", "timeout"[, "on" = true]}: validated (ENDPOINT_RE, timeout 1-5 s), then written.
    {"on"} alone: only the switch state of the saved config is updated."""
    if 'endpoint' not in body and 'on' in body:
        cfg = dict(translate_config(), on=bool(body.get('on')))
        if cfg['on'] and not cfg['endpoint']:
            return 400, {'error': 'chưa cấu hình endpoint dịch'}
        return _write_translate_config(cfg)
    endpoint = str(body.get('endpoint') or '').strip()
    try:
        timeout = float(body.get('timeout'))
    except (TypeError, ValueError):
        return 400, {'error': 'timeout phải là số giây'}
    if not TIMEOUT_MIN <= timeout <= TIMEOUT_MAX:
        return 400, {'error': f'timeout phải từ {TIMEOUT_MIN} đến {TIMEOUT_MAX} giây'}
    cfg = norm_translate_config({'endpoint': endpoint, 'timeout': timeout, 'on': body.get('on', True)})
    if not cfg['endpoint']:
        return 400, {'error': 'endpoint phải là URL https:// (http:// chỉ cho 127.0.0.1 / localhost)'}
    return _write_translate_config(cfg)


def _write_translate_config(cfg):
    try:
        TRANSLATE_CONFIG.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    except OSError as e:
        return 500, {'error': f'không ghi được {TRANSLATE_CONFIG.name}: {e}'}
    return 200, dict(cfg, file=str(TRANSLATE_CONFIG))


def pc_config_file(root):
    return Path(root) / '.claude' / 'promptclever.json'


def pc_config_read(root):
    """GET /pc-config: the PromptClever project config as text (the panel's ⚙ popup)."""
    f = pc_config_file(root)
    try:
        return 200, {'text': f.read_text(encoding='utf-8'), 'file': str(f)}
    except OSError as e:
        return 500, {'error': f'không đọc được {f.name}: {e}'}


def pc_config_save(root, body):
    """POST /pc-config {"text"}: written as typed once it parses as a JSON object."""
    text = body.get('text')
    if not isinstance(text, str):
        return 400, {'error': 'text'}
    try:
        if not isinstance(json.loads(text), dict):
            raise ValueError('phải là object {…}')
    except ValueError as e:
        return 400, {'error': f'JSON lỗi: {e}'}
    f = pc_config_file(root)
    try:
        f.write_text(text.rstrip() + '\n', encoding='utf-8', newline='')
    except OSError as e:
        return 500, {'error': f'không ghi được {f.name}: {e}'}
    return 200, {'text': text.rstrip() + '\n', 'file': str(f)}


def translate_proxy(body):
    """POST /translate {"q": [...], "sl", "tl"} -> {"body": <endpoint response text>}: only the configured endpoint
    (never a caller-given URL), its timeout. The webview CSP needs no endpoint host this way."""
    cfg = translate_config()
    if not cfg['endpoint']:
        return 409, {'error': 'chưa cấu hình endpoint dịch'}
    qs, sl, tl = body.get('q'), str(body.get('sl') or ''), str(body.get('tl') or '')
    if not isinstance(qs, list) or not qs or not all(isinstance(q, str) for q in qs):
        return 400, {'error': 'q'}
    if not (re.fullmatch(r'[A-Za-z-]{2,10}', sl) and re.fullmatch(r'[A-Za-z-]{2,10}', tl)):
        return 400, {'error': 'sl / tl'}
    url = cfg['endpoint'] + ('&' if '?' in cfg['endpoint'] else '?') + urlencode({'sl': sl, 'tl': tl})
    data = '&'.join('q=' + quote(q, safe='') for q in qs).encode('utf-8')
    req = Request(url, data=data, method='POST', headers={
        'Content-Type': 'application/x-www-form-urlencoded;charset=UTF-8', 'User-Agent': 'Mozilla/5.0'})
    try:
        with urlopen(req, timeout=cfg['timeout']) as r:
            return 200, {'body': r.read(2_000_000).decode('utf-8', 'replace')}
    except HTTPError as e:
        return 502, {'error': f'HTTP {e.code}'}
    except (URLError, OSError) as e:
        reason = getattr(e, 'reason', e)
        if isinstance(reason, TimeoutError) or 'timed out' in str(reason):
            return 504, {'error': f'quá {cfg["timeout"]}s'}
        return 502, {'error': str(reason)[:200]}


def ping_proof(token, nonce):
    return hmac.new(token.encode(), nonce.encode(), 'sha256').hexdigest()


USAGE_TTL = 30  # s between two /api/oauth/usage calls behind GET /usage (one per window open, shared by all panels)
_usage = {'t': 0.0, 'windows': None}
_usage_lock = threading.Lock()
TOOLS_DIR = str(Path(__file__).resolve().parent.parent)  # pc_claude.py / pc_config.py


def usage_summary():
    """GET /usage: used % + reset time of the 5 h and weekly windows (pc_claude.usage(): the private /api/oauth/usage,
    login token never printed / sent to the panel). {"enabled": false} unless .claude/promptclever.json
    tokens.usage_api is true and not offline; a failed call keeps the last answer and retries after USAGE_TTL;
    while a call runs, other requests get the last answer at once (no queue behind the 0.5-2 s HTTP call)."""
    if TOOLS_DIR not in sys.path:
        sys.path.insert(0, TOOLS_DIR)
    import pc_claude  # cached in sys.modules after the first call
    import pc_config
    if pc_config.get('tokens.usage_api') is not True or pc_config.offline():
        return {'enabled': False}
    if time.time() - _usage['t'] >= USAGE_TTL and _usage_lock.acquire(blocking=False):
        try:
            _usage['t'] = time.time()
            d = pc_claude.usage()
            if d:
                win = {}
                for k in ('five_hour', 'seven_day'):
                    w = d.get(k)
                    if isinstance(w, dict):
                        pct = w.get('utilization_precise', w.get('utilization'))
                        win[k] = {'pct': pct if isinstance(pct, (int, float)) else None, 'resets_at': w.get('resets_at')}
                _usage['windows'] = win or None
        finally:
            _usage_lock.release()
    return {'enabled': True, 'windows': _usage['windows']}


def make_handler(index, port, token):
    hosts = {f'127.0.0.1:{port}', f'localhost:{port}'}

    class Handler(BaseHTTPRequestHandler):
        def origin(self):
            """Allowed Origin to echo ('' = not a browser), None = refuse (other host / web page)."""
            if self.headers.get('Host', '') not in hosts:  # DNS rebinding
                return None
            o = self.headers.get('Origin')
            if o is None:
                return ''
            return o if o.startswith(('vscode-webview://', 'vscode-file://')) else None

        def authed(self):
            return hmac.compare_digest(self.headers.get('X-PT-Token', ''), token)

        def reply(self, code, obj, origin=''):
            body = json.dumps(obj, ensure_ascii=False).encode('utf-8')
            self.send_response(code)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
            if origin:
                self.send_header('Access-Control-Allow-Origin', origin)
                self.send_header('Vary', 'Origin')
            self.end_headers()
            self.wfile.write(body)

        def do_OPTIONS(self):
            o = self.origin()
            if not o:
                return self.reply(403, {'error': 'origin'})
            self.send_response(204)
            self.send_header('Access-Control-Allow-Origin', o)
            self.send_header('Access-Control-Allow-Methods', 'GET, POST')
            self.send_header('Access-Control-Allow-Headers', 'Content-Type, X-PT-Token')
            self.send_header('Access-Control-Allow-Private-Network', 'true')
            self.send_header('Vary', 'Origin')
            self.end_headers()

        def do_GET(self):
            o = self.origin()
            if o is None:
                return self.reply(403, {'error': 'origin'})
            u = urlsplit(self.path)
            if u.path == '/ping':
                r = {'ok': True, 'root': index.root, 'ready': index.ready, 'files': len(index.files),
                     'symbols': len(index.defs), 'providers': index.pinfo}
                n = (parse_qs(u.query).get('n') or [''])[0]
                if 8 <= len(n) <= 64:
                    r['proof'] = ping_proof(token, n)
                return self.reply(200, r, o)
            if not self.authed():
                return self.reply(403, {'error': 'token'}, o)
            if self.path == '/translate-config':
                return self.reply(200, dict(translate_config(), file=str(TRANSLATE_CONFIG)), o)
            if self.path == '/usage':
                return self.reply(200, usage_summary(), o)
            if self.path == '/pc-config':
                return self.reply(*pc_config_read(index.root), o)
            self.reply(404, {'error': 'not found'}, o)

        def do_POST(self):
            o = self.origin()
            if o is None:
                return self.reply(403, {'error': 'origin'})
            if self.path not in ('/suggest', '/translate', '/translate-config', '/pc-config'):
                return self.reply(404, {'error': 'not found'}, o)
            if not self.authed():
                return self.reply(403, {'error': 'token'}, o)
            if not self.headers.get('Content-Type', '').lower().startswith('application/json'):
                return self.reply(415, {'error': 'Content-Type application/json'}, o)
            if self.path in ('/translate-config', '/pc-config') and not o:
                return self.reply(403, {'error': 'origin'}, o)
            n = int(self.headers.get('Content-Length') or 0)
            if n > 65536:
                return self.reply(413, {'error': 'too large'}, o)
            try:
                body = json.loads(self.rfile.read(n).decode('utf-8') or '{}')
                if not isinstance(body, dict):
                    raise ValueError
            except ValueError:
                return self.reply(400, {'error': 'json'}, o)
            if self.path == '/translate-config':
                code, obj = save_translate_config(body)
                return self.reply(code, obj, o)
            if self.path == '/pc-config':
                return self.reply(*pc_config_save(index.root, body), o)
            if self.path == '/translate':
                code, obj = translate_proxy(body)
                return self.reply(code, obj, o)
            self.reply(200, index.suggest(str(body.get('text', '')), en=str(body.get('en', '') or '')), o)

        def log_message(self, *a):
            pass

    return Handler


class Server(ThreadingHTTPServer):
    allow_reuse_address = False  # Windows SO_REUSEADDR would let a 2nd server share the port silently
    daemon_threads = True


# Running servers, one per workspace: {"<normcase abs root>": {"pid", "port", "started"}}. Written on start, removed on
# a clean exit. On VS Code start the extension keeps the listed server of each workspace when that process is still
# alive with that --root, and kills every other suggest_server.py process (killStale of extension.js).
SERVERS_FILE = Path.home() / '.pc_prompt-servers.json'


def servers_key(root):
    return os.path.normcase(os.path.abspath(root))


def servers_update(fn):
    try:
        d = json.loads(SERVERS_FILE.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        d = {}
    if not isinstance(d, dict):
        d = {}
    fn(d)
    try:
        SERVERS_FILE.write_text(json.dumps(d, indent=2) + '\n', encoding='utf-8')
    except OSError:
        pass


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--root', default='.')
    ap.add_argument('--port', type=int, default=0)
    ap.add_argument('--detach', action='store_true',
                    help='started by tools/pc_suggest_start.py (no extension host): do not exit when stdin closes')
    ap.add_argument('--query', help='CLI test: print the suggestion for this text and exit')
    ap.add_argument('--en', help='CLI test, with --query: its English translation (words() of the providers)')
    ap.add_argument('--where', help='CLI test: run this provider command line (e.g. "--show inject.js suggest") and exit')
    a = ap.parse_args()
    index = Index(a.root)
    if a.query is not None or a.where is not None:
        with __import__('contextlib').suppress(Exception):
            sys.stdout.reconfigure(encoding='utf-8', errors='replace')
        t0 = time.time()
        index.build()
        index.start_providers()
        index.pool.submit(lambda: None).result()  # providers set up
        print(f'index: {len(index.files)} files, {len(index.defs)} names, providers: '
              f'{index.pinfo or "none"}, {round((time.time() - t0) * 1000)} ms')
        if a.where is not None:
            print(index.run(shlex.split(a.where)))
            return 0
        for budget in (None, BUDGET):  # cold (every answer computed), then warm (cached)
            r = index.suggest(a.query, budget, a.en or '')
            print(r['text'] or '(nothing)') if budget is None else None
            print(f'query {"cold" if budget is None else "warm"}: {r["ms"]} ms, pending {r["pending"]}')
        return 0
    token = os.environ.pop('PC_PROMPT_TOKEN', '') or secrets.token_hex(16)
    try:
        srv = Server(('127.0.0.1', a.port), make_handler(index, a.port, token))
    except OSError:
        try:  # port taken: fine when it is our server for the same workspace (another window): it proves the token
            nonce = secrets.token_hex(16)
            other = json.loads(urlopen(f'http://127.0.0.1:{a.port}/ping?n={nonce}', timeout=2).read())
            if (os.path.normcase(other.get('root', '')) == os.path.normcase(index.root)
                    and hmac.compare_digest(str(other.get('proof', '')), ping_proof(token, nonce))):
                return 0
        except Exception:
            pass
        print(f'port {a.port} in use by another program (it does not prove the token of this workspace)', file=sys.stderr)
        return 2
    threading.Thread(target=index.build, daemon=True).start()
    index.start_providers()

    def watch_stdin():  # the extension host keeps stdin open; EOF = it is gone
        try:
            while sys.stdin.buffer.read(4096):
                pass
        except Exception:
            pass
        srv.shutdown()

    # Exit when this file is edited (the extension's fs.watch / minute check / SessionStart restarts the new code)
    # or the --root folder is gone (a deleted temp copy: nothing left to serve). Polled every 1 s (2 stat calls).
    def watch_source():
        me, root = Path(__file__), Path(a.root)
        try:
            m0 = me.stat().st_mtime
            while True:
                time.sleep(1)
                if me.stat().st_mtime != m0 or not root.is_dir():
                    break
        except OSError:
            pass
        srv.shutdown()

    if not a.detach and not sys.stdin.isatty():
        threading.Thread(target=watch_stdin, daemon=True).start()
    threading.Thread(target=watch_source, daemon=True).start()
    servers_update(lambda d: d.__setitem__(servers_key(a.root), {'pid': os.getpid(), 'port': a.port, 'started': int(time.time())}))
    try:
        srv.serve_forever()
    finally:
        key = servers_key(a.root)
        servers_update(lambda d: d.pop(key, None) if (d.get(key) or {}).get('pid') == os.getpid() else None)
    return 0


if __name__ == '__main__':
    sys.exit(main())
