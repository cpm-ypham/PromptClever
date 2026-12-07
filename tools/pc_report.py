"""Before / after report of PromptClever on this project's own transcripts: the standard metric set + an HTML dashboard.

  python .claude/promptclever/tools/pc_report.py                       # text table, before vs after the split date
  python .claude/promptclever/tools/pc_report.py --split 2026-11-20    # split date (default: config report.split,
                                                                       #   else the first git commit adding
                                                                       #   .claude/hooks or .claude/promptclever)
  python .claude/promptclever/tools/pc_report.py --html [file]         # + self-contained HTML (default .tmp/promptclever-report.html)
  python .claude/promptclever/tools/pc_report.py --json [file]         # + metrics as JSON
  python .claude/promptclever/tools/pc_report.py --days 90             # only turns of the last N days (default all)
  python .claude/promptclever/tools/pc_report.py --tests results.json  # + hook latency of `tests/run.py --json`

Metrics (one definition here, used by the text, HTML and JSON output; per finished turn = user prompt → end_turn):
  cost_turn     $ API-equivalent per turn, main agent + subagents (pc_costbench prices)      lower is better
  tokens_turn   tokens per turn (cache read + new input + output)                             lower
  api_turn      model API calls per turn (main + subagents)                                   lower
  seconds_turn  median wall time per turn (prompt → last answer)                              lower
  redo_rate     % of turns whose prompt corrects the previous turn's edits (pc_waste redo)    lower
  error_turn    failed tool calls per turn (pc_waste error tag)                               lower
  waste_turn    $ of avoidable calls per turn (pc_waste estimate)                             lower
  hook_denies   tool calls denied by a PreToolUse hook, per 100 tool calls; by hook           —
  deny_override % of denies retried with the opt-out marker (pc:grep-ok) in the next 3 calls
                = proxy of a wrong block (false positive)                                      lower
  router_use    % of skill nudges followed by a use of that skill (.tmp/skill-router/metrics.jsonl)  higher
  verify_pass   /verify on Stop: passes / (passes + blocks)                                    higher
Before / after compares different tasks over time: read it as a trend, not a controlled experiment.
Parsing is cached per transcript (.tmp/pc_report-cache.json, keyed by size + mtime).
"""
import json
import statistics
import sys
import time
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path

sys.stdout.reconfigure(encoding='utf-8', errors='replace')
sys.path.insert(0, str(Path(__file__).resolve().parent))
import pc_claude  # noqa: E402
import pc_config  # noqa: E402

ROOT = pc_config.ROOT
CACHE = ROOT / '.tmp' / 'pc_report-cache.json'
ROUTER = ROOT / '.tmp' / 'skill-router' / 'metrics.jsonl'
CACHE_VERSION = 2
MARKER = 'pc:grep-ok'
DENY_KIND = (('Out of scope', 'scope'), ('Heredoc', 'shell-heredoc'), ('here-string', 'shell-herestring'),
             ('declarations', 'shell-decl'), ('where.py', 'shell-name'))

METRICS = [  # key, label, unit, better ('-' lower, '+' higher, '' neutral)
    ('cost_turn', '$ / turn', '$', '-'), ('tokens_turn', 'tokens / turn', 'k', '-'), ('api_turn', 'API calls / turn', '', '-'),
    ('seconds_turn', 'median s / turn', 's', '-'), ('redo_rate', 'redo turns', '%', '-'), ('error_turn', 'failed tool calls / turn', '', '-'),
    ('waste_turn', 'waste $ / turn', '$', '-'), ('hook_denies', 'denies / 100 tool calls', '', ''),
    ('deny_override', 'denies overridden (false-block proxy)', '%', '-'), ('router_use', 'nudge → skill used', '%', '+'),
    ('verify_pass', '/verify pass on Stop', '%', '+'),
]


