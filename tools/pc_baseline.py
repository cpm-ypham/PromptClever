"""Measure the always-loaded context against what past sessions actually used, per section / entry.

Items (what /context lists as Memory files, Skills, Custom agents, MCP tools):
  memory   CLAUDE.md files (user, project, CLAUDE.local.md, .claude/CLAUDE.md) and rules without `paths`, split by
           markdown heading; MEMORY.md split by index line (`- [Title](file.md) — hook`)
  skill    name + description of .claude/skills/*/SKILL.md and <config_dir>/skills/*/SKILL.md
  agent    name + description of .claude/agents/*.md and <config_dir>/agents/*.md
  mcp      calls per MCP server (mcp__<server>__*); its tool schemas are not on disk → tokens from /context only

Usage = anchors of an item found in the last N main sessions (+ their subagents): file names (`where.py`, `x.php`,
memory `file.md`), `/skill` names + skill script folders, agent names, backticked folders that exist, path-scoped
rule names (`x.md`: found when a touched file matched its `paths`). Searched in tool inputs only (commands,
file paths, patterns, Skill / Agent names) and typed prompts (`/skill`); never in assistant text or tool results
(naming a thing is not using it). Status:
  used     ≥ 1 anchor found; `anchors 3/12` = anchors found / anchors named, the missing ones listed (trim candidates)
  unused   anchors named, none found in any session → strongest trim candidate
  unread   MEMORY.md line whose file was never read (`read 0/N`): the line may still steer behaviour → judge by hand
  prose    no anchor (a convention / instruction): not measurable here; judge by hand or by an A/B run
Cost per item = tokens × (cache-write 1h once per session + cache read on every later main API call), API list
price (pc_costbench.PRICES) of each call's model. Tokens = chars / CHARS_PER_TOKEN (calibrated on /context
2026-12: 4 files, 2.3–2.6 chars / token for mixed English / Vietnamese markdown); an estimate, not a tokenizer.

  python .claude/promptclever/tools/pc_baseline.py                  # last 20 sessions, every item, unused first
  python .claude/promptclever/tools/pc_baseline.py --last 50 --kind memory --json
"""
import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import pc_claude  # noqa: E402
import pc_config  # noqa: E402
from pc_costbench import price  # noqa: E402
from pc_rulesload import TOUCH, load_rules, rel  # noqa: E402

ROOT = pc_config.ROOT
CHARS_PER_TOKEN = 2.4
FM_RE = re.compile(r'\A---\r?\n(.*?)\r?\n---\r?\n', re.S)
HEAD_RE = re.compile(r'^(#{1,3})\s+(.+?)\s*$')
FENCE_RE = re.compile(r'^\s*(```|~~~)')
FILE_RE = re.compile(r'(?<![\w.-])[\w.-]*[\w-]\.(?:py|php|js|mjs|ts|json|md|sh|ps1|html|sql|jsonl)\b')
SLASH_RE = re.compile(r'(?<![\w/.])/([a-z][\w-]*)\b')
TICK_RE = re.compile(r'`([^`\n]+)`')
MEM_RE = re.compile(r'^\s*-\s*\[([^\]]+)\]\(([^)]+)\)')
GENERIC = {'claude.md', 'memory.md', 'readme.md', 'skill.md', 'settings.json', 'package.json', 'composer.json'}
CMD_KEYS = ('command', 'file_path', 'path', 'pattern', 'glob', 'notebook_path', 'url', 'query')
RULES = load_rules()  # path-scoped rules: name → (size, globs)
SKIP_DIRS = {'.git', 'node_modules', 'vendor', 'media', '.tmp', '__pycache__', 'storage', 'cache'}
KNOWN = set()  # filled by items(): existing file names


def tokens(text):
    return round(len(text) / CHARS_PER_TOKEN)


def frontmatter(text):
    m = FM_RE.match(text)
    out = {}
    if m:
        for line in m.group(1).splitlines():
            if ':' in line and not line.startswith((' ', '\t')):
                k, v = line.split(':', 1)
                out[k.strip()] = v.strip().strip('"\'')
    return out


def sections(text):
    """Markdown → [(heading, text)]; headings inside code fences ignored; text before the first one = '(intro)'."""
    out, title, buf, fence = [], '(intro)', [], False
    for line in text.splitlines(keepends=True):
        if FENCE_RE.match(line):
            fence = not fence
        m = None if fence else HEAD_RE.match(line)
        if m:
            if ''.join(buf).strip():
                out.append((title, ''.join(buf)))
            title, buf = m.group(2), [line]
        else:
            buf.append(line)
    if ''.join(buf).strip():
        out.append((title, ''.join(buf)))
    return out


def known_files():
    """Lower-case names of the files that exist (project tree without SKIP_DIRS, memory folder, user config files):
    a file name in a doc is an anchor only when it exists, so examples (`b_c.php`) are not counted as never used."""
    import os
    names = set()
    for base in (ROOT, pc_config.memory_dir()):
        for _, dirs, files in os.walk(base):
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
            names.update(f.lower() for f in files)
    return names


