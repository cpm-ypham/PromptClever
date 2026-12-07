"""Regression test of the PostToolUse hooks of .claude/settings.json, run the way Claude Code runs them
(every matching hook = its own process, in parallel) on sample payloads of every tool kind; first the fixed
prompt-log cases of pc_reminder.py (UserPromptSubmit).

Per case and hook: exit code, stdout, stderr, ms. Fails on a crash (exit not 0 / 2, or a Traceback),
on stdout starting with "{" that is not valid JSON, and — when a baseline exists — on output that changed.
  --save            store this run as baseline (.tmp/hook_test.json): run it BEFORE editing a hook
  (default)         compare with the baseline: changed outputs + median ms old → new per hook
  --runs N          timing runs per case (default 3, median shown)
  --list            only print the hooks of .claude/settings.json (event, matcher, script + args, timeout) and exit
Side effects kept out: CLAUDE_HOOK_TEST=1 (pc_router writes no metrics), throwaway session ids,
hook state files in .tmp/ backed up and restored before every run, payloads only name real files (nothing written).

Usage: python .claude/promptclever/tools/pc_hooktest.py [--save] [--runs N] [--transcript <jsonl>]   (exit 1 on any failure)
"""
import json
import os
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.stdout.reconfigure(encoding='utf-8', errors='replace')  # Vietnamese test prompts on a cp1252 console

import pc_config  # same folder

ROOT = next((p.parent for p in Path(__file__).resolve().parents if p.name == '.claude'), Path.cwd())
DEFAULT_CASES = [{'name': 'Read README', 'tool': 'Read', 'file': 'README*'},
                 {'name': 'Grep one name', 'tool': 'Grep', 'input': {'pattern': 'import', 'path': '.'}},
                 {'name': 'Bash grep', 'tool': 'Bash', 'input': {'command': 'grep -rn "TODO" . | head'}}]
BASELINE = ROOT / '.tmp' / 'hook_test.json'
FROZEN = ROOT / '.tmp' / 'hook_test.transcript.jsonl'
STATE_FILES = ['.tmp/call-budget.json', '.tmp/codebase-hint.json', '.tmp/where-hint.json']
# pc_reminder.py prompt log (pc_router.log_prompt): (prompt, last prompt saved or None = nothing saved, skills counted as used)
CMD = '<command-message>learn</command-message>\n<command-name>/learn</command-name>\n<command-args>x</command-args>'
PROMPT_CASES = [
    ('<ide_opened_file>a/b.php</ide_opened_file> sửa route setting/item/set', 'sửa route setting/item/set', []),
    ('/verify setting/item', '/verify setting/item', ['verify']),  # core skill: present in every install
    (CMD, CMD, ['learn']),  # skill without triggers still counted
    ('/demo/ trang list lỗi', '/demo/ trang list lỗi', []),  # a path, not a slash command
    ('/nosuchskill abc', '/nosuchskill abc', []),
    ('<task-notification>\n<status>completed</status></task-notification>', None, []),
    ('Another Claude session sent a message:\n<agent-message from="a1">done', None, []),
    ('<agent-message from="a1">done</agent-message>', None, []),
]


def prompt_checks():
    """UserPromptSubmit cases of pc_reminder.py's prompt log with a fixed expectation → number of failures.
    .tmp/reminder.json is restored afterwards: a due reminder shown to a test prompt stays due for the real one."""
    bad = 0
    argv = [sys.executable, '-S', str(ROOT / '.claude' / 'promptclever' / 'hooks' / 'pc_reminder.py')]
    shown = ROOT / '.tmp' / 'reminder.json'
    keep = shown.read_bytes() if shown.is_file() else None
    print('pc_reminder.py prompt log (UserPromptSubmit)')
    try:
        for i, (prompt, saved, used) in enumerate(PROMPT_CASES):
            sid = f'hooktest-p-{i}'
            f = ROOT / '.tmp' / 'skill-router' / f'{sid}.json'
            code, out, err, ms = run_proc(argv, json.dumps({'session_id': sid, 'prompt': prompt}).encode('utf-8'))
            state = json.loads(f.read_text(encoding='utf-8')) if f.is_file() else {}
            f.unlink(missing_ok=True)
            got = ((state.get('prompts') or [None])[-1], state.get('used', []))
            ok = not problem(code, out, err) and got == (saved, used)
            bad += not ok
            print(f'  {"ok  " if ok else "FAIL"} {ms:4.0f} ms  {prompt[:60]!r}' + ('' if ok else f'\n      got: {got!r}'))
    finally:
        if keep is None:
            shown.unlink(missing_ok=True)
        else:
            shown.write_bytes(keep)
    return bad