def parse(path):
    """One transcript → {turns: [...], denies: [...], tool_calls: n, first_pc: ts | ''}."""
    from pc_costbench import turns_of as cost_turns
    from pc_waste import turns_of as waste_turns
    cost = cost_turns(path)
    waste = {(w['ts'], w['prompt'][:40]): w for w in waste_turns(path)}
    turns = []
    for c in cost:
        w = waste.get((c['ts'][:16], c['prompt'][:40])) or {}
        tags = w.get('tags') or {}
        turns.append({'ts': c['ts'][:19], 'cost': round(c['cost'], 5), 'tokens': c['tokens'],
                      'api': c['main']['calls'] + c['sub']['calls'], 'seconds': round(c['seconds'], 1),
                      'redo': bool(tags.get('redo')), 'errors': len(tags.get('error') or []),
                      'waste': round(w.get('waste', 0.0), 5)})
    uses, denies, n_calls = {}, [], 0
    order = []
    for row in pc_claude.read_rows(path):
        msg = row.get('message') or {}
        content = msg.get('content') if isinstance(msg.get('content'), list) else []
        for b in content:
            if not isinstance(b, dict):
                continue
            if b.get('type') == 'tool_use' and row.get('type') == 'assistant':
                uses[b.get('id')] = (b.get('name'), json.dumps(b.get('input'), ensure_ascii=False))
                order.append(b.get('id'))
                n_calls += 1
            elif b.get('type') == 'tool_result':
                text = b.get('content')
                text = text if isinstance(text, str) else ' '.join(x.get('text', '') for x in text or [] if isinstance(x, dict))
                if 'PreToolUse:' in text[:200] and 'hook' in text[:200]:
                    kind = next((k for s, k in DENY_KIND if s in text), 'other')
                    tid = b.get('tool_use_id')
                    nxt = order[order.index(tid) + 1:order.index(tid) + 4] if tid in order else []
                    name = (uses.get(tid) or ('', ''))[0]
                    over = any(uses[n][0] == name and MARKER in uses[n][1] for n in nxt if n in uses)
                    denies.append({'ts': row.get('timestamp', '')[:19], 'kind': kind, 'tid': tid, 'over': over})
    # override is only known once later calls exist: resolve against the full call order
    for d in denies:
        tid = d.pop('tid')
        if not d['over'] and tid in order:
            i = order.index(tid)
            name = uses[tid][0]
            d['over'] = any(uses[n][0] == name and MARKER in uses[n][1] for n in order[i + 1:i + 4])
    return {'turns': turns, 'denies': denies, 'tool_calls': n_calls}


def collect(days):
    try:
        cache = json.loads(CACHE.read_text(encoding='utf-8'))
        if cache.get('v') != CACHE_VERSION:
            cache = {}
    except (OSError, ValueError):
        cache = {}
    files = cache.get('files', {})
    cut = time.time() - days * 86400 if days else 0
    out, fresh = [], {}
    paths = pc_claude.transcripts(pc_claude.projects_dir(ROOT))
    for i, p in enumerate(paths):
        st = p.stat()
        if st.st_mtime < cut:
            continue
        key = f'{st.st_size}|{int(st.st_mtime)}'
        entry = files.get(str(p))
        if not entry or entry.get('key') != key:
            try:
                entry = {'key': key, **parse(p)}
            except Exception as e:  # one unreadable transcript must not stop the report
                print(f'skip {p.name}: {type(e).__name__}: {e}', file=sys.stderr)
                continue
            if sys.stderr.isatty():
                print(f'\rparsed {i + 1}/{len(paths)}', end='', file=sys.stderr)
        fresh[str(p)] = entry
        out.append(entry)
    try:
        CACHE.parent.mkdir(exist_ok=True)
        CACHE.write_text(json.dumps({'v': CACHE_VERSION, 'files': {**files, **fresh}}, separators=(',', ':')), encoding='utf-8')
    except OSError:
        pass
    return out


def router_rows():
    rows = []
    try:
        for line in ROUTER.read_text(encoding='utf-8').splitlines():
            try:
                rows.append(json.loads(line))
            except ValueError:
                pass
    except OSError:
        pass
    return rows


def pct(a, b):
    return round(100 * a / b, 1) if b else None


