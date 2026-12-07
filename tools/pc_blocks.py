"""Exact code blocks (functions, methods, classes, rules, elements, headings) with line ranges, one parser per language.

    from pc_blocks import parse, parse_many, find, enclosing
    how, blocks = parse(path)          # blocks: [{'name', 'qual', 'kind', 'start', 'end'}] sorted by start; how=None: no parser
    python .claude/promptclever/tools/pc_blocks.py <file> [name]   # outline (or the matching blocks) of one file, for a quick check

  php        PHP tokenizer (pc_blocks.php via the PHP CLI): strings, heredoc, comments, {$var}, closures, `new class` handled
  py         Python ast: exact ends, decorators
  js / mjs   lexer (strings, template literals with ${…}, regex literals, comments) + declarations on the token stream:
             function / class / methods (class body, object literal), `x = function`, `x: function`, arrow functions,
             event handlers `.on('click', '.sel', function …)` → on(click, .sel); qual = Container.name
  css / scss / less  lexer (comments, strings): every rule / at-rule with its selector; section comments /* == Name == */
  html / twig  Twig {% block / macro / embed %} … end tags, elements with a static id + form / table / template / script /
             style (matching close tag), inline <script> parsed as JS (lines of the view)
  md         headings h1-h3 (fenced code skipped), block = until the next heading of the same or higher level
start includes the docblock / comments right above (no blank line between), decorators, attributes, modifiers.
Users: where.py (--show, --outline, enclosing block of text hits), pc_codemap.py (JS functions, py / md outline).
"""
import ast
import bisect
import json
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
PHP_SCRIPT = HERE / 'pc_blocks.php'
LANG = {'.php': 'php', '.py': 'py', '.js': 'js', '.mjs': 'js', '.css': 'css', '.scss': 'css', '.less': 'css',
        '.html': 'html', '.twig': 'html', '.htm': 'html', '.md': 'md'}
HOW = {'php': 'tokenizer', 'py': 'ast', 'js': 'lexer', 'css': 'lexer', 'html': 'lexer', 'md': 'headings'}


def _php():
    import shutil
    return shutil.which('php') or 'php'  # php on PATH


def _block(name, kind, start, end, qual=None):
    return {'name': name, 'qual': qual or name, 'kind': kind, 'start': start, 'end': max(end, start)}


# ------------------------------------------------------------------ PHP

def parse_many(paths):
    """{str(path): blocks | None} for PHP files, one PHP process per 200 files."""
    out = {}
    paths = [str(p) for p in paths]
    for i in range(0, len(paths), 200):
        try:
            res = subprocess.run([_php(), str(PHP_SCRIPT)] + paths[i:i + 200], capture_output=True, text=True,
                                 encoding='utf-8', errors='replace', timeout=60, stdin=subprocess.DEVNULL).stdout
            data = json.loads(res)
        except (OSError, ValueError, subprocess.SubprocessError):
            data = {}
        for p in paths[i:i + 200]:
            rows = data.get(p)
            out[p] = None if rows is None else sorted(
                (_block(b['name'], b['kind'], b['start'], b['end'], f"{b['class']}.{b['name']}" if b['class'] else None)
                 for b in rows), key=lambda b: (b['start'], -b['end']))
    return out


# ------------------------------------------------------------------ Python

