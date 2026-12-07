"""Tool usage statistics of Claude Code in this project: calls, errors, time and token / $ cost per tool.

Reads the transcripts (~/.claude/projects/<project>/*.jsonl, subagents in <session>/subagents/*.jsonl).
Per tool call:
  time     = tool_result timestamp - tool_use timestamp (includes the wait for a permission prompt;
             parallel calls overlap, so the sum can exceed wall-clock time)
  tokens   = tokens the call adds to the context: its arguments (written by the model) + its result.
             Measured: context of the next API call - context of the calling API call - its output,
             split between the results of that batch by their size; fallback chars / 4.
  carried  = those tokens x every later API call of the same thread (until /clear or compaction)
  cost $   = arguments as output + result written to cache once (1 h = 2x input) + cache reads while carried.
             API list price (pc_costbench.PRICES), not the plan bill; compare tools with it.

  python .claude/promptclever/skills/tool/scripts/tool.py                 # last 7 days, main + subagents
  python .claude/promptclever/skills/tool/scripts/tool.py --days 30
  python .claude/promptclever/skills/tool/scripts/tool.py --from 2026-11-19 --to 2026-11-25   # local dates, both inclusive
  python .claude/promptclever/skills/tool/scripts/tool.py --session current   # newest session (or an id prefix)
  python .claude/promptclever/skills/tool/scripts/tool.py --tool Bash --top 20 # one tool, more labels
  python .claude/promptclever/skills/tool/scripts/tool.py --json
"""
import argparse
import json
import re
import statistics
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = next((p.parent for p in Path(__file__).resolve().parents if p.name == '.claude'), Path.cwd())
sys.path.insert(0, str(ROOT / '.claude' / 'promptclever' / 'tools'))
from pc_costbench import calls_of, ctx, parse_ts, price, read_rows  # noqa: E402

IMAGE_TOK = 1_500   # rough tokens of an image block in a tool result


def project_dir():
    import pc_claude  # Claude Code file layout lives only there (tools/ on sys.path)
    return pc_claude.projects_dir(ROOT)


def label(name, inp):
    """Groupable label: file name, first command words, pattern, skill / agent type."""
    if name in ('Read', 'Edit', 'Write', 'NotebookEdit'):
        return f"{name} {Path(str(inp.get('file_path') or inp.get('notebook_path') or '')).name}"
    if name in ('Bash', 'PowerShell'):
        cmd = str(inp.get('command', ''))
        # drop leading `cd dir;` / `export X=..;` / `X=..` so the command itself names the group
        prev = None
        while prev != cmd:
            prev = cmd
            cmd = re.sub(r'^\s*(cd\s+\S+|export\s+\w+=\S*|\$env:\w+\s*=\s*\S+)\s*(&&|;|\n)\s*', '', cmd)
            cmd = re.sub(r'^\s*\w+=\S+\s+', '', cmd)
        return f"{name} {' '.join(cmd.split()[:2])[:50]}"
    if name == 'Grep':
        return f"Grep {str(inp.get('pattern', ''))[:30]}"
    if name == 'Glob':
        return f"Glob {str(inp.get('pattern', ''))[:30]}"
    if name == 'Skill':
        return f"Skill {inp.get('skill', '')}"
    if name == 'Agent':
        return f"Agent {inp.get('subagent_type') or 'general-purpose'}"
    return name


def result_size(content):
    """(chars, image tokens) of a tool_result content."""
    if isinstance(content, str):
        return len(content), 0
    chars = img = 0
    for c in content or []:
        if isinstance(c, dict):
            if c.get('type') == 'image':
                img += IMAGE_TOK
            else:
                chars += len(str(c.get('text', '')))
    return chars, img


