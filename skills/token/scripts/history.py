"""Token / API $ history per day, week or month — a stored table, printed instantly.

Every finished day (local time) of this project's transcripts (main agent + subagents) is computed once and kept in
.tmp/token/daily.json; later runs only parse transcripts changed since the last stored day. Stored days outlive the
transcripts (Claude Code deletes them after ~30 days), so history keeps growing. Today is computed live, never stored.

Columns (--cols, comma list or `all`; default = DEFAULT_COLS):
  sessions   chat sessions with a main-agent call in the period (distinct, not summed per day)
  prompts    prompts sent (one Enter = one turn)          calls      API calls, main + subagents
  sub_calls  API calls of subagents                      tools      tool calls of the main agent
  days       days with activity                          span       calendar days of the period (up to today)
  cr cw inp out   $ cache read / cache write / uncached input / output
  tok_cr tok_cw tok_inp tok_out   the same in tokens (M)
  total      $ all       per_day    total / span       per_prompt   total / prompts
  calls_pp   calls per prompt                            sub        $ of subagents
  tok_pp cr_pp cw_pp out_pp   tokens per prompt (k): all types / cache read / cache write / output
  opus sonnet haiku   $ per model family

  python .claude/promptclever/skills/token/scripts/history.py                    # last 6 weeks (Mon–Sun)
  python .claude/promptclever/skills/token/scripts/history.py --by day --last 14
  python .claude/promptclever/skills/token/scripts/history.py --by week --week-start sat --cols all
  python .claude/promptclever/skills/token/scripts/history.py --from 2026-11-14 --to 2026-11-20
  python .claude/promptclever/skills/token/scripts/history.py --refresh          # recompute every day still in the transcripts
Prices: API list prices (pc_costbench.price), not the plan bill.
"""
import argparse
import json
import sys
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = next((p.parent for p in Path(__file__).resolve().parents if p.name == '.claude'), Path.cwd())
sys.path.insert(0, str(ROOT / '.claude' / 'promptclever' / 'tools'))
from pc_costbench import calls_of, call_cost, is_prompt, parse_ts, price, read_rows  # noqa: E402

STORE = ROOT / '.tmp' / 'token' / 'daily.json'
SUMS = ('prompts', 'calls', 'sub_calls', 'tools', 'cr', 'cw', 'inp', 'out', 'tok_cr', 'tok_cw', 'tok_inp', 'tok_out',
        'sub', 'opus', 'sonnet', 'haiku')
DEFAULT_COLS = 'sessions,prompts,calls,total,per_day,cr,cw,out,per_prompt'
ALL_COLS = ('sessions,prompts,calls,sub_calls,tools,days,span,total,per_day,per_prompt,calls_pp,'
            'cr,cw,inp,out,tok_cr,tok_cw,tok_inp,tok_out,tok_pp,cr_pp,cw_pp,out_pp,sub,opus,sonnet,haiku')
PP_COLS = {'tok_pp': ('tok_cr', 'tok_cw', 'tok_inp', 'tok_out'), 'cr_pp': ('tok_cr',), 'cw_pp': ('tok_cw',),
           'out_pp': ('tok_out',)}
HEAD = {'sessions': 'Sessions', 'prompts': 'Prompts', 'calls': 'API calls', 'sub_calls': 'Sub calls', 'tools': 'Tool calls',
        'days': 'Active days', 'span': 'Days', 'total': 'Total $', 'per_day': '$/day', 'per_prompt': '$/prompt',
        'calls_pp': 'Calls/prompt', 'cr': 'Cache read $', 'cw': 'Cache write $', 'inp': 'Input $', 'out': 'Output $',
        'tok_cr': 'Cache read M', 'tok_cw': 'Cache write M', 'tok_inp': 'Input M', 'tok_out': 'Output M',
        'tok_pp': 'Tokens/prompt k', 'cr_pp': 'Cache read/prompt k', 'cw_pp': 'Cache write/prompt k',
        'out_pp': 'Output/prompt k',
        'sub': 'Subagent $', 'opus': 'Opus $', 'sonnet': 'Sonnet $', 'haiku': 'Haiku $'}
WEEKDAYS = ('mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun')


def project_dir():
    import pc_claude  # Claude Code file layout lives only there (tools/ on sys.path)
    return pc_claude.projects_dir(ROOT)


