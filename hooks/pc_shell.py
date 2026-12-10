"""PreToolUse hook (Bash | PowerShell): deny multi-line shell input that is known to fail, before it runs.

- PowerShell `python|php|node … - @'…'@`: a here-string is an ARGUMENT, not stdin → the interpreter opens
  its REPL and hangs until the 120 s timeout (2026-11-30). Fix: Bash tool `python - <<'PY'`, or Write the
  script to the scratchpad and run `python -I <file>`.
- Bash heredoc `<<WORD` / `<<'WORD'` whose terminator line (WORD alone, column 0; tabs allowed for `<<-`)
  never appears → "unexpected EOF while looking for matching" (2026-11-30).
- grep / rg / Select-String / findstr (or the Grep tool) on a file of config shell.deny_search (e.g. the schema
  dumps listed in `.claude/schemas.json`) as a file operand or piped in (`cat dump.sql | grep`); a name inside a
  pattern or an option value is not an operand (args parsed like the declaration check): a table name guessed without
  its prefix misses → 2–3 retry calls with long SQL output (2026-11-30). Fix: `where.py <table>` (one call:
  real name, pk, columns, models). Raw SQL still readable by line range (`sed -n a,bp`); paths of config `allow` not checked.
  GNU `grep -r` on a folder holding such a file (no --include / --exclude): not denied, a note (`--exclude=*.sql`,
  or rg / the Grep tool, which skip it via the project's .ignore).
- grep / rg / git grep / Select-String / findstr (or the Grep tool) whose pattern is a declaration keyword (config
  shell.deny_decl: function / def / class / public … ) on code files or a folder: the agent lists the functions of a
  file line by line (transcripts 2026-12: ~1 200 such greps, `function` alone 673 in 155 sessions) instead of one
  `where.py --outline <file>` / `--show <file> <name>` / `where.py <name>`. Output of a pipe (`git diff | grep def`),
  non-code files (.md, .html, .json …) and commands with the marker `pc:grep-ok` pass.
- grep / rg / git grep (or the Grep tool) of plain names only (config shell.deny_name: `checkJwt`, `a\\|b`) on ONE
  path under config where.text_roots (transcripts 2026-12-03..07: agents grepped names where.py answers). Proven per
  call, never by the pattern's shape alone: the hook runs `where.py <names> --in <dir>` / `--show <file> <names>`,
  scans the searched files itself and denies only when every (file, line) the grep would print is in where.py's
  output, which it returns as the deny reason (no lost info, no extra call). -i / -v / -x / -L, regex, other paths,
  non-code filters, pipe output, cut / missing output, a timeout and the marker pass.
Silent otherwise. Reason goes back to Claude (permissionDecision deny).
"""
import os
import sys

_GATE_WORDS = (b'grep', b'egrep', b'rg', b'select-string', b'sls', b'findstr')  # = SEARCH, lower case


def may_deny(raw):
    """False when the raw hook JSON cannot lead to a deny: no Grep tool / search command word (decl / name / schema
    grep), no heredoc `<<`, no here-string `@'` / `@"`. Bytes only, no json / re (~15 ms of start-up): most commands
    (ls, git, python …) exit here. A superset: \\u escapes or a word after a JSON escape (\\n) take the full path."""
    if b'<<' in raw or b"@'" in raw or b'@\\"' in raw or b'\\u' in raw:
        return True
    low = raw.lower()
    for w in _GATE_WORDS:
        i = low.find(w)
        while i >= 0:
            a, b = low[i - 1:i] if i else b'', low[i + len(w):i + len(w) + 1]
            before = a.isalnum() or a == b'_'
            if before and i >= 2 and low[i - 2:i - 1] == b'\\':
                before = False  # \ngrep in JSON = newline + grep
            if not before and not (b.isalnum() or b == b'_'):
                return True
            i = low.find(w, i + 1)
    return False


_RAW = None
if __name__ == '__main__':
    _RAW = sys.stdin.buffer.read()
    if not may_deny(_RAW):
        sys.exit(0)

import json  # noqa: E402
import re  # noqa: E402

SEARCH = r"\b(grep|egrep|rg|Select-String|sls|findstr)\b"

