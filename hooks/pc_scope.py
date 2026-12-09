"""PreToolUse hook: keep file searches / reads / edits inside the scope of the user's prompt.

Scope of the running turn (latest user prompt of the transcript):
  1. first word of the prompt (colon optional) in config `scope.keywords` → that folder ("" = whole project, no check);
  2. no keyword → the area (config `scope.areas`, e.g. one module `app/*`) of the file open in the IDE
     (`<ide_opened_file>` of this prompt or, when absent, of an earlier one);
  3. neither → no scope, every call allowed.
Each target of the call (Read / Edit / Write file, Grep / Glob path (+ literal folder of its glob / pattern),
paths in a shell command; a shell search (grep -r, rg, find, ls -R, Get-ChildItem -Recurse, Select-String) without a
path = its cwd) is checked:
  - inside the scope, or outside every guarded area (`scope.areas`, `scope.external`) → allowed;
  - an ancestor of the scope (project root, `app/` …) searched → out of scope (it covers other areas);
  - another area → allowed only when the prompt names it (its path, its keyword, its last folder name as a word)
    or, for one file, when that file's path appeared in a tool result of this turn (in-scope code points there).
Out of scope: `scope.mode` "log" → one JSON line in .tmp/scope.log, the call runs; "warn" → also the reason as
additionalContext to the model, the call still runs (rollout step between log and deny); "deny" → also blocked with
the reason. Subagents: a call with its own transcript (<session>/subagents/agent-<id>.jsonl) or with `agent_id`
gets the scope of the main agent's running turn (the user's prompt of <session>.jsonl); the brief written by the main
agent never widens it, a path seen in a tool result of the main turn or of the subagent links that file; log field
`agent` names the subagent.

Config (.claude/promptclever.json `scope`): enabled, mode, keywords {word: folder}, areas [globs], external
{name: {env, default}} (folders outside the project, e.g. a read-only old version), log.
Report of the log (benchmark: out-of-scope calls per day / area / tool / reason):
  python .claude/promptclever/hooks/pc_scope.py --report [--days N] [--last N]
"""
import json
import os
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import pc_config  # noqa: E402
ROOT = pc_config.ROOT
from pc_costbench import is_prompt  # noqa: E402

TAIL_BYTES = 3_000_000
LOG = ROOT / '.tmp' / 'scope.log'
IDE = re.compile(r'<ide_opened_file>.*?the file (.+?) in the IDE', re.S | re.I)
TAG = re.compile(r'<(ide_[a-z_]+|system-reminder)>.*?</\1>', re.S)
SEARCH = re.compile(r'(?:^|[\s|;&(])(?:grep|egrep|rg|find|ls\s+-\w*R|tree|Get-ChildItem\b[^|;]*-Recurse|gci\b[^|;]*-Recurse|'
                    r'dir\s+/s|Select-String)\b', re.I)
TOKEN = re.compile(r'''["']?((?:[A-Za-z]:[\\/]|/[a-zA-Z]/|~/|\$\w+[\\/]|\.{1,2}[\\/]|[\w.-]+[\\/])[^\s"'|;&<>()`]*)''')
CD = re.compile(r'(?:^|[;&|]\s*)(?:cd|Set-Location|pushd)\s+["\']?([^\s"\';&|]+)', re.I)


def norm(p):
    """Absolute normalized path (forward slashes, lower case) or None."""
    s = str(p).strip().strip('"\'')
    if not s:
        return None
    m = re.match(r'^/([a-zA-Z])(/|$)', s)  # Git Bash /d/… → d:/…
    if m:
        s = f'{m.group(1)}:/' + s[3:]
    s = re.sub(r'\$\{?(\w+)\}?', lambda m: os.environ.get(m.group(1), m.group(0)), s)
    s = os.path.expanduser(s)
    try:
        return os.path.normpath(os.path.abspath(s)).replace('\\', '/').lower().rstrip('/')
    except (ValueError, OSError):
        return None


