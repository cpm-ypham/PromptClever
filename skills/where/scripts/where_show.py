"""where.py: code of a file without the index — --show (blocks by name), --outline, block / text grep, infra (docs / tools)
uses, file-name references, inline code of a single definition."""
import contextlib
import json
import os
import pathlib
import re
import subprocess
import sys

import where_core as C  # noqa: F401
from where_core import (
    FILE_RX, RG, ROOT, SHOW_ROOTS, code_blocks)


# file types without a parser in pc_blocks.py: declaration lines, range = until the next one
OUTLINE_FALLBACK = re.compile(r'^\s*(?:(?:public|private|protected|static|async|export)\s+)*(?:function|def|class)\s+\w+')
# --show <name> without a file: definitions are searched in C.SHOW_ROOTS (config where.show_roots)
OUTLINE_TOP = 200  # --outline without [text]: above this many blocks only the top level is listed (+ count of the rest)


def file_blocks(p, text=None):
    """(how, blocks) of one file: exact parser of .claude/promptclever/tools/pc_blocks.py (PHP tokenizer, Python ast, JS / CSS / HTML
    lexers, md headings); other types → declaration lines by regex ('regex')."""
    how, blocks = code_blocks.parse(p, text)
    if blocks is not None:
        return how, blocks
    lines = (text if text is not None else p.read_text(encoding='utf-8', errors='replace')).splitlines()
    hits = [(i, ln.strip()) for i, ln in enumerate(lines, 1) if OUTLINE_FALLBACK.search(ln)]
    return 'regex', [{'name': t[:80], 'qual': t[:80], 'kind': 'line', 'start': i,
                      'end': (hits[j + 1][0] - 1) if j + 1 < len(hits) else len(lines)} for j, (i, t) in enumerate(hits)]


def label(b, p):
    q = b['qual'].replace('.', '::') if p.suffix == '.php' and b['kind'] == 'method' else b['qual']
    return f"{b['kind']} {q}"


def find_path(arg, quiet=False):
    """A file argument → Path: absolute, ROOT-relative, cwd-relative, else a unique tracked file with that name
    (`_` / case ignored: storeSurvey.php = store_survey.php). None (+ a message unless quiet) when missing or ambiguous."""
    p = pathlib.Path(arg)
    for c in ((p,) if p.is_absolute() else (ROOT / p, pathlib.Path.cwd() / p)):
        if c.is_file():
            return c.resolve()
    if quiet:
        return None
    key = lambda s: s.lower().replace('_', '').replace('-', '')  # noqa: E731
    want = key(p.name)
    hits = []  # walk (app/* are nested repos: the root's git ls-files misses them); skip what show_file_refs skips
    for d, dirs, files in os.walk(ROOT):
        dirs[:] = [x for x in dirs if x not in ('.git', '.tmp', 'vendor', 'node_modules', 'media', 'codebase')]
        for fn in files:
            if key(fn) == want:
                rel = pathlib.Path(d, fn).relative_to(ROOT).as_posix()
                if len(p.parts) < 2 or key(rel).endswith(key(p.as_posix())):
                    hits.append(rel)
    if len(hits) == 1:
        print(f'(file {arg} → {hits[0]})')
        return ROOT / hits[0]
    print(f'no file {arg}' + (f'; {len(hits)} files with that name: ' + ', '.join(hits[:8]) + ' — give the path' if hits else
                              ' (tried project root, current dir, file names in the repo)'))
    return None


def outline(path, pattern=''):
    """Structure of one file: every block with its exact line range, nested → Read offset / limit or --show."""
    p = find_path(path)
    if p is None:
        return
    text = p.read_text(encoding='utf-8', errors='replace')
    how, blocks = file_blocks(p, text)
    depth, stack = {}, []
    for k, b in enumerate(blocks):
        while stack and blocks[stack[-1]]['end'] < b['start']:
            stack.pop()
        depth[k] = len(stack)
        stack.append(k)
    rows = [(k, b) for k, b in enumerate(blocks) if not pattern or pattern.lower() in b['qual'].lower()]
    hidden = 0
    if not pattern and len(rows) > OUTLINE_TOP:
        top = [(k, b) for k, b in rows if depth[k] == 0]
        hidden, rows = len(rows) - len(top), top
    rel = p.relative_to(ROOT).as_posix() if p.is_relative_to(ROOT) else p
    print(f"{rel}  {text.count(chr(10)) + 1} lines, {len(rows)} blocks ({how})" + (f" matching '{pattern}'" if pattern else '')
          + (f'; {hidden} nested blocks not listed: add [text]' if hidden else ''))
    for k, b in rows:
        print(f"{b['start']:6}-{b['end']:<6} {'  ' * (0 if pattern else depth[k])}{label(b, p)[:110]}")


