"""PostToolUse hook: nudge inside the running turn when tool calls pile up.

Every API call re-reads the whole context, so cost = calls x context. At CHECKPOINTS calls of
the current turn, when a file is Read again without an edit in between, when a code file of more than
BIG_READ_LINES is Read whole (→ where.py --outline + offset/limit), or when SERIAL_RUN API calls in a row
did only read-only work (pc_waste.is_read_only; once per turn → batch the rest), when an inline script (`python - <<`, `-c`, `php -r`)
failed earlier in the turn (once per turn → Write it to the scratchpad, Edit + rerun), when edits are split over API calls
(pc_waste.edit_runs `split` / `gap`, once per turn → list every change, group by file, ALL Edits in ONE message; also
after a first edit message holding a single Edit when MULTI_READ+ files were Read → send the rest in the next ONE message),
when a shell-only call follows a successful edit-only call (pc_waste.edit_then_run `editrun`, once per turn → send the
Edits AND the check / run in ONE message), when a read-only call greps ONE file (Grep path = file, or a shell grep / rg
with one file argument; once per file per turn → the enclosing blocks of the hits (`where.py --show <file> '<text>'`,
run by the hook, ≤ SHOW_MAX_LINES lines; longer / no block → the ready command), so the grep-then-Read-range `refile`
call is not needed), when SERIAL_ESCALATE+ read-only calls in a row went on after the first note
(once per turn, with their $), when a Read / Grep / Glob / shell result exceeds BIG_RESULT_CHARS (once per tool per
turn → the smaller way for that tool: where.py --show / --outline, Grep head_limit, `| head`; images skipped; output
itself untouched), it adds a short note to Claude's context
(additionalContext). Silent otherwise (no tokens spent). The `refile` note (same files right after the last call) is
once per file set per turn.
Past turns: .claude/promptclever/tools/pc_waste.py. State: .tmp/call-budget.json (last note per session).
Replay (precision of the grep → where.py --show note, serial runs the escalation reaches, big-result notes per tool):
  python .claude/promptclever/hooks/pc_budget.py --replay [--last N]   (N transcripts, default 150)
"""
import json
import re
import sys
from pathlib import Path

ROOT = next((p.parent for p in Path(__file__).resolve().parents if p.name == '.claude'), Path.cwd())
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))  # PromptClever tools (pc_costbench, pc_waste)
from pc_costbench import is_prompt  # noqa: E402
from pc_waste import EDITS, SHELLS, edit_runs, edit_then_run, is_read_only, read_targets, step_cost, steps_of  # noqa: E402

CHECKPOINTS = (4, 7, 11, 16, 22)
SERIAL_RUN = 3  # consecutive read-only API calls → "batch the rest" note (once per turn; no note after the first call)
MULTI_READ = 2  # files Read before a lone first Edit → "send the rest in ONE message" (replay: fewer reads = mostly 1-edit turns)
BIG_READ_LINES = 300  # whole-file Read above this → point to where.py --outline
BIG_READ_SUFFIXES = ('.php', '.html', '.js', '.css', '.py')
TAIL_BYTES = 3_000_000
STATE = ROOT / '.tmp' / 'call-budget.json'
INLINE_SCRIPT = re.compile(r"\b(?:python|py|php|node)(?:\.exe)?\b[^\n|;]*?\s(?:-\s*<<|-c\s|-r\s)", re.I)  # heredoc / -c / -r
SERIAL_ESCALATE = 5  # read-only calls in a row → second note with their $ (once per turn)
SHOW_MAX_LINES = 60  # one-file grep: where.py --show output up to this size goes into the note (saves the Read range call)
SHOW_TIMEOUT = 4
BIG_RESULT_CHARS = 8_000  # Read / Grep / Glob / shell result above this (~2k tokens; was the shell-only threshold) → note (once per tool per turn)
GREP_CMD = re.compile(r'(?:^|\s)(?:grep|rg|Select-String)\b')
FILE_ARG = re.compile(r'''(?<![\w/.\\-])((?:[\w.:-]+[/\\])*[\w.-]+\.(?:php|html|js|css|py|md|json|sql))(?![\w])''')
QUOTED = re.compile(r'''(?:grep|rg|Select-String)\b[^'"]*?(['"])(.+?)\1''')