def under(path, base):
    return path == base or path.startswith(base + '/')


def config():
    cfg = pc_config.get('scope') or {}
    root = norm(ROOT)
    keywords = {k.lower(): (norm(ROOT / v) if v else '') for k, v in (cfg.get('keywords') or {}).items()}
    areas = []
    for pattern in cfg.get('areas') or []:
        if any(c in pattern for c in '*?['):
            areas += [norm(p) for p in ROOT.glob(pattern) if p.is_dir()]
        else:
            areas.append(norm(ROOT / pattern))
    external = {}
    for name, spec in (cfg.get('external') or {}).items():
        val = os.environ.get(spec.get('env', '')) or (str((ROOT / spec['default']).resolve()) if spec.get('default') else '')
        if val:
            external[norm(val)] = name
    return cfg, root, keywords, sorted(set(areas), key=len, reverse=True), external


def tail_rows(path):
    import pc_claude  # tools/ on sys.path
    return pc_claude.read_rows(path, tail_bytes=TAIL_BYTES)


def texts(row):
    content = (row.get('message') or {}).get('content')
    if isinstance(content, str):
        return [content]
    out = []
    for c in content or []:
        if not isinstance(c, dict):
            continue
        if c.get('type') == 'text':
            out.append(c.get('text', ''))
        elif c.get('type') == 'tool_result':
            inner = c.get('content')
            out += [inner] if isinstance(inner, str) else [x.get('text', '') for x in inner or [] if isinstance(x, dict)]
    return out


def turn(rows):
    """(prompt text without tags, IDE file or None, tool result text of this turn) of the latest user prompt."""
    idx = [i for i, r in enumerate(rows) if is_prompt(r)]
    if not idx:
        return None, None, ''
    raw = '\n'.join(texts(rows[idx[-1]]))
    ide = None
    for i in reversed(idx):
        m = IDE.search('\n'.join(texts(rows[i])))
        if m:
            ide = m.group(1)
            break
    results = '\n'.join(t for r in rows[idx[-1] + 1:] if r.get('type') == 'user' for t in texts(r))
    return TAG.sub(' ', raw).strip(), ide, results


def scope_of(prompt, ide, root, keywords, areas):
    """(scope folder, label) or (None, None)."""
    m = re.match(r'\s*([A-Za-z]+)\b', prompt)
    word = m.group(1).lower() if m else ''
    if word in keywords:
        return keywords[word], word
    if ide:
        p = norm(ide)
        for a in areas:
            if p and under(p, a) and a != root:
                return a, 'ide'
    return None, None


def targets(name, inp, cwd):
    """[(absolute path, is one file)] the call reads / searches / edits."""
    out = []
    if name in ('Read', 'Edit', 'Write', 'MultiEdit', 'NotebookEdit'):
        p = inp.get('file_path') or inp.get('notebook_path')
        if p:
            out.append((norm(p), True, False))
    elif name in ('Grep', 'Glob'):
        base = inp.get('path') or cwd
        pat = inp.get('glob') if name == 'Grep' else inp.get('pattern')
        lit = re.split(r'[*?\[{]', str(pat or ''))[0]
        lit = lit.rsplit('/', 1)[0] if '/' in lit else ''
        full = norm(os.path.join(base, lit) if lit else base)
        out.append((full, bool(full) and os.path.isfile(full), True))
    elif name in ('Bash', 'PowerShell'):
        cmd = str(inp.get('command') or '')
        for part in re.split(r'&&|\|\||;|\n', cmd):
            m = CD.search(part)
            if m:
                cwd = os.path.join(cwd, m.group(1).strip('"\'')) if not norm(m.group(1)) else norm(m.group(1))
                continue
            found = [norm(os.path.join(cwd, t)) if not re.match(r'^([A-Za-z]:|/|~|\$)', t) else norm(t)
                     for t in TOKEN.findall(part)]
            # regex / sed programs (`s/<[^>]+>/ /g`, `\$json\[`) and /dev/null are no paths (scope log 2026-12-09)
            found = [f for f in found if f and not re.search(r'[\[\]*+?{}^]', f) and not f.endswith('/dev/null')]
            search = bool(SEARCH.search(part))
            if search and not found:  # bare file / folder names relative to cwd, else cwd itself
                found = [norm(os.path.join(cwd, w)) for w in re.findall(r'''[^\s"'|;&<>()]+''', part)
                         if not w.startswith('-') and os.path.exists(os.path.join(cwd, w))] or [norm(cwd)]
            out += [(f, os.path.isfile(f), search) for f in found if f]
    return [t for t in out if t[0]]


