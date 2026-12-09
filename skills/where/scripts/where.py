"""Project map (skill /where): where a name is defined and used — file names, the agent's own code (.claude), a text
scan of code + CSS with the enclosing block — plus the answer kinds of the project's plugin (e.g. tables + column
readers / writers, models, system classes, routes, config / language keys, v1 port status).

  python .claude/promptclever/skills/where/scripts/where.py <term> [--full] [--all [--all]] [--in <path prefix>]  # term forms: see SKILL.md;
        # --full = plugin detail (e.g. a table: all models + callers); --all = no list is cut (rename / delete), but a
        # name in > ALL_CAP files is printed grouped per area + how to narrow; --all --all = every file anyway;
        # --in app/project/view = only lines of files under that prefix
        # funnel: --not <file|dir>[,…] = drop wrong candidates BEFORE lists are cut; hits a dropped file still holds for this
        # term are listed after the answer (`NOT …`), never hidden silently (same file, new term → may be relevant again)
  python .claude/promptclever/skills/where/scripts/where.py --and <A> <B> [C …] [--in <prefix>] [--not …] [--all]  # files holding EVERY
        # term (text scan; literal unless regex syntax): file count after each term, then per file the lines + block of each term
  python .claude/promptclever/skills/where/scripts/where.py --outline <file> [text] # every block (pc_blocks.py), nested, exact line ranges → Read offset/limit / --show
  python .claude/promptclever/skills/where/scripts/where.py --show <file> <name> [name …] [--full]  # code of a function / method / class /
                                                 # Twig block / CSS selector / md heading, numbered (instead of grep -n + sed -n);
                                                 # <file>:<name> or <name> alone (definition searched in config where.show_roots);
                                                 # whole block: exact parser bounds (pc_blocks.py); --head N = first N lines;
                                                 # no block named so → text: every line containing it, inside its enclosing block (> marks the hit)
  python .claude/promptclever/skills/where/scripts/where.py --plan <term> [term …] [--same] [--in <prefix>] [--not …]  # edit plan:
        # files + lines holding the terms (word match, ripgrep), one Read range per file, and the cheapest call pattern
        # (≤ PLAN_EDIT_FILES files: ONE Read message → ONE message of every Edit + check → reply = 3 calls; more files,
        # or > PLAN_SCRIPT_FILES with --same = one mechanical change → a .tmp script with dry run)
  python .claude/promptclever/skills/where/scripts/where.py --rebuild         # map merged again (plugin load(True)); normally never needed
  python .claude/promptclever/skills/where/scripts/where.py --rescan          # every source parsed again (plugin load(2)): slow, only when the plugin asks
  python .claude/promptclever/skills/where/scripts/where.py --<command> …     # plugin commands (e.g. --unused [module], --v1 [prefix], --flow <route>, --registry)

Project plugin = config where.plugin of .claude/promptclever.json (a .py; see where_core.py for the other keys), every
function optional: sources() / is_source(rel) / load(force) (the map, cached by the plugin), merge_args(args) → args,
pre_answer(idx, term) → term or None (answered), answer_map(idx, term) → (found, end note or None = run the text pass),
command(idx, args) → True when handled, close_names(idx, term) → names for `nothing named`, TEXT_SKIP_SLASH (why a
name with `/` gets no text pass). e.g. .claude/tools/where/where_project.py.
"""

import contextlib
import io
import json
import re
import sys
import time

import where_core as C  # noqa: E402
from where_core import (
    ALL_CAP, FILE_RX, HIDDEN, KNOWN, PATH_RX, area)
from where_show import (
    outline, show, show_file_refs, show_infra)
from where_text import (
    in_scope, print_hidden, rg_hits, show_and, show_text)
from where_text import _Tee  # noqa: F401

P = C.plugin()
BATCH_S = 3  # two CLI map queries this close = parallel tool calls of one message (a dependent call comes later)
PLAN_EDIT_FILES = 8  # --plan: up to this many files → Edits by hand (one message); more → a .tmp script
PLAN_SCRIPT_FILES = 5  # --plan --same (one mechanical change): more files than this → a .tmp script
PLAN_MARGIN = 6  # lines of context around the first / last hit of a file in its Read range
PLAN_SPAN = 160  # hits of one file spread wider than this → one Read range per cluster
PLAN_LIST = 30  # files listed; the rest counted