def print_block(rel, lines, top, end, label_, head=None, marks=()):
    """The whole block, numbered (lines in `marks` flagged with >); --head N (opt-in) prints only its first N lines + where the rest is."""
    stop = end if not head or end - top < head else top + head - 1
    print(f'{rel}:{top}-{end}  {label_}' + (f'  (first {head} lines; rest: Read offset={stop + 1} limit={end - stop})' if stop < end else ''))
    for k in range(top, stop + 1):
        print(f"{k:6}{'>' if k in marks else ''}\t{lines[k - 1]}")


SHOW_TEXT_BLOCK = 60  # text hit inside a bigger block → hit lines ± SHOW_TEXT_CTX + the block's range (whole block opt-in)
SHOW_TEXT_CTX = 3
SHOW_TEXT_BLOCKS = 5  # blocks printed for one text (rest: their line numbers)
SHOW_TEXT_LOOSE = 10  # top-level hits printed with ±2 lines (rest: their line numbers)


def show_hits(rel, p, lines, how, blocks, text, head=None):
    """--show <file> <text> when no block is named so: each line containing the text (case-sensitive, else any case) with its
    innermost enclosing block from the parser (one call instead of grep -n + sed -n). Returns the number printed."""
    hits = [i for i, ln in enumerate(lines, 1) if text in ln] or \
        [i for i, ln in enumerate(lines, 1) if text.lower() in ln.lower()]
    if not hits:
        print(f'{rel}: no definition named {text} and no line contains it ({how}; outline: where.py --outline {rel})')
        return 0
    groups, loose = {}, []
    for i in hits:
        b = code_blocks.enclosing(blocks, i) if how != 'regex' else None
        if b:
            groups.setdefault((b['start'], b['end']), (b, []))[1].append(i)
        else:
            loose.append(i)
    print(f'{rel}: no definition named {text}; {len(hits)} line(s) contain it, shown in their enclosing block ({how})')
    items = list(groups.values())
    for b, ls in items[:SHOW_TEXT_BLOCKS]:
        size = b['end'] - b['start'] + 1
        if size > SHOW_TEXT_BLOCK and not head:
            print(f"{rel}:{b['start']}-{b['end']}  {label(b, p)}  ({size} lines: hits ±{SHOW_TEXT_CTX} lines; whole block: "
                  f"--show {rel} {b['name']} or Read offset={b['start']} limit={size})")
            last = 0
            for i in ls:
                a, z = max(b['start'], i - SHOW_TEXT_CTX, last + 1), min(b['end'], i + SHOW_TEXT_CTX)
                if last and a > last + 1:
                    print('     …')
                for k in range(a, z + 1):
                    print(f"{k:6}{'>' if k in ls else ''}\t{lines[k - 1]}")
                last = max(last, z)
        else:
            print_block(rel, lines, b['start'], b['end'], label(b, p), head, set(ls))
    if len(items) > SHOW_TEXT_BLOCKS:
        print(f"  … {len(items) - SHOW_TEXT_BLOCKS} more blocks contain it, at lines "
              + ', '.join(str(ls[0]) for _, ls in items[SHOW_TEXT_BLOCKS:]))
    for i in loose[:SHOW_TEXT_LOOSE]:
        print_block(rel, lines, max(1, i - 2), min(len(lines), i + 2), 'top level (no enclosing block, ±2 lines)', None, {i})
    if len(loose) > SHOW_TEXT_LOOSE:
        print(f"  … {len(loose) - SHOW_TEXT_LOOSE} more top-level lines: " + ', '.join(map(str, loose[SHOW_TEXT_LOOSE:])))
    return min(len(items), SHOW_TEXT_BLOCKS) + min(len(loose), SHOW_TEXT_LOOSE)


