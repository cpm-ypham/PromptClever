"""Hook latency as Claude Code measured it: the `durationMs` of every hook run recorded in the project's transcripts.

  python .claude/promptclever/tools/pc_hooktime.py [--days 14] [--all] [--json]

Per hook (command, shortened to its script + args): runs, median, P95 ms.
Per event: hooks of one event run in parallel, so one tool call waits for the slowest of its group
(group = same event + toolUseID); median / P95 of that wall time.
Per prompt (user turn, from a typed prompt to the next): sum of the group wall times = time the hooks added to
the turn; mean / median / P95, plus the same per tool call (PreToolUse + PostToolUse groups of one call).
Default: PromptClever hooks only (command contains `promptclever`); --all = every hook of the project.
Counted prompts = those with at least one timed hook (older transcripts have no durationMs).
Limit (Claude Code 2.1, checked 2026-12-07): a run is recorded only when the hook printed something, so the fast
silent path of a hook is missing: per-hook numbers lean slow, per-call / per-prompt sums lean low. The silent path
is covered by tests/run.py (P95 of every hook on fixtures).
Budget: per-prompt P95 > config `hooktime.max_prompt_ms` (default 4000) → OVER line. Context: chars each hook added to
the model (rendered hook output; complete, a silent run adds nothing), per prompt and SessionStart per session.
Transcripts read through tools/pc_claude.py (main sessions of this project, last --days days).
"""
import json
import re
import sys
import time
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import pc_claude  # noqa: E402
import pc_config  # noqa: E402

sys.stdout.reconfigure(encoding='utf-8', errors='replace')
ROOT = pc_config.ROOT
MAX_PROMPT_MS = 4000  # hook time a prompt may add (P95); over → hooks without an end-to-end gain go (pc_abbench.py)
CHARS_PER_TOKEN = 2.4  # same calibration as pc_baseline.py
SCRIPT =re.compile(r'([\w.-]+\.(?:py|js|php|sh|ps1))"?((?:\s+[\w-]+)*)')


def label(cmd):
    """Script name + its plain args: `pc_router.py tool`, `promptclever-where-hint.py`."""
    hits = SCRIPT.findall(cmd or '')
    if not hits:
        return (cmd or '?')[:40]
    name, args = hits[-1]
    return (name + args).strip()


def pct(xs, q):
    if not xs:
        return 0
    xs = sorted(xs)
    return round(xs[min(len(xs) - 1, int(round(q * (len(xs) - 1))))])


def collect(days, only_pc):
    since = time.time() - days * 86400
    per_hook = defaultdict(list)       # label -> [ms]
    groups = defaultdict(int)          # (session, event, toolUseID) -> wall ms (max of the parallel hooks)
    group_turn = {}                    # same key -> (session, turn index)
    turns = set()
    timed = set()                      # prompts with at least one timed hook
    for path in pc_claude.transcripts(pc_claude.projects_dir(ROOT)):
        if path.stat().st_mtime < since:
            break
        turn = 0
        for row in pc_claude.read_rows(path, types=('user', 'attachment')):
            if row.get('type') == 'user':
                if pc_claude.is_prompt(row):
                    turn += 1
                    turns.add((path.stem, turn))
                continue
            a = row.get('attachment') or {}
            ms = a.get('durationMs')
            if not str(a.get('type', '')).startswith('hook_') or not isinstance(ms, (int, float)) or not turn:
                continue
            cmd = a.get('command') or ''
            if only_pc and 'promptclever' not in cmd:
                continue
            per_hook[f"{a.get('hookEvent', '?')}  {label(cmd)}"].append(ms)
            key = (path.stem, a.get('hookEvent', '?'), a.get('toolUseID') or row.get('uuid'))
            groups[key] = max(groups[key], ms)
            group_turn[key] = (path.stem, turn)
            timed.add((path.stem, turn))
    return per_hook, groups, group_turn, turns & timed


def context(days, only_pc):
    """Chars hooks add to the model's context (rendered text of hook_* attachment rows; recorded whenever a hook
    printed, so complete unlike durationMs): per hook, per prompt, SessionStart per session."""
    since = time.time() - days * 86400
    per_hook = defaultdict(list)
    per_turn = defaultdict(int)
    start = []
    for path in pc_claude.transcripts(pc_claude.projects_dir(ROOT)):
        if path.stat().st_mtime < since:
            break
        turn, first = 0, 0
        rows = pc_claude.read_rows(path, types=('user', 'attachment'))
        # hook_additional_context rows carry no command: its hook = the hook_success row of the same call whose
        # stdout holds additionalContext (several → joined label)
        owner = defaultdict(list)
        for row in rows:
            a = row.get('attachment') or {}
            if a.get('command') and 'additionalContext' in (a.get('stdout') or ''):
                owner[(a.get('toolUseID'), a.get('hookEvent'))].append(a['command'])
        for row in rows:
            if row.get('type') == 'user':
                if pc_claude.is_prompt(row):
                    turn += 1
                    per_turn[(path.stem, turn)] += 0
                continue
            a = row.get('attachment') or {}
            if not str(a.get('type', '')).startswith('hook_'):
                continue
            cmds = [a['command']] if a.get('command') else owner.get((a.get('toolUseID'), a.get('hookEvent'))) or ['?']
            if only_pc and not any('promptclever' in c for c in cmds):
                continue
            chars = sum(len(r.get('content') or '') for r in row.get('rendered') or [] if isinstance(r, dict))
            if not chars:
                continue
            per_hook[f"{a.get('hookEvent', '?')}  {' + '.join(sorted({label(c) for c in cmds}))}"].append(chars)
            if turn:
                per_turn[(path.stem, turn)] += chars
            else:
                first += chars
        if turn:
            start.append(first)
    return per_hook, list(per_turn.values()), start


