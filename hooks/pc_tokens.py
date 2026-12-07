"""Stop hook: show the tokens used by the current turn (last user prompt → now), main agent + subagents.

Reads the session transcript (JSONL) given in the hook input, sums `message.usage` of every API call
since the last real user prompt (one count per message id — a message is split over several lines),
adds subagent transcripts (<session>/subagents/*.jsonl) of the same period, and prints a `systemMessage`.

  python pc_tokens.py           # hook mode: JSON on stdin
  python pc_tokens.py <transcript.jsonl>   # manual check of the last turnNever blocks, never fails the turn: any error → no output, exit 0.
"""
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

KEYS = ('input_tokens', 'cache_creation_input_tokens', 'cache_read_input_tokens', 'output_tokens')
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'tools'))  # pc_costbench.price (one price table)

HANDOFF_TOKENS = 2_000       # .tmp/handoff.md injected after /clear (~6 KB)
COLD_MIN = 20_000            # cache a fresh session must write at least (project rules + CLAUDE.md)
MIN_CALLS_PER_TURN = 3       # never assume fewer remaining calls than this
CTX_CLEAR = 130_000          # context of the last call at / above this → CLEAR_HINT even before break-even (break-even alone fired ~180-200k); 2026-12-01 replay of 7 days: 100-120k best (+2-3.3%), 150k +1.2-1.8%
IDLE_HINT_MIN = 30_000       # cache re-written after a break worth a "cache expired" hint
WINDOW_H = 5                 # plan usage window (hours)
WARN_PCT = 80                # 5 h window used % that gets a ⚠️
TZ = timezone(timedelta(hours=7))  # times shown in UTC+7
RATE_FILE = next((p.parent for p in Path(__file__).resolve().parents if p.name == '.claude'), Path.cwd()) / '.tmp' / 'rate_limits.json'  # time_end of the 5 h window
USAGE_URL = 'https://api.anthropic.com/api/oauth/usage?skip_spend=1'
CACHE_FILE = RATE_FILE.parent / 'token_cache.json'  # per transcript: bytes read + calls of the last KEEP_DAYS
KEEP_DAYS = 8                # calls kept in CACHE_FILE (weekly window + margin)
PACE_S = 3600                # 5 h % samples kept for the recent pace (forecast of the time it reaches 100%)
CLEAR_HINT = '🔴⚠️ NÊN /clear: chi phí cache lớn hơn khởi tạo lại (handoff tự nạp)'
ROUTER_WAIT_S = 170          # auto /clear waits this long for pc_router.py's /verify (hook timeout 180 in settings.json)
STARTED = __import__('time').time()  # Stop hook start (router_blocked)
AUTO_CLEAR = False          # on CLEAR_HINT: open a new tab with the handoff (auto /clear), once per session; off 2026-12-07 (user): warning only
AUTO_DONE = RATE_FILE.parent / 'auto_clear_done.json'  # session ids already moved to a new tab
AUTO_PROMPT = 'vừa làm gì'
AUTO_HOLD = RATE_FILE.parent / 'auto_clear_hold.json'  # .tmp/auto_clear_hold.json: per session, last "⏸ Chưa tự /clear" reasons (shown once)
STUCK_MIN = 60  # background task running this long → "kiểm tra hoặc TaskStop" in the ⏸ message
DONE_MARK ='Đã thực hiện và test chạy đúng theo yêu cầu'  # end-of-reply status of a finished task: only then auto /clear
USAGE_EVERY_S = 900        # refresh used % from /api/oauth/usage at most every 15 min
RETRY_S = 600              # after a failed / empty usage answer, ask again no sooner than this
HIST_FILE = RATE_FILE.parent / 'usage_cost.json'  # [kind, window end, t, used %, API $ of this machine at t] per usage read
HIST_DAYS = 35             # samples kept in HIST_FILE
MIN_PCT = 5                # a window counts for "100% ≈ $X" only from this used % (smaller → rounding noise)
FIT_MIN = 12               # samples of a window kind before fit_weights() answers
PLAN_USD = {'pro': 20.0, 'max': 100.0, 'max_20x': 200.0}  # $ / month of the plan (subscriptionType / rateLimitTier)


def read_lines(path):
    rows = []
    with open(path, encoding='utf-8') as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except ValueError:
                continue
    return rows


def is_prompt(row):
    """A prompt typed by the user (not a tool result, not a hook / meta injection)."""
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
    return not content.lstrip().startswith(('<task-notification>', '<local-command'))


def add_usage(rows, since, totals, seen):
    calls = 0
    for row in rows:
        if row.get('type') != 'assistant' or (since and row.get('timestamp', '') < since):
            continue
        msg = row.get('message') or {}
        usage = msg.get('usage')
        key = msg.get('id') or row.get('requestId') or row.get('uuid')
        if not usage or key in seen:
            continue
        seen.add(key)
        calls += 1
        for k in KEYS:
            totals[k] += int(usage.get(k) or 0)
    return calls