PS_ARG_HERESTRING = re.compile(r"\b(python|py|php|node)(\.exe)?\b[^\n|;]*?\s-\s+@['\"]\s*$", re.I | re.M)
HEREDOC = re.compile(r"(?<![<\w'\"])<<(-?)\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\2")
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(__file__))), 'tools'))
import pc_config  # noqa: E402
ROOT = pc_config.ROOT_S  # str: pathlib only on the name-search path

# Files never to search (config shell.deny_search): files = list, or files_from = a JSON {name: file} (e.g. the schema
# dumps of .claude/schemas.json, also indexed by where.py); allow = regex of a command / path that may (e.g. v1);
# reason = the deny text ({files} = their list).
DENY = pc_config.get('shell.deny_search', {}) or {}
try:
    SCHEMA_FILES = tuple(DENY.get('files') or json.loads(open(os.path.join(ROOT, DENY['files_from']), encoding='utf-8').read()).values())
except (OSError, ValueError, KeyError, TypeError):
    SCHEMA_FILES = ()
SCHEMA_NAMES = {f.rsplit('/', 1)[-1].lower() for f in SCHEMA_FILES}
V1_DIR = re.compile(DENY['allow'], re.I) if DENY.get('allow') else None  # command / path the deny skips
SQL_REASON = DENY.get('reason', 'Do not search {files}.').replace('{files}', ', '.join(SCHEMA_FILES))

# Declaration greps (config shell.deny_decl, every key optional; false / enabled: false = off): keywords = regex of the
# declaration words, suffixes = code file suffixes, types = Grep / rg --type names of code, marker = opt-out text,
# reason = the deny text.
_DECL = pc_config.get('shell.deny_decl', {})
DECL_ON = not (_DECL is False or (isinstance(_DECL, dict) and _DECL.get('enabled') is False))
DECL = dict(_DECL) if isinstance(_DECL, dict) else {}
DECL_WORD = re.compile(r"(?<![\w$>.:\-])(?:" + DECL.get(
    'keywords', r"function|def|class|interface|trait|namespace|public|private|protected")
    + r")(?=[\s\\(\[.|)$*+?]|$)") if DECL_ON else None  # `function foo`, `def\s`, `class(` — not `import/x`, `class=`
CODE_SUFFIXES = tuple(DECL.get('suffixes', ['.php', '.py', '.js', '.mjs', '.cjs', '.ts', '.tsx', '.jsx',
                                             '.java', '.go', '.rb', '.cs']))
CODE_TYPES = set(DECL.get('types', ['php', 'py', 'python', 'js', 'javascript', 'ts', 'typescript', 'java', 'go', 'ruby']))
DECL_MARKER = DECL.get('marker', 'pc:grep-ok')
# mode: warn (default: the grep runs, the model gets the reason as context) · log (only a line in .tmp/shell.log) ·
# deny (blocked). Every decl hit is logged, so a project measures it before choosing deny.
DECL_MODE = DECL.get('mode', 'warn')
DECL_REASON = DECL.get('reason', (
    "Do not grep declarations (function / def / class …) of code: it lists a file line by line. One file: "
    "`python .claude/promptclever/skills/where/scripts/where.py --outline <file> [text]` (functions / classes / blocks "
    "with line ranges), then `--show <file> <name> […]` (their numbered code). A name anywhere: `where.py <name>` "
    "(definition, signature, callers). Regex on code really needed: add `# {marker}` to a Bash grep.")).replace(
    '{marker}', DECL_MARKER)
# options taking a value (grep / rg / git grep); the value of -e / --regexp is a pattern, of --include / -g / -t a filter
VALUE_OPTS = {'-e', '--regexp', '-f', '--file', '-A', '-B', '-C', '-m', '--max-count', '--context', '--after-context',
              '--before-context', '--include', '--exclude', '--exclude-dir', '-g', '--glob', '--iglob', '-t', '--type',
              '-T', '--type-not', '-j', '--threads', '-M', '--max-columns', '--color', '--colors', '-E', '--encoding'}
