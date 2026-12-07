"""Regression fixtures from this project's real transcripts, sanitized: tests/fixtures/real_shell.json.

Collects the shell / Grep calls of the newest sessions that pc_shell.py judges without project data (heredoc,
PowerShell here-string, declaration grep), sanitizes them, and keeps a case only when the current hook gives the
sanitized call the same decision as the original one (the sanitizing did not change its meaning). Expected result =
that decision, so a later hook change that flips one shows up in `tests/run.py`.

Sanitizing (nothing of the project's code or data leaves the machine):
  heredoc      every line → `x`, except heredoc operators (`cmd <<'PY'`) and bare words (possible terminators)
  here-string  every line → only its interpreter / `-` / `|` / `@'` `'@` tokens
  grep         paths → p1.php / d1/ (extension and trailing slash kept), identifiers → n1, n2 … (command names, flags,
               declaration keywords kept), hex runs → `hex`, the project root removed
Before / after numbers: the decision recorded in the transcript (denied then or not) vs the current hook on the
original call = how the hook's behaviour changed over time (new blocks, blocks dropped).

  python tests/harvest.py                 # dry run: counts per kind / decision, history agreement, 5 samples
  python tests/harvest.py --sessions 120  # newest N sessions (default 80)
  python tests/harvest.py --write         # write tests/fixtures/real_shell.json (review it before a commit)
  --per N                                 # cases kept per (kind, decision) (default 15)
"""
import json
import re
import subprocess
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding='utf-8', errors='replace')
HERE = Path(__file__).resolve().parent
CORE = HERE.parent
sys.path.insert(0, str(CORE / 'tools'))
sys.path.insert(0, str(HERE))
import pc_claude  # noqa: E402
import pc_config  # noqa: E402
from run import Project  # noqa: E402

OUT = HERE / 'fixtures' / 'real_shell.json'
HEREDOC = re.compile(r"(?<![<\w'\"])<<(-?)\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\2")
DECL = re.compile(r"(?<![\w$>.:\-])(?:function|def|class|interface|trait|namespace|public|private|protected)(?=[\s\\(\[.|)$*+?]|$)")
SEARCH = re.compile(r'(?:^|[\s|;&(])(?:grep|egrep|rg|findstr|Select-String|sls)\b', re.I)
KEEP = {w.lower() for w in '''grep egrep rg git findstr select-string sls head tail cut sort uniq wc cat sed awk xargs ls
    find echo python py php node exe null dev cd du log diff show status cmd pc ok function def class interface trait namespace public private protected
    static abstract final include exclude type glob pattern path literalpath recurse context files with matches count
    only matching line number ignore case invert word regexp fixed strings extended perl output mode content'''.split()}
DRIVER = r'''
import contextlib, io, json, sys
sys.path.insert(0, sys.argv[1])
import pc_shell
out = []
for p in json.load(open(sys.argv[2], encoding='utf-8')):
    sys.stdin = io.TextIOWrapper(io.BytesIO(json.dumps(p).encode('utf-8')), encoding='utf-8')
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        try:
            pc_shell.main()
        except Exception as e:
            print('ERR ' + type(e).__name__)
    text = buf.getvalue().strip()
    out.append('deny' if '"deny"' in text else 'error' if text.startswith('ERR') else 'allow')
json.dump(out, open(sys.argv[3], 'w', encoding='utf-8'))
'''


def kind_of(name, inp):
    cmd = str(inp.get('command', ''))
    if name == 'Bash' and '<<' in cmd:
        return 'heredoc'
    if name == 'PowerShell' and re.search(r"@['\"]\s*$", cmd, re.M):
        return 'herestring'
    if name == 'Grep' and DECL.search(str(inp.get('pattern', ''))):
        return 'decl'
    if name in ('Bash', 'PowerShell') and SEARCH.search(cmd) and DECL.search(cmd):
        return 'decl'
    return None


def harvest(n_sessions):
    """[(kind, tool, input, denied_then)] of the newest sessions."""
    out = []
    for path in pc_claude.transcripts(pc_claude.projects_dir(pc_config.ROOT), limit=n_sessions):
        uses = {}
        for row in pc_claude.read_rows(path, types=('assistant', 'user')):
            content = (row.get('message') or {}).get('content')
            for b in content if isinstance(content, list) else []:
                if not isinstance(b, dict):
                    continue
                if b.get('type') == 'tool_use':
                    k = kind_of(b.get('name'), b.get('input') or {})
                    if k:
                        uses[b.get('id')] = (k, b.get('name'), b.get('input') or {})
                elif b.get('type') == 'tool_result' and b.get('tool_use_id') in uses:
                    t = b.get('content')
                    t = t if isinstance(t, str) else ' '.join(x.get('text', '') for x in t or [] if isinstance(x, dict))
                    k, name, inp = uses.pop(b['tool_use_id'])
                    out.append((k, name, inp, 'PreToolUse:' in t[:200] and 'hook' in t[:200]))
    return out


class Mapper:
    """Stable replacement names within one call: same path / identifier → same placeholder."""

    def __init__(self):
        self.names, self.paths = {}, {}

    def path(self, m):
        p = m.group(0)
        if p.lower().lstrip('/') in ('dev/null', 'nul'):
            return p
        if p not in self.paths:
            ext = re.search(r'\.(\w{1,5})$', p.rstrip('/\\'))
            n = len(self.paths) + 1
            self.paths[p] = (f'p{n}.{ext.group(1)}' if ext else f'd{n}') + ('/' if p.endswith(('/', '\\')) else '')
        return self.paths[p]

    def ident(self, m):
        w = m.group(0)
        flag = re.search(r'(?:^|[\s\'"=])--?$', m.string[:m.start()])  # a token starting with - / -- (option name)
        if w.lower() in KEEP or (flag and w.isascii()) or (len(w) == 1 and w.isascii()):  # + one-letter regex parts
            return w
        self.names.setdefault(w, f'n{len(self.names) + 1}')
        return self.names[w]


