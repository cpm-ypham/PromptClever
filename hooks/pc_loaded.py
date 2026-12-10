"""PromptClever hook (wired by tools/pc_setup.py HOOKS). Show the user which CLAUDE.md / rule files Claude Code loads (the CLI prints "Loaded …", the VS Code extension does not).
Claude Code discards the JSON output of InstructionsLoaded, so two modes:
  (no arg)  InstructionsLoaded: append the event to .tmp/instructions-loaded.jsonl (log) + .tmp/instructions-loaded.pending.jsonl
  --show    PostToolUse / UserPromptSubmit: pending lines of this session → one systemMessage
            "Loaded .claude/rules/code.md ← app/x.php" per file, then removed from the queue (other sessions' lines kept)."""
import json
import os
import sys

try:
    data = json.loads(sys.stdin.buffer.read().decode('utf-8') or '{}')
except ValueError:
    sys.exit(0)
root = os.environ.get('CLAUDE_PROJECT_DIR') or data.get('cwd') or os.getcwd()
tmp = os.path.join(root, '.tmp')
pending = os.path.join(tmp, 'instructions-loaded.pending.jsonl')


def rel(path):
    if not path:
        return ''
    try:
        r = os.path.relpath(path, root)
    except ValueError:  # other drive
        return path.replace('\\', '/')
    return (path if r.startswith('..') else r).replace('\\', '/')


def line(d):
    msg = 'Loaded ' + rel(d.get('file_path'))
    trigger = rel(d.get('trigger_file_path') or d.get('parent_file_path'))
    reason = d.get('load_reason') or ''
    if trigger:
        return msg + ' ← ' + trigger
    if reason and reason != 'session_start':
        return msg + ' (' + reason + ')'
    return msg


if '--show' not in sys.argv:
    try:
        os.makedirs(tmp, exist_ok=True)
        row = json.dumps(data, ensure_ascii=False) + '\n'
        for name in ('instructions-loaded.jsonl', 'instructions-loaded.pending.jsonl'):
            with open(os.path.join(tmp, name), 'a', encoding='utf-8') as f:
                f.write(row)
    except OSError:
        pass
    sys.exit(0)

if not os.path.isfile(pending):
    sys.exit(0)
sid = data.get('session_id')
mine, keep = [], []
try:
    with open(pending, encoding='utf-8') as f:
        for raw in f:
            try:
                d = json.loads(raw)
            except ValueError:
                continue
            (mine if d.get('session_id') == sid else keep).append(raw)
    if not mine:
        sys.exit(0)
    if keep:
        with open(pending, 'w', encoding='utf-8') as f:
            f.writelines(keep)
    else:
        os.remove(pending)
except OSError:
    sys.exit(0)
seen, out = set(), []
for raw in mine:
    text = line(json.loads(raw))
    if text not in seen:
        seen.add(text)
        out.append(text)
sys.stdout.buffer.write(json.dumps({'systemMessage': '\n'.join(out)}, ensure_ascii=False).encode('utf-8'))
