"""PostToolUse hook (Grep | Bash | PowerShell): a search for ONE code name → add what the project map knows about it.

pc_grepbench.py (2026-11-30): 4–8 searches per code turn, `where.py` almost never used (0.00 / code turn) although it
answers most of them in one call (definition, callers, readers / writers, views, permission, line ranges).
When the Grep pattern (or the pattern of a shell grep / rg / Select-String) is one identifier (function, class, config /
language key, table, `table.column`) or one route (`setting/tool/log`), this hook runs
`where.py <term>` and adds its first MAX_LINES lines to Claude's context, so follow-up greps for callers are not needed.
Nothing is denied and the grep result is untouched (where.py does not index free text; accuracy stays with the grep).
Off unless config `where.hint: true` (opt-in: it added ~0.7 s per grep, P95 1.5 s, before 2026-12-07; where.py now runs in
this process and its freshness check reads a stamp: ~0.35-0.45 s per hook run on the bench, MEASUREMENTS.md). Silent when: where.py finds nothing named so, the search is in vendor / .tmp / config `where.hint_skip` (regex of
paths, e.g. a read-only sibling repo), the command already runs where.py,
or this term was hinted before in the session (state: .tmp/where-hint.json). Never fails the tool call.
Replay over past transcripts: `python .claude/hooks/promptclever-where-hint.py --replay [--last N]` (hit rate, ms per lookup).
"""
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

if {s.strip() for s in os.environ.get('PC_SKIP', '').split(',')} & {'all', 'where-hint', 'promptclever-where-hint'}:
    sys.exit(0)  # arm of tools/pc_abbench.py
ROOT = Path(__file__).resolve().parents[2]
WHERE =ROOT / '.claude/promptclever/skills/where/scripts/where.py'
sys.path.insert(0, str(ROOT / '.claude/promptclever/tools'))
try:
    import pc_config
except ImportError:  # core missing (its own repo): no hint, never an error on the tool call
    sys.exit(0)
if pc_config.get('where.hint') is not True and '--replay' not in sys.argv:  # opt-in: ~0.4 s per grep (MEASUREMENTS.md)
    sys.exit(0)
_extra = pc_config.get('where.hint_skip')  # project paths never hinted (regex), e.g. a read-only v1 repo
EXTRA_SKIP = re.compile(_extra, re.I) if _extra else None
STATE = ROOT / '.tmp' / 'where-hint.json'
MAX_LINES = 12  # per hint, split over its terms
MAX_TERMS = 3
TEXT_MAX_FILES = 25  # text-fallback answer without a definition and in more files = generic word → no hint
SHELL_GREP = re.compile(r"\b(?:grep|egrep|rg|Select-String|sls)\b((?:\s+-{1,2}[\w-]+(?:[=\s]\d+)?)*)\s+(?:-e\s+)?(['\"])(.+?)\2", re.I)
# .claude is searched too: where.py knows its py functions / md headings (codebase-claude.json → INFRA section)
SKIP_PATH = re.compile(r"\.claude/codebase|vendor|node_modules|\.tmp|\.md\b|TODO" + (f'|{_extra}' if _extra else ''), re.I)
# code name: identifier / table.column / CSS class or id / data-attr / hyphen name (where.py text fallback covers what no index has)
IDENT = re.compile(r"[.#]?[A-Za-z_][A-Za-z0-9_-]{3,}(?:\.[a-z_][a-z0-9_]*)?")
ROUTE = re.compile(r"[a-z_][a-z0-9_]*(?:/[a-z0-9_]+){1,3}")
NOISE = {'function', 'class', 'return', 'public', 'private', 'protected', 'static', 'this', 'self', 'array', 'string',
         'true', 'false', 'null', 'echo', 'include', 'require', 'foreach', 'select', 'where', 'from', 'insert', 'update',
         'delete', 'TODO', 'FIXME', 'error', 'Error', 'language', 'config', 'model', 'load', 'data', 'json', 'request'}


def terms_of(pattern):
    """Code names of a search pattern: the whole pattern, or each part of an alternation `a|b` / `a\\|b` when every part is one."""
    one = term_of(pattern)
    if one:
        return [one]
    parts = re.split(r'\\?\|', pattern)
    if len(parts) < 2:
        return []
    names = [term_of(x) for x in parts]
    return list(dict.fromkeys(names))[:MAX_TERMS] if all(names) else []


