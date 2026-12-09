"""Find wasted tool calls in past turns, so lessons come from data, not memory.

Reads the same transcripts as pc_costbench.py and tags each finished turn:
  error    tool call that failed (bad escape, wrong path …) → its retry was a wasted call
  reread   same file Read twice in one turn with no edit of it in between
  serial   3+ consecutive API calls doing only read-only work (Read / Grep / Glob / read-only Bash)
           → could have been one batched call (counted: run length - 2)
  refile   read-only call looking only at the file(s) the previous read-only call looked at (grep -n → sed -n / Read
           range): one call with `where.py --show <file> <name|text>` (block around each hit); +1 per call
  split    edit-only API call right after a successful edit-only call → its edits fitted in that message
           (list every change, group by file, send ALL Edits in ONE message); +1 per call
  gap      edit → read-only call reading files not edited yet (new analysis) → edit: reads belonged before
           the first edit; +1 per gap. Edits after a check (php -l) or a failed edit are not counted
  editrun  shell-only API call right after a successful edit-only call → the check / run fitted in the same message
           as the Edits (calls run in the order sent); +1 per call
  diag    turn without any Edit / Write but more than DIAG_MAX calls (diagnosis / question)
  big      tool result over BIG_CHARS characters (re-read by every later call)
  redo     prompt correcting the previous turn (correction words + a name it edited) → listed apart, not waste
Waste $ = extra calls x average cost of one call of that turn (estimate).
Summary line "edit batching": % of edit messages holding a single Edit, turns editing 2+ files sent in ONE message.
Summary line "edit floor": turns with an edit vs the floor of EDIT_FLOOR API calls (ONE Read message → ONE message of
every Edit + the check → reply; `where.py --plan` prints it): median calls, % of turns within floor + 1, calls above it.

  python .claude/promptclever/tools/pc_waste.py              # last 30 finished turns, worst first
  python .claude/promptclever/tools/pc_waste.py --last 100 --top 15
  python .claude/promptclever/tools/pc_waste.py --json
  python .claude/promptclever/tools/pc_waste.py --chain --last 400   # what merging calls could save
--chain: kind of each API call (edit / read / search / check / run / mixed / other) → pairs of consecutive calls of a
turn: count, dep% (the later input uses a name / number first seen in the previous output), $ of the later call,
indep $ = the part not depending on the previous result = ceiling of what merging the two calls could save; most first.

Recurring tag in many turns → write the lesson with /learn (memory call-economy or a rule).
The live side is the hook .claude/promptclever/hooks/pc_budget.py (nudges inside the running turn).
"""
import json
import re
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from pc_costbench import (call_cost, default_dir, is_prompt, prompt_text, read_rows)  # noqa: E402
import pc_words  # noqa: E402

DIAG_MAX = 3
BIG_CHARS = 10_000
READ_ONLY = {'Read', 'Grep', 'Glob', 'ToolSearch'}
EDITS = {'Edit', 'Write', 'MultiEdit', 'NotebookEdit'}
SHELLS = {'Bash', 'PowerShell'}
WRITE_CMD = re.compile(r'(^|[^-])>(?!&)|\b(rm|mv|cp|mkdir|touch|tee)\s|sed\s+-i|--write\b|git\s+(commit|add|push|reset|checkout)'
                       r'|Set-Content|Out-File|Remove-Item|New-Item|Copy-Item|Move-Item')
IDENT = re.compile(r'\b[A-Za-z]\w*(?:_\w+|[a-z][A-Z]\w*)\b')  # snake_case, camelCase, CONST_NAME
FIX_WORDS = pc_words.regex('fix')  # per language: tools/pc_words.py, config `words`
STRONG_FIX = pc_words.regex('strong_fix')
_PREFIX = r'^\s*(?:cd\s+(?:"[^"]+"|\S+)\s*(?:&&|;)\s*)?(?:\w+=\S+\s+)*'
CHECK_CMD = re.compile(r'(?:php\S*|\$\w*PHP)\s+-l\b|twig_lint|verify|smoke|git\s+(?:diff|status)')
SEARCH_CMD = re.compile(_PREFIX + r'(?:grep|rg|find|ls|wc|Select-String|\S*python\S*\s+\S*where\.py)')
READ_CMD = re.compile(_PREFIX + r'(?:sed\s+-n|cat\s|head|tail|Get-Content|\S*python\S*\s+\S*(?:code_blocks|pc_blocks))')
WORD = re.compile(r'[\w./-]*\w\.\w+|\b\d{2,}\b|[A-Za-z_]\w{3,}')