FILTER_OPTS = {'--include', '-g', '--glob', '--iglob', '-t', '--type'}
SEARCH_CMD = re.compile(SEARCH, re.I)

# Bare-name greps (config shell.deny_name, every key optional; false / enabled: false = off): every pattern is a plain
# name or an alternation of names (`checkJwt`, `text_error_a\|text_error_b`) and every searched path lies under config
# where.text_roots → `where.py <names> --in <path>` returns the same hits (case-sensitive substring text scan of code +
# CSS there) plus the definition and the enclosing block of each use, in one call. Passes (where.py would not cover the
# grep): case-insensitive / inverted / whole-line flags, a regex, a path outside the roots or a non-code filter, output
# of a pipe, the marker. min_len = shortest name (default 3), reason ({names} {cmd} {marker}).
_NAME = pc_config.get('shell.deny_name', {})
NAME_ON = not (_NAME is False or (isinstance(_NAME, dict) and _NAME.get('enabled') is False))
NAME_CFG = dict(_NAME) if isinstance(_NAME, dict) else {}
NAME_ROOTS = tuple(str(r).strip('/') for r in (pc_config.get('where.text_roots', []) or []))
NAME_WORD = re.compile(r"[A-Za-z_][\w-]{%d,}" % max(int(NAME_CFG.get('min_len', 3)) - 1, 0))
NAME_ALT = re.compile(r"\\\||\|")
NAME_FLAGS = set('ivxLS')  # grep / rg short flags whose result where.py does not reproduce
NAME_LONG = {'--ignore-case', '--invert-match', '--line-regexp', '--smart-case', '--files-without-match'}
NAME_REASON = NAME_CFG.get('reason', (
    "Grep of plain name(s) {names} answered by `{cmd}` instead (checked now: its output below holds all {hits} "
    "line(s) the grep would print, plus definitions and enclosing blocks) — use it, do not re-run the grep. "
    "Next time call where.py first. Regex / case-insensitive really needed: add `# {marker}` to a Bash grep."))
CWD = os.getcwd()  # set from the hook input in main()


def plain_names(patterns):
    """Names of the patterns when every pattern is a plain name / alternation of names, else []."""
    names = []
    for p in patterns:
        for alt in NAME_ALT.split(p):
            alt = alt.strip().strip('\'"')
            if not NAME_WORD.fullmatch(alt):
                return []
            names.append(alt)
    return names


def root_rel(path):
    """Path relative to the project root (posix) when it lies under a where.py text root, else None."""
    p = str(path).strip('\'"').replace('\\', '/')
    m = re.match(r'^/([a-zA-Z])/(.*)', p)  # Git Bash /d/… → d:/…
    if m:
        p = f'{m[1]}:/{m[2]}'
    import pathlib
    full = p if re.match(r'^[a-zA-Z]:/', p) or p.startswith('/') else os.path.join(CWD, p)
    try:
        rel = pathlib.PurePath(os.path.normpath(full)).relative_to(os.path.normpath(str(ROOT))).as_posix()
    except ValueError:
        return None
    rel = '' if rel == '.' else rel
    return rel if any(rel == r or rel.startswith(r + '/') for r in NAME_ROOTS) else None


TYPE_EXT = {'php': ('.php',), 'py': ('.py',), 'python': ('.py',), 'js': ('.js', '.mjs', '.cjs'),
            'javascript': ('.js', '.mjs', '.cjs'), 'ts': ('.ts', '.tsx'), 'typescript': ('.ts', '.tsx'),
            'html': ('.html', '.htm'), 'css': ('.css',)}