def post_hooks():
    """[(matcher regex, label, argv)] from settings.json PostToolUse, in file order."""
    s = json.loads((ROOT / '.claude' / 'settings.json').read_text(encoding='utf-8'))
    out = []
    for entry in s.get('hooks', {}).get('PostToolUse', []):
        for h in entry.get('hooks', []):
            cmd = h.get('command', '').replace('$CLAUDE_PROJECT_DIR', str(ROOT)).replace('"', '')
            parts = cmd.split()
            script = next((i for i, p in enumerate(parts) if p.endswith('.py')), None)
            if script is None:
                continue
            argv = [sys.executable, '-S'] + parts[script:]
            label = Path(parts[script]).name + ''.join(' ' + a for a in parts[script + 1:])
            out.append((entry.get('matcher') or '.*', label, argv))
    return out


def cases(transcript):
    """(name, payload) — real files, so the hint hooks have something to say. Project cases: config hooktest.cases =
    [{name, tool, file: glob (first match; Edit: + old / new text)} | {name, tool, input: {…}}]; a file case whose glob
    matches nothing is skipped. No config → Read + Grep of the project root."""
    base = {'transcript_path': transcript, 'hook_event_name': 'PostToolUse', 'cwd': str(ROOT)}
    out = []
    for c in pc_config.get('hooktest.cases') or DEFAULT_CASES:
        if 'file' in c:
            f = next(ROOT.glob(c['file']), None)
            if not f:
                continue
            inp = {'file_path': str(f)}
            if c['tool'] in ('Edit', 'MultiEdit'):
                inp.update(old_string=c.get('old', 'a'), new_string=c.get('new', 'a'))
        else:
            inp = c.get('input', {})
        out.append((c['name'], {'tool_name': c['tool'], 'tool_input': inp}))
    out += [
        ('Bash other', {'tool_name': 'Bash', 'tool_input': {'command': 'git status --short'}}),
        ('Skill', {'tool_name': 'Skill', 'tool_input': {'skill': 'verify'}}),
        ('ToolSearch', {'tool_name': 'ToolSearch', 'tool_input': {'query': 'select:WebSearch'}}),
    ]
    return [(n, {**base, **p}) for n, p in out]


def run_proc(argv, raw):
    t = time.perf_counter()
    r = subprocess.run(argv, input=raw, capture_output=True, cwd=ROOT, env={**os.environ, 'CLAUDE_HOOK_TEST': '1'})
    return (r.returncode, r.stdout.decode('utf-8', 'replace').strip(), r.stderr.decode('utf-8', 'replace').strip(),
            (time.perf_counter() - t) * 1000)


def problem(code, out, err):
    if code not in (0, 2) or 'Traceback' in err:
        return f'crash (exit {code}): {err[-200:]}'
    if out.startswith('{'):
        try:
            json.loads(out)
        except ValueError as e:
            return f'invalid JSON: {e}'
    return ''


def run_case(hooks, payload, sid, backup):
    for f, data in backup.items():  # same start state for every run
        (ROOT / f).write_bytes(data)
    raw = json.dumps({**payload, 'session_id': sid}).encode('utf-8')
    todo = [(label, argv) for rx, label, argv in hooks if re.fullmatch(rx, payload['tool_name'])]
    t = time.perf_counter()
    with ThreadPoolExecutor(len(todo) or 1) as ex:
        res = dict(zip([lbl for lbl, _ in todo], ex.map(lambda h: run_proc(h[1], raw), todo)))
    return res, (time.perf_counter() - t) * 1000