EDIT_FLOOR = 3  # fewest API calls of an edit turn: read batch → every Edit + check → reply


def is_read_only(tool):
    name = tool.get('name', '')
    if name in READ_ONLY:
        return True
    if name in SHELLS:
        return not WRITE_CMD.search(str((tool.get('input') or {}).get('command', '')))
    return False


def result_text(block):
    content = block.get('content')
    if isinstance(content, list):
        return ' '.join(str(c.get('text', '')) for c in content if isinstance(c, dict))
    return str(content or '')


def steps_of(rows):
    """API calls of a turn in order: {'usage', 'model', 'tools': [tool_use]} + tool results by id."""
    steps, by_id, results = [], {}, {}
    for row in rows:
        msg = row.get('message') or {}
        if row.get('type') == 'assistant' and msg.get('model') != '<synthetic>' and not row.get('isSidechain'):
            mid = msg.get('id') or row.get('uuid')
            if mid not in by_id:
                by_id[mid] = {'usage': msg.get('usage') or {}, 'model': msg.get('model', ''), 'stop': None, 'tools': []}
                steps.append(by_id[mid])
            step = by_id[mid]
            step['usage'] = msg.get('usage') or step['usage']
            step['stop'] = msg.get('stop_reason') or step['stop']
            for c in msg.get('content') or []:
                if isinstance(c, dict) and c.get('type') == 'tool_use':
                    step['tools'].append(c)
        elif row.get('type') == 'user' and isinstance(msg.get('content'), list):
            for c in msg['content']:
                if isinstance(c, dict) and c.get('type') == 'tool_result':
                    results[c.get('tool_use_id')] = c
    return steps, results


def step_cost(step):
    u = step['usage']
    cc = u.get('cache_creation') or {}
    cw = int(u.get('cache_creation_input_tokens') or 0)
    cw1h = int(cc.get('ephemeral_1h_input_tokens') or 0)
    cw5 = int(cc.get('ephemeral_5m_input_tokens') or 0)
    if cw1h + cw5 != cw:
        cw1h, cw5 = 0, cw
    return call_cost({'model': step['model'], 'inp': int(u.get('input_tokens') or 0), 'cw5': cw5, 'cw1h': cw1h,
                      'cr': int(u.get('cache_read_input_tokens') or 0), 'out': int(u.get('output_tokens') or 0)})


def analyse(steps, results):
    """Tags {tag: [detail …]} and the number of extra (avoidable) calls."""
    tags = {'error': [], 'reread': [], 'serial': [], 'diag': [], 'big': []}
    extra = 0
    read_at, edited = {}, False
    run, prev_tg = 0, set()
    for i, step in enumerate(steps):
        tools = step['tools']
        for t in tools:
            name, inp = t.get('name', ''), t.get('input') or {}
            res = results.get(t.get('id')) or {}
            text = result_text(res)
            if res.get('is_error') or text.lstrip().startswith('<tool_use_error>'):
                tags['error'].append(f"{name}: {' '.join(text.split())[:70]}")
                extra += 1
            if len(text) > BIG_CHARS:
                tags['big'].append(f"{name} {len(text) // 1000}k chars")
            path = str(inp.get('file_path', '')).replace('\\', '/').lower()
            if name in EDITS:
                edited = True
                read_at.pop(path, None)
            elif name == 'Read' and path:
                if path in read_at:
                    tags['reread'].append(Path(path).name)
                    extra += 1
                read_at[path] = i
        if tools and all(is_read_only(t) for t in tools):
            tg = set().union(*(read_targets(t) for t in tools))
            if run and tg and tg <= prev_tg:
                tags.setdefault('refile', []).append(', '.join(sorted(tg)))
                extra += 1
            prev_tg = tg
            run += 1
        else:
            if run >= 3:
                tags['serial'].append(f"{run} read-only calls in a row")
                extra += run - 2
            run = 0
    if run >= 3:
        tags['serial'].append(f"{run} read-only calls in a row")
        extra += run - 2
    split, gap = edit_runs(steps, results)
    if split:
        tags['split'] = split
        extra += len(split)
    if gap:
        tags['gap'] = gap
        extra += len(gap)
    er = edit_then_run(steps, results)
    if er:
        tags['editrun'] = er
        extra += len(er)
    n = sum(1 for s in steps if s['tools'])
    if not edited and n > DIAG_MAX:
        tags['diag'].append(f"{n} calls, no edit")
        extra = max(extra, n - DIAG_MAX)
    return {k: v for k, v in tags.items() if v}, extra


