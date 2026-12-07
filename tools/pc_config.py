"""Shared helpers of the PromptClever core: project root, project config, git repos. Import only (no CLI).

  import pc_config            (sys.path: .claude/promptclever/tools)
  pc_config.ROOT              project root = env CLAUDE_PROJECT_DIR, else parent of the first `.claude` folder above
                              this file, else the working folder (one definition for every hook / tool)
  pc_config.CORE              .claude/promptclever
  pc_config.get('a.b', dflt)  value of .claude/promptclever.json (dotted key), dflt when absent / unreadable
  pc_config.repos([globs])    git repos the project spans: ROOT, CORE, then every match of the globs (default: config
                              `repos`; relative to ROOT, e.g. "app/*") holding a `.git`
  pc_config.projects_dir()    Claude Code folder of this project (session transcripts *.jsonl)
  pc_config.memory_dir()      Claude Code auto-memory folder of this project
ROOT / CORE / CONFIG are pathlib Paths made on first access (module __getattr__): a hook that only reads the config
never imports pathlib (~7 ms of its start-up); ROOT_S / CORE_S / CONFIG_S are the same as str.
"""
import json
import os

CORE_S = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))


def _root():
    env = os.environ.get('CLAUDE_PROJECT_DIR')  # set by Claude Code for hooks: wins over the folder walk
    if env and os.path.isdir(env):
        return os.path.realpath(env)
    d = os.path.dirname(CORE_S)
    while True:
        if os.path.basename(d) == '.claude':
            return os.path.dirname(d)
        parent = os.path.dirname(d)
        if parent == d:
            return os.getcwd()
        d = parent


ROOT_S = _root()
CONFIG_S = os.path.join(ROOT_S, '.claude', 'promptclever.json')
_cache = None


def __getattr__(name):
    if name in ('ROOT', 'CORE', 'CONFIG'):
        from pathlib import Path
        return Path(globals()[name + '_S'])
    raise AttributeError(f'module {__name__!r} has no attribute {name!r}')


def config():
    global _cache
    if _cache is None:
        try:
            with open(CONFIG_S, encoding='utf-8') as f:
                _cache = json.load(f)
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


def offline():
    """Air-gapped mode: config `offline: true` or env PROMPTCLEVER_OFFLINE=1 → no network call, no credentials read,
    no transcript of another project read (enforced in tools/pc_claude.py)."""
    return os.environ.get('PROMPTCLEVER_OFFLINE') == '1' or get('offline') is True


def repos(patterns=None):
    """patterns: globs of nested repos; None = config `repos`."""
    from pathlib import Path
    root = Path(ROOT_S)
    out = [root, Path(CORE_S)]
    for pattern in get('repos', []) if patterns is None else patterns:
        out += sorted(p for p in root.glob(pattern) if p.is_dir())
    seen, res = set(), []
    for d in out:
        if d not in seen and (d / '.git').exists():
            seen.add(d)
            res.append(d)
    return res


def projects_dir():
    """Claude Code's folder of this project (session transcripts *.jsonl): see pc_claude.projects_dir."""
    import pc_claude  # same folder
    return pc_claude.projects_dir(ROOT_S)


def memory_dir():
    return projects_dir() / 'memory'