def thread(path, since, kind):
    """Tool call records of one transcript file (main session or one subagent)."""
    rows = read_rows(path, ('user', 'assistant', 'system'))
    calls = calls_of(rows)
    for c in calls:
        c['_t'] = parse_ts(c['ts'])
    # API call id of each assistant row, and compaction boundaries
    uses, results, resets = {}, {}, []
    msg_of_use = {}
    for row in rows:
        t = row.get('type')
        if t == 'system' and row.get('subtype') == 'compact_boundary':
            resets.append(parse_ts(row.get('timestamp')))
            continue
        msg = row.get('message') or {}
        content = msg.get('content')
        if not isinstance(content, list):
            continue
        if t == 'assistant':
            for b in content:
                if isinstance(b, dict) and b.get('type') == 'tool_use':
                    uses[b['id']] = {'name': b.get('name', '?'), 'input': b.get('input') or {},
                                     'ts': parse_ts(row.get('timestamp')), 'model': msg.get('model', '')}
                    msg_of_use[b['id']] = msg.get('id')
        elif t == 'user':
            for b in content:
                if isinstance(b, dict) and b.get('type') == 'tool_result':
                    chars, img = result_size(b.get('content'))
                    results[b.get('tool_use_id')] = {'ts': parse_ts(row.get('timestamp')), 'chars': chars,
                                                     'img': img, 'error': bool(b.get('is_error'))}
    call_by_msg = {}
    for row in rows:
        msg = row.get('message') or {}
        if row.get('type') == 'assistant' and msg.get('id'):
            call_by_msg.setdefault(msg['id'], parse_ts(row.get('timestamp')))
    # calls_of drops ids; rebuild a msg id → call map by first timestamp
    calls_sorted = sorted(calls, key=lambda c: c['_t'] or datetime.min.replace(tzinfo=timezone.utc))
    times = [c['_t'] for c in calls_sorted]

    def call_at(ts):
        """Index of the API call whose first row has timestamp ts (closest at or before)."""
        best = None
        for i, t in enumerate(times):
            if t and ts and t <= ts:
                best = i
            elif best is not None:
                break
        return best

    def next_call(ts):
        for i, t in enumerate(times):
            if t and ts and t > ts:
                return i
        return None

    def calls_until_reset(i):
        if i is None:
            return 0
        start = times[i]
        stop = min((r for r in resets if r and start and r > start), default=None)
        return sum(1 for t in times[i:] if t and (stop is None or t < stop))

    # group the uses of one API call (a batch of parallel tool calls)
    batches = defaultdict(list)
    for uid, u in uses.items():
        if uid in results and u['ts'] and u['ts'] >= since:
            batches[msg_of_use.get(uid)].append(uid)
    out = []
    for mid, uids in batches.items():
        i = call_at(call_by_msg.get(mid))
        last_res = max(results[u]['ts'] for u in uids if results[u]['ts'])
        j = next_call(last_res)
        arg_tok = {u: len(json.dumps(uses[u]['input'], ensure_ascii=False)) // 4 for u in uids}
        est = {u: results[u]['chars'] // 4 + results[u]['img'] for u in uids}
        measured = None
        if i is not None and j is not None:
            delta = ctx(calls_sorted[j]) - ctx(calls_sorted[i]) - calls_sorted[i]['out']
            if delta > 0 and not any(i_t and calls_sorted[i]['_t'] < i_t <= calls_sorted[j]['_t'] for i_t in resets):
                measured = delta
        total_est = sum(est.values()) or 1
        n_carry = calls_until_reset(j)
        for u in uids:
            use, res = uses[u], results[u]
            tok = round(measured * est[u] / total_est) if measured is not None else est[u]
            ctx_tok = tok + arg_tok[u]
            p_in, p_out, p_cr = price(use['model'])
            cost = (arg_tok[u] * p_out + tok * p_in * 2 + ctx_tok * p_cr * max(n_carry - 1, 0)) / 1_000_000
            sec = (res['ts'] - use['ts']).total_seconds() if res['ts'] and use['ts'] else 0.0
            out.append({'tool': use['name'], 'label': label(use['name'], use['input']), 'kind': kind,
                        'sec': max(sec, 0.0), 'tok': ctx_tok, 'carried': ctx_tok * n_carry, 'cost': cost,
                        'error': res['error'], 'measured': measured is not None, 'ts': use['ts'],
                        'session': path.stem if kind == 'main' else path.parent.parent.name})
    return out


def files(directory, session):
    mains = sorted(directory.glob('*.jsonl'), key=lambda p: p.stat().st_mtime)
    if session == 'current':
        mains = mains[-1:]
    elif session:
        mains = [p for p in mains if p.stem.startswith(session)]
    for m in mains:
        yield m, 'main'
        for s in sorted((directory / m.stem / 'subagents').glob('*.jsonl')):
            yield s, 'sub'


def pct(values, q):
    if not values:
        return 0.0
    values = sorted(values)
    return values[min(len(values) - 1, int(q * len(values)))]


def summarise(records, key):
    groups = defaultdict(list)
    for r in records:
        groups[r[key]].append(r)
    rows = []
    for name, rs in groups.items():
        secs = [r['sec'] for r in rs]
        rows.append({'name': name, 'calls': len(rs), 'errors': sum(r['error'] for r in rs),
                     'sub': sum(r['kind'] == 'sub' for r in rs),
                     'sec_total': round(sum(secs), 1), 'sec_median': round(statistics.median(secs), 1),
                     'sec_p90': round(pct(secs, 0.9), 1), 'sec_max': round(max(secs), 1),
                     'tok': sum(r['tok'] for r in rs), 'tok_avg': round(sum(r['tok'] for r in rs) / len(rs)),
                     'carried': sum(r['carried'] for r in rs), 'usd': round(sum(r['cost'] for r in rs), 3)})
    return sorted(rows, key=lambda r: -r['usd'])


def fmt_n(n):
    return f'{n / 1e6:.1f}M' if n >= 1e6 else f'{n / 1e3:.1f}k' if n >= 1e3 else str(n)


def fmt_s(s):
    return f'{s / 3600:.1f}h' if s >= 3600 else f'{s / 60:.1f}m' if s >= 60 else f'{s:.1f}s'


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--days', type=float, default=7)
    ap.add_argument('--from', dest='date_from', help='first local date YYYY-MM-DD (overrides --days)')
    ap.add_argument('--to', dest='date_to', help='last local date YYYY-MM-DD, inclusive (default: today)')
    ap.add_argument('--session', help="'current' = newest session file, or a session id prefix (ignores --days)")
    ap.add_argument('--tool', help='only this tool name (e.g. Bash)')
    ap.add_argument('--top', type=int, default=10, help='labels / slowest calls to list')
    ap.add_argument('--dir', type=Path, default=None, help='transcript dir (default: this project)')
    ap.add_argument('--json', action='store_true')
    a = ap.parse_args()

    since = datetime.min.replace(tzinfo=timezone.utc) if a.session else datetime.now(timezone.utc) - timedelta(days=a.days)
    until = None
    if a.date_from:
        since = datetime.strptime(a.date_from, '%Y-%m-%d').astimezone(timezone.utc)
    if a.date_to:
        until = (datetime.strptime(a.date_to, '%Y-%m-%d') + timedelta(days=1)).astimezone(timezone.utc)
    records = []
    for path, kind in files(a.dir or project_dir(), a.session):
        if not a.session and datetime.fromtimestamp(path.stat().st_mtime, timezone.utc) < since:
            continue
        records += thread(path, since, kind)
    if until:
        records = [r for r in records if r['ts'] and r['ts'] < until]
    if a.tool:
        records = [r for r in records if r['tool'] == a.tool]
    if not records:
        print('No tool calls found.')
        return

    tools = summarise(records, 'tool')
    labels = summarise(records, 'label')[:a.top]
    slow = sorted(records, key=lambda r: -r['sec'])[:a.top]
    total = {'calls': len(records), 'errors': sum(r['error'] for r in records),
             'sec': round(sum(r['sec'] for r in records), 1), 'tok': sum(r['tok'] for r in records),
             'usd': round(sum(r['cost'] for r in records), 2),
             'sessions': len({r['session'] for r in records}),
             'measured_pct': round(100 * sum(r['measured'] for r in records) / len(records))}
    scope = f'session {a.session}' if a.session else f'last {a.days:g} days'
    if a.date_from or a.date_to:
        scope = f"{a.date_from or '…'} to {a.date_to or 'today'}"
    if a.json:
        print(json.dumps({'scope': scope, 'total': total, 'tools': tools, 'labels': labels,
                          'slowest': [{k: r[k] for k in ('label', 'sec', 'tok', 'session')} for r in slow]},
                         ensure_ascii=False, indent=1))
        return

    print(f"Tool calls, {scope}: {total['calls']} calls in {total['sessions']} sessions, {total['errors']} errors, "
          f"{fmt_s(total['sec'])} tool time, {fmt_n(total['tok'])} tokens into context, ${total['usd']} "
          f"(tokens measured for {total['measured_pct']}% of calls, rest estimated)")
    head = f"{'tool':<24}{'calls':>6}{'err':>5}{'sub':>5}{'time':>8}{'med':>7}{'p90':>7}{'tok/call':>9}{'carried':>9}{'$':>8}{'%$':>5}"
    for title, rows in (('By tool', tools), (f'Top {a.top} labels by $', labels)):
        print(f'\n{title}\n{head}')
        for r in rows:
            share = 100 * r['usd'] / total['usd'] if total['usd'] else 0
            print(f"{r['name'][:23]:<24}{r['calls']:>6}{r['errors']:>5}{r['sub']:>5}{fmt_s(r['sec_total']):>8}"
                  f"{fmt_s(r['sec_median']):>7}{fmt_s(r['sec_p90']):>7}{fmt_n(r['tok_avg']):>9}"
                  f"{fmt_n(r['carried']):>9}{r['usd']:>8.2f}{share:>5.0f}")
    print(f'\nSlowest {a.top} calls')
    for r in slow:
        print(f"{fmt_s(r['sec']):>7}  {r['label'][:60]}  ({r['session'][:8]})")


if __name__ == '__main__':
    main()
