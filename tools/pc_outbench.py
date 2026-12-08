"""Output-token benchmark of this project's Claude Code transcripts.
Splits output tokens into thinking / reply text / narration / tool inputs,
and measures patterns that can be cut without changing results.
usage: python .claude/promptclever/tools/pc_outbench.py [--days 7] [--dir <transcript dir>] [--files a.jsonl ...]
writes .tmp/pc_outbench.json (project root = cwd) and prints a summary."""
import json, sys, os, re, glob, time, argparse, statistics as st
from collections import defaultdict
from pathlib import Path

ap = argparse.ArgumentParser()
ap.add_argument('--days', type=float, default=7)
ap.add_argument('--dir', default=None)
ap.add_argument('--files', nargs='*')
a = ap.parse_args()

if a.files:
    files = a.files
else:
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import pc_claude  # same folder: Claude Code files only via pc_claude
    base = Path(a.dir) if a.dir else pc_claude.projects_dir(os.getcwd())
    if not base.is_dir():
        sys.exit(f'no transcript dir {base}; pass --dir')
    cut = time.time() - a.days * 86400
    files = [str(p) for p in base.rglob('*.jsonl') if p.stat().st_mtime >= cut]

def L(x): return len(x) if isinstance(x, str) else len(json.dumps(x, ensure_ascii=False))

# ---- collect API messages (deduped by message id) ----
msgs = []          # each: dict(out, think, blocks=[(kind, name, chars, input)], sub, sess)
for f in files:
    sub = 'subagents' in f.replace('\\', '/')
    by = {}
    order = []
    try:
        fh = open(f, encoding='utf-8')
    except OSError:
        continue
    for line in fh:
        try: o = json.loads(line)
        except Exception: continue
        if o.get('type') != 'assistant': continue
        m = o.get('message') or {}
        mid = m.get('id') or o.get('uuid')
        if mid not in by:
            by[mid] = {'out': 0, 'think': False, 'blocks': [], 'sub': sub, 'sess': f}
            order.append(mid)
        d = by[mid]
        u = m.get('usage') or {}
        d['out'] = max(d['out'], u.get('output_tokens') or 0)
        for b in m.get('content') or []:
            t = b.get('type')
            if t in ('thinking', 'redacted_thinking'):
                d['think'] = True
                d['blocks'].append(('thinking', '', L(b.get('thinking', '')), None))
            elif t == 'text':
                d['blocks'].append(('text', '', L(b.get('text', '')), b.get('text', '')))
            elif t == 'tool_use':
                d['blocks'].append(('tool', b.get('name', ''), L(b.get('input', {})), b.get('input', {})))
    msgs += [by[k] for k in order]

if not msgs: sys.exit('no assistant messages found')

# ---- calibrate tokens per visible char on messages without thinking ----
pts = [(sum(c for k, _, c, _ in m['blocks']), sum(1 for k, *_ in m['blocks'] if k == 'tool'), m['out'])
       for m in msgs if not m['think'] and m['out'] > 0 and m['blocks']]
cpt, over = 3.3, 25.0   # defaults: chars per token, tokens overhead per tool call
if len(pts) >= 20:
    # fit out = chars/cpt + over*ntools by least squares on 2 params
    sxx = sum(c * c for c, n, o in pts); sxn = sum(c * n for c, n, o in pts); snn = sum(n * n for c, n, o in pts)
    sxo = sum(c * o for c, n, o in pts); sno = sum(n * o for c, n, o in pts)
    det = sxx * snn - sxn * sxn
    if det:
        k = (sxo * snn - sno * sxn) / det; ov = (sxx * sno - sxn * sxo) / det
        if 0.15 < k < 0.6 and 0 <= ov < 120: cpt, over = 1 / k, ov
tok = lambda chars: chars / cpt

