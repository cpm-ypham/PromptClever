"""End-to-end A/B benchmark: real tasks run through `claude -p` with and without the PromptClever hooks.

  python .claude/promptclever/tools/pc_abbench.py run [--arms on,off] [--reps 3] [--task id,…] [--model sonnet]
                                                      [--jobs 2] [--budget 1.5] [--copy] [--keep] [--dry]
  python .claude/promptclever/tools/pc_abbench.py ctx [--arms on,off] [--reps 1] [--model sonnet]
  python .claude/promptclever/tools/pc_abbench.py report [--run ID|last] [--since YYYY-MM-DD] [--model sonnet] [--json]

Arms (env PC_SKIP read by .claude/hooks/promptclever-run.py, so only the PromptClever hooks change; CLAUDE.md,
rules, skills and project hooks stay): `on` = every hook · `off` = PC_SKIP=all · `-pc_shell` (any hook script name)
= every hook except that one, to judge one hook end to end · `nomd:<id>` = every hook, but the CLAUDE.md lines
marked `<!-- ab:<id> -->` removed (one instruction judged end to end; forces copies, see --copy) · `norule:<name>`
= every hook, but `.claude/rules/<name>.md` removed (one rule file judged end to end; forces copies).
run    each task × arm × rep: `claude -p <prompt> --output-format stream-json --verbose --model M --max-budget-usd B`,
       arms of one task/rep in parallel (--jobs). Read-only task: project root, Edit / Write / NotebookEdit denied.
       Task with `"edit": true`: fresh copy of `.claude`, `CLAUDE.md` + its `copy` paths in the system temp dir
       (outside the project, so no parent CLAUDE.md), Edit / Write allowed, verified there, removed (--keep = kept).
       --copy (automatic with a `nomd:` / `norule:` arm) = read-only tasks run in such a copy too, so every arm sees the same tree.
       `setup` [{"file", "replace": [old, new]}] = applied to the copy first (a planted bug for a debug task).
       Score = regex `keys` found in the final answer (case-insensitive) + `verify` checks passed, over their count.
       Row per run → .tmp/abbench/results.jsonl: wall s, $, turns, tool calls, tokens (input + cache write + cache
       read + output), score, hook context chars (attachment rows of the run's transcript), missed keys.
       The run's transcript is moved to .tmp/abbench/transcripts/ so pc_report / pc_costbench / /token stay clean.
ctx    "Reply with exactly OK." per arm: context tokens of that one call (input + cache write + cache read) and
       the hook context chars of SessionStart + UserPromptSubmit → .tmp/abbench/ctx.jsonl.
report per arm (one `run` id = one `run` call; --run last = newest; runs with error and $0 = claude -p never
       worked, e.g. a rate limit → left out, listed with their error text): runs, median / total wall s, total $,
       median turns / tool calls / tokens, score, Δ vs `off`;
       per task × arm medians; last ctx probe per arm.

Tasks: config `abbench.tasks` (default `.claude/abbench-tasks.json`):
  {"vars": {"php": ["python", ".claude/tools/local_env.py", "--get", "php"]},     # stdout → {php} in verify argv
   "tasks": [{"id": "x", "prompt": "…", "keys": {"name": "regex"},
              "edit": false, "copy": ["app/project"], "verify": [{"argv": ["{php}", "-l", "f.php"]},
                                                                  {"file": "f.php", "re": "regex"}]}]}
Cost = what `claude -p` reports (API list price; on a plan an API equivalent). n = reps per cell: small samples,
read medians and score together, never one number alone.
"""
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import pc_claude  # noqa: E402
import pc_config  # noqa: E402

sys.stdout.reconfigure(encoding='utf-8', errors='replace')
ROOT = pc_config.ROOT
OUT = ROOT / '.tmp' / 'abbench'
CTX_PROMPT = 'Reply with exactly OK.'
READ_TOOLS = 'Bash,Read,Grep,Glob,Skill'
COPY_SKIP = shutil.ignore_patterns('.git', '.tmp', '__pycache__', 'node_modules', 'media')
TIMEOUT = 1500
COPY_ARMS = ('nomd:', 'norule:')  # arms that change the instruction files → always run in a copy


def opt(argv, name, default=None):
    return argv[argv.index(name) + 1] if name in argv and argv.index(name) + 1 < len(argv) else default