def plan(terms, same):
    """Edit plan: every file + line holding a term (word match; ripgrep, exact lines), Read ranges, call pattern."""
    files = {}
    for term in terms:
        rx = re.compile(r'(?<![\w$-])' + re.escape(term) + r'(?![\w-])')
        hits = rg_hits(term, rx)
        if hits is None:
            print('PLAN needs ripgrep (rg) on PATH')
            return
        for rel, rows in hits.items():
            if (C.IN and not rel.startswith(C.IN)) or any(rel == n or rel.startswith(n + '/') for n in C.NOT):
                continue
            lines = [n for n, text in rows if rx.search(text)]
            if lines:
                files.setdefault(rel, set()).update(lines)
    n_lines = sum(len(v) for v in files.values())
    print(f"PLAN {' '.join(terms)}: {len(files)} file(s), {n_lines} line(s) (word match{', --in ' + C.IN if C.IN else ''})")
    if not files:
        print('  nothing to edit: check the term (where.py <term> = its definition / callers)')
        return
    for rel in sorted(files, key=lambda f: (-len(files[f]), f))[:PLAN_LIST]:
        lines = sorted(files[rel])
        groups, cur = [], [lines[0]]
        for n in lines[1:]:
            if n - cur[0] > PLAN_SPAN:
                groups.append(cur)
                cur = [n]
            else:
                cur.append(n)
        groups.append(cur)
        ranges = ' · '.join(f'offset={max(1, g[0] - PLAN_MARGIN)} limit={g[-1] - g[0] + 2 * PLAN_MARGIN + 1}' for g in groups)
        shown = ','.join(map(str, lines[:12])) + (f',… ({len(lines)})' if len(lines) > 12 else '')
        print(f'  {rel}  lines {shown}  → Read {ranges}')
    if len(files) > PLAN_LIST:
        print(f'  … {len(files) - PLAN_LIST} more file(s) (--in <prefix> / --not <file> to narrow)')
    if len(files) > PLAN_EDIT_FILES or (same and len(files) > PLAN_SCRIPT_FILES):
        print(f'STRATEGY script: one change in {len(files)} files → ONE .tmp/ script (dry run → review the diff once → '
              '--write) + the check in the same call; no per-file Read / Edit. Floor: 3 API calls')
    else:
        print('STRATEGY by hand: 1) ONE message: every Read range above (parallel calls) · 2) ONE message: every Edit, '
              'grouped by file, + the check (php -l / test / /verify) last (calls run in order) · 3) reply. '
              'Floor: 3 API calls; a further call only for what a check reports')


def answer_capped(idx, term, all_n):
    """answer() under --all / --in: a name in > ALL_CAP files (once --all) → per-area counts + narrowing hint, not 30k tokens."""
    real, buf = sys.stdout, io.StringIO()
    sys.stdout = buf
    try:
        answer(idx, term)
    finally:
        sys.stdout = real
    text = in_scope(buf.getvalue()) if C.IN else buf.getvalue()
    files = sorted({x.split(':', 1)[0] for x in PATH_RX.findall(text)})
    if all_n != 1 or len(files) <= ALL_CAP:
        print(text, end='')
        return
    areas = {}
    for f in files:
        areas.setdefault(area(f), []).append(f)
    print('\n'.join(ln for ln in text.splitlines() if ln and not ln.startswith(' ')))  # section headers + their counts
    print(f'ALL-CAP {term}: --all would list {len(files)} files (~{len(text) // 4:,} tokens); per area (files):')
    for k, v in sorted(areas.items(), key=lambda a: -len(a[1])):
        print(f'  {k} {len(v)}')
    big = max(areas, key=lambda k: len(areas[k]))
    print(f'  narrow: --all --in {big} (one area) · a more exact term (Class::method, model dir/file, table.column) · '
          f'--all --all = every file ({len(files)})')


