"""Benchmark token use per turn (one user prompt → end of answer), with and without subagents.

Reads Claude Code transcripts of this project (~/.claude/projects/<project>/*.jsonl and
<session>/subagents/*.jsonl), takes the last N finished turns, and reports per turn:
API calls, subagents, tokens (cache read / new input / output), API-equivalent cost, wall-clock time.

Summary: turns without vs with subagents. For a turn with subagents it also estimates the cost if the
main agent had done that work itself: each subagent call would have re-read the main context
(C_main at the moment the subagent started) plus what the subagent had accumulated so far.

  python .claude/promptclever/tools/pc_costbench.py              # last 10 finished turns
  python .claude/promptclever/tools/pc_costbench.py --last 30
  python .claude/promptclever/tools/pc_costbench.py --dir <transcript dir> --json

Cost = API list price (platform.claude.com pricing, checked 2026-11-29), NOT the Pro/Max plan bill — on a
plan these $ are an API equivalent; use them to compare turns. Cache write 1h = 2x input, 5m = 1.25x, cache
read = 0.05x (5.5 models); Haiku 5.5 prompts > 100K tokens use the long-context tier (PRICES_LONG).
"""
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path

# $ per 1M tokens: input, output, cache read
PRICES = {
    'claude-fable-5-2': (8.0, 40.0, 0.20),
    'claude-opus-5-5': (4.0, 20.0, 0.20),
    'claude-opus-5': (5.0, 25.0, 0.50),
    'claude-sonnet-5-5': (2.0, 10.0, 0.10),
    'claude-sonnet-5': (2.0, 10.0, 0.20),
    'claude-haiku-5-5': (0.10, 0.50, 0.01),
}
# prompt (input + cache write + cache read) > LONG_PROMPT tokens → long-context tier for the whole call
PRICES_LONG = {
    'claude-haiku-5-5': (0.50, 2.50, 0.05),
}
LONG_PROMPT = 100_000
DEFAULT_MODEL = 'claude-opus-5-5'


def price(model, prompt=0):
    for key in sorted(PRICES, key=len, reverse=True):
        if model and model.startswith(key):
            if prompt > LONG_PROMPT and key in PRICES_LONG:
                return PRICES_LONG[key]
            return PRICES[key]
    return PRICES[DEFAULT_MODEL]


def call_cost(c, model=None):
    p_in, p_out, p_cr = price(model or c['model'], c['inp'] + c['cw5'] + c['cw1h'] + c['cr'])
    return (c['inp'] * p_in + c['cw5'] * p_in * 1.25 + c['cw1h'] * p_in * 2
            + c['cr'] * p_cr + c['out'] * p_out) / 1_000_000


def default_dir():
    cwd = os.getcwd()
    name = ''.join(ch if ch.isalnum() else '-' for ch in cwd)
    return Path.home() / '.claude' / 'projects' / name


MAIN_TYPES = ('user', 'assistant')


def read_rows(path, types=MAIN_TYPES):
    """Rows of a transcript whose type is in `types` (None = every row).

    Every caller reads only user / assistant rows; attachment / api-request-* rows are ~45 % of the bytes,
    so a line without the '"type":"<t>"' text is skipped unparsed (the type is checked again after parsing)."""
    marks = tuple(f'"type":"{t}"'.encode() for t in types) if types else None
    rows = []
    with open(path, 'rb') as f:
        for line in f:
            line = line.strip()
            if not line or (marks and not any(m in line for m in marks)):
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if not types or (isinstance(row, dict) and row.get('type') in types):
                rows.append(row)
    return rows


def is_prompt(row):
    if row.get('type') != 'user' or row.get('isMeta') or row.get('isSidechain'):
        return False
    content = (row.get('message') or {}).get('content')
    if isinstance(content, list):
        if any(isinstance(c, dict) and c.get('type') == 'tool_result' for c in content):
            return False
        content = ' '.join(c.get('text', '') for c in content if isinstance(c, dict))
    if not isinstance(content, str):
        return False
    # subagent "finished" notices and local command output belong to the running turn
    return not content.lstrip().startswith(SYSTEM_PREFIXES)


SYSTEM_PREFIXES = ('<task-notification>', '<local-command')


