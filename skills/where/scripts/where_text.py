"""where.py: text pass over code + CSS (COMPLETE / ALSO / TEXT), --and funnel, --not / --in filters."""
import io
import re
import subprocess

import where_core as C  # noqa: F401
from where_core import (
    ALSO_FILES, CSS_ROOTS, HIDDEN, KNOWN, PATH_RX, RG, ROOT, TEXT_ROOTS, area, code_blocks, kept)
from where_show import (
    file_blocks, label)


def rg_hits(term, rx):
    """{file: [(line, text)]} of lines that may match (ripgrep, a superset: rx re-checks); None = no rg / rg cannot run it."""
    if not RG:
        return None
    literal = rx.pattern == re.escape(term) or rx.pattern.startswith(r'(?<![\w$-])')
    cmd = [RG, '-n', '--no-heading', '--no-messages', '--path-separator', '/', '-g', '!*.min.*']
    cmd += ['-F', '-e', term] if literal else ['-e', term]
    try:
        out = subprocess.run(cmd + [r for r in TEXT_ROOTS + CSS_ROOTS if (ROOT / r).is_dir()], capture_output=True, text=True,
                             encoding='utf-8', errors='replace', cwd=str(ROOT), timeout=20, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode > 1:  # regex syntax rg does not read → Python scan
        return None
    hits = {}
    for row in out.stdout.splitlines():
        rel, line, text = (row.split(':', 2) + ['', ''])[:3]
        if line.isdigit() and C.is_source(rel):
            hits.setdefault(rel, []).append((int(line), text))
    return dict(sorted(hits.items()))  # rg is multi-threaded: file order varies per run → cut lists would differ


def text_sources():
    """Code files for the text fallback: the index sources + theme / site CSS (CSS classes are in no index)."""
    for _, p in C.sources():
        if p.suffix != '.sql':
            yield p
    for d in C.CSS_ROOTS:
        for p in (ROOT / d).rglob('*.css'):
            if '.min.' not in p.name and 'vendor' not in p.parts:
                yield p


class _Tee(io.TextIOBase):
    """stdout copy: the structured answer is printed AND kept, so the text pass lists only files it did not name."""
    def __init__(self, out):
        self.out, self.buf = out, io.StringIO()

    def write(self, s):
        self.buf.write(s)
        return self.out.write(s)


def show_text(term, listed=None):
    """Name in no index (CSS class, JS name, data-attr, text): definitions + users grouped per file with the enclosing
    function / block (pc_blocks.py) → no follow-up grep / whole-file Read. Literal match; a valid regex when it has regex syntax.
    listed = text of the structured answer already printed → only files it does not name (ALSO section), and a
    completeness line either way, so a grep for "every occurrence" is not needed."""
    if listed is not None:
        return show_also(term, listed)
    defs, uses, total = scan_text(term, labels=C.TEXT_FILES)  # print_uses shows the first TEXT_FILES files
    if not defs and not uses:
        return False
    print(f"TEXT {term}  (no table / model / route / function / key of the map; text scan of code + CSS): "
          f"{len(defs)} definition(s), {total} use(s) in {len(uses)} file(s)")
    for d in defs[:8 if C.TEXT_FILES < 999 else None]:
        print(f'  def  {d}')
    if C.TEXT_FILES < 999 and len(defs) > 8:
        print(f'  … {len(defs) - 8} more definitions')
    print_uses(uses)
    return True


def print_uses(uses):
    for rel, hits in uses[:C.TEXT_FILES]:
        groups = {}
        for i, b in hits:
            groups.setdefault(b, []).append(str(i))
        where_in = '; '.join(f"{','.join(ls[:6])}{'…' if len(ls) > 6 else ''}" + (f' in {b}' if b else '') for b, ls in list(groups.items())[:3])
        print(f"  use  {rel}  {where_in}" + (f'; +{len(groups) - 3} blocks' if len(groups) > 3 else ''))
    if len(uses) > C.TEXT_FILES:
        print(f'  … {len(uses) - C.TEXT_FILES} more files ({sum(len(h) for _, h in uses[C.TEXT_FILES:])} uses): add --all')


def show_also(term, listed):
    """After a structured answer: text hits in files it did not name (word match, so `plan_id` ≠ `plan_ids`)."""
    if '/' in term or (len(term) < 5 and not C.ALL):
        return False  # routes: inbound links already listed; short names: too generic for a text pass (unless --all)
    low = listed.replace('\\', '/').lower()
    covered = lambda rel: rel.lower() in KNOWN or rel.lower() in low  # noqa: E731
    # covered files: counted only; blocks of the others are printed only with --all (print_uses), else line numbers only
    defs, uses, total = scan_text(term, whole=True, bare=covered, labels=None if C.TEXT_FILES >= 999 else 0)
    extra = [(rel, hits) for rel, hits in uses if not covered(rel)]
    extra_defs = [d for d in defs if not covered(d.split(':', 1)[0])]
    if not extra and not extra_defs:
        print(f'COMPLETE {term}: every text hit of the code + CSS is in a file listed above ({total} use(s) in {len(uses)} file(s)); no grep needed')
        return True
    n = sum(len(h) for _, h in extra)
    areas = {}
    for rel, _ in extra:
        key = area(rel)
        areas[key] = areas.get(key, 0) + 1
    print(f'ALSO {term}: {n} use(s) in {len(extra)} file(s) NOT listed above (text scan, word match): '
          + ', '.join(f'{k} {v}' for k, v in sorted(areas.items(), key=lambda a: -a[1])))
    for d in extra_defs if C.ALL else extra_defs[:8]:
        print(f'  def  {d}')
    if not C.ALL and len(extra_defs) > 8:
        print(f'  … {len(extra_defs) - 8} more definitions: add --all')
    if C.TEXT_FILES < 999:  # default: the busiest files; --all = every file (rename / delete)
        for rel, hits in extra[:ALSO_FILES]:
            print(f"  use  {rel}  {len(hits)}× {','.join(str(i) for i, _ in hits[:6])}{'…' if len(hits) > 6 else ''}")
        if len(extra) > ALSO_FILES:
            print(f'  … {len(extra) - ALSO_FILES} more files: add --all')
    else:
        print_uses(extra)
    return True


def scan_text(term, whole=False, bare=None, labels=None):
    """(definitions, [(file, [(line, enclosing block)])] most hits first, use count) of a term over text_sources().
    Enclosing blocks only for the first `labels` files (None = every file) and not for files where bare(rel) is true;
    the other hits get '' (no parse: for files the caller only counts)."""
    if re.fullmatch(r'[.#][A-Za-z_][\w-]*', term):  # CSS selector `.x` / `#x` → the bare name, as HTML / JS write it (class="x", id="x")
        term, whole = term[1:], True
    word = re.escape(term.lstrip('.#'))
    attr = re.fullmatch(r'data-([a-z0-9]+(?:-[a-z0-9]+)*)', term)
    if attr:  # data-attr: the HTML name + the JS names that read it (dataset.xY, dataset['xY'], jQuery .data('x-y' | 'xY'))
        kebab = attr.group(1)
        camel = re.sub(r'-([a-z0-9])', lambda c: c.group(1).upper(), kebab)
        js = rf"""dataset\.{camel}\b|dataset\[['"]{camel}['"]\]|\.data\(\s*['"](?:{kebab}|{camel})['"]"""
        term, rx = rf'data-{kebab}\b|{js}', re.compile(rf'data-{kebab}(?![\w-])|{js}')  # term = rg superset (no lookaround)
    else:
        try:
            rx = re.compile(term if re.search(r'[\\^$*+?()\[\]{}|]', term) else re.escape(term))
        except re.error:
            rx = re.compile(re.escape(term))
        if whole and rx.pattern == re.escape(term):
            rx = re.compile(r'(?<![\w$-])' + re.escape(term) + r'(?![\w-])')
    css_def = re.compile(r'[.#]' + word + r'(?![\w-])[^{};]*[{,]')  # rule head, also one-line `.x { … }`; comments blanked first (css_code)
    css_code = {}  # CSS file → its lines with /* … */ blanked (line numbers kept), built only for a file holding a def candidate
    code_def = re.compile(r'\bfunction\s+&?' + word + r'\s*\(|\b(?:var|let|const)\s+' + word + r'\s*=|^\s*' + word + r'\s*:\s*(?:async\s+)?function\b'
                          r'|\bclass\s+' + word + r'\b'  # class X
                          r'|[\w$\])]\.' + word + r'\s*=\s*(?:async\s+)?(?:function\b|\([^)]*\)\s*=>|[\w$]+\s*=>)'  # obj.x = function / arrow
                          r'|^\s*(?:(?:async|static|get|set)\s+)*' + word + r'\s*\([^)]*\)\s*\{'  # class / object method x() {
                          r'|\{%-?\s*(?:macro|block)\s+' + word + r'\b')  # Twig {% macro x(…) %} / {% block x %}
    alias = re.compile(r'\b(?:var|let|const)\s+' + word + r'\s*=\s*[\w$.]+\.' + word + r'\s*;?\s*$')  # var x = a.b.x; → a use
    found = rg_hits(term, rx)
    if found is None:  # no ripgrep on PATH: read every source; literal terms pre-checked by substring (str.find ≫ regex)
        found = {}
        lit = term if rx.pattern == re.escape(term) or rx.pattern.startswith(r'(?<![\w$-])') else None
        for p in text_sources():
            try:
                text = p.read_text(encoding='utf-8', errors='replace')
            except OSError:
                continue
            if (lit in text) if lit else rx.search(text):
                found[p.relative_to(ROOT).as_posix()] = [(i, ln) for i, ln in enumerate(text.splitlines(), 1)
                                                         if (lit is None or lit in ln) and rx.search(ln)]
    defs, uses, total = [], [], 0
    for rel, rows in found.items():
        p = ROOT / rel
        hits = []
        for i, ln in rows:
            if not rx.search(ln):
                continue
            if p.suffix == '.css' and css_def.search(ln) and rel not in css_code:
                src = p.read_text(encoding='utf-8', errors='replace')
                css_code[rel] = re.sub(r'/\*.*?\*/', lambda c: re.sub(r'[^\n]', ' ', c.group()), src, flags=re.S).splitlines()
            if (p.suffix == '.css' and css_def.search(ln) and css_def.search(css_code[rel][i - 1])) or (p.suffix != '.css' and code_def.search(ln) and not alias.search(ln)):
                defs.append(f'{rel}:{i}  {ln.strip()[:90]}')
                continue
            hits.append(i)
        if hits:
            uses.append((rel, hits))
            total += len(hits)
    uses.sort(key=lambda u: (-len(u[1]), u[0]))  # ties by path: same output with or without rg (rg order varies)
    if C.IN or C.NOT:  # before any list is cut: dropped files never crowd out new ones (their hits → HIDDEN)
        defs = [d for d in defs if kept(d)]
        uses = [(rel, h) for rel, h in uses if kept(rel, len(h))]
        total = sum(len(h) for _, h in uses)
    # enclosing blocks only for the files the caller prints (ranked first): parsing every hit file costs ~4 ms each
    todo = {rel for rel, _ in (uses if labels is None else uses[:labels]) if not (bare and bare(rel))}
    lab = enclosing_labels([(rel, lines) for rel, lines in uses if rel in todo])
    return defs, [(rel, lab[rel] if rel in todo else [(i, '') for i in lines]) for rel, lines in uses], total


def enclosing_labels(files):
    """[(rel, [line …])] → {rel: [(line, innermost enclosing block label | '')]}: exact ranges, one PHP process for every .php."""
    php = code_blocks.parse_many([ROOT / r for r, _ in files if r.endswith('.php')])
    out = {}
    for rel, lines in files:
        p = ROOT / rel
        blocks = php.get(str(p), False) if rel.endswith('.php') else False
        if blocks is False:
            blocks = file_blocks(p)[1]
        out[rel] = [(i, label(b, p)[:60] if b else '') for i in lines for b in [code_blocks.enclosing(blocks, i)]]
    return out


def print_hidden(term):
    """After each answer under --not: dropped files that still hold the term (so a new term never hides them blindly)."""
    if C.NOT:
        if HIDDEN:
            top = sorted(HIDDEN.items(), key=lambda x: -x[1])
            print(f"NOT {term}: {sum(HIDDEN.values())} hit(s) hidden in {len(HIDDEN)} dropped file(s) that DO contain this term "
                  f"(new term → may be relevant again; rerun without --not <file>): "
                  + ', '.join(f'{p} {n}×' for p, n in top[:10]) + (f' … +{len(top) - 10}' if len(top) > 10 else ''))
        else:
            print(f"NOT {term}: no hit in the dropped file(s) {', '.join(C.NOT)}")
    HIDDEN.clear()


def show_and(terms):
    """--and A B …: files holding EVERY term (text scan), file count after each term, then per file the lines + enclosing
    block of each term (most hits first). Dropped files (--not) that hold every term are named, never silently lost."""
    per, files, steps, dropped_all = [], None, [], None
    for t in terms:
        before = dict(HIDDEN)
        defs, uses, _ = scan_text(t, labels=0)  # blocks later, only for the printed files
        hits = {rel: list(h) for rel, h in uses}
        for d in defs:
            rel, rest = d.split(':', 1)
            hits.setdefault(rel, []).insert(0, (int(rest.split()[0]), 'definition'))
        per.append(hits)
        files = set(hits) if files is None else files & set(hits)
        dropped_now = {p for p in HIDDEN if HIDDEN[p] != before.get(p, 0)}
        dropped_all = dropped_now if dropped_all is None else dropped_all & dropped_now
        steps.append(f'{t} {len(files)}')
    rank = sorted(files, key=lambda r: (-sum(len(p[r]) for p in per), r))  # ties by path: set order varied per run
    shown = rank[:C.TEXT_FILES]
    lab = enclosing_labels([(rel, sorted({i for p in per for i, b in p[rel] if b != 'definition'})) for rel in shown])
    for p in per:
        for rel in shown:
            m = dict(lab[rel])
            p[rel] = [(i, b if b == 'definition' else m[i]) for i, b in p[rel]]
    print(f"AND {' + '.join(terms)}{f' (under {C.IN})' if C.IN else ''}: files after each term: {' → '.join(steps)}")
    if not rank:
        print('  no file holds every term: the step where the count fell to 0 names the term to change or drop')
    for rel in rank[:C.TEXT_FILES]:
        parts = []
        for t, p in zip(terms, per):
            groups = {}
            for i, b in p[rel]:
                groups.setdefault(b, []).append(str(i))
            parts.append(f'{t}: ' + '; '.join(f"{','.join(ls[:4])}{'…' if len(ls) > 4 else ''}" + (f' in {b}' if b else '')
                                              for b, ls in list(groups.items())[:2]) + (f' +{len(groups) - 2} blocks' if len(groups) > 2 else ''))
        print(f'  file {rel}  ' + ' | '.join(parts))
    if len(rank) > C.TEXT_FILES:
        print(f'  … {len(rank) - C.TEXT_FILES} more files: add --all, or one more term / --in <prefix> to narrow')
    if dropped_all:
        print(f"NOT: dropped file(s) holding EVERY term (re-check: the terms changed): {', '.join(sorted(dropped_all))}")


def in_scope(text):
    """--in / --not (lists not filtered before their cut): keep lines without a path or whose paths are all kept; a comma
    list keeps only its kept items. Paths dropped by --not are counted in HIDDEN (kept())."""
    out = []
    for ln in text.splitlines():
        paths = PATH_RX.findall(ln)
        if not paths or not ln.startswith(' '):
            out.append(ln)
            continue
        ok = [kept(x) for x in paths]
        if all(ok):
            out.append(ln)
        elif any(ok):
            head, sep, items = ln.rpartition(': ') if ', ' in ln else ('', '', ln)
            keep = [i for i in items.split(', ') if not PATH_RX.search(i) or kept(PATH_RX.search(i).group(1), 0)]
            out.append(head + sep + ', '.join(keep))
    return '\n'.join(out) + '\n'