def local_day(ts):
    t = parse_ts(ts)
    return t.astimezone().date().isoformat() if t else None


def new_day():
    d = {k: 0 for k in SUMS}
    d['sids'] = []
    return d


def add_call(d, c, sub):
    p_in, p_out, p_cr = price(c['model'], c['inp'] + c['cw5'] + c['cw1h'] + c['cr'])
    cost = call_cost(c)
    d['calls'] += 1
    d['cr'] += c['cr'] * p_cr / 1e6
    d['cw'] += (c['cw5'] * 1.25 + c['cw1h'] * 2) * p_in / 1e6
    d['inp'] += c['inp'] * p_in / 1e6
    d['out'] += c['out'] * p_out / 1e6
    d['tok_cr'] += c['cr']
    d['tok_cw'] += c['cw5'] + c['cw1h']
    d['tok_inp'] += c['inp']
    d['tok_out'] += c['out']
    fam = next((f for f in ('opus', 'sonnet', 'haiku') if f in (c['model'] or '')), 'opus')
    d[fam] += cost
    if sub:
        d['sub_calls'] += 1
        d['sub'] += cost


def scan(since_day):
    """Day rows of every transcript changed since `since_day` (None = all); only days >= since_day."""
    days = defaultdict(new_day)
    cut = datetime.combine(date.fromisoformat(since_day), datetime.min.time()).timestamp() if since_day else 0
    keep = lambda day: day and (not since_day or day >= since_day)
    for f in project_dir().glob('*.jsonl'):
        if f.stat().st_mtime < cut:
            continue
        rows = read_rows(f)
        sid = f.stem[:8]
        for c in calls_of([r for r in rows if not r.get('isSidechain')]):
            day = local_day(c['ts'])
            if keep(day):
                add_call(days[day], c, False)
                if sid not in days[day]['sids']:
                    days[day]['sids'].append(sid)
        for c in calls_of([r for r in rows if r.get('isSidechain')]):  # old transcripts kept subagents inline
            day = local_day(c['ts'])
            if keep(day):
                add_call(days[day], c, True)
        tool_ids = set()
        for r in rows:
            day = local_day(r.get('timestamp', ''))
            if not keep(day):
                continue
            if is_prompt(r):
                days[day]['prompts'] += 1
            elif r.get('type') == 'assistant' and not r.get('isSidechain'):
                for blk in (r.get('message') or {}).get('content') or []:
                    if isinstance(blk, dict) and blk.get('type') == 'tool_use' and blk.get('id') not in tool_ids:
                        tool_ids.add(blk.get('id'))
                        days[day]['tools'] += 1
        sub_dir = f.with_suffix('') / 'subagents'
        if sub_dir.is_dir() and sub_dir.stat().st_mtime >= cut:
            for g in sub_dir.glob('*.jsonl'):
                if g.stat().st_mtime < cut:
                    continue
                for c in calls_of(read_rows(g)):
                    day = local_day(c['ts'])
                    if keep(day):
                        add_call(days[day], c, True)
    return days


def load(refresh):
    """Stored finished days + live today; stores newly finished days."""
    store = {}
    if STORE.is_file():
        try:
            store = json.loads(STORE.read_text(encoding='utf-8')).get('days', {})
        except ValueError:
            store = {}
    today = date.today().isoformat()
    since = None if refresh or not store else (date.fromisoformat(max(store)) + timedelta(days=1)).isoformat()
    fresh = scan(since)
    for day, row in fresh.items():
        if day < today:
            store[day] = {k: (round(v, 4) if isinstance(v, float) else v) for k, v in row.items()}
    STORE.parent.mkdir(parents=True, exist_ok=True)
    STORE.write_text(json.dumps({'updated': datetime.now().strftime('%Y-%m-%d %H:%M'), 'days': dict(sorted(store.items()))},
                                ensure_ascii=False), encoding='utf-8')
    out = dict(store)
    if today in fresh:
        out[today] = fresh[today]
    return out