def anchors(text, skills):
    found = {f.lower() for f in FILE_RE.findall(text)} & KNOWN - GENERIC
    found |= {'/' + s for s in SLASH_RE.findall(text) if s in skills}
    for tick in TICK_RE.findall(text):
        t = tick.strip()
        if re.fullmatch(r'[\w.-]+(?:/[\w.-]+)+/?', t) and not FILE_RE.search(t) and (ROOT / t).is_dir():
            found.add(t.rstrip('/').lower() + '/')  # folder that exists
    return found


def skill_files():
    out = {}
    for base in (ROOT / '.claude' / 'skills', pc_claude.config_dir() / 'skills'):
        for p in sorted(base.glob('*/SKILL.md')) if base.is_dir() else []:
            out.setdefault(p.parent.name, p)
    return out


def agent_files():
    out = {}
    for base in (ROOT / '.claude' / 'agents', pc_claude.config_dir() / 'agents'):
        for p in sorted(base.glob('*.md')) if base.is_dir() else []:
            out.setdefault(frontmatter(p.read_text(encoding='utf-8')).get('name') or p.stem, p)
    return out


def memory_files():
    files = [pc_claude.config_dir() / 'CLAUDE.md', ROOT / 'CLAUDE.md', ROOT / 'CLAUDE.local.md',
             ROOT / '.claude' / 'CLAUDE.md']
    rules = ROOT / '.claude' / 'rules'
    for p in sorted(rules.glob('*.md')) if rules.is_dir() else []:
        if 'paths' not in frontmatter(p.read_text(encoding='utf-8')):
            files.append(p)
    return [p for p in files if p.is_file()]


def label(path):
    p = Path(path)
    for base, name in ((ROOT, ''), (pc_claude.config_dir(), '~/.claude/')):
        try:
            return name + p.relative_to(base).as_posix()
        except ValueError:
            pass
    return p.as_posix()


def items():
    global KNOWN
    KNOWN = known_files()
    skills = skill_files()
    names = set(skills)
    out = []
    for path in memory_files():
        for title, text in sections(path.read_text(encoding='utf-8')):
            out.append({'kind': 'memory', 'name': f'{label(path)} § {title[:60]}', 'tokens': tokens(text),
                        'anchors': anchors(text, names)})
    index = pc_config.memory_dir() / 'MEMORY.md'
    if index.is_file():
        rest = []
        for line in index.read_text(encoding='utf-8').splitlines(keepends=True):
            m = MEM_RE.match(line)
            if not m:
                rest.append(line)
                continue
            target = Path(m.group(2)).name.lower()
            out.append({'kind': 'memory', 'name': f'MEMORY.md § {m.group(1)[:60]}', 'tokens': tokens(line),
                        'anchors': anchors(line, names) | {target}, 'target': target})
        if ''.join(rest).strip():
            out.append({'kind': 'memory', 'name': 'MEMORY.md § (header)', 'tokens': tokens(''.join(rest)),
                        'anchors': anchors(''.join(rest), names)})
    for name, path in skills.items():
        fm = frontmatter(path.read_text(encoding='utf-8'))
        out.append({'kind': 'skill', 'name': '/' + name, 'tokens': tokens(f"{name}: {fm.get('description', '')}"),
                    'anchors': {'/' + name}})
    for name, path in agent_files().items():
        fm = frontmatter(path.read_text(encoding='utf-8'))
        out.append({'kind': 'agent', 'name': name, 'tokens': tokens(f"{name}: {fm.get('description', '')}"),
                    'anchors': {'agent:' + name.lower()}})
    return out, names


def session_use(path, skills):
    """→ (haystack text of tool inputs, used skill / agent anchors, mcp calls Counter, [model per main API call])."""
    hay, used, mcp, calls = [], set(), Counter(), []
    for f in [path] + pc_claude.subagent_transcripts(path):
        for row in pc_claude.read_rows(f, types=('user', 'assistant')):
            msg = row.get('message') or {}
            if row.get('type') == 'user':
                if pc_claude.is_prompt(row):
                    content = msg.get('content')
                    text = content if isinstance(content, str) else ' '.join(
                        c.get('text', '') for c in content or [] if isinstance(c, dict))
                    used |= {'/' + s for s in SLASH_RE.findall(text) if s in skills}
                continue
            if f == path and not row.get('isSidechain') and msg.get('usage'):
                calls.append((msg.get('id'), msg.get('model')))
            for block in msg.get('content') or []:
                if not isinstance(block, dict) or block.get('type') != 'tool_use':
                    continue
                name, inp = block.get('name') or '', block.get('input') or {}
                if name.startswith('mcp__'):
                    mcp[name.split('__')[1]] += 1
                if name == 'Skill' and inp.get('skill'):
                    used.add('/' + str(inp['skill']).split(':')[-1])
                if name == 'Agent':
                    used.add('agent:' + str(inp.get('subagent_type') or 'general-purpose').lower())
                hay += [str(inp[k]) for k in CMD_KEYS if inp.get(k)]
                f_rel = name in TOUCH and rel(str(inp.get('file_path') or ''))
                for rule, (_, globs) in RULES.items() if f_rel else ():
                    if any(g.match(f_rel) for g in globs):
                        used.add(rule.lower())  # path-scoped rule loaded by this file
    models = [m for _, m in dict(calls).items()]  # one row per API call id (streamed rows repeat the id)
    hay = '\n'.join(hay).replace('\\', '/').lower()
    used |= {'/' + s for s in skills if f'skills/{s.lower()}/' in hay}  # a skill's scripts run = skill used
    return hay, used, mcp, models