def area_of(path, root, areas, external):
    for base, name in external.items():
        if under(path, base):
            return base, name
    for a in areas:
        if under(path, a):
            return a, a[len(root) + 1:]
    return None, None


def named(area_path, area_name, prompt, keywords):
    """The prompt names this area: its path, its keyword, or its last folder name as a word."""
    low = prompt.lower().replace('\\', '/')
    if area_name and area_name.lower() in low:
        if '/' in area_name or re.search(rf'(?<![\w/]){re.escape(area_name.lower())}(?![\w])', low):
            return True
    words = set(re.findall(r'[a-z0-9_]+', low))
    if area_path.rsplit('/', 1)[-1] in words:
        return True
    return any(w in words and d and (under(d, area_path) or under(area_path, d)) for w, d in keywords.items())


def linked(path, root, results):
    """This file's path appeared in a tool result of the turn (relative, absolute, either slash)."""
    low = results.lower().replace('\\', '/')
    rel = path[len(root) + 1:] if under(path, root) else path
    return bool(rel) and rel in low


def subagent_rows(hook):
    """(rows holding the user's prompt, subagent rows or None). A subagent call comes either with its own transcript
    (<session>/subagents/agent-<id>.jsonl, no user prompt in it) or with `agent_id` + the session transcript."""
    import pc_claude  # tools/ on sys.path
    path = hook['transcript_path']
    parent = pc_claude.parent_transcript(path)
    if parent:
        return tail_rows(parent), tail_rows(path)
    rows = tail_rows(path)
    own = pc_claude.subagent_transcript(path, hook.get('agent_id'))
    return rows, (tail_rows(own) if own else [] if hook.get('agent_id') else None)


def check(hook, cfg_tuple=None):
    """→ list of violations [{target, area, why}] for one PreToolUse payload."""
    cfg, root, keywords, areas, external = cfg_tuple or config()
    rows, sub = subagent_rows(hook)
    prompt, ide, results = turn(rows)
    if sub is not None:  # subagent call: scope of the main agent's running turn; results of both count as links
        results += '\n' + '\n'.join(t for r in sub[1:] if r.get('type') == 'user' for t in texts(r))
    if prompt is None:
        return [], None, None, ''
    scope, label = scope_of(prompt, ide, root, keywords, areas)
    if not scope:
        return [], label, None, prompt
    cwd = hook.get('cwd') or str(ROOT)
    bad = []
    for path, is_file, search in targets(hook.get('tool_name', ''), hook.get('tool_input') or {}, cwd):
        if under(path, scope):
            continue
        if under(scope, path):  # ancestor of the scope: a search there covers other areas too
            if search and (path == root or area_of(path, root, areas, external)[0] or any(under(a, path) for a in areas)):
                bad.append({'target': path, 'area': '(ancestor)', 'why': 'search wider than the scope'})
            continue
        base, name = area_of(path, root, areas, external)
        if not base:
            if search and not is_file and any(under(a, path) for a in areas if a != scope and not under(scope, a)):
                bad.append({'target': path, 'area': '(parent)', 'why': 'search covers other areas'})
            continue
        if named(base, name, prompt, keywords):
            continue
        if is_file and linked(path, root, results):
            continue
        bad.append({'target': path, 'area': name, 'why': 'other area, not named in the prompt nor linked by a result'})
    return bad, label, scope, prompt