def safe(arm):
    """Arm as a file-name part (`nomd:turns` → `nomd_turns`; `:` is invalid in Windows paths)."""
    return re.sub(r'[^\w.-]', '_', arm)


def arm_env(arm):
    env = dict(os.environ)
    env.pop('CLAUDECODE', None)  # a nested claude -p refuses to start inside a Claude Code session otherwise
    env['PC_SKIP'] = 'all' if arm == 'off' else arm[1:] if arm.startswith('-') else ''  # on / nomd:<id> → ''
    # Inherited CLAUDE_CODE_ENTRYPOINT=claude-vscode made every run start a detached suggest server (never stopped)
    env['PC_PROMPT_AUTOSTART'] = env['PC_PROMPT_PATCH'] = '0'
    return env


def load_tasks():
    path = ROOT / pc_config.get('abbench.tasks', '.claude/abbench-tasks.json')
    data = json.loads(path.read_text(encoding='utf-8'))
    tvars = {}
    for name, argv in (data.get('vars') or {}).items():
        r = subprocess.run(argv, cwd=ROOT, capture_output=True, text=True, encoding='utf-8')
        tvars[name] = r.stdout.strip()
    return data['tasks'], tvars


def hook_chars(transcript):
    """Chars hooks added to the model's context in one transcript: rendered content of the hook_* attachment rows."""
    total = 0
    for row in pc_claude.read_rows(transcript, types=('attachment',)):
        if str((row.get('attachment') or {}).get('type', '')).startswith('hook_'):
            total += sum(len(r.get('content') or '') for r in row.get('rendered') or [] if isinstance(r, dict))
    return total


def stash_transcript(cwd, sid, tag):
    """Move the run's transcript (+ its subagent folder) out of the project's transcript folder; return new path."""
    if not sid:
        return None
    src_dir = pc_claude.projects_root() / pc_claude.project_slug(cwd)
    dst = OUT / 'transcripts'
    dst.mkdir(parents=True, exist_ok=True)
    moved = None
    for src in (src_dir / f'{sid}.jsonl', src_dir / sid):
        if src.exists():
            target = dst / f'{tag}-{src.name}'
            shutil.move(str(src), str(target))
            moved = moved or (target if target.suffix == '.jsonl' else None)
    if Path(cwd) != ROOT and src_dir.is_dir() and not any(p.is_file() for p in src_dir.rglob('*')):
        shutil.rmtree(src_dir)  # temp copy's project folder: only empty dirs (memory/) left
    return moved


def claude(prompt, cwd, arm, model, budget, tools, deny):
    cmd = [shutil.which('claude') or 'claude', '-p', prompt, '--output-format', 'stream-json', '--verbose', '--model', model,
           '--max-budget-usd', str(budget), '--allowedTools', tools]
    if deny:
        cmd += ['--disallowedTools', deny]
    t0 = time.time()
    try:
        p = subprocess.run(cmd, cwd=cwd, env=arm_env(arm), capture_output=True, text=True, encoding='utf-8',
                           errors='replace', timeout=TIMEOUT)
        lines = p.stdout.splitlines()
    except subprocess.TimeoutExpired as e:
        lines = (e.stdout or '').splitlines() if isinstance(e.stdout, str) else []
    wall = time.time() - t0
    sid, result, calls = None, {}, 0
    for line in lines:
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        sid = sid or ev.get('session_id')
        if ev.get('type') == 'assistant':
            calls += sum(1 for c in (ev.get('message') or {}).get('content') or [] if c.get('type') == 'tool_use')
        elif ev.get('type') == 'result':
            result = ev
    u = result.get('usage') or {}
    ctx = u.get('input_tokens', 0) + u.get('cache_creation_input_tokens', 0) + u.get('cache_read_input_tokens', 0)
    return {'sid': sid, 'wall_s': round(wall, 1), 'cost': round(result.get('total_cost_usd') or 0, 4),
            'turns': result.get('num_turns', 0), 'tool_calls': calls, 'ctx_tokens': ctx,
            'tokens': ctx + u.get('output_tokens', 0), 'error': bool(result.get('is_error')) or not result,
            'error_text': '' if result and not result.get('is_error') else
            (str(result.get('result') or result.get('subtype') or '') or (p.stderr if 'p' in locals() else 'timeout'))[:300],
            'answer': result.get('result') or ''}