def term_of(pattern):
    """The one code name a search pattern looks for, else None."""
    p = pattern.strip().strip('\'"`')
    p = re.sub(r'^(?:\\b|\^)+|(?:\\b|\$)+$', '', p)
    p = re.sub(r'^(?:function\s+|(?:\\?\$this)?-\\?>|::|\\\$)', '', p)
    p = re.sub(r'(?:\\?\()+$|\s*\\?\(\s*\.\*$', '', p)
    p = p.replace('\\.', '.').replace('\\/', '/')
    if p in NOISE:
        return None
    if IDENT.fullmatch(p) or ROUTE.fullmatch(p):
        return p
    return None


# grep for the structure of one file (where are its functions / classes) or grep -n … then sed -n: where.py answers in one call.
# tool_stats (2026-11-30, 7 days): 903 grep → sed -n pairs (245 of them in two calls), 1347 `sed -n 'a,bp'` reads.
STRUCT_PAT = re.compile(r"(?:function|class|def|const|block|macro)\s*(?:\\?\||['\"]|$)|\\\|\s*(?:function|class|def)\b", re.I)
FILE_ARG = re.compile(r"(?:^|\s)['\"]?((?:\.?[\w$.-]+/)*[\w.-]+\.(?:php|py|js|html|twig|css|md))['\"]?(?=\s|$|\||;|&)")
SED_RANGE = re.compile(r"\bsed\s+-n\s+['\"]?\d+,\d+p")


def struct_file(name, inp):
    """The file of a structure search (grep of 'function |class |def' or grep -n + sed -n range), else None."""
    if name == 'Grep':
        path = str(inp.get('path', ''))
        if STRUCT_PAT.search(str(inp.get('pattern', ''))) and re.search(r'\.\w+$', path):
            return path
        return None
    cmd = str(inp.get('command', ''))
    if 'where.py' in cmd or '.tmp/' in cmd or (EXTRA_SKIP and EXTRA_SKIP.search(cmd)):
        return None
    m = SHELL_GREP.search(cmd)
    pair = m and re.search(r'\bgrep\b[^|;&]*-\w*n', cmd) and SED_RANGE.search(cmd)
    if not (m and STRUCT_PAT.search(m.group(3) + ' ')) and not pair:
        return None
    files = [f for f in FILE_ARG.findall(cmd[m.end() if m else 0:]) if not f.startswith('-')]
    return files[0] if len(set(files)) == 1 else None


def struct_hint(path):
    return (f"Structure of `{path}` in one call: `python .claude/promptclever/skills/where/scripts/where.py --outline {path} [text]` "
            f"(functions / blocks with line ranges) or `--show {path} <name> [name …]` (the numbered code of a function / "
            "method / class / block / selector / heading) — instead of grep -n + sed -n.")


def search_terms(name, inp):
    if name == 'Grep':
        if SKIP_PATH.search(str(inp.get('path', ''))):
            return []
        return terms_of(str(inp.get('pattern', '')))
    cmd = str(inp.get('command', ''))
    if 'where.py' in cmd or SKIP_PATH.search(cmd):
        return []
    m = SHELL_GREP.search(cmd)
    return terms_of(m.group(3)) if m else []


_WHERE = []  # where.py imported once per process (hook: one search; --replay: many)


def run_where(term):
    """where.py <term> in this process: no second interpreter + imports (~0.1 s per grep on Windows).
    Its stdout is captured; any failure (import, plugin, SystemExit) falls back to the subprocess with a timeout."""
    import contextlib
    import io
    old_argv, old_cwd = sys.argv, os.getcwd()
    try:
        buf = io.TextIOWrapper(io.BytesIO(), encoding='utf-8', errors='replace')  # where_core reconfigures stdout
        sys.argv = [str(WHERE), term]
        os.chdir(ROOT)
        with contextlib.redirect_stdout(buf):  # import inside: a plugin printing at import stays out of the hook JSON
            if not _WHERE:
                sys.path.insert(0, str(WHERE.parent))
                import where as w  # .claude/promptclever/skills/where/scripts/where.py
                _WHERE.append(w)
            _WHERE[0].main()
        buf.flush()
        return buf.buffer.getvalue().decode('utf-8', 'replace')
    except BaseException:  # noqa: BLE001  SystemExit included: never let where.py end the hook
        env = dict(os.environ, PYTHONIOENCODING='utf-8')
        return subprocess.run([sys.executable, str(WHERE), term], capture_output=True, text=True, encoding='utf-8',
                              errors='replace', timeout=15, env=env, cwd=str(ROOT)).stdout
    finally:
        sys.argv = old_argv
        os.chdir(old_cwd)