PATH = re.compile(r"(?<![\w@'\"$])(?:[A-Za-z]:)?(?:[\w.*{}~-]+[/\\])+[\w.*{}-]*|(?<![\w-])[\w-]+\.(?:php|py|js|ts|html|twig|md|json|sql|txt|css|ini)\b")
IDENT = re.compile(r'(?<![\w$])[A-Za-z_]\w{2,}')


def scrub(text, mapper, root):
    for r in {root.as_posix(), str(root), root.as_posix().replace('/', '\\\\')}:
        text = text.replace(r + '/', '').replace(r + '\\', '').replace(r, '.')
    text = re.sub(r'\b[0-9a-fA-F]{16,}\b', 'hex', text)
    text = re.sub(r'\b\d{5,}\b', '0', text)  # ids, phone numbers, timestamps
    text = PATH.sub(mapper.path, text)
    # every word (any script, Vietnamese too) outside the placeholders just written
    return re.sub(r'(?<!\w)(?!(?:p|d|n)\d+\b)[^\W\d]\w*', mapper.ident, text)


def sanitize(kind, name, inp, root):
    m = Mapper()
    if kind == 'heredoc':
        lines = []
        for line in str(inp.get('command', '')).split('\n'):
            ops = [h.group(0) for h in HEREDOC.finditer(line)]
            lines.append('cmd ' + ' '.join(ops) if ops else line if re.fullmatch(r'\t*[A-Za-z_]\w*\s*', line) else 'x')
        return {'command': '\n'.join(lines)}
    if kind == 'herestring':
        tok = re.compile(r"@['\"]|['\"]@|\||(?<!\S)-(?!\S)|\b(?:python|py|php|node)(?:\.exe)?\b", re.I)
        lines = [' '.join(tok.findall(line)) or 'x' for line in str(inp.get('command', '')).split('\n')]
        return {'command': '\n'.join(lines)}
    if name == 'Grep':
        out = {k: v for k, v in inp.items() if k in ('glob', 'type', 'output_mode', '-n', '-i', 'multiline')}
        out['pattern'] = scrub(str(inp.get('pattern', '')), m, root)
        if inp.get('path'):
            out['path'] = scrub(str(inp['path']), m, root)
        return out
    return {'command': scrub(str(inp.get('command', '')), m, root)}


def decide(proj, payloads):
    src, res, drv = proj.tmp / 'in.json', proj.tmp / 'out.json', proj.tmp / 'driver.py'
    src.write_text(json.dumps(payloads), encoding='utf-8')
    drv.write_text(DRIVER, encoding='utf-8')
    subprocess.run([sys.executable, '-S', str(drv), str(proj.core / 'hooks'), str(src), str(res)],
                   cwd=str(proj.root), env=proj.env(), check=True, timeout=600)
    return json.loads(res.read_text(encoding='utf-8'))


def main(argv):
    n = int(argv[argv.index('--sessions') + 1]) if '--sessions' in argv else 80
    per = int(argv[argv.index('--per') + 1]) if '--per' in argv else 15
    calls = harvest(n)
    proj = Project()
    try:
        root = pc_config.ROOT.resolve()
        orig = [{'tool_name': name, 'tool_input': inp, 'cwd': str(proj.root)} for _, name, inp, _ in calls]
        clean = [{'tool_name': name, 'tool_input': sanitize(k, name, inp, root), 'cwd': str(proj.root)}
                 for k, name, inp, _ in calls]
        now_o, now_s = decide(proj, orig), decide(proj, clean)
    finally:
        proj.close()
    hist = {'same': 0, 'newly denied': 0, 'no longer denied': 0}
    buckets, seen, dropped = {}, set(), 0
    for (k, name, _, then), o, s, c in zip(calls, now_o, now_s, clean):
        hist['same' if (o == 'deny') == then else 'newly denied' if o == 'deny' else 'no longer denied'] += 1
        if o != s or o == 'error':
            dropped += 1
            continue
        key = json.dumps(c['tool_input'], sort_keys=True)
        if key in seen:
            continue
        seen.add(key)
        buckets.setdefault((k, o), []).append(c)
    cases = []
    for (k, o), items in sorted(buckets.items()):
        for i, c in enumerate(items[:per], 1):
            cases.append({'name': f'real {k} {o} #{i}', 'hook': 'hooks/pc_shell.py', 'budget': 'normal',
                          **({'config': {'shell': {'deny_decl': {'mode': 'deny'}}}} if o == 'deny' else {}),
                          'payload': {'tool_name': c['tool_name'], 'tool_input': c['tool_input'], 'cwd': '{ROOT}'},
                          'expect': {'decision': 'deny'} if o == 'deny' else {'silent': True}})
    print(f'{len(calls)} call(s) of {n} session(s): ' + ', '.join(f'{k}/{o} {len(v)}' for (k, o), v in sorted(buckets.items())))
    print(f'history (decision then vs current hook): ' + ', '.join(f'{k} {v}' for k, v in hist.items()))
    print(f'dropped (sanitizing changed the decision, or hook error): {dropped} · kept {len(cases)} case(s)')
    for c in cases[:5]:
        print('  sample:', json.dumps(c['payload']['tool_input'], ensure_ascii=False)[:160])
    if '--write' in argv:
        OUT.write_text('[\n' + ',\n'.join(json.dumps(c, ensure_ascii=False) for c in cases) + '\n]\n', encoding='utf-8')
        print(f'written {OUT}')
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
