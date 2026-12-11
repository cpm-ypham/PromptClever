"""Task queue: a multi-step request runs one task per turn, the hooks hand over the next one — no model call.

  python pc_task.py                status of the active queue (also the local command `task`)
  python pc_task.py pause|resume   stop / allow the automatic hand-over (resume: the next Stop or `task next` continues)

Flow (hooks call the functions below):
  UserPromptSubmit (pc_reminder.py) — `task:` + a numbered / bulleted list → `<task.dir>/task_{YYYYMMDD-HHMM}.md`
    (request verbatim, `- [ ] T{n}: …`), T1 marked [~], context line "do ONLY T1"; `[<file> T{n}] …` (pre-filled prompt
    of a new conversation) binds that session; `task next` → next open task as context; any other prompt of the bound
    session pauses the queue (the user took over).
  Stop (pc_tokens.py) — reply ends with tokens.done_mark → [x], else [!] + paused; next open task: context below
    task.clear_ctx → Stop blocked with the task as reason (same session), else a new conversation with the task
    pre-filled (Claude Code has no submit command: task.auto_submit true → the pc_autoclear extension presses Enter
    when VS Code has the focus, else the user does). All done → file moved to `<task.dir>/done/`.
Marks: [ ] open · [~] running · [x] done · [!] failed / not confirmed. State: .tmp/task_state.json (one active queue).
Config (.claude/promptclever.json): task.dir (default .claude/_task), task.max_auto (hand-overs per run, default 10),
task.clear_ctx (default 130000). Done files older than 3 days are deleted when a queue is created.
"""
import json
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import pc_config  # noqa: E402

ROOT = pc_config.ROOT
DIR = ROOT / (pc_config.get('task.dir') or '.claude/_task')
STATE = ROOT / '.tmp' / 'task_state.json'
MAX_AUTO = int(pc_config.get('task.max_auto') or 10)
CLEAR_CTX = int(pc_config.get('task.clear_ctx') or 130_000)
DONE_KEEP_S = 3 * 86400
LINE = re.compile(r'^- \[([ ~x!])\] (T\d+): (.*)$')
STEP = re.compile(r'^\s*(?:\[\s?\]\s*)?(?:(?:task|step|bước)\s*)?\d+\s*[/.):]\s*(.+)$|^\s*[-*•]\s+(.+)$', re.I)
START = re.compile(r'^\s*task\s*:', re.I)
BIND = re.compile(r'^\s*\[(\S+\.md) (T\d+)\]')


def rel(path):
    return Path(path).relative_to(ROOT).as_posix()


def load():
    try:
        return json.loads(STATE.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}


def save(state):
    STATE.parent.mkdir(exist_ok=True)
    STATE.write_text(json.dumps(state, ensure_ascii=False), encoding='utf-8')


def tasks(path):
    """[(mark, id, text)] of the task lines, in file order."""
    try:
        lines = Path(path).read_text(encoding='utf-8').splitlines()
    except OSError:
        return []
    return [m.groups() for m in map(LINE.match, lines) if m]


def set_mark(path, tid, mark):
    """Exact line `- [?] T{n}: …` of that id; False when absent."""
    p = Path(path)
    lines = p.read_text(encoding='utf-8').split('\n')
    for i, line in enumerate(lines):
        m = LINE.match(line)
        if m and m.group(2) == tid:
            lines[i] = f'- [{mark}] {tid}: {m.group(3)}'
            p.write_text('\n'.join(lines), encoding='utf-8')
            return True
    return False


def next_open(path):
    return next(((tid, text) for mark, tid, text in tasks(path) if mark == ' '), None)


def task_prompt(path, tid, text):
    return f'[{rel(path)} {tid}] {text}'


def parse_steps(prompt):
    """Steps of a `task:` prompt: numbered / bulleted lines; other lines after a step continue it."""
    steps = []
    for line in START.sub('', prompt, count=1).splitlines():
        m = STEP.match(line)
        if m:
            steps.append((m.group(1) or m.group(2)).strip())
        elif steps and line.strip():
            steps[-1] += ' ' + line.strip()
    return steps


def cleanup_done():
    now = time.time()
    for f in (DIR / 'done').glob('task_*.md'):
        try:
            if now - f.stat().st_mtime > DONE_KEEP_S:
                f.unlink()
        except OSError:
            pass


def create(prompt, session):
    """New queue from a `task:` prompt → (path, steps); None when it lists no step."""
    steps = parse_steps(prompt)
    if not steps:
        return None
    DIR.mkdir(parents=True, exist_ok=True)
    cleanup_done()
    stamp = time.strftime('%Y%m%d-%H%M')
    path, n = DIR / f'task_{stamp}.md', 1
    while path.exists():
        n += 1
        path = DIR / f'task_{stamp}-{n}.md'
    body = [f'# {path.stem}', '', 'Request:', *('> ' + line for line in prompt.strip().splitlines()), '']
    body += [f'- [{"~" if i == 0 else " "}] T{i + 1}: {s}' for i, s in enumerate(steps)]
    path.write_text('\n'.join(body) + '\n', encoding='utf-8')
    save({'file': rel(path), 'current': 'T1', 'session': session, 'auto': 0, 'paused': False})
    return path, steps