def parse_py(text):
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return None
    lines = text.split('\n')
    rows = []

    def walk(node, owner):
        for ch in ast.iter_child_nodes(node):
            if isinstance(ch, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                start = min([ch.lineno] + [d.lineno for d in ch.decorator_list])
                start = _comments_above(lines, start)
                is_cls = isinstance(ch, ast.ClassDef)
                kind = 'class' if is_cls else ('method' if owner and owner[1] else 'function')
                qual = f'{owner[0]}.{ch.name}' if owner and owner[1] else ch.name
                rows.append(_block(ch.name, kind, start, ch.end_lineno, qual))
                walk(ch, (qual, True) if is_cls else (qual, False))
    walk(tree, None)
    return sorted(rows, key=lambda b: (b['start'], -b['end']))


def _comments_above(lines, start, marks=('#',)):
    """Move start up over comment lines directly above (no blank line between)."""
    while start > 1 and lines[start - 2].lstrip().startswith(marks) and not lines[start - 2].lstrip().startswith('#!'):
        start -= 1
    return start


# ------------------------------------------------------------------ JS

ID_RE = re.compile(r'[A-Za-z_$À-￿][\w$À-￿]*')
NUM_RE = re.compile(r'\d[\w.]*|\.\d[\w]*')
REGEX_AFTER_ID = {'return', 'typeof', 'instanceof', 'in', 'of', 'new', 'delete', 'void', 'throw', 'case', 'do', 'else',
                  'yield', 'await'}
REGEX_AFTER_P = set('(,=:[!&|?{};+-*%<>~^')
KEYWORDS = {'if', 'for', 'while', 'switch', 'catch', 'function', 'return', 'with', 'else', 'do', 'try', 'new', 'typeof',
            'var', 'let', 'const', 'class', 'throw', 'case', 'delete', 'void', 'yield', 'await', 'in', 'of', 'super'}
STMT_START = {'var', 'let', 'const', 'function', 'return', 'if', 'for', 'while', 'switch', 'try', 'class', 'throw',
              'export', 'import', 'do', 'break', 'continue'}
HANDLERS = {'on', 'one', 'off', 'delegate', 'live', 'bind', 'addEventListener', 'ready', 'click', 'change', 'submit',
            'keyup', 'keydown', 'input', 'focus', 'blur', 'hover', 'scroll', 'resize', 'load', 'each', 'then',
            'setTimeout', 'setInterval', 'done', 'fail', 'always', 'success'}


def js_lex(text, line0=1):
    """Tokens [(kind, value, line, offset)] — kind id / num / str / re / p (one punctuation char) — and comments
    [(start_line, end_line)]. Template literals: `${` … `}` is lexed as code, the text parts as one str token."""
    toks, comments = [], []
    i, n, line = 0, len(text), line0
    stack = []  # '{' or 'tpl' per open brace

    def scan_tpl(j):
        nonlocal line
        while j < n:
            ch = text[j]
            if ch == '\\':
                line += text[j + 1:j + 2] == '\n'
                j += 2
                continue
            if ch == '\n':
                line += 1
            elif ch == '`':
                return j + 1, False
            elif ch == '$' and text.startswith('${', j):
                return j + 2, True
            j += 1
        return n, False

    while i < n:
        c = text[i]
        if c == '\n':
            line += 1
            i += 1
            continue
        if c in ' \t\r\f\v﻿\xa0':
            i += 1
            continue
        if text.startswith('//', i) or text.startswith('<!--', i):
            j = text.find('\n', i)
            j = n if j < 0 else j
            comments.append((line, line))
            i = j
            continue
        if text.startswith('/*', i):
            j = text.find('*/', i + 2)
            j = n if j < 0 else j + 2
            end = line + text.count('\n', i, j)
            comments.append((line, end))
            line, i = end, j
            continue
        if c in '"\'':
            j = i + 1
            while j < n and text[j] != c and text[j] != '\n':
                j += 2 if text[j] == '\\' else 1
            toks.append(('str', text[i + 1:j][:80], line, i))
            i = j + 1
            continue
        if c == '`':
            toks.append(('str', '', line, i))
            i, opened = scan_tpl(i + 1)
            if opened:
                stack.append('tpl')
            continue
        if c == '{':
            stack.append('{')
            toks.append(('p', '{', line, i))
            i += 1
            continue
        if c == '}':
            if stack and stack[-1] == 'tpl':  # end of ${ … } inside a template literal
                stack.pop()
                i, opened = scan_tpl(i + 1)
                if opened:
                    stack.append('tpl')
                else:
                    toks.append(('str', '', line, i))
                continue
            if stack:
                stack.pop()
            toks.append(('p', '}', line, i))
            i += 1
            continue
        if c == '/':
            prev = toks[-1] if toks else None
            if prev is None or (prev[0] == 'p' and prev[1] in REGEX_AFTER_P) or (prev[0] == 'id' and prev[1] in REGEX_AFTER_ID):
                j, cls = i + 1, False
                while j < n and text[j] != '\n':
                    ch = text[j]
                    if ch == '\\':
                        j += 2
                        continue
                    if ch == '[':
                        cls = True
                    elif ch == ']':
                        cls = False
                    elif ch == '/' and not cls:
                        break
                    j += 1
                if j < n and text[j] == '/':
                    j += 1
                    while j < n and (text[j].isalnum() or text[j] == '_'):
                        j += 1
                    toks.append(('re', '', line, i))
                    i = j
                    continue
        m = ID_RE.match(text, i)
        if m:
            toks.append(('id', m.group(), line, i))
            i = m.end()
            continue
        m = NUM_RE.match(text, i)
        if m:
            toks.append(('num', m.group(), line, i))
            i = m.end()
            continue
        toks.append(('p', c, line, i))
        i += 1
    return toks, comments


def _match(toks):
    """match[i] = index of the partner bracket; paren[i] = index of the innermost open '(' around token i."""
    match, paren, brace = {}, [None] * len(toks), [None] * len(toks)
    st = []
    for i, t in enumerate(toks):
        paren[i] = next((j for j in reversed(st) if toks[j][1] == '('), None)
        brace[i] = next((j for j in reversed(st) if toks[j][1] == '{'), None)
        if t[0] != 'p':
            continue
        if t[1] in '([{':
            st.append(i)
        elif t[1] in ')]}':
            want = {')': '(', ']': '[', '}': '{'}[t[1]]
            k = len(st) - 1
            while k >= 0 and toks[st[k]][1] != want:
                k -= 1
            if k >= 0:
                j = st[k]
                del st[k:]
                match[i], match[j] = j, i
    return match, paren, brace


def _is(t, kind, val=None):
    return t is not None and t[0] == kind and (val is None or t[1] == val)


def parse_js(text, line0=1):
    toks, comments = js_lex(text, line0)
    if not toks:
        return []
    match, paren, brace = _match(toks)
    n = len(toks)
    T = lambda k: toks[k] if 0 <= k < n else None  # noqa: E731
    found = []  # (name, kind, start_tok, end_tok, body_open)

    def chain_start(k):
        """Start token of a dotted name ending at k (a.b.c / a.prototype.b / this.x)."""
        while _is(T(k - 1), 'p', '.') and _is(T(k - 2), 'id'):
            k -= 2
        return k

    def decl_prefix(k):
        while _is(T(k - 1), 'id') and T(k - 1)[1] in ('var', 'let', 'const', 'export', 'default', 'async', 'static',
                                                      'get', 'set'):
            k -= 1
        return k

    def named_by_assign(k):
        """(name, start_tok) when the value starting at token k is assigned / a property: `x = …`, `a.b = …`, `x: …`."""
        p = T(k - 1)
        if _is(p, 'p', '=') and not _is(T(k - 2), 'p', '=') and not _is(T(k - 2), 'p', '!') and not _is(T(k - 2), 'p', '<') \
                and not _is(T(k - 2), 'p', '>'):
            if _is(T(k - 2), 'id'):
                s = chain_start(k - 2)
                name = ''.join(t[1] for t in toks[s:k - 1])
                return name, decl_prefix(s)
        if _is(p, 'p', ':') and T(k - 2) and T(k - 2)[0] in ('id', 'str') and _is(T(k - 3), 'p') and T(k - 3)[1] in '{,':
            return T(k - 2)[1], k - 2
        return None, None

    def handler_name(k):
        o = paren[k]
        if o is None or not _is(T(o - 1), 'id'):
            return None
        callee = T(o - 1)[1]
        if callee not in HANDLERS and not (callee == '$' and k == o + 1):
            return None
        args = [t[1] for t in toks[o + 1:k] if t[0] == 'str' and t[1]]
        return f"{'ready' if callee == '$' else callee}({', '.join(args)})", chain_start(o - 1)

    def expr_end(j):
        """Last token of an arrow function's expression body starting at j."""
        last = j
        while j < n:
            t = toks[j]
            if t[0] == 'p' and t[1] in '([{' and j in match:
                last = j = match[j]
                j += 1
                continue
            if t[0] == 'p' and t[1] in ')]};,':
                break
            if j > last and t[2] > toks[last][2] and t[0] == 'id' and t[1] in STMT_START:
                break
            last = j
            j += 1
        return last

    for k, t in enumerate(toks):
        if t[0] == 'id' and t[1] == 'function':
            j = k + 1 + _is(T(k + 1), 'p', '*')
            name = T(j)[1] if _is(T(j), 'id') else None
            po = j + 1 if name else j
            if not _is(T(po), 'p', '(') or po not in match or not _is(T(match[po] + 1), 'p', '{'):
                continue
            body = match[po] + 1
            if body not in match:
                continue
            s = k - 1 if _is(T(k - 1), 'id', 'async') else k
            if name:
                found.append((name, 'function', decl_prefix(s), match[body], body))
                continue
            name, start = named_by_assign(s)
            if not name:
                hn = handler_name(s)
                if hn:
                    name, start = hn
            if name:
                found.append((name, 'function', start, match[body], body))
        elif t[0] == 'p' and t[1] == '=' and _is(T(k + 1), 'p', '>') and T(k + 1)[3] == t[3] + 1:
            # arrow: params `(…)` or one identifier before =>
            if _is(T(k - 1), 'p', ')') and (k - 1) in match:
                s = match[k - 1]
            elif _is(T(k - 1), 'id'):
                s = k - 1
            else:
                continue
            s = s - 1 if _is(T(s - 1), 'id', 'async') else s
            name, start = named_by_assign(s)
            if not name:
                hn = handler_name(s)
                if hn:
                    name, start = hn
            if not name:
                continue
            if _is(T(k + 2), 'p', '{') and (k + 2) in match:
                found.append((name, 'function', start, match[k + 2], k + 2))
            else:
                found.append((name, 'function', start, expr_end(k + 2), None))
        elif t[0] == 'id' and t[1] == 'class' and _is(T(k + 1), 'id'):
            j = k + 2
            while j < n and not _is(T(j), 'p', '{'):
                j = match.get(j, j) + 1 if _is(T(j), 'p', '(') else j + 1
            if j < n and j in match:
                found.append((T(k + 1)[1], 'class', decl_prefix(k), match[j], j))
        elif t[0] == 'id' and t[1] not in KEYWORDS and _is(T(k + 1), 'p', '(') and (k + 1) in match \
                and _is(T(match[k + 1] + 1), 'p', '{') and not _is(T(k - 1), 'p', '.'):
            # method shorthand inside a class body or an object literal: name(…) { … }
            b = brace[k]
            if b is None:
                continue
            pb = T(b - 1)
            in_class = any(f[4] == b and f[1] == 'class' for f in found)
            in_object = pb is not None and ((pb[0] == 'p' and pb[1] in '=:(,[?') or (pb[0] == 'id' and pb[1] == 'return'))
            if not (in_class or in_object) or (k > b + 1 and not (_is(T(k - 1), 'p') and T(k - 1)[1] in '{,;}')
                                                and not (_is(T(k - 1), 'id') and T(k - 1)[1] in ('async', 'static', 'get', 'set'))):
                continue
            body = match[k + 1] + 1
            if body in match:
                found.append((t[1], 'method', decl_prefix(k), match[body], body))
        elif t[0] == 'p' and t[1] == '{' and k in match:
            name, start = named_by_assign(k)  # object literal container: x = { … } / x: { … }
            if name:
                found.append((name, 'object', start, match[k], k))
    # qualified names: container (class / object) chain; objects without a function inside are dropped
    found.sort(key=lambda f: (f[2], -f[3]))
    rows, open_ = [], []
    for name, kind, s, e, body in found:
        while open_ and open_[-1][1] < s:
            open_.pop()
        cont = [o for o in open_ if o[2] in ('class', 'object')]
        qual = (cont[-1][3] + '.' + name) if cont and kind in ('method', 'function', 'object', 'class') else name
        rows.append([name, kind, s, e, qual])
        open_.append((s, e, kind, qual))
    keep = []
    for r in rows:
        if r[1] == 'object' and not any(x is not r and x[1] in ('function', 'method') and r[2] <= x[2] and x[3] <= r[3] for x in rows):
            continue
        keep.append(r)
    clines = sorted(comments)
    ends = {e: s for s, e in clines}
    out = []
    for name, kind, s, e, qual in keep:
        start = toks[s][2]
        while start - 1 in ends and ends[start - 1] < start:  # docblock / comments right above
            start = ends[start - 1]
        out.append(_block(name, kind, start, toks[e][2], qual))
    out.sort(key=lambda b: (b['start'], -b['end']))
    return out


# ------------------------------------------------------------------ CSS

SECTION_RE = re.compile(r'^/\*\s*[=#*-]{2,}\s*(.*?)\s*[=#*-]*\s*\*/$', re.S)


def parse_css(text, line0=1):
    rows, stack, comments = [], [], []
    i, n, line = 0, len(text), line0
    pre_start, pre_line = 0, line0  # prelude (selector) begins after the last { } ;
    while i < n:
        c = text[i]
        if c == '\n':
            line += 1
            i += 1
            continue
        if text.startswith('/*', i):
            j = text.find('*/', i + 2)
            j = n if j < 0 else j + 2
            end = line + text.count('\n', i, j)
            comments.append((line, end, text[i:j], not stack))
            line, i = end, j
            pre_start = j
            continue
        if c in '"\'':
            j = i + 1
            while j < n and text[j] != c and text[j] != '\n':
                j += 2 if text[j] == '\\' else 1
            i = j + 1
            continue
        if c == '{':
            sel = ' '.join(text[pre_start:i].split())
            lead = len(text[pre_start:i]) - len(text[pre_start:i].lstrip())
            sline = line - text.count('\n', pre_start + lead, i)
            stack.append((sel, sline))
            i += 1
            pre_start = i
            continue
        if c == '}':
            if stack:
                sel, sline = stack.pop()
                rows.append(_block(sel, 'at-rule' if sel.startswith('@') else 'rule', sline, line))
            i += 1
            pre_start = i
            continue
        if c == ';':
            pre_start = i + 1
        i += 1
    ends = {e: s for s, e, _, _ in comments}
    for r in rows:
        while r['start'] - 1 in ends and ends[r['start'] - 1] < r['start'] and not SECTION_RE.match(
                next(t for s, e, t, _ in comments if e == r['start'] - 1)):
            r['start'] = ends[r['start'] - 1]
    secs = [(s, next(x.strip(' =#*-') for x in SECTION_RE.match(t).group(1).splitlines() if x.strip(' =#*-')))
            for s, e, t, top in comments if top and SECTION_RE.match(t) and SECTION_RE.match(t).group(1).strip(' =#*-\n')]
    last = line
    for k, (s, title) in enumerate(secs):
        rows.append(_block(title[:80], 'section', s, (secs[k + 1][0] - 1) if k + 1 < len(secs) else last))
    rows.sort(key=lambda b: (b['start'], -b['end']))
    return rows


# ------------------------------------------------------------------ HTML / Twig

TWIG_TAG_RE = re.compile(r'\{%-?\s*(block|endblock|macro|endmacro|embed|endembed)\b\s*([\w.\'"/-]*)')
TAG_RE = re.compile(r'<(/?)([a-zA-Z][\w-]*)((?:[^>"\']|"[^"]*"|\'[^\']*\')*)>')
ID_ATTR_RE = re.compile(r'\bid\s*=\s*["\']([^"\'{}\s]+)["\']')
VOID = {'area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input', 'link', 'meta', 'source', 'track', 'wbr', 'param'}
KEY_TAGS = {'form', 'table', 'template', 'script', 'style', 'dialog'}


def parse_html(text):
    nl = [i for i, c in enumerate(text) if c == '\n']
    ln = lambda pos: bisect.bisect_right(nl, pos - 1) + 1  # noqa: E731
    rows = []
    # Twig blocks / macros
    st = []
    for m in TWIG_TAG_RE.finditer(text):
        tag, arg = m.group(1), m.group(2).strip('\'"')
        if tag.startswith('end'):
            want = tag[3:]
            k = len(st) - 1
            while k >= 0 and st[k][0] != want:
                k -= 1
            if k >= 0:
                kind, name, s = st[k]
                del st[k:]
                rows.append(_block(name, kind, ln(s), ln(m.end())))
        else:
            st.append((tag, arg, m.start()))
    # mask comments, then <script> / <style> bodies (their '<' are not tags)
    masked = re.sub(r'<!--.*?-->|\{#.*?#\}', lambda m: re.sub(r'[^\n]', ' ', m.group()), text, flags=re.S)
    bodies = []
    for m in re.finditer(r'(<(script|style)\b[^>]*>)(.*?)(</\2\s*>)', masked, re.S | re.I):
        bodies.append((m.start(3), m.end(3), m.group(2).lower(), 'src=' in m.group(1).lower()))
    for s, e, _, _ in bodies:
        masked = masked[:s] + re.sub(r'[^\n]', ' ', masked[s:e]) + masked[e:]
    tags = [(m.start(), m.end(), m.group(1) == '/', m.group(2).lower(), m.group(3)) for m in TAG_RE.finditer(masked)]
    by_name = {}
    for idx, t in enumerate(tags):
        by_name.setdefault(t[3], []).append(idx)
    for idx, (s, e, close, tag, attrs) in enumerate(tags):
        if close or tag in VOID or attrs.rstrip().endswith('/'):
            continue
        mid = ID_ATTR_RE.search(attrs)
        if not mid and tag not in KEY_TAGS:
            continue
        depth, end = 0, None
        for j in by_name[tag][by_name[tag].index(idx):]:
            _, e2, c2, _, a2 = tags[j]
            if c2:
                depth -= 1
            elif not a2.rstrip().endswith('/'):
                depth += 1
            if depth == 0:
                end = e2
                break
        name = f"{tag}#{mid.group(1)}" if mid else tag
        rows.append(_block(name, 'element', ln(s), ln(end if end else e)))
    # inline scripts → JS blocks with the view's line numbers
    for s, e, kind, has_src in bodies:
        if kind == 'script' and not has_src:
            rows += parse_js(text[s:e], ln(s))
    rows.sort(key=lambda b: (b['start'], -b['end']))
    return rows


# ------------------------------------------------------------------ Markdown

MD_HEAD_RE = re.compile(r'^(#{1,3})\s+(.+?)\s*#*\s*$')


def parse_md(text):
    lines = text.split('\n')
    n = len(lines) - (1 if text.endswith('\n') else 0)
    heads, fence = [], False
    for i, s in enumerate(lines, 1):
        if s.lstrip().startswith('```'):
            fence = not fence
        m = None if fence else MD_HEAD_RE.match(s)
        if m:
            heads.append((i, len(m.group(1)), m.group(2)[:80]))
    rows = []
    for j, (i, level, title) in enumerate(heads):
        end = next((k - 1 for k, lv, _ in heads[j + 1:] if lv <= level), n)
        rows.append(_block(title, 'heading', i, end))
    return rows


# ------------------------------------------------------------------ API

def lang_of(path):
    return LANG.get(Path(path).suffix.lower())


def parse(path, text=None):
    """(how, blocks) of one file; (None, None) when no parser fits or the file does not parse."""
    lang = lang_of(path)
    if not lang:
        return None, None
    if lang == 'php':
        return HOW[lang], parse_many([path]).get(str(path))
    if text is None:
        try:
            text = Path(path).read_text(encoding='utf-8', errors='replace')
        except OSError:
            return None, None
    fn = {'py': parse_py, 'js': parse_js, 'css': parse_css, 'html': parse_html, 'md': parse_md}[lang]
    return HOW[lang], fn(text)


def find(blocks, name, path=''):
    """Blocks named `name`: plain name, Container.name / Class::name / Class->name, CSS selector (.cls / #id / tag),
    element id (#id), heading text. PHP names are case-insensitive."""
    lang = lang_of(path)
    if lang == 'css':
        rx = re.compile(r'(?<![\w-])' + re.escape(name) + r'(?![\w-])')
        exact = [b for b in blocks if b['kind'] != 'section' and any(s.strip() == name for s in b['name'].split(','))]
        return exact + [b for b in blocks if b not in exact and b['kind'] != 'section' and rx.search(b['name'])] \
            or [b for b in blocks if b['kind'] == 'section' and rx.search(b['name'])]
    if lang == 'md':
        low = name.lower()
        return [b for b in blocks if b['name'].lower() == low] or [b for b in blocks if low in b['name'].lower()]
    q = re.sub(r'::|->', '.', name)
    if lang == 'html' and q.startswith('#'):
        return [b for b in blocks if b['kind'] == 'element' and b['name'].endswith(q)]
    hit = [b for b in blocks if b['qual'] == q or b['name'] == q]
    if not hit and '.' in q:
        hit = [b for b in blocks if b['qual'].endswith('.' + q.split('.')[-1]) and b['qual'].split('.')[0] == q.split('.')[0]]
    if not hit and lang == 'html':
        hit = [b for b in blocks if b['kind'] == 'element' and b['name'].split('#')[-1] == q]
    if not hit and lang == 'php':
        hit = [b for b in blocks if b['qual'].lower() == q.lower() or b['name'].lower() == q.lower()]
    return hit


def enclosing(blocks, line, kinds=None):
    """Innermost block containing `line` (optionally of these kinds), else None."""
    best = None
    for b in blocks or ():
        if b['start'] <= line <= b['end'] and (kinds is None or b['kind'] in kinds):
            if best is None or b['end'] - b['start'] <= best['end'] - best['start']:
                best = b
    return best


def main(argv):
    if not argv:
        sys.exit(__doc__)
    p = Path(argv[0])
    how, blocks = parse(p)
    if blocks is None:
        sys.exit(f'{p}: no parser / parse error')
    if len(argv) > 1:
        blocks = find(blocks, argv[1], p)
    print(f'{p}  ({how}) {len(blocks)} blocks')
    for b in blocks:
        print(f"{b['start']:6}-{b['end']:<6} {b['kind']:8} {b['qual']}")


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8')
    main(sys.argv[1:])