def show_file(p, names, head=None):
    """Print the blocks named `names` of one file, whole and numbered, with their docblock / attributes / decorators.
    Bounds come from the language parser (pc_blocks.py); a CSS name prints every rule whose selector has it."""
    rel = p.relative_to(ROOT).as_posix() if p.is_relative_to(ROOT) else str(p)
    text = p.read_text(encoding='utf-8', errors='replace')
    lines = text.splitlines()
    how, blocks = file_blocks(p, text)
    shown = 0
    for name in names:
        hit = code_blocks.find(blocks, name, p) if how != 'regex' else [b for b in blocks if name.lower() in b['name'].lower()]
        if not hit:
            shown += show_hits(rel, p, lines, how, blocks, name, head)
            continue
        lim = 20 if code_blocks.lang_of(p) == 'css' else 3
        for b in hit[:lim]:
            print_block(rel, lines, b['start'], b['end'], label(b, p) + (' (regex)' if how == 'regex' else ''), head)
            shown += 1
        if len(hit) > lim:
            print(f'  … {len(hit) - lim} more blocks named {name} in {rel}: lines {", ".join(str(b["start"]) for b in hit[lim:])}')
    return shown


GREP_SKIP = {'vendor', 'node_modules', '.git', '__pycache__', 'codebase'}


def grep(roots, exts, rx, files_only=False):
    """{rel: [(line, text)]} of lines matching rx (ripgrep when installed, else a Python walk; same result)."""
    roots = [r for r in roots if (ROOT / r).is_dir()]
    hits = {}
    if RG:
        cmd = [RG, '-n', '--no-heading', '--no-messages', '--path-separator', '/', '-g', '!*.min.*']
        cmd += [x for d in GREP_SKIP for x in ('-g', f'!{d}/**')] + [x for e in exts for x in ('-g', f'*.{e}')]
        out = subprocess.run(cmd + ['-e', rx.pattern] + roots, capture_output=True, text=True, encoding='utf-8',
                             errors='replace', cwd=str(ROOT), timeout=20, stdin=subprocess.DEVNULL)
        if out.returncode <= 1:
            for row in out.stdout.splitlines():
                rel, line, text = (row.split(':', 2) + ['', ''])[:3]
                if line.isdigit():
                    hits.setdefault(rel, []).append((int(line), text))
            return hits
    for r in roots:
        for dirpath, dirnames, filenames in os.walk(ROOT / r):
            dirnames[:] = [d for d in dirnames if d not in GREP_SKIP]
            for fn in filenames:
                if '.min.' in fn or fn.rsplit('.', 1)[-1] not in exts:
                    continue
                p = pathlib.Path(dirpath) / fn
                try:
                    text = p.read_text(encoding='utf-8', errors='replace')
                except OSError:
                    continue
                if not rx.search(text):
                    continue
                rel = p.relative_to(ROOT).as_posix()
                if files_only:
                    hits[rel] = []
                    continue
                for i, ln in enumerate(text.splitlines(), 1):
                    if rx.search(ln):
                        hits.setdefault(rel, []).append((i, ln))
    return hits


def show(args, head=None):
    """--show <file> <name> … | <file>:<name> | <name> …: the code of a function / method / class / block / selector /
    heading, found by name (no grep -n + sed -n). Without a file the definition is searched in SHOW_ROOTS."""
    if not args:
        sys.exit('usage: where.py --show <file> <name> [name …] | <file>:<name> | <name> [--head N]')
    first = args[0]
    path, names = None, args[1:]
    for cand in (first, first.rsplit(':', 1)[0] if ':' in first[2:] else None):
        # an exact path, or a file-looking arg (has an extension) resolved like --outline (cwd, unique tracked name)
        hit = cand and (find_path(cand, quiet=True) or (FILE_RX.fullmatch(cand.replace('\\', '/')) and find_path(cand)))
        if hit:
            path = hit
            if cand != first:
                names = [first.rsplit(':', 1)[1]] + names
            break
        if cand and FILE_RX.fullmatch(cand.replace('\\', '/')):
            return  # find_path said why
    if path:
        if not names:
            return outline(path)
        show_file(path, names, head)
        return
    for name in args:
        base = re.split(r'::|->|\.', name)[-1] if re.fullmatch(r'\w+(?:::|->|\.)\w+', name) else name
        pat = re.compile(rf'(?:function\s+&?|def\s+|class\s+){re.escape(base)}\b|(?m:^\s*(?:(?:var|let|const)\s+)?{re.escape(base)}\s*[:=]\s*(?:async\s+)?function)')
        files = sorted(grep(SHOW_ROOTS, ('php', 'py', 'js'), pat, files_only=True))
        if not files:
            print(f'no definition of {name} in {", ".join(SHOW_ROOTS)} (where.py {name} for other kinds of names)')
            continue
        for f in files[:3]:
            show_file(ROOT / f, [name], head)
        if len(files) > 3:
            print(f'… {len(files) - 3} more files define {name}: {", ".join(files[3:8])} — give the file: --show <file> {name}')


