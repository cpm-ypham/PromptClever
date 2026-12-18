"""PostToolUse hook (Bash | PowerShell): warn — never block — when a shell command edited a repo file with an inline
script instead of the Edit tool: `sed -i` / `perl -pi`, `python -c` / `python - <<` that writes a file
(`open(…,'w')`, `.write(`, `write_text`; files = its argv + `open(` / `Path(` / `name =` literals of the script only), `php -r … file_put_contents`, PowerShell `Set-Content` / `Out-File`.

Why: a week of transcripts (2026-11-23 → 30) had 123 python replace-edits (32 sessions) and 212 `sed -i` (69 sessions):
no diff shown, `\\` / `$` escaping retries, edits split over many calls (memory call-economy).
Silent when every file path in the command is scratch (.tmp/, scratchpad, Temp, media/) or no file path is named,
and for a script file run from .tmp/ (bulk change with dry run + --write is the allowed way).
Output: additionalContext (one line) back to Claude.
Replay (re-measure): python .claude/promptclever/hooks/pc_edithint.py --replay [--days 7] → shell calls, warned, sessions.
"""
import glob
import json
import os
import re
import sys
import time
from pathlib import Path

# (regex, scope): 'stmt' = the files are in the same statement (up to an unquoted ; && || | or newline),
# 'line' = the whole line (PowerShell `(Get-Content f) -replace … | Set-Content f`), 'rest' = the inline script that follows
WRITERS = [
    (re.compile(r"\bsed\b[^\n|;&]*\s-i\b|\bperl\b[^\n|;&]*\s-\w*i\b"), 'stmt'),
    (re.compile(r"\bpython[\w.]*\b[^\n|;&]*\s(-c\s|-\s*<<|-\s+\"?\$)[\s\S]*?(open\([^)]*['\"][wa]b?['\"]|\.write\(|write_text\(|write_bytes\()"), 'rest'),
    (re.compile(r"\bphp[\w.]*\b[^\n|;&]*\s-r\s[\s\S]*?file_put_contents"), 'stmt'),
    (re.compile(r"\b(Set-Content|Add-Content|Out-File)\b", re.I), 'line'),
]
PATH = re.compile(r"[\w.~/\\:${}*-]*[\w*}]\.(?:php|html|twig|js|mjs|css|scss|py|md|json|sql|txt|ini|yml|yaml|xml)\b")
SCRATCH = re.compile(r"\.tmp[/\\]|\.tmp$|scratchpad|[/\\]Temp[/\\]|\$TEMP|\$S\b|\$\{?S\}?/|^media[/\\]|[/\\]media[/\\]|/tmp/", re.I)
CD = re.compile(r"(?:^|[;&|\n]\s*)cd\s+(\"[^\"]*\"|'[^']*'|\S+)")
HEREDOC = re.compile(r"<<-?\s*(['\"]?)(\w+)\1")
TRIPLE = re.compile(r'"""[\s\S]*?"""|\'\'\'[\s\S]*?\'\'\'')  # replace() payloads: paths only mentioned
# python write targets: open('f' / Path('f') / name = 'f' (later opened by name); other literal paths are only read or quoted
PY_TARGET = re.compile(r"(?:\b(?:open|Path)\(\s*|\b\w+\s*=\s*)[rbf]?['\"]([^'\"\n]+)['\"]")


def python_paths(region):
    """Paths a `python -c` / `python - <<` script may write: argv paths before the script, then the literal file names
    of its open( / Path( / assignments — only inside the script (heredoc body or -c argument), never the rest of the command."""
    m = HEREDOC.search(region)
    head = statement(region if not m else region[:m.start()])
    if m:
        end = re.search(r"^\s*" + m.group(2) + r"\s*$", region[m.end():], re.M)
        body = region[m.end():m.end() + end.start() if end else len(region)]
    else:
        body = statement(region)
    head = re.sub(r"\s-c\s[\s\S]*", '', head)  # argv only, the -c script is the body
    body = TRIPLE.sub('', body)
    return PATH.findall(head) + [p for t in PY_TARGET.findall(body) for p in PATH.findall(t)]


def statement(s):
    """s up to the first unquoted ; & | or newline."""
    quote = ''
    for i, ch in enumerate(s):
        if quote:
            quote = '' if ch == quote else quote
        elif ch in '\'"':
            quote = ch
        elif ch in ';&|\n':
            return s[:i]
    return s


def hit(cmd):
    """Source files (as written in the command) an inline script edits; [] = nothing to warn about."""
    paths = []
    for rx, scope in WRITERS:
        for m in rx.finditer(cmd):
            if scope == 'stmt':
                region = statement(cmd[m.start():])
            elif scope == 'line':
                a = cmd.rfind('\n', 0, m.start()) + 1
                b = cmd.find('\n', m.end())
                region = cmd[a:b if b >= 0 else len(cmd)]
            else:
                region = cmd[m.start():]
            cds = CD.findall(cmd[:m.start()])
            in_scratch = bool(cds) and bool(SCRATCH.search(cds[-1]))  # relative paths under a scratch cwd
            for p in (python_paths(region) if scope == 'rest' else PATH.findall(region)):
                relative = not re.match(r'^([A-Za-z]:|/|~|\$)', p)
                if SCRATCH.search(p) or p.startswith('-') or '\\/' in p or (in_scratch and relative):
                    continue
                paths.append(p)
    return list(dict.fromkeys(paths))


def replay(days):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
    import pc_claude
    root = str(pc_claude.projects_dir(next((p.parent for p in Path(__file__).resolve().parents if p.name == '.claude'), Path.cwd())))
    cut, total, warned, sess = time.time() - days * 86400, 0, 0, set()
    for f in glob.glob(root + '/**/*.jsonl', recursive=True):
        if os.path.getmtime(f) < cut:
            continue
        for line in open(f, encoding='utf-8', errors='replace'):
            if '"tool_use"' not in line:
                continue
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if d.get('type') != 'assistant':  # tool_use echoed in progress / other lines → counted once
                continue
            for c in (d.get('message') or {}).get('content') or []:
                if isinstance(c, dict) and c.get('type') == 'tool_use' and c.get('name') in ('Bash', 'PowerShell'):
                    total += 1
                    if hit(str(c['input'].get('command', ''))):
                        warned += 1
                        sess.add(d.get('sessionId'))
    print(f'last {days} days: {total} shell calls, {warned} inline-script edits of source files '
          f'({warned * 100 / max(total, 1):.1f}%) in {len(sess)} sessions')


def main():
    if '--replay' in sys.argv:
        return replay(int(sys.argv[sys.argv.index('--days') + 1]) if '--days' in sys.argv else 7)
    try:
        hook = json.loads(sys.stdin.buffer.read().decode('utf-8'))  # Windows pipe default = cp1252
    except ValueError:
        return
    if hook.get('tool_name') not in ('Bash', 'PowerShell'):
        return
    paths = hit(str((hook.get('tool_input') or {}).get('command', '')))
    if not paths:
        return
    shown = ', '.join(paths[:3]) + (f' (+{len(paths) - 3})' if len(paths) > 3 else '')
    msg = (f"script-edit-hint: {shown} edited by an inline shell script. Next time use Edit (literal text, `\\` / `$` safe, "
           "diff visible; all Edits of the change in ONE message). Same change over many files → script in .tmp/ with dry run + --write.")
    print(json.dumps({'hookSpecificOutput': {'hookEventName': 'PostToolUse', 'additionalContext': msg}}))


if __name__ == '__main__':
    main()
