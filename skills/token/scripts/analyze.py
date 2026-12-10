"""Where the tokens / API $ of Claude Code went, and what each lever would have saved — input of /token.

Reads this project's transcripts (~/.claude/projects/<project>/*.jsonl, subagents too) of the last N days and
prints a digest of precomputed facts (not raw logs):

  money     $ by token type (cache read / cache write / output / input), model, subagents
  quota     plan, "100% ≈ $X" and quota weights from .tmp/usage_cost.json (pc_tokens.py)
  levers    each with the $ it cost and an estimated saving:
            long_context  calls whose context exceeds LONG_CTX: cache read above the session baseline
            idle_rewarm   cache written again after a pause > TTL (1 h) — the break cost
            carry         big tool results (>= BIG_TOK tokens) re-read by every later call until /clear
            reread        the same file Read again in a session with no Edit in between
            baseline      context of the first call of a session (system prompt + CLAUDE.md + rules)
            output        output share, longest answers
            subagents     subagent $ vs the same work inline (pc_costbench.inline_estimate)
  turns     costliest turns with their prompt, calls per turn, waste tags of pc_waste.analyse
  trend     previous run of this script (.tmp/token/last.json) for the same window
Each transcript is parsed once: facts() per file are cached in .tmp/token/files.json (size + mtime signature).

  python .claude/promptclever/skills/token/scripts/analyze.py              # last 7 days
  python .claude/promptclever/skills/token/scripts/analyze.py --days 3 --json
Estimates use API list prices (pc_costbench.PRICES), not the plan bill.
"""
import argparse
import json
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = next((p.parent for p in Path(__file__).resolve().parents if p.name == '.claude'), Path.cwd())
sys.path.insert(0, str(ROOT / '.claude' / 'promptclever' / 'tools'))
from pc_costbench import (MAIN_TYPES, calls_of, call_cost, inline_estimate, is_prompt, parse_ts, price,  # noqa: E402
                          prompt_text, read_rows)
from pc_waste import analyse, result_text, steps_of, EDITS  # noqa: E402

LONG_CTX = 130_000      # = pc_tokens.py CTX_CLEAR; context above this → /clear + handoff is usually cheaper
BIG_TOK = 2_500         # tool result this big (≈ 10k chars) counts as "carried"
TTL_S = 3600            # cache TTL of Claude Code on a plan (1 h writes)
HANDOFF_TOK = 25_000    # context of a fresh session after /clear + handoff (baseline + handoff)
STATE = ROOT / '.tmp' / 'token' / 'last.json'
CACHE = ROOT / '.tmp' / 'token' / 'files.json'  # per-transcript facts(), keyed by file name + change signature
CACHE_VERSION = 1  # bump when facts() changes its output
CALL_KEYS = ('ts', 'model', 'inp', 'cw5', 'cw1h', 'cr', 'out')
HIST = ROOT / '.tmp' / 'usage_cost.json'


def project_dir():
    import pc_claude  # Claude Code file layout lives only there (tools/ on sys.path)
    return pc_claude.projects_dir(ROOT)


def ctx(c):
    return c['inp'] + c['cw5'] + c['cw1h'] + c['cr']


def tool_label(name, inp):
    """Short, groupable name of a tool call: file name for Read, first words of a command."""
    if name in ('Read', 'Edit', 'Write'):
        return f"{name} {Path(str(inp.get('file_path', ''))).name}"
    if name in ('Bash', 'PowerShell'):
        import re
        cmd = re.sub(r'^\s*cd\s+\S+\s*(&&|;)\s*', '', str(inp.get('command', '')))
        return f"{name} {' '.join(cmd.split()[:3])[:60]}"
    if name == 'Grep':
        return f"Grep {str(inp.get('pattern', ''))[:30]}"
    return name


def call_row(c):
    return {k: c[k] for k in CALL_KEYS}