INFRA_USES = 8  # .claude files listed with their use lines (rest counted)


def show_infra(term):
    """Names of the agent's own code (.claude: hooks / skills / tools — codebase-claude.json outline): definition with
    line range + users in .claude, so infra work needs no grep either."""
    files = {}
    for top, scope in (('.claude', 'claude'), ('.claude/promptclever', 'promptclever')):  # project adapter + PromptClever core
        try:
            got = json.loads((ROOT / f'.claude/codebase/codebase-{scope}.json').read_text(encoding='utf-8')).get('files', {})
        except (OSError, ValueError):
            continue
        files.update({f'{top}/{f}': e for f, e in got.items()})
    if not files:
        return False
    low = term.lower()
    defs = [(f, o) for f, e in files.items() if f.endswith('.py') for o in e.get('outline', [])
            if o[0] == term or o[0].endswith('.' + term)]
    defs += [(f, o) for f, e in files.items() if f.endswith('.md') for o in e.get('outline', []) if o[0].lower() == low]
    if not defs:
        return False
    for f, (name, a, b) in defs[:8]:
        print(f"INFRA {name}  {f}:{a}-{b}  (where.py --show {f} {name})")
    if len(defs) > 8:
        print(f'  … {len(defs) - 8} more definitions')
    if re.fullmatch(r'[\w.-]+', term):
        word = re.compile(rf'(?<![\w-]){re.escape(term.rsplit(".", 1)[-1])}(?![\w-])')
        uses = {}
        for rel, rows in grep(['.claude', '.claude/promptclever'],  # explicit: rg skips the gitignored nested repo
                           ('py', 'md', 'json', 'sh', 'ps1'), word).items():
            # dict.fromkeys: .claude/promptclever is inside .claude, so both roots can return the same line
            ls = list(dict.fromkeys(str(i) for i, _ in rows if not any(rel == f and i == o[1] for f, o in defs)))
            if ls:
                uses[rel] = ls
        for rel, ls in sorted(uses.items(), key=lambda u: -len(u[1]))[:INFRA_USES]:
            print(f"  use  {rel}  {','.join(ls[:8])}{'…' if len(ls) > 8 else ''}")
        if len(uses) > INFRA_USES:
            print(f'  … {len(uses) - INFRA_USES} more .claude / promptclever files')
    return True


INLINE_HEAD = 40  # lines of code a plain answer prints for a single definition (rest: Read offset / --show)


def inline_code(rel, name):
    """Code of the one definition a plain answer found, first INLINE_HEAD lines (exact block bounds)."""
    p = ROOT / rel.split(':', 1)[0] if not re.match(r'^[A-Za-z]:', rel) else pathlib.Path(rel)
    if p.is_file():
        with contextlib.suppress(Exception):
            show_file(p, [name], INLINE_HEAD)
REF_EXT = ('.php', '.html', '.js', '.css', '.py', '.md', '.json', '.sh', '.ps1', '.yml', '.yaml', '.txt', '.xml', '.ini')
REF_SKIP = {'.git', '.tmp', 'vendor', 'node_modules'}  # dir names; + REF_SKIP_REL (e.g. media = uploads, .claude/codebase = generated map)
REF_SKIP_REL = set(C.CFG.get('ref_skip', []))  # paths from the root (config where.ref_skip)


def _walk_refs(os, Path):
    """(dirpath, rel_dir, dirs, fnames) of an os.walk of the repo without the dirs show_file_refs skips."""
    cut = len(str(ROOT)) + 1
    for dirpath, dirs, fnames in os.walk(ROOT):
        rel_dir = dirpath[cut:].replace('\\', '/') or '.'
        dirs[:] = [d for d in dirs if d not in REF_SKIP and (f'{rel_dir}/{d}' if rel_dir != '.' else d) not in REF_SKIP_REL]
        yield dirpath, rel_dir, dirs, fnames


_PATH_RUN = re.compile(r'[\w./$-]*')
_PATH_CH = re.compile(r'[\w./$-]')