def main():
    cfg = pc_config.get('scope') or {}
    if not cfg or cfg.get('enabled') is False:
        return
    try:
        hook = json.loads(sys.stdin.buffer.read().decode('utf-8'))
        res = check(hook)
    except (ValueError, KeyError, OSError):
        return
    if not res[0]:
        return
    bad, label, scope, prompt = res
    root = norm(ROOT)
    rel = lambda p: p[len(root) + 1:] if under(p, root) and p != root else p  # noqa: E731
    mode = cfg.get('mode', 'log')
    try:
        LOG.parent.mkdir(exist_ok=True)
        with open(LOG, 'a', encoding='utf-8') as f:
            for b in bad:
                f.write(json.dumps({'ts': time.strftime('%Y-%m-%d %H:%M:%S'), 'sid': hook.get('session_id', '')[:8],
                                    'mode': mode, 'tool': hook.get('tool_name'), 'scope': rel(scope), 'by': label,
                                    'agent': hook.get('agent_id') or ('sub' if '/subagents/' in
                                                                      hook.get('transcript_path', '').replace('\\', '/') else ''),
                                    'target': rel(b['target']), 'area': b['area'], 'why': b['why'],
                                    'input': json.dumps(hook.get('tool_input'), ensure_ascii=False)[:300],
                                    'prompt': prompt[:120]}, ensure_ascii=False) + '\n')
    except OSError:
        pass
    if mode not in ('warn', 'deny'):
        return
    import pc_claude  # tools/ on sys.path
    lines = '; '.join(f"{rel(b['target'])} ({b['why']})" for b in bad)
    reason = (f"Out of scope `{rel(scope)}` (from {'the prompt keyword ' + label if label != 'ide' else 'the IDE file'}): {lines}. "
              "Stay inside the scope; leave it only when the prompt names the other place or a result of this turn "
              "points to that exact file (open only that file). Otherwise ask the user ONE question.")
    import pc_audit
    pc_audit.log('pc_scope', mode, hook, reason, scope=rel(scope))
    if mode == 'warn':  # the call runs; the model sees the note
        print(pc_claude.hook_output('PreToolUse', context='Scope warning (call allowed). ' + reason))
    else:
        print(pc_claude.hook_output('PreToolUse', deny=reason))


def report(argv):
    days = int(argv[argv.index('--days') + 1]) if '--days' in argv else 7
    last = int(argv[argv.index('--last') + 1]) if '--last' in argv else 10
    since = time.strftime('%Y-%m-%d', time.localtime(time.time() - days * 86400))
    try:
        rows = [json.loads(x) for x in LOG.read_text(encoding='utf-8').splitlines() if x.strip()]
    except (OSError, ValueError):
        rows = []
    rows = [r for r in rows if r.get('ts', '') >= since]
    print(f'pc_scope: {len(rows)} out-of-scope target(s) since {since} ({LOG.relative_to(ROOT).as_posix()})')
    for key in ('ts', 'area', 'tool', 'scope', 'why'):
        count = {}
        for r in rows:
            k = r.get(key, '')[:10] if key == 'ts' else r.get(key, '')
            count[k] = count.get(k, 0) + 1
        print(f'  by {"day" if key == "ts" else key}: ' + ', '.join(f'{k} {v}' for k, v in sorted(count.items(), key=lambda x: -x[1])))
    for r in rows[-last:]:
        print(f"  {r['ts']} [{r['mode']}] {r['tool']} scope={r['scope']} ({r['by']}) → {r['target']} | {r['input'][:120]}")


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    if '--report' in sys.argv:
        report(sys.argv)
    else:
        main()