def metrics(turns, denies, tool_calls, router):
    n = len(turns)
    m = {'turns': n}
    if n:
        m['cost_turn'] = round(sum(t['cost'] for t in turns) / n, 4)
        m['tokens_turn'] = round(sum(t['tokens'] for t in turns) / n / 1000, 1)
        m['api_turn'] = round(sum(t['api'] for t in turns) / n, 1)
        m['seconds_turn'] = round(statistics.median(t['seconds'] for t in turns), 1)
        m['redo_rate'] = pct(sum(t['redo'] for t in turns), n)
        m['error_turn'] = round(sum(t['errors'] for t in turns) / n, 2)
        m['waste_turn'] = round(sum(t['waste'] for t in turns) / n, 4)
    m['hook_denies'] = round(100 * len(denies) / tool_calls, 2) if tool_calls else None
    m['deny_override'] = pct(sum(d['over'] for d in denies), len(denies))
    by = defaultdict(int)
    for d in denies:
        by[d['kind']] += 1
    m['deny_by_hook'] = dict(sorted(by.items(), key=lambda kv: -kv[1]))
    nudged = {(r.get('s'), r.get('t', '')[:10]) for r in router if r.get('e') == 'nudge'}
    used = {(r.get('s'), r.get('t', '')[:10]) for r in router if r.get('e') == 'use'}
    m['router_use'] = pct(len(nudged & used), len(nudged))
    passes = sum(r.get('e') == 'pass' for r in router)
    blocks = sum(r.get('e') == 'block' and r.get('s') == 'verify' for r in router)
    m['verify_pass'] = pct(passes, passes + blocks)
    return m


def split_date(arg):
    if arg:
        return arg, 'given'
    cfg = pc_config.get('report.split')
    if cfg:
        return cfg, 'config report.split'
    import subprocess
    try:
        r = subprocess.run(['git', 'log', '--reverse', '--diff-filter=A', '--format=%ad', '--date=short', '--',
                            '.claude/hooks', '.claude/promptclever'], cwd=ROOT, capture_output=True, text=True, timeout=20)
        first = (r.stdout.split() or [''])[0]
    except (OSError, subprocess.SubprocessError):
        first = ''
    return (first, 'first git commit adding .claude/hooks or the core') if first else ('', 'unknown: pass --split')


def weekly(turns):
    weeks = defaultdict(list)
    for t in turns:
        try:
            d = datetime.fromisoformat(t['ts'][:10])
        except ValueError:
            continue
        weeks[(d - timedelta(days=d.weekday())).strftime('%Y-%m-%d')].append(t)
    return [{'week': w, 'turns': len(ts), 'cost_turn': round(sum(t['cost'] for t in ts) / len(ts), 4),
             'api_turn': round(sum(t['api'] for t in ts) / len(ts), 1)} for w, ts in sorted(weeks.items())]


def fmt(key, v):
    if v is None:
        return '-'
    unit = next((u for k, _, u, _ in METRICS if k == key), '')
    return f'${v:.3f}' if unit == '$' else f'{v}%' if unit == '%' else f'{v}k' if unit == 'k' else f'{v}s' if unit == 's' else str(v)


def delta(key, a, b):
    if a in (None, 0) or b is None:
        return ''
    better = next((d for k, _, _, d in METRICS if k == key), '')
    change = (b - a) / abs(a) * 100
    good = (change < 0) if better == '-' else (change > 0) if better == '+' else None
    return f'{change:+.0f}%' + ('' if good is None or abs(change) < 1 else ' ✓' if good else ' ✗')


def html(report, path):
    b, a = report['before'], report['after']
    rows = ''.join(f'<tr><td>{label}</td><td>{fmt(k, b.get(k))}</td><td>{fmt(k, a.get(k))}</td>'
                   f'<td>{delta(k, b.get(k), a.get(k))}</td></tr>' for k, label, _, _ in METRICS)
    weeks = report['weeks']
    peak = max((w['cost_turn'] for w in weeks), default=1) or 1
    bw = 36
    bars = ''.join(
        f'<g><rect x="{i * bw + 4}" y="{160 - 140 * w["cost_turn"] / peak:.1f}" width="{bw - 8}" '
        f'height="{140 * w["cost_turn"] / peak:.1f}" class="{"after" if report["split"] and w["week"] >= report["split"][:10] else "before"}">'
        f'<title>{w["week"]}: ${w["cost_turn"]:.3f}/turn, {w["api_turn"]} API calls/turn, {w["turns"]} turns</title></rect>'
        f'<text x="{i * bw + bw / 2}" y="176" text-anchor="middle">{w["week"][5:]}</text></g>' for i, w in enumerate(weeks))
    deny = ''.join(f'<li>{k}: {v}</li>' for k, v in a.get('deny_by_hook', {}).items()) or '<li>none</li>'
    lat = ''
    if report.get('tests'):
        lat = '<h2>Hook latency (tests/run.py)</h2><table><tr><th>case</th><th>P95 ms</th><th>budget</th></tr>' + ''.join(
            f'<tr class="{"slow" if t["slow"] else ""}"><td>{t["name"]}</td><td>{t["p95_ms"]}</td><td>{t["budget_ms"]} {t["budget"]}</td></tr>'
            for t in report['tests'] if t.get('budget_ms')) + '</table>'
    doc = f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>PromptClever report</title>
