"""UserPromptSubmit + UserPromptExpansion hook: hand the due re-measures of .claude/reminders.json to Claude, who runs them unasked.

Entry: {"id", "due": "YYYY-MM-DD", "say": what to check (with its baseline), "run": command, "then": how to decide}.
Due entries (due <= today, oldest first, at most MAX_PER_PROMPT per prompt, each at most once per day:
.tmp/reminder.json) → additionalContext: after answering the user's request, run `run`, compare with the baseline,
apply `then`, delete the entry (or move `due` when the data is still too thin), report in a few lines.
The user never has to remember or type anything. The agent adds an entry when it ships a change that needs a
re-measure later. Silent otherwise (no tokens). Prompts that are not the user's (task notifications, messages from
other sessions) are skipped.

Idle block: pc_tokens.idle_block — previous answer older than the cache TTL (60 / 5 min) and context ≥ IDLE_HINT_MIN
above a fresh start → the prompt is blocked (no cache re-write), the reason says /clear (handoff loads itself);
the same prompt sent again within 15 min passes. State .tmp/idle_block.json.

Local commands (LOCAL_CMDS): a prompt (leading IDE context blocks <ide_*>…</ide_*> ignored) that is a skill name without slash + allowed arguments (`token --days 30`,
`tool`, `skill-report`, `clean-tmp` (dry run; `--write` passes to the model), `verify [file …]`, `where <term …>`)
runs the skill's script here and is blocked with its output (pc_plain.to_plain: tables aligned for the hook message
font) as reason → shown to the user, no model call, no tokens. Any other argument (a question, Vietnamese text) or
`/<skill> …` passes → the skill runs with the model, except the report skills SLASH_LOCAL (`/token`, `/tool`, `/skill-report`)
bare or with options only: same local output, blocked on UserPromptExpansion (UserPromptSubmit, fired first for the same
prompt, cannot block a slash command: there they only skip the reminders); `/token <question>` → the model.
Task queue (tools/pc_task.py on_prompt): `task:` + a list → queue file + "do ONLY T1" context; `[<file> T{n}] …` binds the
session; `task next` → next task as context; another prompt of the bound session pauses the queue. `task` /
`task pause|resume` are local commands.

Prompt log: every user prompt is also recorded in the skill-router state (pc_router.log_prompt: last 5 prompts for
the Stop miss log, typed /skill → metric `use` for /skill-report). The only UserPromptSubmit writer of that state.
"""
import json
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import pc_config  # noqa: E402
ROOT = pc_config.ROOT
SRC = ROOT / '.claude' / 'reminders.json'
STATE = ROOT / '.tmp' / 'reminder.json'
MAX_PER_PROMPT = 2  # a day with many due entries spreads them over prompts instead of one heavy turn
NOT_USER = ('<task-notification>', 'Another Claude session', '<agent-message')
# name → (script relative to the PromptClever core, fixed args, argument kind): opts = `--x` options (+ their value),
# files = opts or existing paths, terms = 1–6 code-like words
LOCAL_CMDS = {'token': ('skills/token/scripts/token_report.py', ['--plain'], 'opts'),
              'tool': ('skills/tool/scripts/tool.py', [], 'opts'),
              'skill-report': ('skills/skill-report/scripts/report.py', [], 'opts'),
              'clean-tmp': ('skills/clean-tmp/scripts/clean.py', [], 'opts'),
              'verify': ('skills/verify/scripts/verify.py', [], 'files'),
              'where': ('skills/where/scripts/where.py', [], 'terms'),
              'task': ('tools/pc_task.py', [], {'pause', 'resume'})}  # `task next` → pc_task.on_prompt (model)
SLASH_LOCAL = {'token', 'tool', 'skill-report'}  # `/name [--opts]` = report only, nothing for the model to decide
LOCAL_FORBID = {'--write'}  # destructive: only with the model (it confirms first)
LOCAL_TIMEOUT = 8  # s, below the hook timeout (10 s, .claude/settings.json)
CODE_WORD = re.compile(r"^[\w.$:/\\'\"()>-]+$", re.ASCII)
IDE_CONTEXT = re.compile(r'^(?:\s*<(ide_\w+)>.*?</\1>)+', re.S)  # VS Code prepends <ide_opened_file> / <ide_selection>
PROSE = {'a', 'an', 'the', 'is', 'are', 'was', 'of', 'to', 'in', 'on', 'for', 'and', 'or', 'how', 'what', 'why', 'which',
         'who', 'does', 'do', 'did', 'can', 'it', 'this', 'that', 'used', 'with', 'me', 'my', 'i', 'you', 'please'}


def local_args_ok(words, kind):
    if any(w in LOCAL_FORBID for w in words):
        return False
    if isinstance(kind, set):  # sub-commands: none or one of them
        return len(words) <= 1 and all(w in kind for w in words)
    if kind == 'terms':
        return 1 <= len(words) <= 6 and all(CODE_WORD.match(w) and w.lower() not in PROSE for w in words)
    for i, w in enumerate(words):
        value = i and words[i - 1].startswith('--') and CODE_WORD.match(w)
        if not (w.startswith('--') or re.fullmatch(r'[\d.:-]+', w) or value
                or kind == 'files' and CODE_WORD.match(w) and (ROOT / w).exists()):
            return False
    return True