def check(task, answer, work, tvars):
    missed, total = [], 0
    for name, rx in (task.get('keys') or {}).items():
        total += 1
        if not re.search(rx, answer, re.I | re.S):
            missed.append(name)
    for i, v in enumerate(task.get('verify') or []):
        total += 1
        name = v.get('name') or f'verify{i + 1}'
        if 'argv' in v:
            argv = [a.format(**tvars) for a in v['argv']]
            ok = subprocess.run(argv, cwd=work, capture_output=True).returncode == 0
        else:
            f = Path(work) / v['file']
            text = f.read_text(encoding='utf-8', errors='replace') if f.is_file() else ''
            ok = bool(re.search(v['re'], text, re.M)) if 're' in v else not re.search(v['not'], text, re.M)
        if not ok:
            missed.append(name)
    return total - len(missed), total, missed


def copy_file(src, dst):
    """copy2 that skips a file gone since the listing (an editor's atomic-save temp file in another session)."""
    try:
        return shutil.copy2(src, dst)
    except FileNotFoundError:
        return dst


def make_copy(task, work):
    """`.claude`, CLAUDE.md, config `abbench.copy_always` (globs: what the project's checks need, e.g. the generated
    module rule copies, so /verify on Stop does not fail on a partial tree) + the task's `copy` paths."""
    shutil.rmtree(work, ignore_errors=True)
    rels = ['.claude', 'CLAUDE.md'] + list(task.get('copy') or [])
    for pattern in pc_config.get('abbench.copy_always', []):
        rels += [p.relative_to(ROOT).as_posix() for p in sorted(ROOT.glob(pattern))]
    for rel in rels:
        src, dst = ROOT / rel, work / rel
        if src.is_dir() and not dst.exists():
            shutil.copytree(src, dst, ignore=COPY_SKIP, copy_function=copy_file)
        elif src.is_dir():
            shutil.copytree(src, dst, ignore=COPY_SKIP, dirs_exist_ok=True, copy_function=copy_file)
        elif src.is_file():
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)


def run_one(task, arm, rep, model, budget, keep, tvars, copy_all=False, run_id=''):
    work = ROOT
    copied = bool(task.get('edit') or copy_all or arm.startswith(COPY_ARMS))
    if copied:
        work = Path(tempfile.gettempdir()) / 'pc_abbench' / f"{task['id']}-{safe(arm)}-{rep}-{os.getpid()}"
        make_copy(task, work)
        if arm.startswith('norule:'):
            rule = work / '.claude' / 'rules' / f'{arm[7:]}.md'
            if not rule.is_file():
                raise SystemExit(f'arm {arm}: no rule file .claude/rules/{arm[7:]}.md')
            rule.unlink()
        if arm.startswith('nomd:'):
            md = work / 'CLAUDE.md'
            mark = f'<!-- ab:{arm[5:]} -->'
            md.write_text(''.join(x for x in md.read_text(encoding='utf-8').splitlines(True) if mark not in x),
                          encoding='utf-8')
        for s in task.get('setup') or []:
            f = work / s['file']
            text = f.read_text(encoding='utf-8')
            if s['replace'][0] not in text:
                raise SystemExit(f"setup of {task['id']}: text not found in {s['file']}")
            f.write_text(text.replace(s['replace'][0], s['replace'][1], 1), encoding='utf-8', newline='')
    tools =READ_TOOLS + (',Edit,Write' if task.get('edit') else '')
    r = claude(task['prompt'], work, arm, model, budget, tools, '' if task.get('edit') else 'Edit,Write,NotebookEdit')
    score, total, missed = check(task, r.pop('answer'), work, tvars)
    tr = stash_transcript(work, r['sid'], f"{task['id']}-{safe(arm)}-{rep}")
    if copied and not keep:
        shutil.rmtree(work, ignore_errors=True)
    row = {'ts': time.strftime('%Y-%m-%dT%H:%M:%S'), 'run': run_id, 'model': model, 'task': task['id'], 'arm': arm, 'rep': rep,
           **r, 'score': score, 'of': total, 'missed': missed, 'hook_chars': hook_chars(tr) if tr else None}
    print(f"{task['id']:<18} {arm:<10} rep {rep}  {row['wall_s']:>6}s  ${row['cost']:<7} turns {row['turns']:<3} "
          f"calls {row['tool_calls']:<3} score {score}/{total}{'  ERROR' if row['error'] else ''}"
          f"{'  missed ' + ','.join(missed) if missed else ''}", flush=True)
    return row