def prompt_text(row):
    content = row['message']['content']
    if isinstance(content, list):
        content = ' '.join(c.get('text', '') for c in content if isinstance(c, dict))
    content = re.sub(r'<(ide_[a-z_]+|system-reminder)>.*?</\1>', ' ', str(content), flags=re.S)
    return ' '.join(content.split())


def calls_of(rows):
    """API calls (deduplicated by message id), sorted by time."""
    calls = {}
    for row in rows:
        if row.get('type') != 'assistant':
            continue
        msg = row.get('message') or {}
        usage = msg.get('usage')
        if not usage or msg.get('model') == '<synthetic>':
            continue
        cc = usage.get('cache_creation') or {}
        cw = int(usage.get('cache_creation_input_tokens') or 0)
        cw1h = int(cc.get('ephemeral_1h_input_tokens') or 0)
        cw5 = int(cc.get('ephemeral_5m_input_tokens') or 0)
        if cw1h + cw5 != cw:
            cw1h, cw5 = 0, cw
        calls[msg.get('id') or row.get('uuid')] = {
            'ts': row.get('timestamp', ''), 'model': msg.get('model', ''), 'stop': msg.get('stop_reason'),
            'inp': int(usage.get('input_tokens') or 0), 'cw5': cw5, 'cw1h': cw1h,
            'cr': int(usage.get('cache_read_input_tokens') or 0), 'out': int(usage.get('output_tokens') or 0),
        }
    return sorted(calls.values(), key=lambda c: c['ts'])


def ctx(c):
    return c['inp'] + c['cw5'] + c['cw1h'] + c['cr']


def sum_calls(calls):
    t = {'calls': len(calls), 'cr': 0, 'new': 0, 'out': 0, 'cost': 0.0}
    for c in calls:
        t['cr'] += c['cr']
        t['new'] += c['inp'] + c['cw5'] + c['cw1h']
        t['out'] += c['out']
        t['cost'] += call_cost(c)
    t['tokens'] = t['cr'] + t['new'] + t['out']
    return t


def inline_estimate(main_calls, sub_calls):
    """Cost of the subagent's calls if made by the main agent in its own context."""
    if not sub_calls:
        return 0.0
    model = (main_calls[-1]['model'] if main_calls else '') or DEFAULT_MODEL
    start = sub_calls[0]['ts']
    before = [c for c in main_calls if c['ts'] <= start] or main_calls[:1]
    c_main = ctx(before[-1]) if before else 0
    base = ctx(sub_calls[0])
    total = 0.0
    for c in sub_calls:
        grown = max(ctx(c) - base, 0)
        new = c['inp'] + c['cw5'] + c['cw1h']
        est = {'model': model, 'inp': 0, 'cw5': 0, 'cw1h': min(new, grown) if grown else 0,
               'cr': c_main + max(grown - new, 0), 'out': c['out']}
        total += call_cost(est, model)
    return total


def parse_ts(ts):
    try:
        return datetime.fromisoformat(ts.replace('Z', '+00:00'))
    except (ValueError, AttributeError):
        return None


def seconds(a, b):
    ta, tb = parse_ts(a), parse_ts(b)
    return (tb - ta).total_seconds() if ta and tb else 0.0


def turns_of(session_file):
    rows = read_rows(session_file)
    starts = [(i, r) for i, r in enumerate(rows) if is_prompt(r)]
    subs = []
    sub_dir = session_file.with_suffix('') / 'subagents'
    if sub_dir.is_dir():
        for f in sorted(sub_dir.glob('*.jsonl')):
            sc = calls_of(read_rows(f))
            if sc:
                subs.append(sc)
    turns = []
    for k, (i, prompt) in enumerate(starts):
        end_i = starts[k + 1][0] if k + 1 < len(starts) else len(rows)
        t0 = prompt.get('timestamp', '')
        t1 = starts[k + 1][1].get('timestamp', '') if k + 1 < len(starts) else '9999'
        main = calls_of(rows[i:end_i])
        if not main or main[-1]['stop'] != 'end_turn':
            continue  # in progress / interrupted
        turn_subs = [sc for sc in subs if t0 <= sc[0]['ts'] < t1]
        sub_all = [c for sc in turn_subs for c in sc]
        last_ts = max([main[-1]['ts']] + [sc[-1]['ts'] for sc in turn_subs])
        m, s = sum_calls(main), sum_calls(sub_all)
        turns.append({
            'session': session_file.stem[:8], 'ts': t0, 'prompt': prompt_text(prompt)[:70],
            'subagents': len(turn_subs), 'main': m, 'sub': s,
            'tokens': m['tokens'] + s['tokens'], 'cost': m['cost'] + s['cost'],
            'seconds': seconds(t0, last_ts),
            'sub_seconds': sum(seconds(sc[0]['ts'], sc[-1]['ts']) for sc in turn_subs),
            'inline_cost': (m['cost'] + sum(inline_estimate(main, sc) for sc in turn_subs)) if turn_subs else None,
        })
    return turns