def literal(pattern):
    """Longest plain-text piece (≥ 3 chars) of a regex, usable as where.py --show text; '' if none."""
    parts = re.split(r'\\[|()nrtwsdbWSDB.]|[|()\[\]^$*+?{}\\]', pattern or '')
    best = max((p.strip() for p in parts), key=len, default='')
    return best if len(best) >= 3 and "'" not in best else ''


def grep_file(tool):
    """(path, text) when a read-only call greps ONE file: Grep with path = a file, or a shell grep / rg / Select-String
    part with exactly one file argument (where.py calls excluded). Else None."""
    name, inp = tool.get('name', ''), tool.get('input') or {}
    if name == 'Grep':
        path, pattern = str(inp.get('path') or ''), str(inp.get('pattern') or '')
    elif name in SHELLS:
        cmd = str(inp.get('command') or '')
        if 'where.py' in cmd:
            return None
        parts = [p for p in re.split(r'&&|;|\|\||\|', cmd) if GREP_CMD.search(p)]
        if len(parts) != 1:
            return None
        files = set(FILE_ARG.findall(parts[0]))
        if len(files) != 1:
            return None
        path = files.pop()
        m = QUOTED.search(parts[0])
        pattern = m.group(2) if m else ''
    else:
        return None
    if not Path(path).suffix or '*' in path:
        return None
    return path.replace('\\', '/'), literal(pattern)


def show_blocks(path, text):
    """`where.py --show <path> <text>` output when it is a block listing of at most SHOW_MAX_LINES lines, else ''."""
    import subprocess
    try:
        out = subprocess.run([sys.executable, str(ROOT / '.claude/promptclever/skills/where/scripts/where.py'), '--show', path, text],
                             cwd=ROOT, capture_output=True, text=True, encoding='utf-8', timeout=SHOW_TIMEOUT,
                             env={**__import__('os').environ, 'PYTHONIOENCODING': 'utf-8'}).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ''
    lines = out.splitlines()
    numbered = sum(bool(re.match(r'\s*\d+\t', l)) for l in lines)
    return out if numbered and len(lines) <= SHOW_MAX_LINES else ''


def result_chars(res):
    """Text size of a tool result (live tool_response or transcript tool_result content): strings summed recursively;
    images (type image / base64) count 0 — a screenshot Read is deliberate."""
    if isinstance(res, str):
        return len(res)
    if isinstance(res, list):
        return sum(result_chars(v) for v in res)
    if isinstance(res, dict):
        if res.get('type') == 'image' or 'base64' in res:
            return 0
        return sum(result_chars(v) for v in res.values())
    return 0


def big_result_tip(name, inp):
    """How this tool's result gets smaller next time; '' = tool not covered (Skill, Agent, Edit …)."""
    where = 'python .claude/promptclever/skills/where/scripts/where.py'
    if name == 'Read':
        f = Path(str(inp.get('file_path', ''))).name
        if inp.get('offset') or inp.get('limit'):
            return f"a narrower range of {f}: `{where} --show <file> <function|text>` (one block) or `--outline <file>` (line ranges)."
        if Path(f).suffix.lower() in BIG_READ_SUFFIXES:
            return f"`{where} --outline <file> [text]` (line ranges), then Read offset/limit of {f}."
        return f"Grep {f} (`-n`, `head_limit`) or Read offset/limit of the part needed."
    if name == 'Grep':
        return "`head_limit`, fewer `-A/-B/-C` lines, or `output_mode: files_with_matches` first, then content of the right file only."
    if name == 'Glob':
        return "a narrower pattern / path."
    if name in SHELLS:
        return ("narrow it in the same command (`| head -N`, `grep`, `cut -c1-200`, a where.py / pc_blocks.py block) "
                "or write it to a scratchpad file and read only the part needed.")
    return ''