def on_prompt(prompt, session):
    """UserPromptSubmit → {'context': …, 'message': …, 'block': …} or {} (not a queue prompt)."""
    if START.match(prompt):
        made = create(prompt, session)
        if not made:
            return {}
        path, steps = made
        return {'context': f'Task queue {rel(path)}: do ONLY T1 now ({steps[0]}); '
                           f'T2–T{len(steps)} are handed over automatically after this turn.',
                'message': f'📋 Queue {rel(path)}: {len(steps)} task(s), T1 running'}
    state = load()
    if not state.get('file'):
        return {}
    path = ROOT / state['file']
    m = BIND.match(prompt)
    if m and m.group(1) == state['file']:  # pre-filled prompt of the new conversation sent
        set_mark(path, m.group(2), '~')
        state.update(current=m.group(2), session=session, paused=False)
        save(state)
        return {}
    if re.fullmatch(r'task\s+next', prompt.strip(), re.I):
        nxt = next_open(path)
        if not nxt:
            return {'block': f'Queue {state["file"]}: no open task left'}
        set_mark(path, nxt[0], '~')
        state.update(current=nxt[0], session=session, paused=False, auto=0)
        save(state)
        return {'context': task_prompt(path, *nxt), 'message': f'▶ {state["file"]} {nxt[0]} running'}
    if state.get('session') == session and not state.get('paused'):
        state['paused'] = True
        save(state)
        return {'message': f'⏸ Queue {state["file"]} paused (new prompt) → `task next` to continue'}
    return {}


def on_stop(session, done, ctx, blockers):
    """Stop of a turn → None (no queue of this session) or {'reason': block reason, 'new': prompt of a new
    conversation, 'message': text for the user}."""
    state = load()
    if not state.get('file') or state.get('session') != session or state.get('paused') or not state.get('current'):
        return None
    if blockers:  # background work / queued input: the session goes on, a later Stop decides
        return {'message': '⏸ Queue waits: ' + '; '.join(blockers)}
    path = ROOT / state['file']
    cur = state['current']
    if not done:
        set_mark(path, cur, '!')
        state['paused'] = True
        save(state)
        return {'message': f'⏸ {state["file"]} {cur} [!] (reply without the done line) → fix it, then `task next`'}
    set_mark(path, cur, 'x')
    nxt = next_open(path)
    if not nxt:
        (DIR / 'done').mkdir(parents=True, exist_ok=True)
        path.replace(DIR / 'done' / path.name)
        STATE.unlink(missing_ok=True)  # no state file → pc_reminder.py skips the import
        return {'message': f'✅ Queue {state["file"]}: all tasks done (moved to done/)'}
    if state.get('auto', 0) >= MAX_AUTO:
        state.update(current='', paused=True)
        save(state)
        return {'message': f'⏸ Queue {state["file"]}: {MAX_AUTO} hand-overs in a row → check, then `task next`'}
    state['auto'] = state.get('auto', 0) + 1
    if ctx < CLEAR_CTX:
        set_mark(path, nxt[0], '~')
        state['current'] = nxt[0]
        save(state)
        return {'reason': task_prompt(path, *nxt), 'message': f'▶ {state["file"]} {cur} [x] → {nxt[0]}'}
    state.update(current='', session='')  # bound again by the pre-filled prompt, or `task next`
    save(state)
    return {'new': task_prompt(path, *nxt),
            'message': f'▶ {state["file"]} {cur} [x] · context {ctx // 1000}k → {nxt[0]} pre-filled in a new conversation'}


def status():
    state = load()
    if not state.get('file'):
        return 'No active task queue (start one with `task:` + a numbered list)'
    rows = tasks(ROOT / state['file'])
    done = sum(1 for r in rows if r[0] == 'x')
    flag = ' · paused' if state.get('paused') else ''
    lines = [f'{state["file"]}: {done}/{len(rows)} done{flag}']
    lines += [f'[{mark}] {tid}: {text[:90]}' for mark, tid, text in rows]
    return '\n'.join(lines)


def main():
    arg = sys.argv[1] if len(sys.argv) > 1 else ''
    if arg in ('pause', 'resume'):
        state = load()
        if state.get('file'):
            state['paused'] = arg == 'pause'
            save(state)
    elif arg:
        print('usage: pc_task.py [pause|resume]   (`task next` runs with the model)')
        return
    print(status())


if __name__ == '__main__':
    main()