def grep_hits(rel, names, filters):
    """{(file, line)} a grep of the names would print under rel (every file, like grep -r), None = cannot tell."""
    import pathlib
    base = pathlib.Path(ROOT) / rel
    files = [base] if base.is_file() else [p for p in base.rglob('*') if p.is_file()] if base.is_dir() else None
    if files is None or len(files) > NAME_CFG.get('max_files', 6000):
        return None
    globs = [f for f in filters if not f.startswith('!')]
    keep = []
    for f in globs:
        if f.lower() in TYPE_EXT:
            keep += [f'*{e}' for e in TYPE_EXT[f.lower()]]
        elif re.fullmatch(r'[\w*.{},/-]+', f):
            keep += [g.strip() for g in re.sub(r'\{([^}]*)\}', lambda m: m[1], f).split(',')] if '{' in f else [f]
        else:
            return None
    hits = set()
    needles = [n.encode() for n in names]
    for p in files:
        import fnmatch
        if keep and not any(fnmatch.fnmatch(p.name, g.rsplit('/', 1)[-1]) for g in keep):
            continue
        try:
            data = p.read_bytes()
        except OSError:
            continue
        if not any(n in data for n in needles):
            continue
        rp = p.relative_to(pathlib.Path(ROOT)).as_posix()
        for i, line in enumerate(data.split(b'\n'), 1):
            if any(n in line for n in needles):
                hits.add((rp, i))
    return hits


def covered(out, hits, single):
    """True when every grep hit (file, line) is printed by where.py: `file … line` on one output line, or (--show of
    one file) a numbered code line."""
    for f, ln in hits:
        if re.search(rf'{re.escape(f)}[^\n]*?(?<![\d.]){ln}(?!\d)', out):
            continue
        if single and re.search(rf'^\s*{ln}[>\t]', out, re.M):
            continue
        return False
    return True


def name_search(patterns, paths, filters, flags):
    """Deny reason + where.py's answer when where.py prints every line this grep of plain names would, else ''.
    Proven per call: where.py runs and the searched files are scanned; any doubt (cut output, a hit missing, a file
    where.py does not scan, a timeout) lets the grep run."""
    if not (NAME_ON and NAME_ROOTS and patterns and paths) or flags & NAME_FLAGS:
        return ''
    names = list(dict.fromkeys(plain_names(patterns)))
    rels = list(dict.fromkeys(root_rel(p) for p in paths))
    if not names or None in rels or len(rels) != 1 or not is_code_target(paths, filters):
        return ''
    rel = rels[0]
    hits = grep_hits(rel, names, filters)
    if not hits:
        return ''  # nothing to find, unreadable or too big: grep is as cheap
    where = '.claude/promptclever/skills/where/scripts/where.py'
    single = os.path.isfile(os.path.join(ROOT, rel))
    args = ['--show', rel, *names] if single else [*names, '--in', rel]
    import subprocess
    try:
        out = subprocess.run([sys.executable, os.path.join(ROOT, where), *args], cwd=ROOT, capture_output=True,
                             timeout=NAME_CFG.get('timeout', 10), env={**os.environ, 'PYTHONIOENCODING': 'utf-8'}
                             ).stdout.decode('utf-8', 'replace')
    except (OSError, subprocess.SubprocessError):
        return ''
    if not out.strip() or len(out) > NAME_CFG.get('max_chars', 8000) or not covered(out, hits, single):
        return ''
    cmd = f"python {where} {' '.join(args)}"
    return NAME_REASON.replace('{names}', ', '.join(names)).replace('{cmd}', cmd).replace(
        '{marker}', DECL_MARKER).replace('{hits}', str(len(hits))) + '\n\n' + out.rstrip()


def short_flags(args):
    """Letters of the short flag clusters (`-rni` → r n i) + long flags kept as names."""
    out = set()
    for a in args:
        if a.startswith('--'):
            out.add(a.partition('=')[0])
        elif a.startswith('-') and a[1:].isalpha():
            out |= set(a[1:])
    return {'i' if f == '--ignore-case' or f == '--smart-case' else 'v' if f == '--invert-match' else
            'x' if f in ('--line-regexp', '--files-without-match') else f for f in out}


def strip_heredocs(cmd):
    """Command without its heredoc bodies (script text fed to python / php / cat is not a search)."""
    keep, pending = [], []
    for line in cmd.split('\n'):
        if pending:
            word, strip_tabs = pending[0]
            if (line.rstrip('\r').lstrip('\t') if strip_tabs else line.rstrip('\r')) == word:
                pending.pop(0)
            continue
        keep.append(line)
        pending = [(m.group(3), bool(m.group(1))) for m in HEREDOC.finditer(line)]
    return '\n'.join(keep)