def fmt(n):
    if n >= 1_000_000:
        return f'{n / 1_000_000:.2f}M'
    if n >= 1_000:
        return f'{n / 1_000:.1f}k'
    return str(n)


def main_calls(rows):
    """API calls of the main agent in this session, one per message id: context size, cache write, TTL, model."""
    calls, seen = [], set()
    for row in rows:
        if row.get('type') != 'assistant' or row.get('isSidechain'):
            continue
        msg = row.get('message') or {}
        usage = msg.get('usage')
        key = msg.get('id') or row.get('requestId') or row.get('uuid')
        if not usage or key in seen:
            continue
        seen.add(key)
        cw = int(usage.get('cache_creation_input_tokens') or 0)
        cw1h = int((usage.get('cache_creation') or {}).get('ephemeral_1h_input_tokens') or 0)
        calls.append({'ctx': int(usage.get('input_tokens') or 0) + cw + int(usage.get('cache_read_input_tokens') or 0),
                      'cw': cw, 'h1': cw1h * 2 >= cw, 'model': msg.get('model') or ''})
    return calls


def clear_advice(rows):
    """Suggest /clear when restarting (handoff) is cheaper than continuing within one average turn.

    Continue: every call reads the whole context C from cache (C × cache read price).
    Restart: once, the cold part K of a fresh session is written (K × write price), then every call reads B
    (fresh context measured on this session's first call + handoff). Restart wins after
    n = K × (write − read) / ((C − B) × read) calls; advise when n ≤ calls of an average turn of this session.
    Cache write = 2× input (1h TTL) or 1.25× (5m). Output tokens are the same both ways.
    Also advise once the context reaches CTX_CLEAR (later turns of a long session cost more than one turn shows).
    """
    calls = main_calls(rows)
    prompts = sum(1 for r in rows if is_prompt(r))
    if len(calls) < 2 or not prompts:
        return ''
    from pc_costbench import price
    first, last = calls[0], calls[-1]
    base = first['ctx'] + HANDOFF_TOKENS
    cold = max(first['cw'], COLD_MIN) + HANDOFF_TOKENS
    p_in, _, p_cr = price(last['model'] or None)
    write = p_in * (2 if last['h1'] else 1.25)
    gain = (last['ctx'] - base) * p_cr / 1_000_000
    if gain <= 0:
        return ''
    extra = cold * (write - p_cr) / 1_000_000
    n_break = extra / gain
    per_turn = max(MIN_CALLS_PER_TURN, len(calls) / prompts)
    ttl = 60 if last['h1'] else 5
    if n_break <= per_turn or last['ctx'] >= CTX_CLEAR:
        return f'{CLEAR_HINT} · ngữ cảnh {fmt(last["ctx"])} token'
    return idle_hint(rows, ttl)


def idle_hint(rows, ttl):
    """Only after a real break: this turn's prompt came > ttl minutes after the previous answer and its first call
    re-wrote ≥ IDLE_HINT_MIN tokens of cache (expired) → say what the break cost. Working without breaks → ''."""
    from pc_costbench import parse_ts
    idx = next((i for i in range(len(rows) - 1, -1, -1) if is_prompt(rows[i])), None)
    if idx is None:
        return ''
    prev = next((parse_ts(r.get('timestamp', '')) for r in reversed(rows[:idx]) if r.get('type') == 'assistant'), None)
    start = parse_ts(rows[idx].get('timestamp', ''))
    first = next((r for r in rows[idx:] if r.get('type') == 'assistant' and (r.get('message') or {}).get('usage')), None)
    if not prev or not start or not first:
        return ''
    gap = (start - prev).total_seconds() / 60
    cw = int((first['message']['usage']).get('cache_creation_input_tokens') or 0)
    if gap <= ttl or cw < IDLE_HINT_MIN:
        return ''
    return f'💡 Vừa nghỉ {gap:.0f} phút → cache hết hạn, ghi lại {fmt(cw)} token; lần sau nghỉ >{ttl} phút thì /clear trước'


def save_rate_limits():
    """statusLine mode: Claude Code passes the plan's real 5 h window only to the status line
    (`rate_limits.five_hour` = used_percentage, resets_at in unix seconds, all devices + claude.ai).
    Save it for the Stop hook and print a short status line."""
    data = json.loads(sys.stdin.buffer.read().decode('utf-8') or '{}')
    five = (data.get('rate_limits') or {}).get('five_hour')
    if not five or not five.get('resets_at'):
        return ''
    five['saved_at'] = int(datetime.now(timezone.utc).timestamp())
    seven = (data.get('rate_limits') or {}).get('seven_day') or {}
    if seven.get('resets_at'):
        five['seven_day_end'] = int(seven['resets_at'])
    RATE_FILE.parent.mkdir(exist_ok=True)
    RATE_FILE.write_text(json.dumps(five), encoding='utf-8')
    end = datetime.fromtimestamp(int(five['resets_at']), TZ)
    return f'5h {five.get("used_percentage", 0):.0f}% · reset {end:%H:%M}'