TARGET = re.compile(r'[\w.-]*[\w-]+/[\w./-]*\.(?:php|html|js|css|py|md|json|sql|txt)\b|[\w-]+\.(?:php|html|js|css|py|md|json|sql)\b')
RUNNER = re.compile(r'\s*(?:time\s+)?(?:\S+=\S+\s+)*(?:python|php|node|\$\w*PHP)\S*\s')  # $PHP / $<PROJECT>_PHP


def read_targets(tool):
    """File names a read-only call looks at: Read / Grep path, paths in a shell command (the script a python / php command
    runs is a tool, not a target)."""
    inp = tool.get('input') or {}
    out = {pathlib_name(inp[k]) for k in ('file_path', 'path') if inp.get(k)}
    for part in re.split(r'&&|;|\|\||\n', str(inp.get('command') or '')):
        found = TARGET.findall(part)
        out |= {pathlib_name(m) for m in (found[1:] if RUNNER.match(part) else found)}
    return out


def pathlib_name(p):
    return Path(str(p)).name.lower()


def failed(tool, results):
    res = results.get(tool.get('id')) or {}
    return bool(res.get('is_error')) or result_text(res).lstrip().startswith('<tool_use_error>')


def edit_runs(steps, results):
    """Edit batching of one turn → (split, gap), one item per avoidable API call (file names edited by it).

    split: an edit-only API call right after an edit-only call whose edits all succeeded: its edits fitted in that
           previous message (nothing new was learned in between).
    gap:   edit call → read-only call(s) that read nothing edited this turn (new analysis, not a check) → edit call:
           the reads belonged before the first edit, the edits in one message.
    A call mixing edits with a check (php -l, test) or following a failed edit resets both: the next edit may depend on it.
    """
    split, gap = [], []
    edited, prev_ok, pending = set(), False, False
    for step in steps:
        tools = step['tools']
        if not tools:
            continue
        eds = [t for t in tools if t.get('name') in EDITS]
        names = ', '.join(sorted({Path(str((t.get('input') or {}).get('file_path', ''))).name for t in eds}))
        if eds:
            if len(eds) == len(tools) and prev_ok:
                split.append(names)
            elif pending:
                gap.append(names)
            ok = not any(failed(t, results) for t in eds)
            prev_ok = ok and len(eds) == len(tools)
            pending = False
            edited |= {str((t.get('input') or {}).get('file_path', '')).replace('\\', '/').lower() for t in eds}
        elif edited and all(is_read_only(t) for t in tools):
            reads = {str((t.get('input') or {}).get('file_path', '')).replace('\\', '/').lower() for t in tools}
            pending = pending or (prev_ok or pending) and not (reads & edited)
            prev_ok = False
        else:
            prev_ok = pending = False
    return split, gap


def edit_then_run(steps, results):
    """Shell-only API call right after an edit-only call whose edits all succeeded → its command (one item per call):
    it could have gone in the same message as the Edits (calls run in the order sent)."""
    out, prev_ok = [], False
    for step in steps:
        tools = step['tools']
        if not tools:
            continue
        if all(t.get('name') in EDITS for t in tools):
            prev_ok = not any(failed(t, results) for t in tools)
            continue
        if prev_ok and all(t.get('name') in SHELLS for t in tools):
            out.append(' '.join(str((tools[0].get('input') or {}).get('command', '')).split())[:50])
        prev_ok = False
    return out


