"""Session handoff: a fast replacement for /compact (no model call, ~ms).

Writes .tmp/handoff.md from the current transcript: last N user prompts, session directives (every prompt of the
session that states a rule / correction, + those carried by the handoff injected into it, so they survive chained
/clear), the last answer of Claude, changed files (git status of the root, the core + every nested repo of config `repos`)
and open items of TODO.local.md (its `[Date:YYYY-MM-DD]` sections older than TODO_KEEP_DAYS are removed from the file).
After /clear or a compaction the SessionStart hook prints it, so the new context starts with ~1-2k tokens instead of
the whole history (after a compaction: next to the summary, which may drop exact directives).

  python .claude/promptclever/tools/pc_handoff.py                     # Stop / PreCompact hook: JSON on stdin (transcript_path) → write
  python .claude/promptclever/tools/pc_handoff.py --inject            # SessionStart hook (source clear / compact): print if fresh
  python .claude/promptclever/tools/pc_handoff.py --inject-auto       # SessionStart hook (source startup): same, only for the tab
                                                      # opened by pc_tokens.py auto /clear (.tmp/auto_clear.flag)
  python .claude/promptclever/tools/pc_handoff.py <transcript.jsonl>  # manual: write + print the path
  --prompts N  (default 5)
Never blocks, never fails a hook: any error → no output, exit 0.
"""
import json
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = next((p.parent for p in Path(__file__).resolve().parents if p.name == '.claude'), Path.cwd())
OUT = ROOT / '.tmp' / 'handoff.md'
MAX_AGE = 12 * 3600          # --inject ignores an older handoff (another task)
AUTO_FLAG = ROOT / '.tmp' / 'auto_clear.flag'  # written by pc_tokens.py when it opens a new tab (auto /clear)
AUTO_MAX_AGE = 300           # --inject-auto: flag older than this = not our tab (a failed auto open must not leak into a tab the user opens later)
PROMPT_CHARS = 400
ANSWER_CHARS = 2500
GIT_LINES = 30
TODO_MAX = 5                 # open TODO items copied (the rest: a count, the file is on disk)
TODO_CHARS = 200
TODO_KEEP_DAYS = 3           # a [Date:YYYY-MM-DD] section of TODO.local.md is kept this many days (its date = day 1)
TODO_DATE_RE = re.compile(r'^\[Date:(\d{4}-\d{2}-\d{2})\]\s*$')
UNRESOLVED = ROOT / '.tmp/verify_unresolved.json'  # /verify errors pc_router.py gave up on, per session
HANDOFF_HEAD = '# Handoff (auto, .claude/promptclever/tools/pc_handoff.py)'
DIRECTIVES_HEAD = '## Session directives'
DIRECTIVE_MAX = 10           # newest kept (older ones: the transcript / memory)
DIRECTIVE_CHARS = 300
# a prompt that sets a rule or corrects Claude (Vietnamese + English); plain "luôn" ("làm luôn" = right away) excluded
DIRECTIVE_RE = re.compile(r'(?<!\w)(nhớ|luôn luôn|luôn (?:dùng|phải|là|giữ)|đừng|không được|không phải|sai rồi|lỗi logic'
                          r'|lần sau|thống nhất|từ (?:giờ|nay)|mặc định|bao giờ|remember|always|never|from now on)(?!\w)',
                          re.I)

sys.path.insert(0, str(Path(__file__).resolve().parent))
from pc_costbench import read_rows, is_prompt, prompt_text  # noqa: E402


def last_answer(rows):
    """Last text block written by the main agent (its final reply)."""
    for row in reversed(rows):
        if row.get('type') != 'assistant' or row.get('isSidechain'):
            continue
        content = (row.get('message') or {}).get('content') or []
        texts = [c.get('text', '') for c in content if isinstance(c, dict) and c.get('type') == 'text']
        text = '\n'.join(t for t in texts if t.strip())
        if text:
            return text
    return ''


def cut(text, limit):
    text = text.strip()
    return text if len(text) <= limit else text[:limit].rstrip() + ' …'