def collect(directory, last):
    files = sorted(Path(directory).glob('*.jsonl'), key=lambda p: p.stat().st_mtime, reverse=True)
    turns = []
    for f in files:
        turns.extend(turns_of(f))
        if len(turns) >= last * 3:
            break
    turns.sort(key=lambda t: t['ts'])
    return turns[-last:]


def fmt(n):
    if n >= 1_000_000:
        return f'{n / 1_000_000:.2f}M'
    if n >= 1_000:
        return f'{n / 1_000:.1f}k'
    return str(int(n))


def avg(items, key):
    return sum(t[key] for t in items) / len(items) if items else 0


def report(turns):
    out = ['#  | thời điểm        | sub | gọi | token   | cache đọc | mới    | output | $ API  | giây | prompt',
           '---|------------------|-----|-----|---------|-----------|--------|--------|--------|------|-------']
    for n, t in enumerate(turns, 1):
        cr = t['main']['cr'] + t['sub']['cr']
        new = t['main']['new'] + t['sub']['new']
        o = t['main']['out'] + t['sub']['out']
        local = parse_ts(t['ts'])
        when = local.astimezone().strftime('%m-%d %H:%M:%S') if local else t['ts'][:16]
        out.append(f"{n:<3}| {when:<17}| {t['subagents']:<4}| {t['main']['calls'] + t['sub']['calls']:<4}"
                   f"| {fmt(t['tokens']):<8}| {fmt(cr):<10}| {fmt(new):<7}| {fmt(o):<7}| {t['cost']:<7.3f}"
                   f"| {t['seconds']:<5.0f}| {t['prompt']}")
    plain = [t for t in turns if not t['subagents']]
    split = [t for t in turns if t['subagents']]
    out.append('')
    out.append('Tổng hợp            | số lượt | token TB | $ API TB | giây TB')
    out.append(f"Không sub agent     | {len(plain):<8}| {fmt(avg(plain, 'tokens')):<9}| {avg(plain, 'cost'):<9.3f}| {avg(plain, 'seconds'):.0f}")
    out.append(f"Có sub agent        | {len(split):<8}| {fmt(avg(split, 'tokens')):<9}| {avg(split, 'cost'):<9.3f}| {avg(split, 'seconds'):.0f}")
    for t in split:
        diff = t['cost'] - t['inline_cost']
        out.append(f"  lượt {turns.index(t) + 1}: đo được ${t['cost']:.3f} (sub agent ${t['sub']['cost']:.3f}, "
                   f"{t['subagents']} agent, tổng {t['sub_seconds']:.0f}s chạy) · ước tính tự làm ${t['inline_cost']:.3f} "
                   f"→ chia việc {'tốn thêm' if diff > 0 else 'tiết kiệm'} ${abs(diff):.3f}")
    if not split:
        out.append('  (không có lượt nào dùng sub agent trong khoảng này — tăng --last)')
    return '\n'.join(out)


def main():
    import argparse  # lazy: ~10 ms on every hook that imports this module
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--last', type=int, default=10)
    ap.add_argument('--dir', default=None)
    ap.add_argument('--json', action='store_true')
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding='utf-8')
    directory = Path(args.dir) if args.dir else default_dir()
    if not directory.is_dir():
        sys.exit(f'transcript dir not found: {directory}')
    turns = collect(directory, args.last)
    print(json.dumps(turns, ensure_ascii=False, indent=1) if args.json else report(turns))


if __name__ == '__main__':
    main()