def facts(path):
    """Window-independent facts of one main transcript + its subagents; every item keeps the timestamps that
    session() filters on, so one parse serves every --days window (cached per file in CACHE)."""
    rows = read_rows(path, None)
    main = [c for c in calls_of([r for r in rows if not r.get('isSidechain')]) if c['model'] != '<synthetic>']
    every = [call_row(c) for c in calls_of([r for r in rows if r.get('type') in MAIN_TYPES])]
    out = {'main': [call_row(c) for c in main], 'every': every, 'idle': [], 'carry': [], 'reread': [], 'turns': [], 'subs': []}
    # idle re-warm: big cache write right after a pause longer than the TTL (filtered on the earlier call)
    for a, b in zip(main, main[1:]):
        gap = (parse_ts(b['ts']) - parse_ts(a['ts'])).total_seconds()
        if gap > TTL_S and b['cw5'] + b['cw1h'] > 20_000:
            out['idle'].append({'prev_ts': a['ts'], 'at': b['ts'][:16], 'gap_min': round(gap / 60),
                                'tokens': b['cw5'] + b['cw1h'], 'cost': call_cost(dict(b, out=0, cr=0))})
    # carried tool results + re-reads (tool_use / tool_result pairs of the main agent)
    p_in, p_out, p_cr = price(main[0]['model'] if main else None)
    steps, results = steps_of(rows)
    by_ts = main
    uses, read_seen = {}, {}
    for r in rows:
        msg = r.get('message') or {}
        if r.get('type') == 'assistant' and not r.get('isSidechain'):
            for blk in msg.get('content') or []:
                if isinstance(blk, dict) and blk.get('type') == 'tool_use':
                    uses[blk.get('id')] = (blk.get('name', ''), blk.get('input') or {}, r.get('timestamp', ''))
    for tid, (name, inp, ts) in uses.items():
        res = results.get(tid)
        if not res:
            continue
        tok = len(result_text(res)) // 4
        if tok >= BIG_TOK:
            later = [c for c in by_ts if c['ts'] > ts]
            # carried until the context drops (compact / clear) or the session ends
            base = ctx(later[0]) if later else 0
            n = 0
            for c in later:
                if ctx(c) < base * 0.7:
                    break
                n += 1
            cost = tok * (2 * p_in + n * p_cr) / 1e6
            out['carry'].append({'ts': ts, 'what': tool_label(name, inp), 'tokens': tok, 'calls_after': n, 'cost': cost})
    for tid, (name, inp, ts) in sorted(uses.items(), key=lambda x: x[1][2]):
        path_ = str(inp.get('file_path', '')).replace('\\', '/').lower()
        if name in EDITS:
            read_seen.pop(path_, None)
        elif name == 'Read' and path_:
            tok = len(result_text(results.get(tid) or {})) // 4
            if path_ in read_seen and not inp.get('offset') and tok >= 100:  # images / tiny files: no lesson
                out['reread'].append({'prev_ts': read_seen[path_], 'file': Path(path_).name, 'tokens': tok})
            read_seen[path_] = ts
    # turns: cost + prompt + waste tags
    starts = [(i, r) for i, r in enumerate(rows) if is_prompt(r)]
    for k, (i, pr) in enumerate(starts):
        end = starts[k + 1][0] if k + 1 < len(starts) else len(rows)
        seg = rows[i:end]
        tc = [c for c in calls_of([r for r in seg if not r.get('isSidechain')]) if c['model'] != '<synthetic>']
        if not tc:
            continue
        st, rs = steps_of(seg)
        tags, extra = analyse(st, rs)
        out['turns'].append({'ts': pr.get('timestamp', ''), 'at': pr.get('timestamp', '')[:16], 'prompt': prompt_text(pr)[:90],
                             'calls': len(tc), 'cost': sum(call_cost(c) for c in tc),
                             'ctx_end': ctx(tc[-1]), 'out': sum(c['out'] for c in tc),
                             'waste': {t: len(v) for t, v in tags.items()}, 'extra_calls': extra})
    sub_dir = path.with_suffix('') / 'subagents'
    if sub_dir.is_dir():
        for f in sorted(sub_dir.glob('*.jsonl')):
            out['subs'].append([call_row(c) for c in calls_of(read_rows(f))])
    return out


def file_sig(path):
    """Change signature of a transcript + its subagent files (size, mtime ns)."""
    st = path.stat()
    sig = [st.st_size, st.st_mtime_ns]
    sub_dir = path.with_suffix('') / 'subagents'
    if sub_dir.is_dir():
        for f in sorted(sub_dir.glob('*.jsonl')):
            s = f.stat()
            sig += [f.name, s.st_size, s.st_mtime_ns]
    return sig


def cached_facts(paths):
    """facts() of each path; only transcripts whose signature changed are parsed again. Entries of deleted
    transcripts are dropped; the cache holds derived numbers only (no prompt text beyond turns' 90 chars)."""
    try:
        cache = json.loads(CACHE.read_text(encoding='utf-8'))
        if cache.get('v') != CACHE_VERSION:
            cache = {}
    except (OSError, ValueError):
        cache = {}
    files = cache.get('files', {})
    out, dirty = {}, False
    for p in paths:
        sig = file_sig(p)
        hit = files.get(p.name)
        if not hit or hit['sig'] != sig:
            hit = {'sig': sig, 'facts': facts(p)}
            files[p.name] = hit
            dirty = True
        out[p] = hit['facts']
    live = {p.name for p in project_dir().glob('*.jsonl')}
    for name in [n for n in files if n not in live]:
        del files[name]
        dirty = True
    if dirty:
        CACHE.parent.mkdir(parents=True, exist_ok=True)
        tmp = CACHE.with_suffix('.tmp')
        tmp.write_text(json.dumps({'v': CACHE_VERSION, 'files': files}, ensure_ascii=False, separators=(',', ':')),
                       encoding='utf-8')
        tmp.replace(CACHE)
    return out


