"""Shared helpers of the PromptClever core: project root, project config, git repos. Import only (no CLI).

  import pc_config            (sys.path: .claude/promptclever/tools)
  pc_config.ROOT              project root = parent of the first `.claude` folder above this file
  pc_config.CORE              .claude/promptclever
  pc_config.get('a.b', dflt)  value of .claude/promptclever.json (dotted key), dflt when absent / unreadable
  pc_config.repos([globs])    git repos the project spans: ROOT, CORE, then every match of the globs (default: config
                              `repos`; relative to ROOT, e.g. "app/*") holding a `.git`
  pc_config.projects_dir()    Claude Code folder of this project (session transcripts *.jsonl)
  pc_config.memory_dir()      Claude Code auto-memory folder of this project
"""
import json
import re
from pathlib import Path

CORE = Path(__file__).resolve().parents[1]
ROOT = next((p.parent for p in CORE.parents if p.name == '.claude'), Path.cwd())
CONFIG = ROOT / '.claude' / 'promptclever.json'
_cache = None


def config():
    global _cache
    if _cache is None:
        try:
            _cache = json.loads(CONFIG.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            _cache = {}
    return _cache


def get(key, default=None):
    node = config()
    for part in key.split('.'):
        if not isinstance(node, dict) or part not in node:
            return default
        node = node[part]
    return node


def repos(patterns=None):
    """patterns: globs of nested repos; None = config `repos`."""
    out = [ROOT, CORE]
    for pattern in get('repos', []) if patterns is None else patterns:
        out += sorted(p for p in ROOT.glob(pattern) if p.is_dir())
    seen, res = set(), []
    for d in out:
        if d not in seen and (d / '.git').exists():
            seen.add(d)
            res.append(d)
    return res


def projects_dir():
    """Claude Code's folder of this project (session transcripts *.jsonl): ~/.claude/projects/<root, non-alphanumerics → ->."""
    return Path.home() / '.claude' / 'projects' / re.sub(r'[^A-Za-z0-9]', '-', str(ROOT))


def memory_dir():
    return projects_dir() / 'memory'