def local_command(prompt, on_fail_model=False):
    """Output of a LOCAL_CMDS script when the prompt is only that command + allowed arguments; None → normal prompt
    (also when the script fails or times out and on_fail_model is set)."""
    words = prompt.split()
    if not words or words[0] not in LOCAL_CMDS:
        return None
    rel, fixed, kind = LOCAL_CMDS[words[0]]
    if not local_args_ok(words[1:], kind):
        return None
    import os
    import subprocess
    script = Path(__file__).resolve().parents[1] / rel
    try:
        r = subprocess.run([sys.executable, str(script), *fixed, *words[1:]], capture_output=True, timeout=LOCAL_TIMEOUT,
                           cwd=str(ROOT), env={**os.environ, 'PYTHONIOENCODING': 'utf-8'})
        out = r.stdout.decode('utf-8', 'replace').strip() or r.stderr.decode('utf-8', 'replace').strip()[-800:]
    except (OSError, subprocess.SubprocessError) as e:
        if on_fail_model:
            return None
        out = f'{words[0]}: {e}'
    try:
        from pc_plain import to_plain
        out = to_plain(out)
    except Exception:  # noqa: BLE001  raw output beats no output
        pass
    return f'{out}\n\n(local {words[0]}, no model call · with the model: /{words[0]} <question>)'


def slash_local(prompt):
    """`/token --days 7` → `token --days 7` when it needs no model (SLASH_LOCAL + options only), else ''."""
    words = prompt.split()
    if not words or words[0][:1] != '/' or words[0][1:] not in SLASH_LOCAL:
        return ''
    return ' '.join([words[0][1:], *words[1:]]) if local_args_ok(words[1:], LOCAL_CMDS[words[0][1:]][2]) else ''


def record_prompt(payload, raw):
    """Prompt log for pc_router.py stop (miss log) and /skill-report; never fails the prompt."""
    try:
        from pc_router import load_state, load_triggers, log_prompt, save_state
        triggers = load_triggers()
        f, state = load_state(payload.get('session_id'))
        log_prompt(raw, triggers, state)
        save_state(f, state)
    except Exception:  # noqa: BLE001  a broken log must not block the reminders
        pass


def main():
    try:
        payload = json.loads(sys.stdin.buffer.read().decode('utf-8') or '{}')
    except ValueError:
        payload = {}
    prompt = str(payload.get('prompt', '')) if isinstance(payload, dict) else ''
    if prompt.lstrip().startswith(NOT_USER):
        return
    bare = IDE_CONTEXT.sub('', prompt).strip()
    if payload.get('hook_event_name') == 'UserPromptExpansion':
        local = local_command(slash_local(bare), on_fail_model=True)
        if local is not None:
            sys.stdout.buffer.write(json.dumps({'decision': 'block', 'reason': local}, ensure_ascii=False).encode('utf-8'))
        return
    record_prompt(payload, prompt.lstrip())
    if slash_local(bare):
        return  # answered by the UserPromptExpansion run; no reminder spent on a prompt the model never sees
    local = local_command(bare)
    if local is not None:
        sys.stdout.buffer.write(json.dumps({'decision': 'block', 'reason': local}, ensure_ascii=False).encode('utf-8'))
        return
    task = {}
    # task queue (pc_task): `task:` list, pre-filled task prompt, `task next`, other prompt → pause; imported only then
    if bare[:4].lower() == 'task' or (ROOT / '.tmp' / 'task_state.json').exists():
        try:
            import pc_task
            task = pc_task.on_prompt(bare, payload.get('session_id') or '')
        except Exception:  # noqa: BLE001  a broken queue must not block the prompt
            task = {}
    if task.get('block'):
        sys.stdout.buffer.write(json.dumps({'decision': 'block', 'reason': task['block']}, ensure_ascii=False).encode('utf-8'))
        return
    task_out = {}
    if task.get('message'):
        task_out['systemMessage'] = task['message']
    if task.get('context'):
        task_out['hookSpecificOutput'] = {'hookEventName': 'UserPromptSubmit', 'additionalContext': task['context']}
    if task_out:  # the queue owns this prompt: no idle block, no due re-measures in this turn
        sys.stdout.buffer.write(json.dumps(task_out, ensure_ascii=False).encode('utf-8'))
        return
    try:  # break longer than the cache TTL → block, /clear with the handoff (pc_tokens.idle_block)
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import pc_tokens
        reason = pc_tokens.idle_block(payload.get('transcript_path') or '', payload.get('session_id') or '', prompt) \
            if payload.get('transcript_path') else ''
    except Exception:
        reason = ''
    if reason:
        sys.stdout.buffer.write(json.dumps({'decision': 'block', 'reason': reason}, ensure_ascii=False).encode('utf-8'))
        return
    try:
        items = json.loads(SRC.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return
    today = time.strftime('%Y-%m-%d')
    try:
        shown = json.loads(STATE.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        shown = {}
    due = sorted((i for i in items if str(i.get('due', '9999')) <= today and shown.get(i.get('id')) != today),
                 key=lambda i: str(i.get('due')))[:MAX_PER_PROMPT]
    if not due:
        return
    lines = ['Due re-measure (.claude/reminders.json, set by an earlier session; do it unasked, the user does not track it). '
             'FIRST finish the user\'s request of this turn, then for each entry: run the command, compare with the baseline '
             'in "say", decide by "then" (keep / tune / remove the change, with doc sync), delete the entry from '
             'reminders.json (data still too thin → move "due" 7 days on instead), and report the numbers in ≤ 3 lines '
             'under a heading "Scheduled re-measure" (in the user\'s language).']
    for i in due:
        lines.append(f"- [{i.get('id')}] {i.get('say', '')}\n  run: {i.get('run', '')}"
                     + (f"\n  then: {i['then']}" if i.get('then') else ''))
        shown[i.get('id')] = today
    try:
        STATE.parent.mkdir(exist_ok=True)
        STATE.write_text(json.dumps(shown), encoding='utf-8')
    except OSError:
        pass
    print(json.dumps({'hookSpecificOutput': {'hookEventName': 'UserPromptSubmit', 'additionalContext': '\n'.join(lines)}}))


if __name__ == '__main__':
    main()