def _name_matches(ln, base, rx):
    """Distinct rx matches (`[\\w./$-]*` + base) of one line. A match lies inside one run of path chars, so rx runs only on
    the run around each occurrence of base: same matches, but a 4 MB one-line JSON no longer costs seconds."""
    if _PATH_RUN.fullmatch(base) is None:
        return {m.group(0) for m in rx.finditer(ln)}
    out, done, j = set(), set(), ln.find(base)
    while j >= 0:
        lo = max(0, j - 4096)
        a = j
        while a > lo and _PATH_CH.match(ln, a - 1):  # back to the run start (a regex search from lo is quadratic)
            a -= 1
        if a == lo and lo:  # run longer than the window: whole line
            return {m.group(0) for m in rx.finditer(ln)}
        e = _PATH_RUN.match(ln, j).end()
        if a not in done:
            done.add(a)
            out.update(m.group(0) for m in rx.finditer(ln, a, e))
        j = ln.find(base, e)
    return out


def _rg_holding(text):
    """Files (rel) whose bytes hold `text`, by ripgrep over the same tree (ignore files off, skips as _walk_refs; a superset
    is fine: the walk decides); None = no rg / rg failed → read every file."""
    if not C.RG:
        return None
    cmd = [C.RG, '-l', '-F', '-a', '--no-ignore', '--hidden', '--no-messages', '--path-separator', '/']
    for d in sorted(REF_SKIP):
        cmd += ['-g', f'!{d}/']
    for r in sorted(REF_SKIP_REL):
        cmd += ['-g', f'!/{r}/']
    try:
        out = subprocess.run(cmd + ['-e', text, '.'], capture_output=True, text=True, encoding='utf-8', errors='replace',
                             cwd=str(ROOT), timeout=30, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode > 1:
        return None
    return {ln[2:] if ln.startswith('./') else ln for ln in out.stdout.splitlines()}


def show_file_refs(term, stem=False):
    """File name (`x.sql`, `a/b.php`): where files with that name are + every line naming it (by basename,
    whole repo but .git / .tmp / vendor / node_modules / media / .claude/codebase) with the path as written there →
    a move / rename needs no grep (no index knows file names).
    stem=True (fallback of a term found nowhere else): `x` also names files `x.<ext>`; answers only when such a file exists."""
    import os  # lazy: only file-name terms walk the tree
    from pathlib import Path
    base = term.rsplit('/', 1)[-1]
    bbase = base.encode('utf-8')
    rx = re.compile(r'[\w./$-]*(?<![\w-])' + re.escape(base) + r'(?![\w-])')
    named, refs, n = [], [], 0
    if stem and not any(fn.rsplit('.', 1)[0] == base for _, _, _, fns in _walk_refs(os, Path) for fn in fns):
        return False  # names-only pass first: a miss costs no file reads
    holding = _rg_holding(base)  # rg finds the files holding the name; the walk keeps its order and skips
    for dirpath, rel_dir, dirs, fnames in _walk_refs(os, Path):
        for fn in fnames:
            rel = f'{rel_dir}/{fn}' if rel_dir != '.' else fn
            if fn == base or (stem and fn.rsplit('.', 1)[0] == base):
                named.append(rel)
            if not fn.endswith(REF_EXT) or '.min.' in fn or (holding is not None and rel not in holding):
                continue
            try:
                data = Path(dirpath, fn).read_bytes()
            except OSError:
                continue
            if bbase not in data:  # bytes test first: decoding all ~50 MB was most of the time
                continue
            text = data.decode('utf-8', 'replace')
            rows = [(i, sorted(_name_matches(ln, base, rx))) for i, ln in enumerate(text.splitlines(), 1) if base in ln]
            rows = [(i, t) for i, t in rows if t]
            if rows:
                refs.append((rel, rows))
                n += len(rows)
    if (not named and not refs) or (stem and not named):
        return False
    print(f"FILE {base}  at: {', '.join(named) or 'no file'}; named on {n} line(s) in {len(refs)} file(s) "
          "(basename, whole repo; path as written)")
    refs.sort(key=lambda r: -len(r[1]))
    for rel, rows in refs[:C.TEXT_FILES]:
        print(f"  use  {rel}  " + '; '.join(f"{i}: {', '.join(t)}" for i, t in rows[:6]) + ('…' if len(rows) > 6 else ''))
    if len(refs) > C.TEXT_FILES:
        print(f'  … {len(refs) - C.TEXT_FILES} more files: add --all')
    return True

