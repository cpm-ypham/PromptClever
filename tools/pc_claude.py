"""Claude Code compatibility layer of the PromptClever core: the ONLY module that knows where Claude Code keeps its
files and how they look (transcripts, credentials, usage API, hook payload / output). Import only (no CLI).

Every other hook / tool reads Claude Code data through these functions, so a change of Claude Code's internal
layout (none of it is a stable public API) is fixed here once. Stdlib only, cheap to import (urllib is lazy).

  import pc_claude                       (sys.path: .claude/promptclever/tools)
  config_dir()                           $CLAUDE_CONFIG_DIR, else ~/.claude
  projects_root()                        <config_dir>/projects (one folder per project)
  project_slug(root)                     folder name Claude Code gives a project path (non-alphanumerics → -)
  projects_dir(root)                     <projects_root>/<slug>: session transcripts <session>.jsonl + memory/
  transcripts(directory, newest_first=True, limit=None)   *.jsonl of a project folder, by mtime
  all_transcripts()                      every *.jsonl under projects_root() (subagents too); offline: this project's only
  subagent_transcripts(session_file)     <session>/subagents/*.jsonl
  parent_transcript(path)                <session>.jsonl of a subagent transcript, else None
  subagent_transcript(session, agent_id) <session>/subagents/agent-<agent_id>.jsonl when it exists, else None
  read_rows(path, types=None, tail_bytes=None)
                                         parsed rows (dicts) of a transcript; bad / half-written lines skipped;
                                         types = row types kept (a line without '"type":"<t>"' is skipped unparsed);
                                         tail_bytes = only the last N bytes (first partial line dropped)
  is_prompt(row)                         True for a user row the person typed (not tool result / meta / subagent / notice)
  read_payload()                         hook payload from stdin (UTF-8 bytes: the Windows pipe default is cp1252)
  hook_output(event, deny=None, context=None, ask=None)
                                         JSON text a hook prints: deny / ask = permissionDecision + reason
                                         (PreToolUse), context = additionalContext shown to the model
  oauth()                                claudeAiOauth block of the login credentials, or None (never printed / stored;
                                         None without reading when pc_config.offline())
  plan(oauth_block)                      'max_20x' / subscription type of a credentials block
  usage(timeout=5)                       GET /api/oauth/usage (no model call, no tokens) → dict, or None on any error
                                         (None without a network call when pc_config.offline())

Known layout (Claude Code 2.x, checked 2026-12): transcript rows {type: user|assistant|attachment|system|…,
timestamp, uuid, message: {id, model, usage, content}}; subagent rows carry isSidechain + agentId, their first user
row is the brief written by the main agent (not a user prompt); credentials <config_dir>/.credentials.json
{claudeAiOauth: {accessToken, subscriptionType, rateLimitTier}} (macOS: keychain, file may be absent → None).
"""
import json
import os
import re
import sys
from pathlib import Path

USAGE_URL = 'https://api.anthropic.com/api/oauth/usage?skip_spend=1'
OAUTH_BETA = 'oauth-2025-04-20'


def config_dir():
    env = os.environ.get('CLAUDE_CONFIG_DIR')
    return Path(env).expanduser() if env else Path.home() / '.claude'


def projects_root():
    return config_dir() / 'projects'


def project_slug(root):
    return re.sub(r'[^A-Za-z0-9]', '-', str(root))


def projects_dir(root):
    return projects_root() / project_slug(root)


def transcripts(directory, newest_first=True, limit=None):
    d = Path(directory)
    if not d.is_dir():
        return []
    files = sorted(d.glob('*.jsonl'), key=lambda p: p.stat().st_mtime, reverse=newest_first)
    return files[:limit] if limit else files


def _offline():
    import pc_config  # same folder: on sys.path of every importer
    return pc_config.offline()


def all_transcripts():
    if _offline():  # air-gapped: this project's transcripts only
        import pc_config
        root = projects_dir(pc_config.ROOT_S)
    else:
        root = projects_root()
    return list(root.glob('**/*.jsonl')) if root.is_dir() else []


def subagent_transcripts(session_file):
    d = Path(session_file).with_suffix('') / 'subagents'
    return sorted(d.glob('*.jsonl')) if d.is_dir() else []


def parent_transcript(path):
    """Session transcript of a subagent transcript (<session>/subagents/agent-<id>.jsonl → <session>.jsonl), else None."""
    p = Path(path)
    if p.parent.name != 'subagents':
        return None
    parent = p.parent.parent.with_suffix('.jsonl')
    return parent if parent.is_file() else None


def subagent_transcript(session_file, agent_id):
    """Transcript of one subagent of a session (hook payload `agent_id`), or None when absent."""
    if not agent_id:
        return None
    p = Path(session_file).with_suffix('') / 'subagents' / f'agent-{agent_id}.jsonl'
    return p if p.is_file() else None


def read_rows(path, types=None, tail_bytes=None):
    marks = tuple(f'"type":"{t}"'.encode() for t in types) if types else None
    with open(path, 'rb') as f:
        if tail_bytes:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - tail_bytes))
            data = f.read()
            if size > tail_bytes:
                data = data[data.find(b'\n') + 1:]
        else:
            data = f.read()
    rows = []
    for line in data.split(b'\n'):
        line = line.strip()
        if not line or (marks and not any(m in line for m in marks)):
            continue
        try:
            row = json.loads(line.decode('utf-8', 'replace'))
        except ValueError:
            continue
        if isinstance(row, dict) and (not types or row.get('type') in types):
            rows.append(row)
    return rows


PROMPT_SKIP = ('<task-notification>', '<local-command')  # user rows that belong to the running turn


def is_prompt(row):
    """True for a user row the person typed (not a tool result, meta row, subagent row or task notice)."""
    if row.get('type') != 'user' or row.get('isMeta') or row.get('isSidechain'):
        return False
    content = (row.get('message') or {}).get('content')
    if isinstance(content, list):
        if any(isinstance(c, dict) and c.get('type') == 'tool_result' for c in content):
            return False
        content = ' '.join(c.get('text', '') for c in content if isinstance(c, dict))
    return isinstance(content, str) and not content.lstrip().startswith(PROMPT_SKIP)


def read_payload():
    return json.loads(sys.stdin.buffer.read().decode('utf-8') or '{}')


def hook_output(event, deny=None, context=None, ask=None):
    out = {'hookEventName': event}
    if deny or ask:
        out['permissionDecision'] = 'deny' if deny else 'ask'
        out['permissionDecisionReason'] = deny or ask
    if context:
        out['additionalContext'] = context
    return json.dumps({'hookSpecificOutput': out}, ensure_ascii=False)


def oauth():
    if _offline():
        return None
    try:
        cred = json.loads((config_dir() / '.credentials.json').read_text(encoding='utf-8'))
        block = cred.get('claudeAiOauth')
        return block if isinstance(block, dict) and block.get('accessToken') else None
    except (OSError, ValueError, AttributeError):
        return None


def plan(block):
    block = block or {}
    return 'max_20x' if '20x' in (block.get('rateLimitTier') or '') else block.get('subscriptionType')


def usage(timeout=5, block=None):
    if _offline():
        return None
    block = block or oauth()
    if not block:
        return None
    import urllib.request  # lazy: ~40 ms, only when the usage API is called
    req = urllib.request.Request(USAGE_URL, headers={'Authorization': 'Bearer ' + block['accessToken'],
                                                     'anthropic-beta': OAUTH_BETA, 'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read().decode('utf-8'))
        return data if isinstance(data, dict) else None
    except Exception:
        return None