<style>body{{font:14px/1.5 system-ui,sans-serif;margin:24px auto;max-width:980px;color:#1f2328;padding:0 16px}}
table{{border-collapse:collapse;width:100%;margin:8px 0 24px}}td,th{{border-bottom:1px solid #d0d7de;padding:6px 10px;text-align:left}}
th{{background:#f6f8fa}}td:nth-child(n+2){{font-variant-numeric:tabular-nums}}.before{{fill:#8c959f}}.after{{fill:#2f81f7}}
svg text{{font-size:10px;fill:#57606a}}.slow td{{color:#cf222e}}.note{{color:#57606a;font-size:13px}}</style></head><body>
<h1>PromptClever: before / after</h1>
<p class="note">Project transcripts, split {report['split'] or '—'} ({report['split_by']}). Before: {b['turns']} turns · after: {a['turns']} turns.
Different tasks over time: a trend, not a controlled experiment. Generated {report['generated']}.</p>
<table><tr><th>metric</th><th>before</th><th>after</th><th>change</th></tr>{rows}</table>
<h2>$ per turn by week</h2><svg width="{max(len(weeks), 1) * bw}" height="184" role="img" aria-label="cost per turn by week">{bars}</svg>
<p class="note"><span style="color:#8c959f">■</span> before · <span style="color:#2f81f7">■</span> after</p>
<h2>Denies by hook (after)</h2><ul>{deny}</ul>{lat}
</body></html>"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(doc, encoding='utf-8')


def opt(argv, name, default=None):
    if name not in argv:
        return default
    i = argv.index(name)
    return argv[i + 1] if i + 1 < len(argv) and not argv[i + 1].startswith('--') else ''


def main(argv):
    days = int(opt(argv, '--days', 0) or 0)
    data = collect(days)
    split, how = split_date(opt(argv, '--split'))
    turns = [t for d in data for t in d['turns']]
    router = router_rows()
    side = lambda ts: 'after' if split and ts[:10] >= split else 'before'  # noqa: E731
    parts = {}
    for name in ('before', 'after'):
        t = [x for x in turns if side(x['ts']) == name]
        dn = [x for d in data for x in d['denies'] if side(x['ts']) == name]
        calls = sum(d['tool_calls'] for d in data if d['turns'] and side(d['turns'][0]['ts']) == name)
        parts[name] = metrics(t, dn, calls, [r for r in router if side(r.get('t', '')) == name])
    report = {'generated': time.strftime('%Y-%m-%d %H:%M'), 'split': split, 'split_by': how, **parts,
              'weeks': weekly(turns)}
    tests = opt(argv, '--tests')
    if tests:
        report['tests'] = json.loads(Path(tests).read_text(encoding='utf-8'))
    print(f"split {split or '—'} ({how}) · before {parts['before']['turns']} turns · after {parts['after']['turns']} turns")
    w = max(len(label) for _, label, _, _ in METRICS)
    print(f"{'metric':<{w}}  {'before':>10}  {'after':>10}  change")
    for k, label, _, _ in METRICS:
        print(f"{label:<{w}}  {fmt(k, parts['before'].get(k)):>10}  {fmt(k, parts['after'].get(k)):>10}  "
              f"{delta(k, parts['before'].get(k), parts['after'].get(k))}")
    if parts['after'].get('deny_by_hook'):
        print('denies by hook (after): ' + ', '.join(f'{k} {v}' for k, v in parts['after']['deny_by_hook'].items()))
    if '--html' in argv:
        path = Path(opt(argv, '--html') or ROOT / '.tmp' / 'promptclever-report.html')
        html(report, path)
        print(f'html: {path}')
    if '--json' in argv:
        path = Path(opt(argv, '--json') or ROOT / '.tmp' / 'promptclever-report.json')
        path.write_text(json.dumps(report, indent=1, ensure_ascii=False), encoding='utf-8')
        print(f'json: {path}')
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