def replay(n_files):
    """Past transcripts: how often the next call after a one-file grep reads that file again (the refile the
    grep note targets) and how many read-only calls serial runs spend past SERIAL_ESCALATE."""
    import glob
    import os
    from pc_costbench import read_rows
    from pc_config import projects_dir
    files = sorted(glob.glob(str(projects_dir() / '*.jsonl')),
                   key=os.path.getmtime)[-n_files:]
    g_n = g_hit = g_text = 0
    runs = past = 0
    past_cost = 0.0
    big_note, big_after = {}, {}  # per tool: notes, big results of that tool later in the same turn
    for f in files:
        rows = read_rows(f)
        starts = [i for i, r in enumerate(rows) if is_prompt(r)] + [len(rows)]
        for a, b in zip(starts, starts[1:]):
            steps, results = steps_of(rows[a:b])
            steps = [s for s in steps if s['tools']]
            noted = set()
            for s in steps:
                for t in s['tools']:
                    nm = t.get('name', '')
                    if not big_result_tip(nm, t.get('input') or {}):
                        continue
                    size = result_chars((results.get(t.get('id')) or {}).get('content'))
                    if size <= BIG_RESULT_CHARS:
                        continue
                    key = 'Shell' if nm in SHELLS else nm
                    if nm in noted:
                        big_after[key] = big_after.get(key, 0) + 1
                    else:
                        noted.add(nm)
                        big_note[key] = big_note.get(key, 0) + 1
            seen = set()
            for i, s in enumerate(steps):
                if not all(is_read_only(t) for t in s['tools']):
                    continue
                for t in s['tools']:
                    gf = grep_file(t)
                    if not gf or gf[0].lower() in seen:
                        continue
                    seen.add(gf[0].lower())
                    g_n += 1
                    g_text += bool(gf[1])
                    nxt = steps[i + 1] if i + 1 < len(steps) else None
                    if nxt and all(is_read_only(x) for x in nxt['tools']) and \
                            Path(gf[0]).name.lower() in {x.lower() for y in nxt['tools'] for x in read_targets(y)}:
                        g_hit += 1
            run = 0
            for s in steps + [{'tools': [{'name': 'Edit'}]}]:
                if all(is_read_only(t) for t in s['tools']):
                    run += 1
                    if run > SERIAL_ESCALATE:
                        past += 1
                        past_cost += step_cost(s)
                    continue
                runs += run >= SERIAL_ESCALATE
                run = 0
    print(f"{len(files)} transcripts")
    print(f"grep of one file: {g_n} (first per file per turn), with a usable text: {g_text}; "
          f"next call reads that file again: {g_hit} → note precision {g_hit / g_n * 100 if g_n else 0:.0f}%")
    print(f"serial runs ≥ {SERIAL_ESCALATE} read-only calls: {runs}; calls past the escalation point: {past} "
          f"(${past_cost:.2f}) = what the second note can save at most")
    print(f"big results > {BIG_RESULT_CHARS // 1000}k chars: notes per tool {big_note}; big results of the same tool later "
          f"in that turn (what the note targets) {big_after}")


def tail_rows(path):
    with open(path, 'rb') as f:
        f.seek(0, 2)
        size = f.tell()
        f.seek(max(0, size - TAIL_BYTES))
        data = f.read().decode('utf-8', 'replace')
    lines = data.split('\n')
    if size > TAIL_BYTES:
        lines = lines[1:]
    rows = []
    for line in lines:
        try:
            rows.append(json.loads(line))
        except ValueError:
            pass
    return rows


def save(state):
    try:
        STATE.write_text(json.dumps(dict(list(state.items())[-100:])), encoding='utf-8')
    except OSError:
        pass