def lookup(term, max_lines=MAX_LINES):
    out = run_where(term)
    lines = [ln[:300] for ln in out.splitlines() if ln.strip() and not ln.startswith('(index rebuilt')]
    if not lines or lines[0].startswith('nothing named'):
        return None
    m = re.match(r'TEXT .*?(\d+) definition\(s\), \d+ use\(s\) in (\d+) file', lines[0])
    if m and not int(m.group(1)) and int(m.group(2)) > TEXT_MAX_FILES:
        return None  # generic word: no definition, used everywhere → the grep result already says it all
    more = len(lines) - max_lines
    body = '\n'.join(lines[:max_lines])
    if more > 0:
        body += f"\n… (+{more} lines: `where.py {term}`)"
    return body


def main():
    try:
        hook = json.loads(sys.stdin.buffer.read().decode('utf-8'))  # Windows pipe default = cp1252
        try:
            state = json.loads(STATE.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            state = {}
        sid = hook.get('session_id', '')
        tool, inp = hook.get('tool_name', ''), hook.get('tool_input') or {}
        sf = struct_file(tool, inp)
        if sf and not state.get(f'{sid}:struct'):  # once per session: the habit, not the file, is the point
            state[f'{sid}:struct'] = 1
            STATE.parent.mkdir(exist_ok=True)
            STATE.write_text(json.dumps(dict(list(state.items())[-300:])), encoding='utf-8')
            print(json.dumps({'hookSpecificOutput': {'hookEventName': 'PostToolUse', 'additionalContext': struct_hint(sf)}}))
            return
        terms = [t for t in search_terms(tool, inp) if not state.get(f"{sid}:{t}")]
        if not terms:
            return
        bodies = []
        for t in terms:
            body = lookup(t, max(4, MAX_LINES // len(terms)))
            state[f"{sid}:{t}"] = 1
            if body:
                bodies.append(body)
        STATE.parent.mkdir(exist_ok=True)
        STATE.write_text(json.dumps(dict(list(state.items())[-300:])), encoding='utf-8')
        if bodies:
            note = (f"Project map for {', '.join(f'`{t}`' for t in terms)} (`python .claude/promptclever/skills/where/scripts/where.py <term>`; "
                    "next time run it before grepping a code name):\n" + '\n'.join(bodies))
            print(json.dumps({'hookSpecificOutput': {'hookEventName': 'PostToolUse', 'additionalContext': note}}))
    except Exception:  # noqa: BLE001  a hint must never break the tool call
        return


def replay(last):
    """Past searches: how many name a code term, how many of those where.py knows, ms per lookup."""
    proj = pc_config.projects_dir()  # same transcripts as pc_grepbench.py
    files = sorted(proj.glob('*.jsonl'), key=lambda f: f.stat().st_mtime)[-last:]
    searches, code, terms = 0, 0, {}
    for f in files:
        for line in f.open(encoding='utf-8', errors='replace'):
            if '"tool_use"' not in line:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            for c in (row.get('message') or {}).get('content') or []:
                if not (isinstance(c, dict) and c.get('type') == 'tool_use' and c.get('name') in ('Grep', 'Bash', 'PowerShell')):
                    continue
                inp = c.get('input') or {}
                if c['name'] != 'Grep' and not SHELL_GREP.search(str(inp.get('command', ''))):
                    continue
                searches += 1
                target = str(inp.get('path', '')) + str(inp.get('glob', '')) if c['name'] == 'Grep' else str(inp.get('command', ''))
                code += not SKIP_PATH.search(target)
                ts = tuple(search_terms(c['name'], inp))
                if ts:
                    terms[ts] = terms.get(ts, 0) + 1
    hits, mapped, ms, known = 0, 0, [], {}
    for ts in terms:
        for t in ts:
            if t not in known:
                t0 = time.perf_counter()
                body = lookup(t)
                known[t] = 'map' if body and not body.startswith('TEXT') else ('text' if body else '')
                ms.append((time.perf_counter() - t0) * 1000)
        if any(known[t] for t in ts):
            hits += terms[ts]
            mapped += terms[ts] if any(known[t] == 'map' for t in ts) else 0
    named = sum(terms.values())
    print(f"{len(files)} sessions | searches {searches} | on one code name {named} ({named * 100 // max(searches, 1)}%) "
          f"| where.py knows {hits} ({hits * 100 // max(searches, 1)}% of searches) | code searches (not .claude / .tmp / md / v1) {code}, "
          f"where.py knows {hits * 100 // max(code, 1)}% of them (index {mapped * 100 // max(code, 1)}%, text scan "
          f"{(hits - mapped) * 100 // max(code, 1)}%) | distinct terms {len(terms)} "
          f"| lookup ms median {sorted(ms)[len(ms) // 2] if ms else 0:.0f}, max {max(ms) if ms else 0:.0f}")


if __name__ == '__main__':
    if '--replay' in sys.argv:
        i = sys.argv.index('--last') + 1 if '--last' in sys.argv else 0
        replay(int(sys.argv[i]) if i else 40)
    else:
        main()