def measure(last=20, folder=None):
    """(sessions measured, items with status / cost / sessions_used) over the newest `last` main sessions."""
    files = pc_claude.transcripts(Path(folder) if folder else pc_config.projects_dir(), limit=last)
    its, skills = items()
    sessions, mcp_total, mcp_sessions = [], Counter(), Counter()
    for f in files:
        hay, used, mcp, models = session_use(f, skills)
        if not models:
            continue
        p_in = price(models[0])[0]
        per_token = (p_in * 2 + sum(price(m)[2] for m in models[1:])) / 1_000_000
        sessions.append((hay, used, per_token))
        mcp_total.update(mcp)
        mcp_sessions.update(set(mcp))
    n = len(sessions)
    for it in its:
        hits, cost, seen = Counter(), 0.0, 0
        for hay, used, per_token in sessions:
            cost += it['tokens'] * per_token
            found = {a for a in it['anchors'] if a in used or (a[0] != '/' and not a.startswith('agent:') and a in hay)}
            if it.get('target'):
                it['read'] = it.get('read', 0) + (it['target'] in hay)
                found.discard(it['target'])  # reading the memory file is counted apart (read k/N), not as usage
            hits.update(found)
            seen += bool(found)
        own = it['anchors'] - {it.get('target')}
        status = 'used' if hits or it.get('read') else 'prose' if not own else 'unused'
        if it.get('target') and status != 'used' and not own:
            status = 'unread'  # memory index line: file never read; the line itself may still steer behaviour
        it.update(cost=cost, sessions_used=seen, found=sorted(hits), missing=sorted(own - set(hits)),
                  status=status)
        it['anchors'] = sorted(it['anchors'])
    for server in sorted(set(mcp_total) | set()):
        its.append({'kind': 'mcp', 'name': server, 'tokens': None, 'cost': 0.0, 'sessions_used': mcp_sessions[server],
                    'found': [f'{mcp_total[server]} calls'], 'missing': [], 'anchors': [], 'status': 'used'})
    return n, its


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--last', type=int, default=20, help='main sessions measured (newest first)')
    ap.add_argument('--kind', choices=('memory', 'skill', 'agent', 'mcp'), help='only this kind')
    ap.add_argument('--dir', default=None, help='transcript folder (default: this project)')
    ap.add_argument('--json', action='store_true')
    args = ap.parse_args()
    n, its = measure(args.last, args.dir)
    if args.kind:
        its = [i for i in its if i['kind'] == args.kind]
    order = {'unused': 0, 'unread': 1, 'prose': 2, 'used': 3}
    its.sort(key=lambda i: (order[i['status']], -i['cost']))
    if args.json:
        print(json.dumps({'sessions': n, 'items': its}, ensure_ascii=False, indent=1))
        return
    print(f'{n} sessions (+ subagents) · cost = API list price of carrying the item in every main call')
    totals = defaultdict(lambda: [0, 0.0])
    for i in its:
        totals[i['status']][0] += i['tokens'] or 0
        totals[i['status']][1] += i['cost']
    print('  ' + ' · '.join(f'{s} {t:,} tok ${c:.2f}' for s, (t, c) in sorted(totals.items(), key=lambda x: order[x[0]])))
    print('  MCP schemas are not on disk: their tokens come from /context; a server with no call here = unused.')
    last = None
    for i in its:
        if i['status'] != last:
            last = i['status']
            print(f'\n[{last}]')
        tok = '   ?' if i['tokens'] is None else f"{i['tokens']:>5}"
        line = f"  ${i['cost']:6.2f} {tok} tok  {i['sessions_used']:>2}/{n}  {i['kind']:<6} {i['name']}"
        if i['status'] == 'used' and i['kind'] == 'skill':
            pass
        elif i['status'] == 'used' and i['found']:
            line += f"  anchors {len(i['found'])}/{len(i['found']) + len(i['missing'])}"
            if i['missing']:
                line += '  never: ' + ' '.join(i['missing'])
        elif i['status'] == 'used':
            line += '  ' + ' '.join(i['found'])
        elif i['status'] == 'unused':
            line += '  ' + ' '.join(i['anchors'])
        if i.get('target'):
            line += f"  read {i['read']}/{n}"
        print(line)


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8')
    main()