def periods(by, last, week_start, frm, to):
    """[(label, first day, last day)] oldest first."""
    today = date.today()
    if frm or to:
        a = date.fromisoformat(frm) if frm else today - timedelta(days=6)
        b = date.fromisoformat(to) if to else today
        return [(f'{a:%d/%m}–{b:%d/%m}', a, b)]
    out = []
    if by == 'day':
        for i in range(last - 1, -1, -1):
            d = today - timedelta(days=i)
            out.append((f'{d:%a %d/%m}', d, d))
    elif by == 'week':
        start = today - timedelta(days=(today.weekday() - WEEKDAYS.index(week_start)) % 7)
        for i in range(last - 1, -1, -1):
            a = start - timedelta(weeks=i)
            b = a + timedelta(days=6)
            out.append((f'{a:%d/%m}–{b:%d/%m}', a, b))
    else:
        y, m = today.year, today.month
        for i in range(last - 1, -1, -1):
            yy, mm = divmod(m - 1 - i, 12)
            a = date(y + yy, mm + 1, 1)
            nxt = date(a.year + (a.month == 12), a.month % 12 + 1, 1)
            out.append((f'{a:%m/%Y}', a, nxt - timedelta(days=1)))
    return out


def aggregate(days, a, b):
    agg = {k: 0 for k in SUMS}
    sids, active = set(), 0
    d = a
    while d <= b:
        row = days.get(d.isoformat())
        if row:
            active += 1
            sids.update(row.get('sids', []))
            for k in SUMS:
                agg[k] += row.get(k, 0)
        d += timedelta(days=1)
    span = (min(b, date.today()) - a).days + 1
    total = agg['cr'] + agg['cw'] + agg['inp'] + agg['out']
    agg.update(sessions=len(sids), days=active, span=max(span, 0), total=total,
               per_day=total / span if span > 0 else 0, per_prompt=total / agg['prompts'] if agg['prompts'] else 0,
               calls_pp=agg['calls'] / agg['prompts'] if agg['prompts'] else 0)
    for k, parts in PP_COLS.items():
        agg[k] = sum(agg[p] for p in parts) / agg['prompts'] if agg['prompts'] else 0
    return agg


def fmt(k, v):
    if k in PP_COLS:
        return f'{v / 1e3:,.1f}'
    if k.startswith('tok_'):
        return f'{v / 1e6:,.1f}'
    if k in ('per_prompt',):
        return f'{v:,.2f}'
    if k == 'calls_pp':
        return f'{v:,.1f}'
    if isinstance(v, float) or k in ('total', 'per_day', 'cr', 'cw', 'inp', 'out', 'sub', 'opus', 'sonnet', 'haiku'):
        return f'{v:,.1f}'
    return f'{v:,}'


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--by', choices=('day', 'week', 'month'), default='week')
    ap.add_argument('--last', type=int, help='number of periods (default: day 14, week 6, month 6)')
    ap.add_argument('--week-start', choices=WEEKDAYS, default='mon')
    ap.add_argument('--from', dest='frm', help='YYYY-MM-DD: one custom period (with --to; default to today)')
    ap.add_argument('--to', help='YYYY-MM-DD')
    ap.add_argument('--cols', default=DEFAULT_COLS, help=f'comma list or "all": {ALL_COLS}')
    ap.add_argument('--refresh', action='store_true', help='recompute every day still in the transcripts')
    ap.add_argument('--json', action='store_true')
    a = ap.parse_args()
    cols = (ALL_COLS if a.cols == 'all' else a.cols).split(',')
    bad = [c for c in cols if c not in HEAD]
    if bad:
        sys.exit(f'unknown column(s): {", ".join(bad)}; known: {ALL_COLS}')
    days = load(a.refresh)
    last = a.last or {'day': 14, 'week': 6, 'month': 6}[a.by]
    rows = [(label, aggregate(days, x, y)) for label, x, y in periods(a.by, last, a.week_start, a.frm, a.to)]
    first = min(days) if days else '-'
    if a.json:
        print(json.dumps({'first_day': first, 'rows': [{'period': lb, **{c: r[c] for c in cols}} for lb, r in rows]},
                         ensure_ascii=False))
        return
    print('| Period | ' + ' | '.join(HEAD[c] for c in cols) + ' |')
    print('|---|' + '---:|' * len(cols))
    for label, r in rows:
        print(f'| {label} | ' + ' | '.join(fmt(c, r[c]) for c in cols) + ' |')
    print(f'\nData since {first} (API prices, not the plan bill) · stored in{STORE.relative_to(ROOT).as_posix()}')


if __name__ == '__main__':
    main()