def git_changes():
    import pc_config
    repos = pc_config.repos()  # root, core, nested repos of config `repos`
    nested = tuple(f'?? {r.relative_to(ROOT).as_posix()}' for r in repos if r != ROOT)

    def status(repo):
        try:
            return subprocess.run(['git', '-C', str(repo), 'status', '--short', '--untracked-files=normal'],
                                  capture_output=True, text=True, encoding='utf-8', timeout=5).stdout
        except (OSError, subprocess.SubprocessError):
            return None

    # all repos at once (sequential git status = ~25 ms each); results kept in repo order
    with ThreadPoolExecutor(max_workers=len(repos) or 1) as pool:
        results = list(pool.map(status, repos))
    out = []
    for repo, stdout in zip(repos, results):
        if stdout is None:
            continue
        lines = [l for l in stdout.splitlines() if l.strip()]
        if repo == ROOT:
            # module repos show up as untracked dirs of the root: listed by their own repo
            lines = [l for l in lines if not l.startswith(nested)]
        if not lines:
            continue
        name = '.' if repo == ROOT else repo.relative_to(ROOT).as_posix()
        more = len(lines) - GIT_LINES
        out.append(f'- `{name}`: ' + ', '.join(l[3:].strip() + f' ({l[:2].strip()})' for l in lines[:GIT_LINES])
                   + (f' … +{more}' if more > 0 else ''))
    return out


def todo_items(today=None):
    """Open items of TODO.local.md as (date, line); date = the [Date:YYYY-MM-DD] header above it ('' before the first).
    Sections whose date is older than TODO_KEEP_DAYS days (date = day 1) are removed from the file: it only shows
    the user what the agent is working on. Lines before the first header are never removed."""
    todo = ROOT / 'TODO.local.md'
    if not todo.is_file():
        return []
    text = todo.read_text(encoding='utf-8')
    now = time.mktime(time.strptime(today, '%Y-%m-%d')) if today else time.time()
    oldest = time.strftime('%Y-%m-%d', time.localtime(now - (TODO_KEEP_DAYS - 1) * 86400))
    kept, items, date = [], [], ''
    for line in text.splitlines():
        m = TODO_DATE_RE.match(line.strip())
        if m:
            date = m.group(1)
        if date and date < oldest:
            continue
        kept.append(line)
        if line.lstrip().startswith('- [ ]'):
            items.append((date, line.strip()))
    new = '\n'.join(kept).rstrip() + '\n'
    if new != text:
        todo.write_bytes(new.encode('utf-8'))  # keep LF line ends
    return items


def open_todos(context):
    """Up to TODO_MAX open items: first the ones closest to this session (paths / routes shared with prompts /
    answer / changed files), then the newest date, later in the file. Each cut to TODO_CHARS with its date,
    + how many more are in the file."""
    items = todo_items()
    def refs(text):  # paths / routes / identifiers only (plain words match every item)
        return {w.strip('./') for w in re.findall(r'[\w-]*[./_][\w./-]*\w', text.lower()) if len(w) >= 5}

    context = context.lower()
    score = [(sum(1 for r in refs(t) if r in context), d, i)  # visit/edit ⊂ controller/visit/edit.php
             for i, (d, t) in enumerate(items)]
    keep = sorted(i for _, _, i in sorted(score, reverse=True)[:TODO_MAX])
    out = [cut(items[i][1], TODO_CHARS) + (f' _({items[i][0]})_' if items[i][0] else '') for i in keep]
    if len(items) > len(keep):
        out.append(f'- … {len(items) - len(keep)} more open items in TODO.local.md')
    return out


def injected_handoffs(transcript):
    """Texts of the handoffs SessionStart printed into this transcript (attachment rows: read_rows skips them;
    a Read of handoff.md by Claude is a tool_result, not counted)."""
    mark = HANDOFF_HEAD.encode()
    with open(transcript, 'rb') as f:
        for line in f:
            if mark not in line:
                continue
            try:
                att = json.loads(line).get('attachment') or {}
            except ValueError:
                continue
            if att.get('hookEvent') == 'SessionStart' and isinstance(att.get('content'), str):
                yield att['content'].replace('\r\n', '\n')  # handoff.md is written with CRLF on Windows