def fetch_window_end(now):
    """GET /api/oauth/usage (the extension's Usage panel source; no model call, no tokens) with the login token
    of ~/.claude/.credentials.json (never printed / stored) → end + used % of the 5 h and the weekly window.
    Called when the saved time_end is missing / passed or the last call is older than USAGE_EVERY_S;
    a failed / empty answer keeps the saved values and waits RETRY_S."""
    try:
        saved = json.loads(RATE_FILE.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        saved = {}
    since = now - (saved.get('checked_at') or 0)
    ok = saved.get('resets_at') and saved['resets_at'] > now
    if since < (USAGE_EVERY_S if ok else RETRY_S):
        return
    import urllib.request  # lazy: ~40 ms, needed only when the usage API is actually called
    out = dict(saved, checked_at=now)
    if not ok:
        out['resets_at'] = None
    try:
        cred = json.loads((Path.home() / '.claude' / '.credentials.json').read_text(encoding='utf-8'))
        req = urllib.request.Request(USAGE_URL, headers={
            'Authorization': 'Bearer ' + cred['claudeAiOauth']['accessToken'],
            'anthropic-beta': 'oauth-2025-04-20', 'Content-Type': 'application/json'})
        with urllib.request.urlopen(req, timeout=5) as r:
            usage = json.loads(r.read().decode('utf-8'))
        # same answer carries both windows: end (unix s) + utilization (%)
        for end_key, pct_key, name in (('resets_at', 'used_percentage', 'five_hour'),
                                       ('seven_day_end', 'seven_day_pct', 'seven_day')):
            win = usage.get(name) or {}
            if win.get('resets_at'):
                out[end_key] = int(datetime.fromisoformat(win['resets_at'].replace('Z', '+00:00')).timestamp())
            if win.get('utilization') is not None:
                out[pct_key] = float(win['utilization'])
        out['saved_at'] = now
        oauth = cred['claudeAiOauth']
        out['plan'] = 'max_20x' if '20x' in (oauth.get('rateLimitTier') or '') else oauth.get('subscriptionType')
        record_sample(now, out)
        # 5 h % samples of the current window (last PACE_S) → recent pace for the "full at" forecast
        samples = [s for s in out.get('samples') or [] if s[0] >= now - PACE_S and out.get('resets_at') == saved.get('resets_at')]
        if out.get('used_percentage') is not None:
            samples.append([now, out['used_percentage']])
        out['samples'] = samples
    except Exception:
        pass
    RATE_FILE.parent.mkdir(exist_ok=True)
    RATE_FILE.write_text(json.dumps(out), encoding='utf-8')


_ALL_CALLS = None


def all_calls(now):
    """Calls of the last KEEP_DAYS on this machine (all projects, subagents too): {(ts, tokens): (ts, tokens, $)}.

    Per transcript, CACHE_FILE keeps the byte offset already read + its calls (ts, tokens, $ per message id);
    a later run reads only the bytes appended after that offset (complete lines only) and keeps calls newer
    than the newest cached ts. A file that shrank (rewritten) is read again from the start. Cached once per run."""
    global _ALL_CALLS
    if _ALL_CALLS is not None:
        return _ALL_CALLS
    from pc_costbench import calls_of, call_cost
    try:
        cache = json.loads(CACHE_FILE.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        cache = {}
    old = (now - timedelta(days=KEEP_DAYS)).strftime('%Y-%m-%dT%H:%M:%S')
    fresh = {}
    for f in (Path.home() / '.claude' / 'projects').glob('**/*.jsonl'):
        try:
            st = f.stat()
        except OSError:
            continue
        if st.st_mtime < now.timestamp() - KEEP_DAYS * 86400:
            continue
        key = str(f)
        entry = cache.get(key) or {}
        offset = entry.get('offset', 0)
        calls = entry.get('calls') or {}
        if st.st_size < offset or any(len(v) < 6 for v in calls.values()):  # rewritten / old format → read again
            offset, calls = 0, {}
        if st.st_size > offset:
            with open(f, 'rb') as fh:
                fh.seek(offset)
                chunk = fh.read()
            end = chunk.rfind(b'\n') + 1  # a half-written last line waits for the next run
            rows = []
            for line in chunk[:end].decode('utf-8', 'replace').splitlines():
                try:
                    rows.append(json.loads(line))
                except ValueError:
                    continue
            last = max((v[0] for v in calls.values()), default='')
            # message id of each call (calls_of drops it): a message split over the offset merges on the next run
            ids = {}
            for r in rows:
                msg = r.get('message') or {}
                if r.get('type') == 'assistant' and msg.get('usage'):
                    ids[(r.get('timestamp', ''), msg.get('model', ''))] = msg.get('id') or r.get('uuid')
            for c in calls_of(rows):
                if c['ts'] < last:
                    continue
                cid = ids.get((c['ts'], c['model'])) or c['ts']
                tokens = c['inp'] + c['cw5'] + c['cw1h'] + c['cr'] + c['out']
                calls[cid] = [c['ts'], tokens, round(call_cost(c), 6), c['cr'], c['inp'] + c['cw5'] + c['cw1h'], c['out']]
            offset += end
        calls = {k: v for k, v in calls.items() if v[0] >= old}
        fresh[key] = {'offset': offset, 'calls': calls}
    try:
        CACHE_FILE.parent.mkdir(exist_ok=True)
        CACHE_FILE.write_text(json.dumps(fresh, separators=(',', ':')), encoding='utf-8')
    except OSError:
        pass
    merged = {}
    for entry in fresh.values():
        for cid, call in entry['calls'].items():
            merged[cid] = call  # one per message id: resumed sessions / subagent copies share it
    _ALL_CALLS = merged
    return merged


def record_sample(now, rate):
    """At each usage read: API $ of this machine in both windows at that same moment, next to the used % →
    HIST_FILE (kept HIST_DAYS). Base of full_cost(); $ and % taken together, never % of 15:01 vs $ of now."""
    try:
        hist = json.loads(HIST_FILE.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        hist = []
    at = datetime.fromtimestamp(now, timezone.utc)
    for kind, end_key, pct_key, hours in (('5h', 'resets_at', 'used_percentage', WINDOW_H),
                                          ('7d', 'seven_day_end', 'seven_day_pct', 168)):
        end, pct = rate.get(end_key), rate.get(pct_key)
        if end and pct is not None and now < end:
            _, cost, kinds = window_cost(datetime.fromtimestamp(end, timezone.utc) - timedelta(hours=hours), at)
            hist.append([kind, end, now, pct, round(cost, 4)] + kinds)  # + cache read, new input, output
    hist = [h for h in hist if h[2] >= now - HIST_DAYS * 86400]
    HIST_FILE.parent.mkdir(exist_ok=True)
    HIST_FILE.write_text(json.dumps(hist, separators=(',', ':')), encoding='utf-8')


def full_cost(kind):
    """API $ of 100% of a window ('5h' / '7d') = 100 × Σ$ / Σ% over the latest sample of each window in HIST_FILE
    (current window + history) with % ≥ MIN_PCT — weighted by use, so a nearly empty window weighs little.
    → (usd, windows) or None. Counts this machine only: use on claude.ai / other machines raises % without $,
    so the result is a lower bound."""
    try:
        hist = json.loads(HIST_FILE.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    last = {}
    for h in hist:  # appended in time order → the latest sample per window wins
        k, end, _, pct, cost = h[:5]
        if k == kind and pct >= MIN_PCT:
            last[end] = (pct, cost)
    if not last:
        return None
    return 100 * sum(c for _, c in last.values()) / sum(p for p, _ in last.values()), len(last)


def _solve(rows, cols):
    """Least squares without intercept on columns `cols` of rows [(y, [x…])] → {col: w} or None (singular)."""
    n = len(cols)
    a = [[sum(x[i] * x[j] for _, x in rows) for j in cols] + [sum(y * x[i] for y, x in rows)] for i in cols]
    for i in range(n):  # Gauss-Jordan with partial pivot
        p = max(range(i, n), key=lambda r: abs(a[r][i]))
        if abs(a[p][i]) < 1e-12:
            return None
        a[i], a[p] = a[p], a[i]
        for r in range(n):
            if r != i:
                f = a[r][i] / a[i][i]
                a[r] = [v - f * w for v, w in zip(a[r], a[i])]
    return {c: a[i][n] / a[i][i] for i, c in enumerate(cols)}


def fit_weights(kind):
    """Quota weight of each token type, fitted on HIST_FILE: used % = w_cr·cache read + w_new·new input + w_out·output
    (tokens in M), least squares without intercept (a window starts at 0% / 0 tokens), every weight ≥ 0 (best of all
    column subsets). Every sample of `kind` that carries token types is one cumulative point of its window.
    → {'w': [cr, new, out] (% per 1M), 'r2' (uncentered), 'n', 'windows'} or None when fewer than FIT_MIN samples.
    Use on claude.ai / other machines adds % without tokens → noise in the fit."""
    from itertools import combinations
    try:
        hist = json.loads(HIST_FILE.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    rows = [(h[3], [v / 1e6 for v in h[5:8]]) for h in hist if h[0] == kind and len(h) >= 8]
    if len(rows) < FIT_MIN:
        return None
    best = None
    for k in (3, 2, 1):
        for cols in combinations(range(3), k):
            w = _solve(rows, cols)
            if w is None or any(v < 0 for v in w.values()):
                continue
            sse = sum((y - sum(w[c] * x[c] for c in cols)) ** 2 for y, x in rows)
            if best is None or sse < best[0]:
                best = (sse, [w.get(c, 0.0) for c in range(3)])
    sst = sum(y * y for y, _ in rows)
    if not best or not sst:
        return None
    windows = len({h[1] for h in hist if h[0] == kind and len(h) >= 8})
    return {'w': best[1], 'r2': 1 - best[0] / sst, 'n': len(rows), 'windows': windows}


def fit_text(kind, label):
    """'• Trọng số hạn mức …' line: weight of cache read / new input vs output, next to the API price ratio
    (default model; new input ≈ 1h cache write = 2× input). '' without a fit."""
    fit = fit_weights(kind)
    if not fit:
        return ''
    from pc_costbench import price
    p_in, p_out, p_cr = price(None)
    w_cr, w_new, w_out = fit['w']
    head = f'• Trọng số hạn mức {label} ({fit["n"]} mẫu, {fit["windows"]} khung, R² {fit["r2"]:.2f}):'
    if w_out <= 0:  # output dropped by the fit → % per 1M tokens
        return f'{head} %/1M token: đọc cache {w_cr:.3f} · input mới {w_new:.3f} · output 0'
    return (f'{head} so với output: đọc cache ×{w_cr / w_out:.4f} (API ×{p_cr / p_out:.4f})'
            f' · input mới ×{w_new / w_out:.3f} (API ×{2 * p_in / p_out:.3f}) · 1M output = {w_out:.2f}%')


def plan_ratio(week_usd, plan):
    """API $ of a full week ÷ the plan's $ per week (month × 12 / 52); None for an unknown plan."""
    month = PLAN_USD.get(plan or '')
    return week_usd / (month * 12 / 52) if month else None


def window_cost(start, now):
    """Tokens, API-price $ and [cache read, new input (input + cache write), output] tokens of the Claude Code calls
    on this machine (all projects, subagents too) since `start`."""
    from pc_costbench import parse_ts
    tokens = cost = 0
    kinds = [0, 0, 0]
    for ts, t, c, cr, new, out in all_calls(now).values():
        d = parse_ts(ts)
        if d and start <= d <= now:
            tokens += t
            cost += c
            kinds[0] += cr
            kinds[1] += new
            kinds[2] += out
    return tokens, cost, kinds


def window_text():
    """time_end = real reset of the 5 h window (/api/oauth/usage, every USAGE_EVERY_S), time_start = time_end − 5 h;
    tokens / $ of this machine in between. Nothing when time_end is unknown (no guessing)."""
    now = datetime.now(timezone.utc)
    fetch_window_end(int(now.timestamp()))
    try:
        five = json.loads(RATE_FILE.read_text(encoding='utf-8'))
        end = datetime.fromtimestamp(int(five['resets_at']), timezone.utc)
    except (OSError, ValueError, KeyError, TypeError):
        return []
    if now >= end:
        return []
    start = end - timedelta(hours=WINDOW_H)
    left = int((end - now).total_seconds() // 60)
    reset = f'{left // 60}h{left % 60:02d}' if left >= 60 else f'{left} phút'
    seen = datetime.fromtimestamp(int(five.get('saved_at') or 0), TZ)

    def used(pct):
        """(warning mark, ' đã dùng N% (lúc HH:MM) ·') of a window, empty when the % is unknown."""
        if pct is None:
            return '', ''
        return ('⚠️ ' if pct >= WARN_PCT else ''), f' đã dùng {pct:.0f}% (lúc {seen:%H:%M}) ·'

    lines = []
    # weekly window: end saved by the same fetch; shown until it passes
    if five.get('seven_day_end'):
        end7 = datetime.fromtimestamp(int(five['seven_day_end']), timezone.utc)
        if now < end7:
            tokens7, cost7, _ = window_cost(end7 - timedelta(days=7), now)
            warn, pct = used(five.get('seven_day_pct'))
            if pct:  # used % vs share of the week already gone
                gone = (now - (end7 - timedelta(days=7))).total_seconds() / (7 * 86400) * 100
                pct = pct[:-2] + f' / đã qua {gone:.0f}% tuần ·'
            full7, ratio = full_cost('7d'), ''
            if full7:
                n = plan_ratio(full7[0], five.get('plan'))
                ratio = f' · 100% ≈ ${full7[0]:.0f}' + (f' ≈ {n:.0f}× giá gói' if n else '') + f' ({full7[1]} tuần)'
            lines.append(f'• {warn}Tuần đến {end7.astimezone(TZ):%d/%m %H:%M}:{pct} {fmt(tokens7)} token'
                         f' ≈ ${cost7:.2f} giá API{ratio}')
    tokens, cost, _ = window_cost(start, now)
    warn, pct = used(five.get('used_percentage'))
    full = full_at(five, start, end)
    full5 = full_cost('5h')
    full5 = f' · 100% ≈ ${full5[0]:.0f} ({full5[1]} khung)' if full5 else ''
    lines.append(f'• {warn}Khung 5h {start.astimezone(TZ):%H:%M}–{end.astimezone(TZ):%H:%M}:{pct}'
                 f' {fmt(tokens)} token ≈ ${cost:.2f} giá API{full5} · reset sau {reset}{full}')
    lines += [t for t in (fit_text('5h', '5h'), fit_text('7d', 'tuần')) if t]
    return lines


def full_at(five, start, end):
    """' · ⏳ hết ~HH:MM' when the 5 h window reaches 100% before its reset at the current pace, else ''.
    Pace = change over the samples of the last PACE_S (span ≥ 10 min), else the average since the window start."""
    pct, at = five.get('used_percentage'), five.get('saved_at')
    if pct is None or not at or pct >= 100:
        return ''
    samples = five.get('samples') or []
    if len(samples) >= 2 and samples[-1][0] - samples[0][0] >= 600:
        rate = (samples[-1][1] - samples[0][1]) / (samples[-1][0] - samples[0][0])
    else:
        rate = pct / max(at - start.timestamp(), 60)
    if rate <= 0:
        return ''
    t = at + (100 - pct) / rate
    if t >= end.timestamp():
        return ''
    return f' · ⏳ hết ~{datetime.fromtimestamp(t, TZ):%H:%M}'


def turn_cost(groups, since):
    """API-price $ of the calls since the last prompt, one per message id: [main agent, each subagent …]."""
    from pc_costbench import calls_of, call_cost
    costs, seen = [], set()
    for rows in groups:
        total = 0.0
        for c in calls_of(rows):
            key = (c['ts'], c['model'], c['cr'], c['out'])
            if (not since or c['ts'] >= since) and key not in seen:
                seen.add(key)
                total += call_cost(c)
        costs.append(total)
    return costs


def report(transcript):
    path = Path(transcript)
    rows = read_lines(path)
    since = ''
    for row in reversed(rows):
        if is_prompt(row):
            since = row.get('timestamp', '')
            break
    totals = dict.fromkeys(KEYS, 0)
    seen = set()
    add_usage(rows, since, totals, seen)

    agents = 0
    groups = [rows]
    sub_dir = path.with_suffix('') / 'subagents'
    if sub_dir.is_dir():
        for f in sub_dir.glob('*.jsonl'):
            sub_rows = read_lines(f)
            if add_usage(sub_rows, since, totals, seen):
                agents += 1
                groups.append(sub_rows)

    total = sum(totals.values())
    if not total:
        return ''
    new = totals['input_tokens'] + totals['cache_creation_input_tokens']
    detail = [f'cache đọc {fmt(totals["cache_read_input_tokens"])}', f'input mới {fmt(new)}',
              f'output {fmt(totals["output_tokens"])}']
    # shown by Claude Code as "Stop says: <text>" (label fixed by Claude Code)
    try:
        costs = turn_cost(groups, since)
        cost = f' ≈ ${sum(costs):.2f} giá API (Pro: không tính tiền)'
        if agents:  # split: main agent vs subagents
            detail.append(f'chính ${costs[0]:.2f} · {agents} sub agent ${sum(costs[1:]):.2f}')
    except Exception:
        cost = ''
        if agents:
            detail.append(f'{agents} sub agent')
    lines = [f'• Lượt này {fmt(total)} token{cost} ({" · ".join(detail)})']
    try:
        lines += window_text()
    except Exception:
        pass
    try:
        advice = clear_advice(rows)
    except Exception:
        advice = ''
    if advice:
        lines.append(advice)
    return '\n'.join(lines)


def router_blocked(session_id):
    """Wait for the parallel Stop hook pc_router.py (/verify) of this turn: it writes last_stop into its state.
    True when it blocked the Stop (the session must go on fixing) or did not finish within ROUTER_WAIT_S."""
    import time
    state = RATE_FILE.parent / 'skill-router' / f'{session_id or "default"}.json'
    since = STARTED - 3  # both hooks start together; a last_stop older than this belongs to an earlier turn
    while time.time() - STARTED < ROUTER_WAIT_S:
        try:
            last = json.loads(state.read_text(encoding='utf-8')).get('last_stop') or {}
        except (OSError, ValueError):
            last = {}
        if last.get('at', 0) >= since:
            return bool(last.get('block'))
        time.sleep(0.5)
    return True


def clear_blockers(transcript, now=None):
    """Reasons (Vietnamese) not to auto /clear now; [] = safe. One pass over the transcript, structured fields only
    (tool output text is never scanned: a grep of another transcript would bring its task ids in).
    1. background work still running: Bash run_in_background, Monitor, async Agent started (toolUseResult
       backgroundTaskId / Monitor taskId / async_launched agentId) without a delivered <task-notification> with a
       <status> (attachment, user message or queue-operation remove / dequeue) or a TaskStop; shown with its age.
       One only enqueued still counts: Claude will be re-invoked for it.
    2. queued input: queue-operation enqueue not yet matched by dequeue / remove (a prompt typed mid-turn).
    3. /loop or cron of the session: ScheduleWakeup (not stop) whose delay has not run out, CronCreate recurring
       minus CronDelete, CronCreate one-shot whose prompt was not delivered yet.
    4. last answer without DONE_MARK (it asks the user or names a next step)."""
    import re
    from pc_costbench import parse_ts
    now = now or datetime.now(timezone.utc)
    # one notification may list several ids (orphan summary of tasks cut by a closed session)
    finished = re.compile(r'<task-notification>((?:(?!</task-notification>).)*?<status>\w+</status>)', re.S)
    run, done, queued, last_text = {}, set(), 0, ''
    wake_until, cron_rec, cron_once = None, 0, []
    keys = ('backgroundTaskId', 'timeoutMs', 'async_launched', 'task-notification', 'Successfully stopped',
            'queue-operation', '"assistant"')

    def ts(row):
        t = parse_ts(row.get('timestamp', ''))
        return t.replace(tzinfo=timezone.utc) if t and t.tzinfo is None else t
    try:
        with open(transcript, encoding='utf-8') as f:
            for line in f:
                if not any(k in line for k in keys) and not any(p and p in line for p in cron_once):
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                kind = row.get('type')
                if kind == 'assistant' and not row.get('isSidechain'):
                    for c in (row.get('message') or {}).get('content') or []:
                        if not isinstance(c, dict):
                            continue
                        if c.get('type') == 'text' and c.get('text', '').strip():
                            last_text = c['text']
                        if c.get('type') != 'tool_use':
                            continue
                        inp = c.get('input') or {}
                        if c.get('name') == 'ScheduleWakeup':
                            delay = min(3600, max(60, int(inp.get('delaySeconds') or 0)))
                            t = ts(row)
                            wake_until = None if inp.get('stop') or not t else t + timedelta(seconds=delay + 120)
                        elif c.get('name') == 'CronCreate':
                            if inp.get('recurring', True):
                                cron_rec += 1
                            else:
                                cron_once.append(str(inp.get('prompt') or ''))
                        elif c.get('name') == 'CronDelete':
                            cron_rec = max(0, cron_rec - 1)
                    continue
                res = row.get('toolUseResult')
                if kind == 'user' and isinstance(res, dict):
                    tid = res.get('backgroundTaskId') and ('script', res['backgroundTaskId']) \
                        or ('timeoutMs' in res and res.get('taskId') and ('monitor', res['taskId'])) \
                        or (res.get('status') == 'async_launched' and res.get('agentId') and ('agent', res['agentId']))
                    if tid and tid[1] not in run:
                        run[tid[1]] = (tid[0], ts(row))
                    if res.get('task_id') and str(res.get('message', '')).startswith('Successfully stopped'):
                        done.add(res['task_id'])  # TaskStop
                if kind == 'attachment':
                    text = (row.get('attachment') or {}).get('prompt')
                elif kind == 'queue-operation':
                    op = row.get('operation')
                    queued += 1 if op == 'enqueue' else -1 if op in ('remove', 'dequeue') else 0
                    text = row.get('content') if op in ('remove', 'dequeue') else None
                elif kind == 'user':
                    text = (row.get('message') or {}).get('content')
                else:
                    text = None
                if isinstance(text, str):
                    for ids in finished.findall(text):
                        done.update(re.findall(r'<task-id>([^<]+)</task-id>', ids))
                    cron_once = [p for p in cron_once if not p or p not in text]  # one-shot fired
    except OSError:
        return []
    out = []
    for tid, (what, start) in run.items():
        if tid not in done:
            mins = int((now - start).total_seconds() // 60) if start else -1
            age = '' if mins < 0 else f' chạy {mins} phút' if mins < 60 else f' chạy {mins // 60} giờ'
            stuck = ' (kiểm tra hoặc TaskStop)' if mins >= STUCK_MIN else ''
            out.append(f'{what} nền {tid}{age}{stuck}')
    if queued > 0:
        out.append(f'{queued} prompt / thông báo đang chờ trong hàng đợi')
    if wake_until and now < wake_until:
        out.append('/loop đang hẹn giờ (ScheduleWakeup)')
    if cron_rec or cron_once:
        out.append(f'{cron_rec + len(cron_once)} cron của phiên còn hiệu lực')
    if not last_text.rstrip().rstrip('.').endswith(DONE_MARK):  # the closing line, not a quote of it in the middle
        out.append(f'câu trả lời cuối chưa có «{DONE_MARK}» (còn bước tiếp / câu hỏi)')
    return out


def session_title(transcript):
    """Title of the session = label of its Claude tab: last `custom-title` (renamed), else last `ai-title` of the transcript."""
    custom = ai = ''
    try:
        with open(transcript, encoding='utf-8') as f:
            for line in f:
                if '-title"' not in line:
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if row.get('type') == 'custom-title':
                    custom = row.get('customTitle') or custom
                elif row.get('type') == 'ai-title':
                    ai = row.get('aiTitle') or ai
    except OSError:
        pass
    return custom or ai


def auto_clear(transcript, session_id):
    """Auto /clear (no hook can run /clear): write the handoff now, flag it for the SessionStart (startup) hook
    (pc_handoff.py --inject-auto), then New Conversation in the same panel via the local extension
    (vscode://local.claude-autoclear/run, .claude/promptclever/tools/pc_autoclear) or, without it, a new Claude Code tab
    (vscode://anthropic.claude-code/open?prompt=…) — no key presses. Once per session; off when AUTO_CLEAR is False."""
    if not AUTO_CLEAR:
        return ''
    import os
    import subprocess
    from urllib.parse import quote
    try:
        done = json.loads(AUTO_DONE.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        done = []
    if session_id in done:
        return ''
    if router_blocked(session_id):
        return ''
    blockers = clear_blockers(transcript)
    if blockers:  # a new conversation would drop them; not marked done → a later Stop without blockers clears
        import re
        # shown once per set of reasons (task ages left out: they change every turn)
        key = re.sub(r' chạy \d+ (phút|giờ)( \(kiểm tra hoặc TaskStop\))?', '', '; '.join(blockers))
        try:
            hold = json.loads(AUTO_HOLD.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            hold = {}
        if hold.get(session_id) == key:
            return ''
        hold.pop(session_id, None)
        hold[session_id] = key
        AUTO_HOLD.write_text(json.dumps(dict(list(hold.items())[-50:]), ensure_ascii=False), encoding='utf-8')
        return '\n⏸ Chưa tự /clear: ' + '; '.join(blockers) + ' → sẽ /clear ở lượt sau khi hết'
    root = RATE_FILE.parents[1]
    subprocess.run([sys.executable, str(Path(__file__).resolve().parents[1] / 'tools' / 'pc_handoff.py'), transcript],
                   cwd=root, capture_output=True, timeout=30)
    AUTO_DONE.write_text(json.dumps((done + [session_id])[-50:]), encoding='utf-8')
    (root / '.tmp' / 'auto_clear.flag').write_text(session_id, encoding='utf-8')
    # local extension (.claude/promptclever/tools/pc_autoclear) → New Conversation in this same panel; else a new tab
    # title / session / ws: the extension acts only on the Claude tab of THIS session, in this workspace's window
    if list((Path.home() / '.vscode' / 'extensions').glob('local.claude-autoclear-*')):
        query = 'title=' + quote(session_title(transcript)) + '&session=' + quote(session_id) + '&ws=' + quote(str(root)) \
            + '&prompt=' + quote(AUTO_PROMPT)
        os.startfile('vscode://local.claude-autoclear/run?' + query)
        return '\n🔄 Tự /clear (New Conversation, kèm handoff) nếu tab này đang mở phía trước'
    os.startfile('vscode://anthropic.claude-code/open?prompt=' + quote(AUTO_PROMPT))
    return '\n🔄 Đã tự mở hội thoại mới (thay /clear, kèm handoff) → làm tiếp ở tab mới, đóng tab này'


def main():
    try:
        if sys.argv[1:2] == ['--statusline']:
            sys.stdout.buffer.write(save_rate_limits().encode('utf-8'))
            return
        if sys.argv[1:2] == ['--fit']:  # quota weights per token type (HIST_FILE), raw numbers
            for kind in ('5h', '7d'):
                fit = fit_weights(kind)
                n = sum(1 for h in json.loads(HIST_FILE.read_text(encoding='utf-8')) if h[0] == kind and len(h) >= 8) \
                    if HIST_FILE.exists() else 0
                text = json.dumps(fit) if fit else f'chưa đủ mẫu ({n}/{FIT_MIN})'
                sys.stdout.buffer.write(f'{kind}: {text}\n'.encode('utf-8'))
            return
        if len(sys.argv) > 1:
            sys.stdout.buffer.write((report(sys.argv[1]) + '\n').encode('utf-8'))
            return
        data = json.loads(sys.stdin.buffer.read().decode('utf-8') or '{}')
        transcript = data.get('transcript_path')
        if not transcript:
            return
        text = report(transcript)
        if text and CLEAR_HINT in text:
            text += auto_clear(transcript, data.get('session_id') or '')
        if text:
            sys.stdout.buffer.write(json.dumps({'systemMessage': text}, ensure_ascii=False).encode('utf-8'))
    except Exception:
        pass


if __name__ == '__main__':
    main()
