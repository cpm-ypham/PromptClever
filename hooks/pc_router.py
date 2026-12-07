"""Skill router: nudges Claude to the right project skill (.claude/skills/triggers.json) and runs /verify on Stop.

  Prompts are not scored (pc_what.py removed 2026-12-03); pc_reminder.py (UserPromptSubmit) records each prompt in this
  file's state via log_prompt (last 5 prompts for the miss log, typed /skill → metric `use`).
  python pc_router.py tool     # PostToolUse: records edited files / used skills; path matches → one nudge per skill
  python pc_router.py stop     # Stop: verify.py on the files edited this session; errors → block (max 2 per batch)

State per session: .tmp/skill-router/<session_id>.json. Misses (code edited, no skill nudged or used; files of triggers `_miss_ignore` skipped): .tmp/skill-router.log.
Never fails the session: any internal error → exit 0 without output.
"""
import datetime
import json
import os
import pathlib
import re
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'tools'))
import pc_config  # noqa: E402
ROOT = pc_config.ROOT
TRIGGERS = ROOT / '.claude/skills/triggers.json'
STATE_DIR = ROOT / '.tmp/skill-router'
LOG = ROOT / '.tmp/skill-router.log'
VERIFY = pc_config.CORE / 'skills/verify/scripts/verify.py'
MAX_BLOCKS = 2
UNRESOLVED = ROOT / '.tmp/verify_unresolved.json'  # session → errors left after MAX_BLOCKS (read by pc_handoff.py)