def append(name, rows):
    OUT.mkdir(parents=True, exist_ok=True)
    with open(OUT / name, 'a', encoding='utf-8') as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + '\n')


def cmd_run(argv):
    arms = opt(argv, '--arms', 'on,off').split(',')
    reps = int(opt(argv, '--reps', '3'))
    model = opt(argv, '--model', pc_config.get('abbench.model', 'sonnet'))
    budget = float(opt(argv, '--budget', '1.5'))
    tasks, tvars = load_tasks()
    only = opt(argv, '--task')
    if only:
        tasks = [t for t in tasks if t['id'] in only.split(',')]
    plan = [(t, a, rep) for rep in range(1, reps + 1) for t in tasks for a in arms]
    print(f'{len(tasks)} task(s) × {len(arms)} arm(s) × {reps} rep(s) = {len(plan)} run(s), model {model}, '
          f'max ${budget}/run')
    copy_all = '--copy' in argv or any(a.startswith(COPY_ARMS) for a in arms)
    run_id = time.strftime('%Y%m%d-%H%M%S')
    if '--dry' in argv:
        for t, a, rep in plan:
            print(f"  {t['id']} {a} rep {rep}{' (edit)' if t.get('edit') else ''}"
                  f"{' copy ' + ','.join(t.get('copy') or []) if t.get('edit') or copy_all else ''}")
        return 0
    with ThreadPoolExecutor(int(opt(argv, '--jobs', '2'))) as ex:
        for row in ex.map(lambda p: run_one(*p, model, budget, '--keep' in argv, tvars, copy_all, run_id), plan):
            append('results.jsonl', [row])
    return cmd_report(['--run', run_id])


def cmd_ctx(argv):
    arms = opt(argv, '--arms', 'on,off').split(',')
    model = opt(argv, '--model', pc_config.get('abbench.model', 'sonnet'))
    rows = []
    for rep in range(1, int(opt(argv, '--reps', '1')) + 1):
        for arm in arms:
            r = claude(CTX_PROMPT, ROOT, arm, model, 0.5, READ_TOOLS, '')
            tr = stash_transcript(ROOT, r['sid'], f'ctx-{safe(arm)}-{rep}')
            row = {'ts': time.strftime('%Y-%m-%dT%H:%M:%S'), 'model': model, 'arm': arm, 'ctx_tokens': r['ctx_tokens'],
                   'cost': r['cost'], 'hook_chars': hook_chars(tr) if tr else None, 'answer': r['answer'][:40]}
            rows.append(row)
            print(f"{arm:<10} context {row['ctx_tokens']:>7,} tokens  ${row['cost']:<7} hook context "
                  f"{row['hook_chars'] or 0:,} chars", flush=True)
    append('ctx.jsonl', rows)
    return 0


def read_jsonl(name):
    path = OUT / name
    if not path.is_file():
        return []
    return [json.loads(x) for x in path.read_text(encoding='utf-8').splitlines() if x.strip()]


def med(xs):
    return round(statistics.median(xs), 1) if xs else 0


