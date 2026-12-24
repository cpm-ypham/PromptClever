#!/usr/bin/env python3
"""Automatic plugin version: every commit of this repo bumps the patch of .claude-plugin/plugin.json and tags it.

Scheme (SemVer): 0.1.0 → 0.1.1 → 0.1.2 … → 0.1.10 (patch + 1; major / minor changed by hand).

  python tools/pc_version.py                  print the current version
  python tools/pc_version.py --next           print the version the next commit gets (nothing written)
  python tools/pc_version.py --bump           write the next version into plugin.json
  python tools/pc_version.py --install-hook   install .git/hooks/pre-commit + commit-msg + post-commit of this repo (once per clone)
  python tools/pc_version.py --commit-msg F   (git hook) refuse only an empty / "no message" message; a vague subject ("wip", "Update") gets a hint, never a block
  python tools/pc_version.py --pre-commit     (git hook) bump + stage plugin.json, unless the commit already changes "version"
  python tools/pc_version.py --post-commit    (git hook) annotated tag v<version> on the new commit, when missing

--install-hook also sets `push.followTags` for this clone, so a plain `git push` publishes the tags. An amended commit is bumped again (one number skipped, harmless).
"""
import json
import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
MANIFEST = REPO / '.claude-plugin' / 'plugin.json'
REL = '.claude-plugin/plugin.json'
HOOK = '''#!/bin/sh
# PromptClever: {what} (tools/pc_version.py --install-hook)
PY=$(command -v python || command -v python3)
exec "$PY" -S tools/pc_version.py --{what} "$@"
'''


SEMVER = re.compile(r'(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)')  # SemVer core: no leading zeros


def next_version(v):
    """'0.1.0' → '0.1.1'; '0.1.9' → '0.1.10' (SemVer: numbers without leading zeros)."""
    m = SEMVER.fullmatch(v)
    if not m:
        raise ValueError(f'version {v!r} is not SemVer MAJOR.MINOR.PATCH (no leading zeros)')
    return f'{m.group(1)}.{m.group(2)}.{int(m.group(3)) + 1}'


def read_version():
    return json.loads(MANIFEST.read_text(encoding='utf-8'))['version']


def write_version(new):
    """Replace only the "version" value: key order, spacing and line endings of plugin.json stay as they are."""
    text = MANIFEST.read_bytes().decode('utf-8')
    out, n = re.subn(r'("version"\s*:\s*")[^"]*(")', lambda m: m.group(1) + new + m.group(2), text, count=1)
    if n != 1:
        raise ValueError(f'no "version" key in {REL}')
    MANIFEST.write_bytes(out.encode('utf-8'))


def git(*args):
    return subprocess.run(['git', *args], cwd=REPO, capture_output=True, text=True, encoding='utf-8')


def pre_commit():
    staged = git('diff', '--cached', '-U0', '--', REL).stdout
    if re.search(r'^\+\s*"version"', staged, re.M):
        return 0  # version set by hand in this commit: keep it
    new = next_version(read_version())
    write_version(new)
    r = git('add', '--', REL)
    if r.returncode:
        print(f'pc_version: git add failed: {r.stderr.strip()}', file=sys.stderr)
        return 1
    print(f'pc_version: {new}')
    return 0


def post_commit():
    tag = 'v' + read_version()
    if git('rev-parse', '-q', '--verify', f'refs/tags/{tag}').returncode == 0:
        return 0
    r = git('tag', '-a', tag, '-m', tag)
    print(f'pc_version: tag {tag}' if r.returncode == 0 else f'pc_version: tag {tag} failed: {r.stderr.strip()}')
    return 0  # a missing tag never fails the commit


# whole subject = filler, hint only: "wip", ".", "update", "minor fix", "fix bug", "update code." …
NO_MSG = re.compile(r'no message[\s.!]*', re.I)  # refused
VAGUE_MSG = re.compile(r'wip|[.\-]+'
                       r'|(?:(?:minor|small|quick|some)\s+)?(?:update[sd]?|fix(?:e[sd])?|changes?|edit[s]?)'
                       r'(?:\s+(?:code|files?|bugs?|stuff|things|it|this))?[\s.!:]*', re.I)
GIT_COMMENT = re.compile(r'#(\s|$)')  # git template comments ("# Please enter …", "#"); "#12 …" is a subject


def commit_msg(path=None):
    """commit-msg hook: refuse a missing message; a vague subject only prints a hint (the commit goes on)."""
    try:
        text = Path(path or sys.argv[2]).read_text(encoding='utf-8-sig', errors='replace')
    except (IndexError, OSError):
        return 0
    lines = [ln.strip() for ln in text.splitlines() if ln.strip() and not GIT_COMMENT.match(ln)]
    if not lines or NO_MSG.fullmatch(lines[0]):
        print('pc_version: commit message missing: write what the commit changes', file=sys.stderr)
        return 1
    if VAGUE_MSG.fullmatch(lines[0]):
        print(f'pc_version: committed; hint: "{lines[0]}" does not say what changed')
    return 0


def install_hook():
    r = git('rev-parse', '--git-path', 'hooks')
    if r.returncode:
        print(f'pc_version: not a git repo: {REPO}', file=sys.stderr)
        return 1
    hooks = (REPO / r.stdout.strip()).resolve()
    hooks.mkdir(parents=True, exist_ok=True)
    for what in ('pre-commit', 'commit-msg', 'post-commit'):
        f = hooks / what
        if f.is_file() and 'pc_version.py' not in f.read_text(encoding='utf-8', errors='replace'):
            print(f'pc_version: {f} exists and is not ours: add "tools/pc_version.py --{what}" to it by hand')
            continue
        f.write_bytes(HOOK.format(what=what).encode('utf-8'))
        f.chmod(0o755)
        print(f'pc_version: installed {f}')
    git('config', 'push.followTags', 'true')  # tags are made locally; without this a plain push leaves them behind
    return 0


def main(argv):
    arg = argv[1] if len(argv) > 1 else ''
    if arg in ('-h', '--help'):
        print(__doc__)
        return 0
    if arg == '--next':
        print(next_version(read_version()))
        return 0
    if arg == '--bump':
        new = next_version(read_version())
        write_version(new)
        print(new)
        return 0
    actions = {'--pre-commit': pre_commit, '--post-commit': post_commit, '--install-hook': install_hook,
               '--commit-msg': commit_msg}
    if arg in actions:
        return actions[arg]()
    if arg:
        print(f'unknown option {arg}; see --help', file=sys.stderr)
        return 2
    print(read_version())
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