def split_segments(cmd):
    """Shell command → [(segment, after_pipe)], split on | ; && || and newlines outside quotes."""
    cmd = strip_heredocs(cmd)
    out, cur, quote, i, after_pipe = [], [], '', 0, False
    while i < len(cmd):
        c = cmd[i]
        if quote:
            cur.append(c)
            if c == '\\' and quote == '"' and i + 1 < len(cmd):
                cur.append(cmd[i + 1])
                i += 1
            elif c == quote:
                quote = ''
        elif c in '\'"':
            quote = c
            cur.append(c)
        elif c in '|;&\n':
            two = cmd[i:i + 2]
            out.append((''.join(cur), after_pipe))
            cur = []
            after_pipe = c == '|' and two != '||'
            if two in ('||', '&&'):
                i += 1
        else:
            cur.append(c)
        i += 1
    out.append((''.join(cur), after_pipe))
    return out


REDIRECT = re.compile(r'^(\d*|&)(?:>>?|<)(&?\S*)$')  # group 2 empty = bare operator (target follows)


def is_code_target(paths, filters):
    """True when the search may read code: a code file, or a folder / glob not filtered to non-code files."""
    exts = {s.lstrip('.') for s in CODE_SUFFIXES}
    filters = [f for f in filters if not f.startswith('!')]  # exclusions do not narrow the file types
    if filters and not any(f.lower() in CODE_TYPES or exts & set(re.findall(r'\w+', f.lower())) for f in filters):
        return False
    for p in paths:
        if p.endswith(('/', '\\')):
            return True  # folder
        suffix = os.path.splitext(p)[1].lower()
        if not suffix or suffix in CODE_SUFFIXES:
            return True  # folder / glob without a file type, or a code file
    return False


def seg_tokens(seg):
    try:
        import shlex
        return shlex.split(seg, posix=True)
    except ValueError:
        return seg.split()


def search_calls(cmd):
    """Search commands of a shell line → (seg, after_pipe, tool, args, patterns, paths, filters) each; paths = file /
    folder operands (a pattern or an option value is never a path)."""
    for seg, after_pipe in split_segments(cmd):
        tokens = seg_tokens(seg)
        idx = next((i for i, t in enumerate(tokens) if SEARCH_CMD.fullmatch(t)), None)
        if idx is None:
            continue
        tool = tokens[idx].lower()
        args, it = [], iter(tokens[idx + 1:])
        for a in it:  # redirections (`2>/dev/null`, `> out.txt`, `2>&1`) are not search paths
            m = REDIRECT.match(a)
            if not m:
                args.append(a)
            elif not m.group(2):
                next(it, None)  # bare operator: its target is the next token
        patterns, paths, filters, rest = [], [], [], []
        if tool in ('select-string', 'sls'):
            it = iter(args)
            for a in it:
                low = a.lower()
                if low in ('-pattern', '-path', '-literalpath', '-include'):
                    val = next(it, '')
                    (patterns if low == '-pattern' else filters if low == '-include' else paths).append(val)
                elif not a.startswith('-'):
                    rest.append(a)
            if not patterns and rest:
                patterns.append(rest.pop(0))
            paths += rest
        elif tool == 'findstr':
            for a in args:
                if a.lower().startswith('/c:'):
                    patterns.append(a[3:])
                elif not a.startswith('/'):
                    rest.append(a)
            if not patterns and rest:
                patterns.append(rest.pop(0))
            paths += rest
        else:  # grep / egrep / rg / git grep
            if '--files' in args:
                continue
            it = iter(args)
            for a in it:
                if a == '--':
                    rest += list(it)
                    break
                opt, eq, val = a.partition('=')
                if a.startswith('--') and eq:
                    if opt in ('--regexp',):
                        patterns.append(val)
                    elif opt in FILTER_OPTS:
                        filters.append(val)
                elif a in VALUE_OPTS and not (a == '-E' and tool != 'rg'):
                    val = next(it, '')
                    if a in ('-e', '--regexp'):
                        patterns.append(val)
                    elif a in FILTER_OPTS:
                        filters.append(val)
                elif not a.startswith('-'):
                    rest.append(a)
            if not patterns and rest:
                patterns.append(rest.pop(0))
            paths += rest
            git = idx > 0 and tokens[idx - 1].lower() == 'git'
            if not paths and not after_pipe and (tool == 'rg' or git or any(
                    a.startswith('-') and not a.startswith('--') and 'r' in a.lower() for a in args)):
                paths.append('.')  # rg / grep -r without a path search the working folder
        yield seg, after_pipe, tool, args, patterns, paths, filters