def session(path, f, since):
    """Facts of one main transcript limited to calls / items since `since`."""
    main = [c for c in f['main'] if c['ts'] >= since]
    if not main:
        return None
    out = {'file': path.stem[:8], 'calls': len(main), 'cost': sum(call_cost(c) for c in main),
           'baseline': ctx(main[0]), 'max_ctx': max(ctx(c) for c in main), 'long': 0.0, 'long_calls': 0,
           'idle': [{k: v for k, v in i.items() if k != 'prev_ts'} for i in f['idle'] if i['prev_ts'] >= since],
           'carry': [i for i in f['carry'] if i['ts'] >= since],
           'reread': [i for i in f['reread'] if i['prev_ts'] >= since],
           'turns': [{k: v for k, v in t.items() if k != 'ts'} for t in f['turns'] if t['ts'] >= since]}
    # long context: cache read above what a fresh session (+ handoff) would carry
    for c in main:
        if ctx(c) > LONG_CTX:
            out['long_calls'] += 1
            out['long'] += (ctx(c) - HANDOFF_TOK) * price(c['model'])[2] / 1e6
    subs = []
    for calls in f['subs']:
        sc = [c for c in calls if c['ts'] >= since]
        if sc:
            subs.append({'cost': sum(call_cost(c) for c in sc),
                         'inline': inline_estimate([c for c in main if c['ts'] <= sc[0]['ts']] or main[:1], sc),
                         'calls': len(sc), 'model': sc[0]['model']})
    out['subagents'] = subs
    return out


def money(sessions_calls):
    t = defaultdict(float)
    models = defaultdict(float)
    for c in sessions_calls:
        p_in, p_out, p_cr = price(c['model'], ctx(c))
        t['cache_read'] += c['cr'] * p_cr / 1e6
        t['cache_write'] += (c['cw5'] * 1.25 + c['cw1h'] * 2) * p_in / 1e6
        t['output'] += c['out'] * p_out / 1e6
        t['input'] += c['inp'] * p_in / 1e6
        t['tok_cache_read'] += c['cr']
        t['tok_new'] += c['inp'] + c['cw5'] + c['cw1h']
        t['tok_out'] += c['out']
        models[c['model']] += call_cost(c)
    return dict(t), dict(models)


def quota():
    """Plan facts kept by pc_tokens.py: latest % + $, 100% ≈ $X, quota weights when fitted."""
    try:
        sys.path.insert(0, str(ROOT / '.claude' / 'promptclever' / 'hooks'))
        import importlib.util
        spec = importlib.util.spec_from_file_location('tt', ROOT / '.claude' / 'promptclever' / 'hooks' / 'pc_tokens.py')
        tt = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(tt)
        rate = json.loads(tt.RATE_FILE.read_text(encoding='utf-8'))
        full7, full5 = tt.full_cost('7d'), tt.full_cost('5h')
        return {'plan': rate.get('plan'), 'week_pct': rate.get('seven_day_pct'), 'five_pct': rate.get('used_percentage'),
                'full_week_usd': full7 and round(full7[0]), 'full_5h_usd': full5 and round(full5[0]),
                'plan_ratio': full7 and tt.plan_ratio(full7[0], rate.get('plan')) and round(tt.plan_ratio(full7[0], rate.get('plan'))),
                'fit_5h': tt.fit_weights('5h'), 'fit_7d': tt.fit_weights('7d')}
    except Exception as e:  # quota is optional context
        return {'error': str(e)[:80]}