def carried_directives(transcript):
    """Directives of the first handoff injected into this transcript:
    its directive lines + its recent prompts that are directives (listed only there, not repeated)."""
    for s in injected_handoffs(transcript):
        if HANDOFF_HEAD in s:
            out = []
            if DIRECTIVES_HEAD in s:
                block = s.split(DIRECTIVES_HEAD, 1)[1].split('\n## ', 1)[0]
                out += [l[2:].strip() for l in block.splitlines() if l.startswith('- ')]
            m = re.search(r'\n## Last \d+ prompts\n(.*?)(?:\n## |\Z)', s, re.S)
            if m:
                out += [cut(p, DIRECTIVE_CHARS) for p in re.findall(r'^\d+\. (.*)$', m.group(1), re.M)
                        if DIRECTIVE_RE.search(p)]
            return out
    return []


def directives(transcript, all_prompts, recent):
    """Carried + this session's directive prompts, oldest first, without duplicates / the recent prompts listed."""
    shown = {cut(p, DIRECTIVE_CHARS) for p in recent}
    out = []
    for d in carried_directives(transcript) + [cut(p, DIRECTIVE_CHARS) for p in all_prompts if DIRECTIVE_RE.search(p)]:
        if d and d not in out:
            out.append(d)
    return [d for d in out if d not in shown][-DIRECTIVE_MAX:]


def build(transcript, n_prompts):
    rows = read_rows(transcript)
    all_prompts = [p for p in (prompt_text(r) for r in rows if is_prompt(r)) if p]
    prompts = all_prompts[-n_prompts:]
    parts = [f'{HANDOFF_HEAD} — context of the previous session',
             f'_Written {time.strftime("%Y-%m-%d %H:%M")}; read files again before editing (they may have changed)._', '']
    rules = directives(transcript, all_prompts, prompts)
    if rules:
        parts += [f'{DIRECTIVES_HEAD} (user rules / corrections of this task, oldest first; still apply)']
        parts += [f'- {d}' for d in rules] + ['']
    parts += [f'## Last {len(prompts)} prompts']
    parts += [f'{i}. {cut(p, PROMPT_CHARS)}' for i, p in enumerate(prompts, 1)]
    answer = last_answer(rows)
    if answer:
        parts += ['', '## Last answer', cut(answer, ANSWER_CHARS)]
    try:
        left = json.loads(UNRESOLVED.read_text(encoding='utf-8')).get(Path(transcript).stem)
    except (OSError, ValueError):
        left = None
    if left:
        parts += ['', f'## /verify errors left unresolved ({left.get("at", "")}, after 2 blocks — fix or name them)']
        parts += [f'- files: {", ".join(left.get("files") or [])}'] + [f'- {cut(e, 300)}' for e in left.get('errors') or []]
    changes = git_changes()
    if changes:
        parts += ['', '## Uncommitted changes'] + changes
    todos = open_todos('\n'.join(prompts + [answer or ''] + changes))
    if todos:
        parts += ['', '## Open TODO.local.md'] + todos
    return '\n'.join(parts) + '\n'


def main():
    args = sys.argv[1:]
    n_prompts = 5
    if '--prompts' in args:
        i = args.index('--prompts')
        n_prompts = max(1, int(args[i + 1]))
        del args[i:i + 2]

    if '--inject-auto' in args:  # SessionStart (startup): only the tab opened by pc_tokens.py auto /clear
        if AUTO_FLAG.is_file() and time.time() - AUTO_FLAG.stat().st_mtime < AUTO_MAX_AGE and OUT.is_file():
            AUTO_FLAG.unlink()
            sys.stdout.write(OUT.read_text(encoding='utf-8'))
        return

    if '--inject' in args:
        if OUT.is_file() and time.time() - OUT.stat().st_mtime < MAX_AGE:
            sys.stdout.write(OUT.read_text(encoding='utf-8'))
        return

    manual = bool(args)
    if manual:
        transcript = Path(args[0])
    else:
        data = json.loads(sys.stdin.buffer.read().decode('utf-8') or '{}')  # Windows pipe default = cp1252
        transcript = Path(data.get('transcript_path') or '')
    if not transcript.is_file():
        return
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(build(transcript, n_prompts), encoding='utf-8')
    if manual:
        print(f'{OUT} ({OUT.stat().st_size} bytes)')


if __name__ == '__main__':
    try:
        sys.stdout.reconfigure(encoding='utf-8')
        main()
    except Exception:  # a hook must never fail the turn
        pass