# ---- split ----
cat = defaultdict(float)
tool_tok = defaultdict(float)
final_replies, narr, think_simple = [], [], []
edit = {'n': 0, 'old': 0, 'new': 0, 'excess': 0, 'big_old': 0}
writes = {'n': 0, 'tok': 0, 'rewrite_n': 0, 'rewrite_tok': 0}
seen_paths = defaultdict(set)
bash_script_tok = 0; bash_n = 0
write_area = defaultdict(float); bash_kind = defaultdict(float); bash_kind_n = defaultdict(int)
def area(p):
    p = (p or '').replace('\\', '/'); i = p.lower().find('ftrackv2/')
    r = p[i + 9:] if i >= 0 else p
    parts = r.split('/')
    if parts[0] in ('app',) and len(parts) > 2: return '/'.join(parts[:3])
    if parts[0] == '.claude' and len(parts) > 1: return '.claude/' + parts[1]
    return parts[0] if len(parts) > 1 else '(root file)'
def bkind(c):
    c1 = c.strip()
    m = re.search(r"(python3?|php|node)\s+(-\S*\s+)*([\w./\\-]+\.(py|php|js))", c1)
    if re.search(r"<<|python3? -c|python3? -\s|php -r|@'|@\"", c1): return 'inline script (heredoc / -c / -r)'
    if m: return 'run ' + m.group(3).replace('\\', '/').split('/')[-1]
    w = re.split(r"[\s;&|]+", re.sub(r"^cd\s+\S+\s*(&&|;)\s*", "", c1))
    return 'cmd ' + (w[0] if w and w[0] else '?')
todo_tok = 0; agent_prompt_tok = 0
SIMPLE = {'Read', 'Glob', 'Grep', 'TodoWrite', 'TaskUpdate', 'TaskCreate'}

def common_ps(a, b):
    p = 0
    while p < min(len(a), len(b)) and a[p] == b[p]: p += 1
    s = 0
    while s < min(len(a), len(b)) - p and a[-1 - s] == b[-1 - s]: s += 1
    return p + s

for m in msgs:
    vis = 0.0
    tools = [b for b in m['blocks'] if b[0] == 'tool']
    texts = [b for b in m['blocks'] if b[0] == 'text']
    for k, name, chars, data in m['blocks']:
        if k == 'text':
            t = tok(chars); vis += t
            (narr if tools else final_replies).append(t)
            cat['text: narration (giữa các tool)' if tools else 'text: trả lời cuối'] += t
        elif k == 'tool':
            t = tok(chars) + over; vis += t
            tool_tok[name] += t; cat['tool input'] += t
            inp = data if isinstance(data, dict) else {}
            p = inp.get('file_path') or inp.get('path') or ''
            if name in ('Edit', 'MultiEdit'):
                eds = inp.get('edits') or [inp]
                for e in eds:
                    o_, n_ = e.get('old_string', '') or '', e.get('new_string', '') or ''
                    edit['n'] += 1; edit['old'] += tok(len(o_)); edit['new'] += tok(len(n_))
                    if len(o_) > 600: edit['big_old'] += 1
                    ex = common_ps(o_, n_) - 160          # allow ~2 anchor lines of unchanged context
                    if ex > 0: edit['excess'] += tok(ex) * 2   # unchanged text is written twice (old + new)
                seen_paths[m['sess']].add(p)
            elif name == 'Write':
                t2 = tok(len(inp.get('content', '') or '')); writes['n'] += 1; writes['tok'] += t2
                write_area[area(p)] += t2
                if p in seen_paths[m['sess']]: writes['rewrite_n'] += 1; writes['rewrite_tok'] += t2
                seen_paths[m['sess']].add(p)
            elif name == 'Read':
                seen_paths[m['sess']].add(p)
            elif name in ('Bash', 'PowerShell'):
                c = inp.get('command', '') or ''; bash_n += 1
                bk = bkind(c); bash_kind[bk] += t; bash_kind_n[bk] += 1
                if re.search(r"<<|python3? -c|python3? -\s|@'|@\"", c) and len(c) > 400: bash_script_tok += tok(len(c))
            elif name in ('TodoWrite',):
                todo_tok += t
            elif name in ('Task', 'Agent'):
                agent_prompt_tok += tok(len(inp.get('prompt', '') or ''))
    th = max(0.0, m['out'] - vis) if m['think'] else 0.0
    cat['thinking (ước tính = output − phần nhìn thấy)'] += th
    if m['think'] and tools and not texts and all(b[1] in SIMPLE for b in tools):
        think_simple.append(th)

