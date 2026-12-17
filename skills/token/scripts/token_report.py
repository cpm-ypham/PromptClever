"""Full /token report as text, no model needed: digest (analyze.build) + weekly table (history), Vietnamese.

Every number, ranking and saving estimate is computed here from the digest; the model is only needed for
commentary the rules below cannot give (why one turn was unusual).

  python .claude/promptclever/skills/token/scripts/token_report.py [--days 7] [--weeks 6]

Savings (per week, API price; % quota = saving / quota.full_week_usd):
  output        20% of output $ (split multi-step turns, lower effort)
  long_context  lever $ (upper bound)
  baseline      upper bound: always-loaded items pc_baseline.measure() finds unused in the last 20 sessions,
                calls × their tokens × cache-read price + sessions × their tokens × cache-write price
  idle_rewarm   lever $ − re-warms × a fresh baseline write
  waste         carry $ + failed calls × median $ per call (rough)
Levers < $1 / week or < 2% of the total are skipped. Running it updates .tmp/token/last.json like analyze.py.
"""
import argparse
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import analyze  # noqa: E402
import history  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / 'tools'))
import pc_baseline  # noqa: E402
from pc_plain import box  # noqa: E402

BASELINE_SESSIONS = 20


def num(v, dec=0):
    s = f'{v:,.{dec}f}'
    return s.replace(',', '\0').replace('.', ',').replace('\0', '.')


def usd(v):
    return '$' + num(v, 0 if abs(v) >= 20 else 1)


def kt(tokens):
    return f'{num(tokens / 1e3)}k'


def short(prompt, words=4):
    out = []
    for w in prompt.split():
        if '\\' in w or '/' in w:
            w = re.split(r'[\\/]', w.rstrip('\\/'))[-1]
        out.append(w)
        if len(out) == words:
            break
    return ' '.join(out).replace('"', "'") + '…'


def advice(d):
    L, m, scale = d['levers'], d['money'], 7 / d['window_days']
    cr_price = m['cache_read'] / m['tok_cache_read'] if m['tok_cache_read'] else 0
    cw_price = m['cache_write'] / m['tok_new'] if m['tok_new'] else 0
    by_at = {t['at']: t for t in d['top_turns']}
    items = []

    o = L['output']
    big = [by_at.get(t['at'], t) | {'prompt': t['prompt']} for t in o['top_turns'][:3]]
    names = ', '.join(f'"{short(t["prompt"])}"' for t in big)
    costs = [t['cost'] for t in big if 'cost' in t]
    calls = [t['calls'] for t in big if 'calls' in t]
    ctx = [t['ctx_end'] for t in big if 'ctx_end' in t]
    ev = f'Các lượt {names}'
    if costs:
        ev += f' tốn {usd(min(costs))}–{usd(max(costs))} mỗi lượt, {min(calls)}–{max(calls)} lệnh gọi, ngữ cảnh lên {kt(min(ctx))}–{kt(max(ctx))}'
    items.append((o['usd'] * 0.2 * scale, f'Output: {usd(o["usd"] * scale)}/tuần ({o["share"]:.0%})', ev + '.',
                  'khi giao việc nhiều bước, mỗi lượt chỉ giao 1–2 bước rồi `/clear`; việc đơn giản → effort thấp.', False))

    lc = L['long_context']
    if lc.get('usd'):
        top = max(d['top_turns'], key=lambda t: t['ctx_end'], default=None)
        ev = f'{lc["sessions_over"]} phiên vượt {kt(lc["threshold"])}, cao nhất {kt(lc["max_ctx"])}'
        if top:
            ev += f' (lượt "{short(top["prompt"])}" tốn {usd(top["cost"])} với {top["calls"]} lệnh gọi)'
        ev += '. Hook `pc_tokens.py` chưa ngắt kịp → ngưỡng cao hoặc auto-clear tắt / bị giữ'
        items.append((lc['usd'] * scale, f'Ngữ cảnh dài: tối đa {usd(lc["usd"] * scale)}/tuần', ev + '.',
                      'thấy 🔴 hoặc xong task → `/clear` ngay (handoff tự động).', True))

    b = L['baseline']
    n_bl, its = pc_baseline.measure(BASELINE_SESSIONS)
    own = [i for i in its if i['tokens']]
    own_tok = sum(i['tokens'] for i in own)
    cut = sum(i['tokens'] for i in own if i['status'] == 'unused')
    save_b = (d['calls'] * cut * cr_price + d['sessions'] * cut * cw_price) * scale
    items.append((save_b, f'Ngữ cảnh nền: trung vị {kt(b["median_tokens"])}, max {kt(b["max_tokens"])}',
                  f'Đọc lại ở {num(d["calls"])} lệnh gọi, ghi lại ở {num(d["sessions"])} phiên. '
                  f'Repo kiểm soát {kt(own_tok)} (CLAUDE.md, rule luôn nạp, MEMORY.md, mô tả skill / agent); '
                  f'phần còn lại là system prompt + schema tool của Claude Code. '
                  f'{kt(cut)} không thấy dùng trong {n_bl} phiên gần nhất.',
                  'xem mục `unused` của `pc_baseline.py`; chỉ cắt mô tả skill / agent / mục thật sự thừa '
                  '(rule hành vi không để dấu vết nhưng vẫn cần).', True))

    ir = L['idle_rewarm']
    if ir.get('usd'):
        save_i = max(ir['usd'] - ir['count'] * b['median_tokens'] * cw_price, 0) * scale
        t0 = ir['top'][0] if ir.get('top') else None
        ev = f'{ir["count"]} lần ghi lại cache sau khi nghỉ > 1 giờ'
        if t0:
            ev += f'; lớn nhất {t0["at"][8:10]}/{t0["at"][5:7]}: nghỉ {t0["gap_min"]} phút → ghi lại {kt(t0["tokens"])}, {usd(t0["cost"])}'
        items.append((save_i, f'Nghỉ lâu rồi quay lại: {usd(ir["usd"] * scale)}/tuần', ev + '.',
                      'trước khi nghỉ > 1 giờ: chốt việc + `/clear`.', False))

    ts, ca = d['turn_stats'], L['carry']
    w = ts['waste_tags']
    per_call = d['total_usd'] / d['calls'] if d['calls'] else 0
    save_w = (ca.get('usd', 0) + w.get('error', 0) * per_call) * scale
    tops = ', '.join(f'`{t["what"].removeprefix("Read ")[:30]}` ×{t["n"]}' for t in ca.get('top', [])[:2])
    ev = (f'{w.get("error", 0)} lệnh lỗi, {w.get("serial", 0)} chuỗi đọc tuần tự, {usd(ca.get("usd", 0))} mang theo kết quả tool lớn'
          + (f' ({tops})' if tops else ''))
    sa = L['subagents']
    sub = ''
    if sa.get('count'):
        sub = ('Subagent rẻ hơn làm trực tiếp' if sa['usd'] < sa['inline_usd'] else 'Subagent đắt hơn làm trực tiếp') + \
              f' ({usd(sa["usd"])} so với {usd(sa["inline_usd"])})' + (' → tiếp tục dùng.' if sa['usd'] < sa['inline_usd'] else ' → làm inline.')
    items.append((save_w, 'Lệnh gọi lỗi và đọc tuần tự', ev + '.',
                  'gộp các lần đọc độc lập vào một lượt, file lớn đọc `offset/limit`; chi tiết `pc_waste.py`.' + (f' {sub}' if sub else ''), False))

    floor = max(1, d['total_usd'] * scale * 0.02)
    return sorted([i for i in items if i[0] >= floor], key=lambda i: -i[0])