def build(days):
    since = (datetime.now(timezone.utc) - timedelta(days=days)).strftime('%Y-%m-%dT%H:%M:%S')
    cut = datetime.now().timestamp() - days * 86400
    sess, all_calls = [], []
    paths = [f for f in project_dir().glob('*.jsonl') if f.stat().st_mtime >= cut]
    for f, fx in cached_facts(paths).items():
        s = session(f, fx, since)
        if s:
            sess.append(s)
        all_calls += [c for c in fx['every'] if c['ts'] >= since and c['model'] != '<synthetic>']
        for calls in fx['subs']:
            all_calls += [c for c in calls if c['ts'] >= since]
    by_type, by_model = money(all_calls)
    total = sum(by_model.values())
    turns = [t for s in sess for t in s['turns']]
    carry = defaultdict(lambda: {'n': 0, 'tokens': 0, 'cost': 0.0})
    for s in sess:
        for c in s['carry']:
            g = carry[c['what']]
            g['n'] += 1
            g['tokens'] += c['tokens']
            g['cost'] += c['cost']
    reread = defaultdict(lambda: {'n': 0, 'tokens': 0})
    for s in sess:
        for r in s['reread']:
            reread[r['file']]['n'] += 1
            reread[r['file']]['tokens'] += r['tokens']
    subs = [x for s in sess for x in s['subagents']]
    idle = [i for s in sess for i in s['idle']]
    p_in, p_out, p_cr = price(None)
    rr_tok = sum(v['tokens'] for v in reread.values())
    baselines = sorted(s['baseline'] for s in sess)
    waste = defaultdict(int)
    for t in turns:
        for k, v in t['waste'].items():
            waste[k] += v
    r2 = lambda x: round(x, 2)
    digest = {
        'window_days': days, 'sessions': len(sess), 'turns': len(turns), 'calls': len(all_calls), 'total_usd': r2(total),
        'per_day_usd': r2(total / days),
        'money': {k: r2(v) if not k.startswith('tok') else int(v) for k, v in by_type.items()},
        'models': {k: r2(v) for k, v in sorted(by_model.items(), key=lambda x: -x[1])},
        'quota': quota(),
        'levers': {
            'long_context': {'usd': r2(sum(s['long'] for s in sess)), 'calls': sum(s['long_calls'] for s in sess),
                             'threshold': LONG_CTX, 'sessions_over': sum(1 for s in sess if s['max_ctx'] > LONG_CTX),
                             'max_ctx': max((s['max_ctx'] for s in sess), default=0),
                             'note': 'cache read above a fresh session + handoff; upper bound of what /clear earlier saves'},
            'idle_rewarm': {'usd': r2(sum(i['cost'] for i in idle)), 'count': len(idle),
                            'top': sorted(idle, key=lambda i: -i['cost'])[:5]},
            'carry': {'usd': r2(sum(g['cost'] for g in carry.values())),
                      'top': [dict(what=k, **{kk: (r2(vv) if isinstance(vv, float) else vv) for kk, vv in v.items()})
                              for k, v in sorted(carry.items(), key=lambda x: -x[1]['cost'])[:10]]},
            'reread': {'usd': r2(rr_tok * 2 * p_in / 1e6), 'tokens': rr_tok,
                       'top': [dict(file=k, **v) for k, v in sorted(reread.items(), key=lambda x: -x[1]['tokens'])[:8]]},
            'baseline': {'median_tokens': baselines[len(baselines) // 2] if baselines else 0,
                         'max_tokens': baselines[-1] if baselines else 0,
                         'usd_per_1k_calls': r2((baselines[len(baselines) // 2] if baselines else 0) * p_cr * 1000 / 1e6),
                         'note': 'read by every call; trim CLAUDE.md / always-loaded rules / hook injections'},
            'output': {'usd': r2(by_type.get('output', 0)), 'share': r2(by_type.get('output', 0) / total) if total else 0,
                       'top_turns': [{k: t[k] for k in ('at', 'prompt', 'out')} for t in sorted(turns, key=lambda t: -t['out'])[:3]]},
            'subagents': {'count': len(subs), 'usd': r2(sum(x['cost'] for x in subs)),
                          'inline_usd': r2(sum(x['inline'] for x in subs))},
        },
        'turn_stats': {'avg_usd': r2(sum(t['cost'] for t in turns) / len(turns)) if turns else 0,
                       'avg_calls': r2(sum(t['calls'] for t in turns) / len(turns)) if turns else 0,
                       'extra_calls': sum(t['extra_calls'] for t in turns), 'waste_tags': dict(waste)},
        'top_turns': [{k: (r2(v) if isinstance(v, float) else v) for k, v in t.items() if k != 'waste'}
                      for t in sorted(turns, key=lambda t: -t['cost'])[:8]],
    }
    try:
        digest['previous'] = json.loads(STATE.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        digest['previous'] = None
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps({'at': datetime.now().strftime('%Y-%m-%d %H:%M'), 'window_days': days,
                                 'total_usd': digest['total_usd'], 'per_day_usd': digest['per_day_usd'],
                                 'turn_avg_usd': digest['turn_stats']['avg_usd'],
                                 'levers_usd': {k: v.get('usd') for k, v in digest['levers'].items() if 'usd' in v}},
                                ensure_ascii=False), encoding='utf-8')
    return digest


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--days', type=float, default=7)
    ap.add_argument('--json', action='store_true', help='one JSON line (default: indented JSON)')
    a = ap.parse_args()
    d = build(a.days)
    sys.stdout.buffer.write((json.dumps(d, ensure_ascii=False, indent=None if a.json else 1) + '\n').encode('utf-8'))


if __name__ == '__main__':
    main()