def tool_kind(tool):
    name = tool.get('name', '')
    if name in EDITS:
        return 'edit'
    if name == 'Read':
        return 'read'
    if name in ('Grep', 'Glob'):
        return 'search'
    if name in SHELLS:
        cmd = str((tool.get('input') or {}).get('command', ''))
        if CHECK_CMD.search(cmd) and not WRITE_CMD.search(cmd):
            return 'check'
        if WRITE_CMD.search(cmd):
            return 'edit'
        if SEARCH_CMD.match(cmd):
            return 'search'
        if READ_CMD.match(cmd):
            return 'read'
        return 'run'
    return 'other'


def chain_of(steps, results):
    """Consecutive API calls of a turn → [(prev kind, kind, $ of the later call, depends on the previous output)]."""
    out, prev = [], None
    for step in steps:
        tools = step['tools']
        if not tools:
            prev = None
            continue
        kinds = {tool_kind(t) for t in tools}
        kind = kinds.pop() if len(kinds) == 1 else 'mixed'
        if prev:
            seen_out = ' '.join(result_text(results.get(t.get('id')) or {}) for t in prev[1])
            seen_in = ' '.join(json.dumps(t.get('input') or {}) for t in prev[1])
            dep = any(w in seen_out and w not in seen_in
                      for t in tools for w in WORD.findall(json.dumps(t.get('input') or {})))
            out.append((prev[0], kind, step_cost(step), dep))
        prev = (kind, tools)
    return out


def print_chain(turns, top):
    pairs, money, dep = Counter(), Counter(), Counter()
    for t in turns:
        for p, k, cost, d in t['chain']:
            pairs[p, k] += 1
            money[p, k] += cost
            dep[p, k] += d
    indep = {k: money[k] * (1 - dep[k] / pairs[k]) for k in pairs}
    print(f"{len(turns)} turns  ${sum(t['cost'] for t in turns):.2f}; {sum(pairs.values())} consecutive API call pairs "
          f"${sum(money.values()):.2f}; independent (ceiling of merging) ${sum(indep.values()):.2f}")
    print('prev -> next        pairs  dep%       $  indep $')
    for k in sorted(pairs, key=lambda k: -indep[k])[:top]:
        print(f"{k[0]:>7} -> {k[1]:<7} {pairs[k]:5} {dep[k] * 100 // pairs[k]:4}% {money[k]:7.2f} {indep[k]:8.2f}")


def edited_ids(steps):
    """File stems + identifiers (snake_case / camelCase / CONST, >= 5 chars) of every Edit / Write of a turn."""
    ids = set()
    for s in steps:
        for t in s['tools']:
            if t.get('name') not in EDITS:
                continue
            inp = t.get('input') or {}
            ids.add(Path(str(inp.get('file_path', ''))).stem.lower())
            text = ' '.join(str(inp.get(k, '')) for k in ('old_string', 'new_string', 'content'))
            ids.update(w.lower() for w in IDENT.findall(text) if len(w) >= 5)
    ids.discard('')
    return ids


def redo_of(prompt, prev_ids):
    """Prompt that corrects what the previous turn edited: correction words + a name it edited,
    or a plain "wrong" word alone. → candidate lesson for /learn (not counted as waste)."""
    p = prompt.lower()
    if STRONG_FIX.search(p):
        return 'correction words'
    if not FIX_WORDS.search(p):
        return ''
    hit = sorted(w for w in {w.lower() for w in IDENT.findall(prompt)} | set(re.findall(r'[\w-]{5,}', p)) if w in prev_ids)
    return ', '.join(hit[:4])