def is_schema(path):
    """A search operand naming a file of shell.deny_search (by name, or a glob matching one)."""
    p = path.strip('\'"').replace('\\', '/')
    if any(c in p for c in '*?['):
        import fnmatch
        return any(fnmatch.fnmatch(f, p.lstrip('./')) or fnmatch.fnmatch(f, '*/' + p.lstrip('./')) for f in SCHEMA_FILES)
    return p.rsplit('/', 1)[-1].lower() in SCHEMA_NAMES


def schema_search(cmd):
    """True when a search reads a deny_search file as an operand, or filters its content piped in
    (`cat dump.sql | grep x`). A file name inside a pattern (`grep 'dump\\.sql' *.md`) is not an operand."""
    if not SCHEMA_FILES or not SEARCH_CMD.search(cmd) or (V1_DIR and V1_DIR.search(cmd)):
        return False
    if any(is_schema(p) for *_, paths, _f in search_calls(cmd) for p in paths):
        return True
    prev = []
    for seg, after_pipe in split_segments(cmd):
        tokens = seg_tokens(seg)
        if after_pipe and any(SEARCH_CMD.fullmatch(t) for t in tokens) and any(is_schema(t) for t in prev):
            return True
        prev = tokens
    return False


def schema_folder_note(cmd):
    """Note when GNU grep -r reads a folder holding a deny_search file (rg / the Grep tool skip it via .ignore)."""
    if not SCHEMA_FILES or not SEARCH_CMD.search(cmd):
        return ''
    for seg, after_pipe, tool, args, patterns, paths, filters in search_calls(cmd):
        rec = {'r', 'R', '--recursive', '--dereference-recursive'} & short_flags(args)
        if tool not in ('grep', 'egrep') or not rec or filters or any(a.startswith('--exclude') for a in args):
            continue
        hit = [f for p in paths for f in SCHEMA_FILES if os.path.join(ROOT, f).replace('\\', '/').startswith(
            os.path.abspath(os.path.join(CWD, p.strip('\'"'))).replace('\\', '/').rstrip('/') + '/')]
        if hit:
            return (f"grep -r also reads the schema dump(s) {', '.join(sorted(set(hit)))} (long CREATE TABLE lines). "
                    "Add `--exclude=*.sql`, or use rg / the Grep tool (they skip them via .ignore); a table → where.py <table>.")
    return ''


def decl_search(name, tool_input, cmd):
    """Deny reason when the call greps declaration keywords of code, else ''."""
    if name == 'Grep':
        filters = [f for f in (tool_input.get('glob'), tool_input.get('type')) if f]
        path = [str(tool_input.get('path') or '.')]
        if DECL_WORD and DECL_WORD.search(str(tool_input.get('pattern', ''))) and is_code_target(path, filters):
            return DECL_REASON
        flags = {'i'} if tool_input.get('-i') else set()
        if tool_input.get('multiline'):
            flags.add('x')
        return name_search([str(tool_input.get('pattern', ''))], path, filters, flags)
    if not DECL_WORD and not NAME_ON:
        return ''
    if DECL_MARKER in cmd or not SEARCH_CMD.search(cmd):
        return ''
    for seg, after_pipe, tool, args, patterns, paths, filters in search_calls(cmd):
        if not paths and after_pipe:
            continue  # filters another command's output
        global LAST_HIT
        if DECL_WORD and any(DECL_WORD.search(p) for p in patterns) and is_code_target(paths, filters):
            LAST_HIT = seg  # for replays / tests
            return DECL_REASON
        flags = short_flags(args) if tool not in ('select-string', 'sls', 'findstr') else {'i'}  # both: case-insensitive by default
        reason = name_search(patterns, paths, filters, flags)
        if reason:
            LAST_HIT = seg
            return reason
    return ''