def plugin():
    """Project plugin (config router.plugin, a .py; every function optional): nudge_extra(skill, path) -> text added to a
    skill nudge · after_verify(touched, metric) -> (text, failed) on Stop once verify.py passed (e.g. /smoke)."""
    import importlib.util
    path = pc_config.get('router.plugin')
    if not path or not (ROOT / path).is_file():
        return None
    spec = importlib.util.spec_from_file_location('router_plugin', ROOT / path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


CODE =re.compile(r'\.(php|html|js|css|py|sql)$')


def rel(path):
    """Project-relative posix path, or the absolute posix path (lower-case drive) outside the project."""
    p = pathlib.Path(path)
    try:
        return p.resolve().relative_to(ROOT).as_posix()
    except ValueError:
        s = p.as_posix()
        return s[0].lower() + s[1:] if re.match(r'^[A-Za-z]:', s) else s


def load_state(sid):
    f = STATE_DIR / f'{sid or "default"}.json'
    try:
        return f, json.loads(f.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return f, {'used': [], 'nudged': [], 'suggested': [], 'touched': [], 'prompts': [], 'blocks': 0}


def save_state(f, state):
    """Atomic write (tmp + os.replace): a parallel reader never sees a truncated file and resets the state."""
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_name(f'{f.name}.{os.getpid()}.tmp')
    tmp.write_text(json.dumps(state, ensure_ascii=False), encoding='utf-8')
    for _ in range(10):
        try:
            os.replace(tmp, f)
            return
        except PermissionError:  # Windows: target open by another hook for a moment
            time.sleep(0.02)
    tmp.unlink(missing_ok=True)


def lock_state(sid):
    """Serialize load → save of one session state: batched Edits run N PostToolUse hooks at once and
    would otherwise drop N-1 touched files. Gives up after 3 s (works unlocked); a lock older than 240 s is stale."""
    lock = STATE_DIR / f'{sid or "default"}.lock'
    lock.parent.mkdir(parents=True, exist_ok=True)
    end = time.time() + 3
    while True:
        try:
            os.close(os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            return lock
        except FileExistsError:
            try:
                if time.time() - lock.stat().st_mtime > 240:
                    lock.unlink()
                    continue
            except OSError:
                pass
            if time.time() > end:
                return None
            time.sleep(0.02)


def emit(event, text):
    print(json.dumps({'hookSpecificOutput': {'hookEventName': event, 'additionalContext': text}}, ensure_ascii=False))


def any_match(patterns, text):
    return next((p for p in patterns or [] if re.search(p, text, re.I)), None)


def metric(event, skill='', **extra):
    if os.environ.get('CLAUDE_HOOK_TEST'):  # .claude/promptclever/tools/pc_hooktest.py: keep skill-report stats clean
        return
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    with open(STATE_DIR / 'metrics.jsonl', 'a', encoding='utf-8') as f:
        f.write(json.dumps({'t': datetime.datetime.now().isoformat(timespec='seconds'), 'e': event, 's': skill, **extra}, ensure_ascii=False) + '\n')


def load_triggers():
    """triggers.json = project data (written by the project / proposed by /skill-report); no file yet = no nudges,
    while the prompt log and /verify on Stop still run."""
    if not TRIGGERS.is_file():
        return {}
    return json.loads(TRIGGERS.read_text(encoding='utf-8'))


def log_prompt(raw, triggers, state):
    """Prompt log in the shared state (read by `stop` for the miss log, and by /skill-report): last 5 prompts, and a
    typed /skill → `used` + metric `use`. Called by pc_reminder.py (UserPromptSubmit).
    → the typed text (IDE context, system reminders, agent messages removed), or None for a slash command."""
    # Slash command = the skill is already invoked: count it as used (no nudge for it afterwards)
    cmd = re.match(r'(?:<command-message>[^<]*</command-message>\s*<command-name>)?/([\w:-]+)(?=[\s<]|$)', raw)
    if cmd:
        state['prompts'] = (state['prompts'] + [raw[:300]])[-5:]
        name = cmd.group(1).split(':')[-1]
        # any project skill (not only those with triggers: /learn, /token … have none), as for the Skill tool
        if (name in triggers or (ROOT / '.claude/skills' / name / 'SKILL.md').is_file()) and name not in state['used']:
            state['used'].append(name)
            metric('use', name, suggested=name in state['suggested'] or name in state['nudged'])
        return None
    # Only what the user typed: IDE context, system reminders and agent messages are not the request
    prompt = re.sub(r'<(ide_\w+|system-reminder|agent-message)\b[^>]*>.*?</\1>', ' ', raw, flags=re.S).strip()
    state['prompts'] = (state['prompts'] + [prompt[:300]])[-5:]
    return prompt


def git_untracked(path):
    """True when the file is not tracked by the git repo that contains it."""
    import subprocess  # lazy: ~10 ms, only Write of a new file / model audit / Stop need it
    p = pathlib.Path(path).resolve()
    p = p if p.is_dir() else p.parent
    r = subprocess.run(['git', 'ls-files', '--error-unmatch', str(pathlib.Path(path).resolve())],
                       cwd=p, capture_output=True)
    return r.returncode != 0


def on_tool(payload, triggers, state):
    tool = payload.get('tool_name') or ''
    inp = payload.get('tool_input') or {}
    if tool == 'Skill':
        name = (inp.get('skill') or '').split(':')[-1]
        if name and name not in state['used']:
            state['used'].append(name)
            metric('use', name, suggested=name in state['suggested'] or name in state['nudged'])
        return
    path = inp.get('file_path') or inp.get('path') or inp.get('notebook_path') or ''
    if not path:
        return
    r = rel(path)
    inside = not re.match(r'^([a-z]:)?/', r)  # rel() keeps absolute paths outside the project (scratchpad, v1)
    if tool in ('Edit', 'Write', 'MultiEdit', 'NotebookEdit') and inside and CODE.search(r) and not r.startswith(('.tmp/', '.claude/codebase/')):
        if str(pathlib.Path(path).resolve()) not in state['touched']:
            state['touched'].append(str(pathlib.Path(path).resolve()))
    nudges = []
    for skill, t in triggers.items():
        if skill.startswith('_') or skill in state['used'] or skill in state['nudged']:
            continue
        why = None
        if tool in ('Edit', 'Write', 'MultiEdit'):
            why = any_match(t.get('edit'), r)
            if not why and tool == 'Write' and any_match(t.get('new_file'), r) and git_untracked(path):
                why = 'new file'
            if why and t.get('edit_content'):  # nudge only when the written text itself shows the problem
                added = inp.get('new_string') or inp.get('content') or ''
                added += ''.join(e.get('new_string', '') for e in inp.get('edits') or [])
                if not any(re.search(p, added) for p in t['edit_content']):
                    why = None
        elif tool in ('Read', 'Grep', 'Glob'):
            why = any_match(t.get('read'), r)
        if why:
            state['nudged'].append(skill)
            metric('nudge', skill, path=r)
            extra = (getattr(plugin(), 'nudge_extra', None) or (lambda *a: ''))(skill, r)
            nudges.append(f'- `/{skill}` ({r}){extra}')
    if nudges:
        emit('PostToolUse', 'Skill router: the file just touched belongs to a project skill:\n' + '\n'.join(nudges)
             + '\nFollow that skill (Skill tool) for the rest of this change, unless it clearly does not fit.')


def unresolved(sid, entry):
    """Set (entry) or drop (None) the /verify errors this session gave up on; last 20 sessions kept."""
    try:
        data = json.loads(UNRESOLVED.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        data = {}
    if entry is None and sid not in data:
        return
    data.pop(sid, None)
    if entry:
        data[sid] = entry
    UNRESOLVED.write_text(json.dumps(dict(list(data.items())[-20:]), ensure_ascii=False, indent=1), encoding='utf-8')


def on_stop(payload, triggers, state):
    touched = [f for f in state['touched'] if pathlib.Path(f).is_file()]
    if not touched or not triggers.get('verify', {}).get('stop'):
        return
    import subprocess
    # files no skill covers (theme CSS / JS, scratch files outside the project) are never a miss
    missed = [r for r in map(rel, touched) if not any_match(triggers.get('_miss_ignore'), r)]
    if missed and not (set(state['used']) | set(state['nudged'])) and not state.get('logged'):
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with open(LOG, 'a', encoding='utf-8') as f:
            f.write(json.dumps({'at': datetime.datetime.now().isoformat(timespec='seconds'), 'prompts': state['prompts'],
                                'files': missed}, ensure_ascii=False) + '\n')
        state['logged'] = True
        metric('miss', '', prompts=state['prompts'][-2:], files=missed[:10])
    sid = payload.get('session_id') or 'default'
    try:
        r = subprocess.run([sys.executable, str(VERIFY), '--touched', *touched], cwd=ROOT, capture_output=True, text=True,
                           encoding='utf-8', errors='replace', timeout=170, env={**os.environ, 'PYTHONIOENCODING': 'utf-8'})
    except subprocess.TimeoutExpired:
        # never block on a verify that cannot finish (each retry would cost another 170 s): give back control, keep the
        # files in the handoff so the next session runs it by hand; state is still saved by main()
        state['touched'], state['blocks'] = [], 0
        metric('timeout', 'verify', files=len(touched))
        unresolved(sid, {'at': datetime.datetime.now().isoformat(timespec='seconds'), 'files': [rel(f) for f in touched][:20],
                         'errors': ['verify timed out after 170 s: run /verify by hand on these files']})
        return
    out = r.stdout
    if r.returncode == 0:
        after = getattr(plugin(), 'after_verify', None)  # project checks once verify passed (e.g. /smoke)
        if after:
            text, failed = after([rel(f) for f in touched], metric)
            out += text
            if failed:
                r = subprocess.CompletedProcess(r.args, 1, out, '')
    if r.returncode == 0:
        docs = [l for l in out.splitlines() if l.startswith('W docs-sync')]
        if docs and not state.get('docs_asked'):  # once per batch: then the model's call (updated / not needed)
            state['docs_asked'] = True
            metric('block', 'docs-sync', n=len(docs))
            reason = ('Docs describe files changed in this session but were not updated. '
                      'Update every doc whose content this change made wrong (behavior, options, output, file names); '
                      'if none is affected, say so in one line of the reply.\n' + '\n'.join(docs[:15]))
            import pc_audit
            pc_audit.log('pc_router', 'block', None, reason, sid=str(sid)[:8], check='docs-sync')
            print(json.dumps({'decision': 'block', 'reason': reason}, ensure_ascii=False))
            return 'block'
        state['touched'], state['blocks'], state['docs_asked'] = [], 0, False
        metric('pass', 'verify', files=len(touched))
        unresolved(sid, None)
        return
    errors = [l for l in out.splitlines() if l.startswith(('E ', '==')) or 'ERR' in l][-25:]
    if state['blocks'] >= MAX_BLOCKS:
        # give back control; the errors stay in the reply's responsibility + the handoff (survive a /clear)
        state['touched'], state['blocks'] = [], 0
        metric('give_up', 'verify')
        unresolved(sid, {'at': datetime.datetime.now().isoformat(timespec='seconds'),
                         'files': [rel(f) for f in touched][:20], 'errors': errors})
        return
    state['blocks'] += 1
    metric('block', 'verify', n=state['blocks'])
    reason = ('/verify or /smoke failed on the files edited in this session — fix before reporting done '
              f'(attempt {state["blocks"]}/{MAX_BLOCKS}). An error that existed before this change and is out of scope: '
              'do not fix it silently — name it in the reply as a found issue.\n' + '\n'.join(errors))
    import pc_audit
    pc_audit.log('pc_router', 'block', None, reason, sid=str(sid)[:8], check='verify')
    print(json.dumps({'decision': 'block', 'reason': reason}, ensure_ascii=False))
    return 'block'


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else ''
    if mode not in ('tool', 'stop'):  # caller outside settings.json (or an old `prompt` entry): log who, never wait on stdin
        try:
            LOG.parent.mkdir(parents=True, exist_ok=True)
            with open(LOG, 'a', encoding='utf-8') as log:
                log.write(json.dumps({'error': f'bad mode {mode!r}', 't': datetime.datetime.now().isoformat(timespec='seconds'),
                                      'argv': sys.argv, 'cwd': os.getcwd(), 'ppid': os.getppid()}) + '\n')
        except OSError:
            pass
        return 0
    try:
        sys.stdout.reconfigure(encoding='utf-8')
        payload = json.loads(sys.stdin.buffer.read().decode('utf-8') or '{}')
        triggers = load_triggers()
        lock = lock_state(payload.get('session_id'))
        try:
            f, state = load_state(payload.get('session_id'))
            result = {'tool': on_tool, 'stop': on_stop}[mode](payload, triggers, state)
            if mode == 'stop':
                # read by pc_tokens.py (auto /clear waits for it: never clear a session whose Stop was blocked)
                state['last_stop'] = {'at': time.time(), 'block': result == 'block'}
            save_state(f, state)
        finally:
            if lock:
                lock.unlink(missing_ok=True)
    except Exception as e:  # a router bug must never block the session
        try:
            LOG.parent.mkdir(parents=True, exist_ok=True)
            with open(LOG, 'a', encoding='utf-8') as log:
                log.write(json.dumps({'error': f'{mode}: {type(e).__name__}: {e}'}) + '\n')
        except OSError:
            pass
    return 0


if __name__ == '__main__':
    sys.exit(main())