def weekly(weeks):
    days = history.load(False)
    rows = [(lb, history.aggregate(days, x, y)) for lb, x, y in history.periods('week', weeks, 'mon', None, None)]
    return [(lb, r) for lb, r in rows if r['prompts']]


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--days', type=float, default=7)
    ap.add_argument('--weeks', type=int, default=6)
    ap.add_argument('--plain', action='store_true',
                    help='plain text (no **, _, markdown table; one labelled line per week) for unrendered output')
    ap.add_argument('--md-out', metavar='PATH', help='also write the markdown report to PATH')
    a = ap.parse_args()
    d = analyze.build(a.days)
    m, q, ts = d['money'], d['quota'], d['turn_stats']
    full = q.get('full_week_usd') or 0
    pct = lambda v: f' (≈ {num(v / full * 100, 1)}% quota)' if full else ''
    out = []
    names = {'cache_write': 'cache write', 'cache_read': 'cache read', 'output': 'output'}
    parts = sorted(((m[k], v) for k, v in names.items()), reverse=True)
    tot = d['total_usd'] or 1
    head = f'**{parts[0][1]} {usd(parts[0][0])} ({parts[0][0] / tot:.0%})**, sau đó ' + \
           ' và '.join(f'{n} {usd(v)} ({v / tot:.0%})' for v, n in parts[1:])
    quota = f', tuần này đã dùng {num(q["week_pct"])}% quota (một tuần full ≈ {usd(full)})' if q.get('week_pct') is not None and full else ''
    out.append(f'**Kết luận:** {num(d["window_days"])} ngày qua tốn {usd(d["total_usd"])} (≈ {usd(d["per_day_usd"])}/ngày, '
               f'{num(d["turns"])} lượt), **${num(ts["avg_usd"], 2)}/lượt**{quota}. Khoản lớn nhất là {head}.')
    out.append('\n**Lời khuyên, xếp theo $ tiết kiệm:**\n')
    for i, (save, title, ev, act, upper) in enumerate(advice(d), 1):
        out.append(f'{i}. **{title}.** {ev}')
        out.append(f'   - Cách làm: {act}')
        out.append(f'   - Ước tính: {"tối đa " if upper else "≈ "}{usd(save)}/tuần{pct(save)}.')
    fit = q.get('fit_5h', {}).get('w')
    if fit and len(fit) == 3 and fit[2] > fit[0]:
        out.append('\n_Theo fit 5h, output nặng nhất trong quota; cache read nhẹ → tiết kiệm ngữ cảnh dài tính theo quota nhỏ hơn theo $._')

    p = d.get('previous')
    if p and p.get('window_days') == d['window_days']:
        pl, cl = p.get('levers_usd', {}), d['levers']
        moved = [f'{k} {usd(pl[k])} → {usd(cl[k]["usd"])}' for k in pl
                 if k in cl and cl[k].get('usd') is not None and abs(cl[k]['usd'] - pl[k]) >= max(1, pl[k] * 0.05)]
        out.append(f'\n**Xu hướng** (so với lần chạy {p["at"]}): ${num(p["per_day_usd"], 1)} → ${num(d["per_day_usd"], 1)}/ngày, '
                   f'${num(p["turn_avg_usd"], 2)} → ${num(ts["avg_usd"], 2)}/lượt; '
                   + ('; '.join(moved) if moved else 'các khoản gần như không đổi') + '.')

    rows = weekly(a.weeks)
    md_tbl, plain_tbl = [], []
    if rows:
        out.append('\0')  # weekly table slot: markdown or plain lines
        md_tbl += ['\n| Tuần | Prompt | Token / prompt (k) | Cache read / prompt (k) | Output / prompt (k) | Lệnh gọi / prompt | $ / prompt |',
                   '|---|---:|---:|---:|---:|---:|---:|']
        grid = [('Tuần', 'Prompt', 'Token (k)', 'Cache read (k)', 'Output (k)', 'Lệnh gọi', '$')]
        partial = ''
        for lb, r in rows:
            if r['span'] < 7:
                partial = f'Tuần cuối mới {r["days"]} ngày.'
            grid.append((lb, num(r['prompts']), num(r['tok_pp'] / 1e3), num(r['cr_pp'] / 1e3),
                         num(r['out_pp'] / 1e3, 1), num(r['calls_pp'], 1), num(r['per_prompt'], 2)))
        plain_tbl += ['\nTheo tuần (Token … $ = trung bình mỗi prompt):'] + box(grid, [False] + [True] * 6) + ([partial] if partial else [])
        for lb, r in rows:
            part = f' (mới {r["days"]} ngày)' if r['span'] < 7 else ''
            md_tbl.append(f'| {lb}{part} | {num(r["prompts"])} | {num(r["tok_pp"] / 1e3)} | {num(r["cr_pp"] / 1e3)} | '
                          f'{num(r["out_pp"] / 1e3, 1)} | {num(r["calls_pp"], 1)} | {num(r["per_prompt"], 2)} |')
        full_rows = [r for _, r in rows if r['span'] >= 7]
        if len(full_rows) >= 2:
            f0, f1 = full_rows[0], full_rows[-1]
            ratio = f0['tok_pp'] / f1['tok_pp'] if f1['tok_pp'] else 0
            verb = f'giảm khoảng {num(ratio, 1)} lần' if ratio >= 1 else f'tăng khoảng {num(1 / ratio, 1)} lần'
            out.append(f'\n- Token mỗi prompt {verb} trong {len(full_rows) - 1} tuần; lệnh gọi / prompt '
                       f'{num(f0["calls_pp"], 1)} → {num(f1["calls_pp"], 1)}, cache read / prompt {kt(f0["cr_pp"])} → {kt(f1["cr_pp"])}.')
        lb, cur = rows[-1]
        if cur['span'] < 7 and full_rows:
            f1 = full_rows[-1]
            d_tok = cur['tok_pp'] / f1['tok_pp'] - 1 if f1['tok_pp'] else 0
            trend = 'chững lại' if abs(d_tok) < 0.05 else ('tăng' if d_tok > 0 else 'giảm')
            out.append(f'- Tuần này {trend} (token / prompt {d_tok:+.0%}, lệnh gọi / prompt {num(f1["calls_pp"], 1)} → '
                       f'{num(cur["calls_pp"], 1)}, $/prompt {num(f1["per_prompt"], 2)} → {num(cur["per_prompt"], 2)}); '
                       f'mới {cur["days"]} ngày nên chưa chắc là xu hướng.')
    md = '\n'.join(out).replace('\0', '\n'.join(md_tbl))
    if a.md_out:
        Path(a.md_out).parent.mkdir(parents=True, exist_ok=True)
        Path(a.md_out).write_text(md + '\n', encoding='utf-8')
    text = md
    if a.plain:
        text = '\n'.join(out).replace('\0', '\n'.join(plain_tbl))
        text = text.replace('**', '').replace('\n_', '\n').replace('$._', '$.')
        if a.md_out:
            text += f'\n\nBản markdown: {a.md_out} (VS Code: mở file, Ctrl+Shift+V)'
    sys.stdout.buffer.write((text + '\n').encode('utf-8'))


if __name__ == '__main__':
    main()