def main(tip=False):
    with contextlib.suppress(Exception):  # Vietnamese text on a cp1252 console without PYTHONIOENCODING
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    C.FULL = '--full' in sys.argv
    all_n = sys.argv.count('--all')
    C.ALL = all_n > 0
    if C.ALL:  # every list printed whole (callers, uses, text sections): rename / delete needs every occurrence
        C.TEXT_FILES = 10 ** 6
    argv = sys.argv[1:]
    if '--in' in argv:
        k = argv.index('--in')
        C.IN = argv[k + 1].replace('\\', '/').strip('/') + '/' if k + 1 < len(argv) else ''
        argv = argv[:k] + argv[k + 2:]
    while '--not' in argv:  # repeatable, comma lists: files / dirs dropped from this call's answers (funnel)
        k = argv.index('--not')
        C.NOT += [n.replace('\\', '/').strip().strip('/') for n in (argv[k + 1] if k + 1 < len(argv) else '').split(',') if n.strip()]
        argv = argv[:k] + argv[k + 2:]
    and_mode = '--and' in argv
    args = [a for a in argv if a not in ('--full', '--all', '--and')]
    if not args:
        sys.exit(__doc__)
    if args[0] == '--plan':  # text scan only: no index needed
        plan([a for a in args[1:] if a != '--same'], '--same' in args)
        return
    if and_mode:  # text scan only: no index needed
        show_and([a.strip('/') for a in args])
        print_hidden('AND') if not C.NOT or HIDDEN else None
        HIDDEN.clear()
        return
    if args[0] == '--outline':  # no index needed
        for f in args[1:2]:
            outline(f, args[2] if len(args) > 2 else '')
        return
    if args[0] == '--show':  # no index needed
        rest = args[1:]
        head = None
        if '--head' in rest:  # opt-in: first N lines of each block
            k = rest.index('--head')
            head = int(rest[k + 1]) if k + 1 < len(rest) and rest[k + 1].isdigit() else 80
            rest = rest[:k] + rest[k + 2:]
        show(rest, head)
        return
    idx = C.load(2 if '--rescan' in args else '--rebuild' in args)
    if args[0] in ('--rebuild', '--rescan'):
        return
    if args[0].startswith('--'):
        if not (hasattr(P, 'command') and P.command(idx, args)):
            print(f'unknown option {args[0]} (core: --and, --outline, --show, --rebuild, --all, --in, --not, --full; '
                  'the rest come from the plugin of config where.plugin)')
        return
    if hasattr(P, 'merge_args'):
        args = P.merge_args(args)
    if tip:
        batch_tip(args)
    for n, term in enumerate(args):  # several terms → one call, index loaded once
        if n:
            print()
        if C.ALL or C.IN or C.NOT:
            answer_capped(idx, term.strip('/'), all_n)
            print_hidden(term.strip('/'))
        else:
            answer(idx, term.strip('/'))


def answer(idx, term):
    """Everything the map knows about one term, then the text pass (COMPLETE / ALSO) or the text fallback (TEXT).
    A file name (`x.sql`, `a/b.php`) → show_file_refs only. The plugin's pre_answer may answer alone (e.g. route query)."""
    if hasattr(P, 'pre_answer'):
        term = P.pre_answer(idx, term)
        if term is None:
            return
    if FILE_RX.fullmatch(term) and show_file_refs(term):
        return
    KNOWN.clear()
    tee = sys.stdout = _Tee(sys.stdout)
    found, end_note = P.answer_map(idx, term) if hasattr(P, 'answer_map') else (False, None)
    found = show_infra(term) or found
    sys.stdout = tee.out
    # Every answer ends with one marker line (COMPLETE / ALSO / END / nothing named): the reader knows it is whole.
    if found and not end_note:
        if not show_text(term, tee.buf.getvalue()):
            print(f'END {term}: map answer above; text pass skipped ('
                  + (getattr(P, 'TEXT_SKIP_SLASH', 'path-like name') if '/' in term else 'name < 5 chars: add --all for one') + ')')
        return
    if found:
        print(f'END {term}: {end_note}')
        return
    if show_text(term):
        print(f'END {term}: text scan above (name in no map)')
        return
    if re.fullmatch(r'[\w.-]+', term) and show_file_refs(term, stem=True):  # file name without its extension (`where-hint`)
        print(f'END {term}: file name match above (name in no map)')
        return
    near = P.close_names(idx, term) if hasattr(P, 'close_names') else []
    print(f'nothing named {term}.' + (' Close: ' + ', '.join(near) if near else ''))


def batch_tip(terms):
    """CLI only (hooks import main()): another map query < BATCH_S s ago = parallel calls of one message → one line
    asking for ONE call with every term (map loaded once). State: .tmp/where-last.json."""
    f = C.ROOT / '.tmp' / 'where-last.json'
    now = time.time()
    try:
        last = json.loads(f.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        last = {}
    with contextlib.suppress(OSError):
        f.parent.mkdir(exist_ok=True)
        f.write_text(json.dumps({'t': now, 'terms': terms}, ensure_ascii=False), encoding='utf-8')
    gap = now - last.get('t', 0)
    if 0 <= gap < BATCH_S:
        print(f"TIP: where.py ran {gap:.1f}s ago ({' '.join(last.get('terms', []))}): put every term in ONE call "
              f"(where.py a b c): one start, map loaded once\n")


if __name__ == '__main__':
    main(tip=True)