def list_hooks():
    s = json.loads((ROOT / '.claude' / 'settings.json').read_text(encoding='utf-8'))
    for event, groups in s.get('hooks', {}).items():
        print(event)
        for g in groups:
            for h in g.get('hooks', []):
                cmd = re.sub(r'^python -S "\$CLAUDE_PROJECT_DIR/\.claude/|"', '', h.get('command', ''))
                print(f"  {g.get('matcher', '*'):48} {cmd}" + (f"  ({h['timeout']} s)" if 'timeout' in h else ''))
    return 0


def main():
    if '--list' in sys.argv:
        return list_hooks()
    runs =int(sys.argv[sys.argv.index('--runs') + 1]) if '--runs' in sys.argv else 3
    transcript = sys.argv[sys.argv.index('--transcript') + 1] if '--transcript' in sys.argv else ''
    if not transcript and '--save' not in sys.argv and FROZEN.is_file():
        transcript = str(FROZEN)  # the baseline's own copy: a live transcript grows → call-budget text would differ
    if not transcript:
        tdir = Path.home() / '.claude' / 'projects' / re.sub(r'[^A-Za-z0-9]', '-', str(ROOT))
        files = sorted(tdir.glob('*.jsonl'), key=lambda p: p.stat().st_mtime) if tdir.is_dir() else []
        transcript = str(files[-1]) if files else ''
    if '--save' in sys.argv and transcript:
        FROZEN.write_bytes(Path(transcript).read_bytes())
        transcript = str(FROZEN)
    bad = prompt_checks()
    hooks = post_hooks()
    base = json.loads(BASELINE.read_text(encoding='utf-8')) if BASELINE.is_file() and '--save' not in sys.argv else {}
    backup = {f: (ROOT / f).read_bytes() for f in STATE_FILES if (ROOT / f).is_file()}
    sids, snap, shown = [], {}, set()
    try:
        for i, (name, payload) in enumerate(cases(transcript)):
            walls, per = [], {}
            for r in range(runs):
                sid = f'hooktest-{i}-{r}'
                sids.append(sid)
                res, wall = run_case(hooks, payload, sid, backup)
                walls.append(wall)
                for label, (code, out, err, ms) in res.items():
                    per.setdefault(label, {'code': code, 'out': out, 'err': err, 'ms': []})['ms'].append(ms)
            wall = sorted(walls)[runs // 2]
            old = base.get(name, {})
            print(f'{name}  wall {wall:.0f} ms' + (f' (was {old["wall"]:.0f})' if old else ''))
            for label, p in per.items():
                ms = sorted(p['ms'])[runs // 2]
                was = old.get('hooks', {}).get(label)
                msg = problem(p['code'], p['out'], p['err'])
                if not msg and was and (was['code'], was['out']) != (p['code'], p['out']):
                    sig = (label, was['out'], p['out'])  # the same change in several cases: details once
                    msg = ('CHANGED output (same as above)' if sig in shown else
                           f'CHANGED output\n      was: {was["out"][:240]!r}\n      now: {p["out"][:240]!r}')
                    shown.add(sig)
                bad += bool(msg)
                note = f'{len(p["out"])} chars out' if p['out'] else 'silent'
                print(f'  {label:24} {ms:6.0f} ms' + (f' (was {was["ms"]:.0f})' if was else '') + f'  {note}  {msg or "ok"}')
                per[label] = {'code': p['code'], 'out': p['out'], 'ms': ms}
            snap[name] = {'wall': wall, 'hooks': per}
        if '--save' in sys.argv:
            BASELINE.write_text(json.dumps(snap, ensure_ascii=False, indent=1), encoding='utf-8')
            print(f'baseline saved: {BASELINE.relative_to(ROOT).as_posix()}')
        print(f'{bad} problem(s)' + ('' if base or '--save' in sys.argv else ' (no baseline: --save first to compare)'))
    finally:
        for f, data in backup.items():
            (ROOT / f).write_bytes(data)
        for s in sids:
            (ROOT / '.tmp' / 'skill-router' / f'{s}.json').unlink(missing_ok=True)
    return 1 if bad else 0


if __name__ == '__main__':
    sys.exit(main())