total = sum(m['out'] for m in msgs)
main = sum(m['out'] for m in msgs if not m['sub']); subs = total - main
def pct(x): return f"{x / total * 100:5.1f}%" if total else '-'
def q(v):
    if not v: return '-'
    v = sorted(v); return f"n={len(v)} median={int(st.median(v))} p90={int(v[int(len(v) * .9)])}"

res = {
    'files': len(files), 'api_messages': len(msgs), 'output_tokens': total,
    'subagent_output_tokens': subs, 'calibration': {'chars_per_token': round(cpt, 2), 'tokens_per_tool_call': round(over, 1), 'points': len(pts)},
    'categories': {k: int(v) for k, v in sorted(cat.items(), key=lambda x: -x[1])},
    'tools': {k: int(v) for k, v in sorted(tool_tok.items(), key=lambda x: -x[1])[:12]},
    'final_reply_tokens': q(final_replies), 'narration_tokens': q(narr),
    'thinking_before_simple_tool_only': {'tokens': int(sum(think_simple)), 'dist': q(think_simple)},
    'edit': {k: int(v) for k, v in edit.items()}, 'write': {k: int(v) for k, v in writes.items()},
    'bash_inline_scripts_tokens': int(bash_script_tok), 'bash_calls': bash_n,
    'write_by_area': {k: int(v) for k, v in sorted(write_area.items(), key=lambda x: -x[1])[:15]},
    'bash_by_kind': {k: [bash_kind_n[k], int(v)] for k, v in sorted(bash_kind.items(), key=lambda x: -x[1])[:20]},
    'todowrite_tokens': int(todo_tok), 'agent_prompt_tokens': int(agent_prompt_tok),
}
out = Path(os.getcwd()) / '.tmp' / 'pc_outbench.json'
out.parent.mkdir(exist_ok=True)
out.write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding='utf-8')

print(f"files {res['files']}  API messages {len(msgs)}  output {total:,} tok  (subagents {subs:,} = {pct(subs)})")
print(f"calibration: {cpt:.2f} chars/token, +{over:.0f} tok per tool call ({len(pts)} msgs without thinking)")
print('\n== output by kind')
for k, v in res['categories'].items(): print(f"  {v:>10,}  {pct(v)}  {k}")
print('\n== tool inputs (top)')
for k, v in res['tools'].items(): print(f"  {v:>10,}  {pct(v)}  {k}")
print('\n== patterns that can be cut')
print(f"  final reply per turn ........ {res['final_reply_tokens']}")
print(f"  narration text mid-turn ..... {res['narration_tokens']}  total {int(sum(narr)):,} ({pct(sum(narr))})")
print(f"  thinking before Read/Grep/Glob/Todo-only calls: {int(sum(think_simple)):,} ({pct(sum(think_simple))})  {q(think_simple)}")
print(f"  Edit: {edit['n']} edits, old_string {int(edit['old']):,} tok vs new_string {int(edit['new']):,}; "
      f"unchanged context beyond 2 lines ≈ {int(edit['excess']):,} tok ({pct(edit['excess'])}); old_string > 600 chars: {edit['big_old']}")
print(f"  Write: {writes['n']} files {int(writes['tok']):,} tok; rewrite of a file already read/edited: {writes['rewrite_n']} = {int(writes['rewrite_tok']):,} tok ({pct(writes['rewrite_tok'])})")
print(f"  Bash inline scripts (>400 chars, heredoc / -c): {int(bash_script_tok):,} tok ({pct(bash_script_tok)})")
print(f"  TodoWrite (full list re-sent each call): {int(todo_tok):,} tok ({pct(todo_tok)})")
print(f"  Agent/Task prompts: {int(agent_prompt_tok):,} tok ({pct(agent_prompt_tok)})")
print('\n== Write by folder (tokens)')
for k, v in res['write_by_area'].items(): print(f"  {v:>10,}  {pct(v)}  {k}")
print('\n== Bash by kind [calls, tokens]')
for k, (n, v) in res['bash_by_kind'].items(): print(f"  {v:>10,}  {pct(v)}  {n:>5}x  {k}")
print(f"\n→ {out}")