def main():
    try:
        hook = json.loads(sys.stdin.buffer.read().decode('utf-8'))  # Windows pipe default = cp1252
        rows = tail_rows(hook['transcript_path'])
    except (ValueError, KeyError, OSError):
        return
    start = max((i for i, r in enumerate(rows) if is_prompt(r)), default=0)
    steps, results = steps_of(rows[start:])
    steps = [s for s in steps if s['tools']]
    n = len(steps)
    notes = []

    name, inp = hook.get('tool_name', ''), hook.get('tool_input') or {}
    path = str(inp.get('file_path', '')).replace('\\', '/').lower()
    if name == 'Read' and path:
        seen = False
        for s in steps[:-1]:
            for t in s['tools']:
                p = str((t.get('input') or {}).get('file_path', '')).replace('\\', '/').lower()
                if p == path:
                    seen = t.get('name') == 'Read' or (seen and t.get('name') not in EDITS)
        if seen:
            notes.append(f"{Path(path).name} was already read this turn and not edited since: reuse it.")
        elif not inp.get('offset') and not inp.get('limit') and Path(path).suffix in BIG_READ_SUFFIXES:
            try:
                n_lines = Path(inp['file_path']).read_bytes().count(b'\n')
            except OSError:
                n_lines = 0
            if n_lines > BIG_READ_LINES:
                notes.append(f"{Path(path).name}: whole file read ({n_lines} lines). Next time: "
                             f"`python .claude/promptclever/skills/where/scripts/where.py --outline <file> [text]` (line ranges), then Read offset/limit.")
    read_noted = bool(notes)  # reread / whole-file note already says it → no big-result note for this Read

    try:
        state = json.loads(STATE.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        state = {}
    sid = hook.get('session_id', '')
    key = f"{start}:{n}"
    run = 0
    for s in reversed(steps):
        if not all(is_read_only(t) for t in s['tools']):
            break
        run += 1
    serial_key = f"serial:{sid}:{start}"
    if run >= SERIAL_RUN and not state.get(serial_key):
        notes.append(f"{run} read-only calls in a row: put every remaining read (files, ranges, greps, git) "
                     "in ONE message (parallel calls) or ONE Bash call; a further read only for what those results reveal.")
        state[serial_key] = 1
        save(state)
    escalate_key = f"serial3:{sid}:{start}"
    if run >= SERIAL_ESCALATE and not state.get(escalate_key):
        cost = sum(step_cost(s) for s in steps[-run:])
        notes.append(f"{run} read-only calls in a row already (${cost:.2f}, each re-reads the whole context): stop, list "
                     "EVERYTHING still unknown, get it in ONE call; if what you have answers the request, reply now.")
        state[escalate_key] = 1
        save(state)
    if n and all(is_read_only(t) for t in steps[-1]['tools']):
        gf = grep_file({'name': name, 'input': inp})
        if gf and ((ROOT / gf[0]).is_file() or Path(gf[0]).is_file()):
            grep_key = f"grep:{sid}:{start}:{gf[0].lower()}"
            if not state.get(grep_key):
                where = 'python .claude/promptclever/skills/where/scripts/where.py'
                cmd = f"{where} --show {gf[0]} '{gf[1]}'" if gf[1] else f"{where} --outline {gf[0]}"
                code = show_blocks(gf[0], gf[1]) if gf[1] else ''
                if code:  # the next call (Read / sed range around the hits) is not needed any more
                    notes.append(f"Grep in {Path(gf[0]).name}: enclosing block of each hit (`{cmd}`), "
                                 f"no Read / sed range needed:\n{code}")
                else:
                    notes.append(f"Grep in {Path(gf[0]).name}: code around these hits → ONE call `{cmd}` "
                                 "(enclosing block of each hit), not a Read / sed range in the next call.")
                state[grep_key] = 1
                save(state)
    if name in EDITS:
        edit_key = f"edit:{sid}:{start}"
        split, gap = edit_runs(steps, results)
        edit_steps = [s for s in steps if any(t.get('name') in EDITS for t in s['tools'])]
        if (split or gap) and state.get(edit_key) != 'split':
            notes.append(f"Edits split over {len(edit_steps)} API calls this turn ({len(split) + len(gap)} avoidable): stop "
                         "editing piecemeal. List EVERY remaining change (all files), group it by file, send ALL the Edits "
                         "in ONE message; edit again only after a check (php -l / test / smoke) shows a need.")
            state[edit_key] = 'split'
            save(state)
        elif len(edit_steps) == 1 and not state.get(edit_key):
            read = {str((t.get('input') or {}).get('file_path', '')).lower() for s in steps for t in s['tools']
                    if t.get('name') == 'Read'}
            if sum(t.get('name') in EDITS for t in edit_steps[0]['tools']) == 1 and len(read) >= MULTI_READ:
                notes.append("Single Edit sent: if more changes are planned (this file or others), send ALL of them in the "
                             "NEXT ONE message, grouped by file (one Edit per spot, adjacent spots in one old_string).")
            state[edit_key] = 'first'
            save(state)
    editrun_key = f"editrun:{sid}:{start}"
    if name in SHELLS and n >= 2 and not state.get(editrun_key) and edit_then_run(steps[-2:], results):
        notes.append("Edit, then this command in a separate API call: next time send the Edits AND the check / run "
                     "(php -l, test, smoke, script) in ONE message: calls run in the order sent; a failed Edit only "
                     "makes the check run on the old file.")
        state[editrun_key] = 1
        save(state)
    if n >= 2 and all(is_read_only(t) for s in steps[-2:] for t in s['tools']):
        now, before = (set().union(*(read_targets(t) for t in s['tools'])) for s in steps[-2:][::-1])
        refile_key = f"refile:{sid}:{start}:{','.join(sorted(now))}"  # once per file set per turn
        if now and now <= before and not state.get(refile_key):
            notes.append(f"{', '.join(sorted(now))} again right after the last call: a function / block → `where.py --show "
                         "<file> <name>`; a text → `where.py --show <file> <text>` (block around each hit) — one call, "
                         "not grep -n then sed -n / Read range.")
            state[refile_key] = 1
            save(state)
    bigout_key = f"bigout:{sid}:{start}:{name}"
    tip = '' if read_noted else big_result_tip(name, inp)
    if tip and not state.get(bigout_key):
        size = result_chars(hook.get('tool_response'))
        if size > BIG_RESULT_CHARS:
            notes.append(f"{name} result {size // 1000}k chars (~{size // 4000}k tokens): it stays in the context and is "
                         f"re-read by every later call until /clear (output itself untouched). Next time: {tip}")
            state[bigout_key] = 1
            save(state)
    script_key = f"script:{sid}:{start}"
    if not state.get(script_key):
        for s in steps:
            for t in s['tools']:
                res = results.get(t.get('id')) or {}
                if t.get('name') in ('Bash', 'PowerShell') and res.get('is_error') \
                        and INLINE_SCRIPT.search(str((t.get('input') or {}).get('command', ''))):
                    notes.append("An inline script failed this turn: Write it ONCE to the scratchpad, fix it with Edit and "
                                 "rerun `python -I <file>`; never resend the whole script.")
                    state[script_key] = 1
                    save(state)
                    break
            if state.get(script_key):
                break
    if n in CHECKPOINTS and state.get(sid) != key:
        cost = sum(step_cost(s) for s in steps)
        ctx = int((steps[-1]['usage'].get('cache_read_input_tokens') or 0) / 1000)
        notes.append(f"call-budget: {n} calls this turn (~{ctx}k context each, ${cost:.2f} so far). "
                     "If what you have already answers the request, reply now; otherwise put every remaining "
                     "read / check in ONE call. Small error or question: 2 calls max, then ask.")
        state[sid] = key
        save(state)
    if notes:
        print(json.dumps({'hookSpecificOutput': {'hookEventName': 'PostToolUse', 'additionalContext': ' '.join(notes)}}))


if __name__ == '__main__':
    if '--replay' in sys.argv:
        sys.stdout.reconfigure(encoding='utf-8')
        replay(int(sys.argv[sys.argv.index('--last') + 1]) if '--last' in sys.argv else 150)
    else:
        main()