def unterminated(cmd):
    """First heredoc word with no terminator line; heredoc bodies are skipped (a `<<` inside one is code)."""
    pending = []  # (word, strip_tabs) opened on the current command line, bodies follow in order
    for line in cmd.split('\n'):
        line = line.rstrip('\r')
        if pending:
            word, strip_tabs = pending[0]
            if (line.lstrip('\t') if strip_tabs else line) == word:
                pending.pop(0)
            continue
        pending = [(m.group(3), bool(m.group(1))) for m in HEREDOC.finditer(line)]
    return pending[0][0] if pending else None


def log_decl(hook, cmd):
    """One JSON line per declaration grep in <project>/.tmp/shell.log (evidence before switching to deny)."""
    root = os.environ.get('CLAUDE_PROJECT_DIR') or CWD
    try:
        log = os.path.join(root, '.tmp', 'shell.log')
        os.makedirs(os.path.dirname(log), exist_ok=True)
        import time
        with open(log, 'a', encoding='utf-8') as f:
            f.write(json.dumps({'ts': time.strftime('%Y-%m-%d %H:%M:%S'), 'rule': 'deny_decl', 'mode': DECL_MODE,
                                'tool': hook.get('tool_name'), 'input': (cmd or json.dumps(hook.get('tool_input'),
                                ensure_ascii=False))[:300]}, ensure_ascii=False) + '\n')
    except OSError:
        pass


def main():
    try:
        hook = json.loads((_RAW if _RAW is not None else sys.stdin.buffer.read()).decode('utf-8'))
    except ValueError:
        return
    global CWD
    CWD = str(hook.get('cwd') or CWD)
    name = hook.get('tool_name', '')
    cmd = str((hook.get('tool_input') or {}).get('command', ''))
    reason = decl_search(name, hook.get('tool_input') or {}, cmd) if name in ('Grep', 'Bash', 'PowerShell') else ''
    decl = bool(reason) and reason == DECL_REASON  # a deny_name reason is not a declaration grep (no warn downgrade)
    if reason:
        pass  # declaration grep: reason set
    elif name == 'Grep':
        path = str((hook.get('tool_input') or {}).get('path', '')).replace('\\', '/')
        if SCHEMA_FILES and path.endswith(SCHEMA_FILES) and not (V1_DIR and V1_DIR.search(path)):
            reason = SQL_REASON
    elif schema_search(cmd):
        reason = SQL_REASON
    elif name == 'PowerShell' and PS_ARG_HERESTRING.search(cmd):
        reason = ("PowerShell here-string after `-` is passed as an argument, not stdin: the interpreter opens its REPL "
                  "and hangs. Use the Bash tool (`python - <<'PY'` … `PY`) or Write the script to the scratchpad "
                  "and run `python -I <file>`.")
    elif name == 'Bash':
        word = unterminated(cmd)
        if word:
            reason = (f"Heredoc `<<{word}` has no terminator line `{word}` (alone, at column 0): bash fails with "
                      "'unexpected EOF'. Add it, use a distinct word per heredoc, or Write the script to the scratchpad.")
    if not reason and name in ('Bash', 'PowerShell'):
        note = schema_folder_note(cmd)
        if note:
            print(json.dumps({'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'additionalContext': note}}))
        return
    if reason and decl and DECL_MODE != 'deny':
        log_decl(hook, cmd)
        if DECL_MODE == 'warn':
            import pc_audit
            pc_audit.log('pc_shell', 'warn', hook, reason, check='deny_decl')
            print(json.dumps({'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'additionalContext':
                                                     'Declaration grep (allowed, shell.deny_decl.mode warn). ' + reason}}))
        return
    if reason:
        if decl:
            log_decl(hook, cmd)
        import pc_audit
        pc_audit.log('pc_shell', 'deny', hook, reason)
        print(json.dumps({'hookSpecificOutput': {'hookEventName': 'PreToolUse',
                                                 'permissionDecision': 'deny',
                                                 'permissionDecisionReason': reason}}))


if __name__ == '__main__':
    main()