def cmd_report(argv):
    since, model, run = opt(argv, '--since', ''), opt(argv, '--model'), opt(argv, '--run')
    rows = [r for r in read_jsonl('results.jsonl') if r['ts'] >= since and (not model or r['model'] == model)]
    if run == 'last':
        run = max((r.get('run', '') for r in rows), default='')
    if run:
        rows = [r for r in rows if r.get('run') == run]
    # error with $0 = claude -p never worked (rate / usage limit, crash): not a result of the arm → left out, counted
    dead = [r for r in rows if r['error'] and not r['cost']]
    rows = [r for r in rows if not (r['error'] and not r['cost'])]
    if dead:
        reasons = sorted({(r.get('error_text') or '?')[:80] for r in dead})
        print(f"{len(dead)} run(s) left out (error, $0): {'; '.join(reasons)}")
    ctx = [r for r in read_jsonl('ctx.jsonl') if r['ts'] >= since and (not model or r['model'] == model)]
    arms = {}
    for r in rows:
        arms.setdefault(r['arm'], []).append(r)
    summary = {}
    for arm, rs in arms.items():
        summary[arm] = {'runs': len(rs), 'wall_med': med([r['wall_s'] for r in rs]),
                        'wall_sum': round(sum(r['wall_s'] for r in rs)), 'cost_sum': round(sum(r['cost'] for r in rs), 2),
                        'turns_med': med([r['turns'] for r in rs]), 'calls_med': med([r['tool_calls'] for r in rs]),
                        'tokens_med': med([r['tokens'] for r in rs]), 'score': sum(r['score'] for r in rs),
                        'of': sum(r['of'] for r in rs), 'errors': sum(1 for r in rs if r['error']),
                        'hook_chars_med': med([r['hook_chars'] or 0 for r in rs])}
    last_ctx = {}
    for r in ctx:
        last_ctx[r['arm']] = r
    if '--json' in argv:
        print(json.dumps({'arms': summary, 'ctx': last_ctx}, indent=1))
        return 0
    if not summary and not last_ctx:
        print('no results yet: run `pc_abbench.py run` / `ctx` first')
        return 0
    base = summary.get('off')
    print(f"A/B benchmark ({len(rows)} run(s){', model ' + model if model else ''}{', since ' + since if since else ''})")
    print(f"{'arm':<12}{'runs':>5}{'wall med s':>11}{'wall Σ s':>9}{'$ Σ':>8}{'turns med':>10}{'calls med':>10}"
          f"{'tokens med':>12}{'score':>9}{'hook chars':>11}  Δ vs off (wall Σ / $ Σ)")
    for arm, s in sorted(summary.items()):
        d = ''
        if base and arm != 'off' and base['wall_sum'] and base['cost_sum']:
            d = (f"{(s['wall_sum'] / base['wall_sum'] - 1) * 100:+.0f}% / "
                 f"{(s['cost_sum'] / base['cost_sum'] - 1) * 100:+.0f}%")
        print(f"{arm:<12}{s['runs']:>5}{s['wall_med']:>11}{s['wall_sum']:>9}{s['cost_sum']:>8}{s['turns_med']:>10}"
              f"{s['calls_med']:>10}{s['tokens_med']:>12,.0f}{str(s['score']) + '/' + str(s['of']):>9}"
              f"{s['hook_chars_med']:>11,.0f}  {d}{'  errors ' + str(s['errors']) if s['errors'] else ''}")
    tasks = sorted({r['task'] for r in rows})
    if tasks:
        print(f"\n{'task':<18}{'arm':<12}{'n':>3}{'wall med':>9}{'$ med':>8}{'calls med':>10}{'score':>8}  missed")
        for t in tasks:
            for arm in sorted(arms):
                rs = [r for r in arms[arm] if r['task'] == t]
                if rs:
                    missed = sorted({m for r in rs for m in r['missed']})
                    print(f"{t:<18}{arm:<12}{len(rs):>3}{med([r['wall_s'] for r in rs]):>9}"
                          f"{med([r['cost'] for r in rs]):>8}{med([r['tool_calls'] for r in rs]):>10}"
                          f"{str(sum(r['score'] for r in rs)) + '/' + str(sum(r['of'] for r in rs)):>8}  {','.join(missed)}")
    if last_ctx:
        print(f'\n"{CTX_PROMPT}" (context of one call, last probe per arm):')
        off = last_ctx.get('off', {}).get('ctx_tokens')
        for arm, r in sorted(last_ctx.items()):
            d = f"  {r['ctx_tokens'] - off:+,} vs off" if off and arm != 'off' else ''
            print(f"  {arm:<10} {r['ctx_tokens']:>7,} tokens  ${r['cost']}  hook context {r['hook_chars'] or 0:,} chars{d}")
    return 0


def main(argv):
    if not argv or '-h' in argv or '--help' in argv:  # `run --help` used to start a full paid run
        print(__doc__)
        return 0
    return {'run': cmd_run, 'ctx': cmd_ctx, 'report': cmd_report}.get(argv[0], lambda a: print(__doc__) or 2)(argv[1:])


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