def main(argv):
    days = int(argv[argv.index('--days') + 1]) if '--days' in argv else 14
    only_pc = '--all' not in argv
    per_hook, groups, group_turn, turns = collect(days, only_pc)
    by_event = defaultdict(list)
    turn_ms = defaultdict(float)
    call_ms = defaultdict(float)
    for (sid, event, tid), ms in groups.items():
        by_event[event].append(ms)
        turn_ms[group_turn[(sid, event, tid)]] += ms
        if event in ('PreToolUse', 'PostToolUse'):
            call_ms[(sid, tid)] += ms
    per_turn = [turn_ms.get(t, 0) for t in turns]
    out = {
        'days': days, 'scope': 'promptclever' if only_pc else 'all', 'prompts': len(turns), 'tool_calls': len(call_ms),
        'hooks': {k: {'runs': len(v), 'median_ms': pct(v, .5), 'p95_ms': pct(v, .95)} for k, v in sorted(per_hook.items())},
        'events': {k: {'groups': len(v), 'median_ms': pct(v, .5), 'p95_ms': pct(v, .95)} for k, v in sorted(by_event.items())},
        'per_call_ms': {'mean': round(sum(call_ms.values()) / len(call_ms)) if call_ms else 0,
                        'median': pct(list(call_ms.values()), .5), 'p95': pct(list(call_ms.values()), .95)},
        'per_prompt_ms': {'mean': round(sum(per_turn) / len(per_turn)) if per_turn else 0,
                          'median': pct(per_turn, .5), 'p95': pct(per_turn, .95)},
    }
    budget = pc_config.get('hooktime.max_prompt_ms', MAX_PROMPT_MS)
    out['budget_ms'] = budget
    out['over_budget'] = bool(per_turn) and out['per_prompt_ms']['p95'] > budget
    c_hook, c_turn, c_start = context(days, only_pc)
    out['context_chars'] = {
        'hooks': {k: {'outputs': len(v), 'mean': round(sum(v) / len(v)), 'total': sum(v)} for k, v in sorted(c_hook.items())},
        'per_prompt': {'prompts': len(c_turn), 'mean': round(sum(c_turn) / len(c_turn)) if c_turn else 0,
                       'median': pct(c_turn, .5), 'p95': pct(c_turn, .95)},
        'session_start_median': pct(c_start, .5)}
    if '--json' in argv:
        print(json.dumps(out, indent=1))
        return 0
    if not turns:
        print(f'no prompts with hook timings in the last {days} day(s)')
        return 0
    print(f"Hook latency, last {days} day(s), {out['scope']} hooks: {len(turns)} prompt(s), {len(call_ms)} tool call(s)")
    w = max(len(k) for k in out['hooks'])
    print(f"{'hook':<{w}}  runs  median   P95 ms")
    for k, v in sorted(out['hooks'].items(), key=lambda kv: -kv[1]['p95_ms']):
        print(f"{k:<{w}}  {v['runs']:>4}  {v['median_ms']:>6}  {v['p95_ms']:>6}")
    print('\nevent (parallel group = slowest hook)   groups  median   P95 ms')
    for k, v in out['events'].items():
        print(f"{k:<39}  {v['groups']:>6}  {v['median_ms']:>6}  {v['p95_ms']:>6}")
    c, t = out['per_call_ms'], out['per_prompt_ms']
    print(f"\nper tool call (Pre + Post): mean {c['mean']} · median {c['median']} · P95 {c['p95']} ms")
    print(f"per prompt (all hooks of the turn): mean {t['mean']} · median {t['median']} · P95 {t['p95']} ms")
    print(f"budget {budget} ms / prompt (config hooktime.max_prompt_ms): P95 {t['p95']} ms → "
          + ('OVER: the slowest hooks above → log mode / async / removed, unless `pc_abbench.py run --arms on,-<hook>` '
             'shows a clear gain' if out['over_budget'] else 'ok'))
    cc = out['context_chars']
    if cc['hooks']:
        print(f"\nhook context added to the model (chars, ~tokens = chars / {CHARS_PER_TOKEN})   outputs    mean    total")
        w = max(len(k) for k in cc['hooks'])
        for k, v in sorted(cc['hooks'].items(), key=lambda kv: -kv[1]['total']):
            print(f"{k:<{w}}  {v['outputs']:>7}  {v['mean']:>6}  {v['total']:>7}")
        p = cc['per_prompt']
        print(f"per prompt: mean {p['mean']} · median {p['median']} · P95 {p['p95']} chars "
              f"(~{round(p['mean'] / CHARS_PER_TOKEN)} tokens mean, re-read by every later call of the session); "
              f"SessionStart median {cc['session_start_median']} chars / session")
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