def turns_of(path, chain=False):
    rows = read_rows(path)
    starts = [i for i, r in enumerate(rows) if is_prompt(r)]
    out = []
    prev_ids = set()
    for k, i in enumerate(starts):
        end = starts[k + 1] if k + 1 < len(starts) else len(rows)
        steps, results = steps_of(rows[i:end])
        ids, redo = edited_ids(steps), redo_of(prompt_text(rows[i]), prev_ids)
        prev_ids = ids or prev_ids  # a question turn between keeps the last edits
        if not steps or steps[-1]['stop'] != 'end_turn':
            continue
        tags, extra = analyse(steps, results)
        if redo:
            tags['redo'] = [redo]
        cost = sum(step_cost(s) for s in steps)
        em = [[t for t in s['tools'] if t.get('name') in EDITS] for s in steps]
        em = [e for e in em if e]
        files = {str((t.get('input') or {}).get('file_path', '')).lower() for e in em for t in e}
        out.append({'edit_msgs': len(em), 'edit_single': sum(len(e) == 1 for e in em), 'edit_files': len(files),
                    'session': path.stem[:8], 'ts': rows[i].get('timestamp', '')[:16], 'prompt': prompt_text(rows[i])[:60],
                    'calls': len(steps), 'cost': cost, 'extra': extra,
                    'waste': cost / len(steps) * extra if steps else 0.0, 'tags': tags})
        if chain:
            out[-1]['chain'] = chain_of(steps, results)
    return out


def main():
    import argparse  # lazy: ~10 ms on every hook that imports this module
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--last', type=int, default=30)
    ap.add_argument('--top', type=int, default=10)
    ap.add_argument('--dir', default=None)
    ap.add_argument('--json', action='store_true')
    ap.add_argument('--chain', action='store_true', help='pairs of consecutive API calls: what merging could save')
    a = ap.parse_args()
    files = sorted(Path(a.dir or default_dir()).glob('*.jsonl'), key=lambda p: p.stat().st_mtime, reverse=True)
    turns = []
    for f in files:
        turns = turns_of(f, a.chain) + turns
        if len(turns) >= a.last:
            break
    turns = sorted(turns, key=lambda t: t['ts'])[-a.last:]
    if a.chain and not a.json:
        print_chain(turns, a.top)
        return
    if a.json:
        print(json.dumps(turns, ensure_ascii=False, indent=1))
        return
    total, waste = sum(t['cost'] for t in turns), sum(t['waste'] for t in turns)
    count = Counter(tag for t in turns for tag in t['tags'])
    print(f"{len(turns)} turns  ${total:.2f}  est. waste ${waste:.2f} ({waste / total * 100 if total else 0:.0f}%)")
    print('turns per tag: ' + ', '.join(f"{k} {v}" for k, v in count.most_common()))
    msgs = sum(t['edit_msgs'] for t in turns)
    multi = [t for t in turns if t['edit_files'] > 1]
    if msgs:
        print(f"edit batching: {sum(t['edit_single'] for t in turns) * 100 // msgs}% of {msgs} edit messages hold 1 Edit; "
              f"turns editing 2+ files: {len(multi)}, all edits in ONE message: {sum(t['edit_msgs'] == 1 for t in multi)}")
    edits = sorted(t['calls'] for t in turns if t['edit_msgs'])
    if edits:
        within = sum(c <= EDIT_FLOOR + 1 for c in edits)
        print(f"edit floor ({EDIT_FLOOR} calls): {len(edits)} edit turns, median {edits[len(edits) // 2]} calls, "
              f"{within * 100 // len(edits)}% within floor + 1, {sum(max(0, c - EDIT_FLOOR) for c in edits)} calls above")
    print()
    for t in sorted(turns, key=lambda t: t['waste'], reverse=True)[:a.top]:
        if not t['extra']:
            break
        print(f"{t['ts']} {t['calls']:>3} calls ${t['cost']:.2f} waste ${t['waste']:.2f}  {t['prompt']}")
        for tag, items in t['tags'].items():
            shown = '; '.join(items[:3]) + (f' (+{len(items) - 3})' if len(items) > 3 else '')
            print(f"    {tag:<6} {shown}")
    redo = [t for t in turns if 'redo' in t['tags']]
    if redo:
        print(f"\nredo: {len(redo)} prompt(s) correcting the previous turn → a lesson for /learn?")
        for t in redo[-a.top:]:
            print(f"  {t['ts']}  {t['prompt']}  [{t['tags']['redo'][0]}]")


if __name__ == '__main__':
    main()
