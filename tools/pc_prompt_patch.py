#!/usr/bin/env python3
"""SessionStart hook: keep the pc_prompt patch (translate.js + inject.js) in Claude Code's panel without the VS Code extension.

Runs `node tools/pc_prompt/claude-patch.js` (writes only when the patch is missing or older than the source, e.g. after a
Claude Code update or an edit of inject.js). The panel already loaded this session keeps the old code: when something was
patched, the user gets one line (`systemMessage`) asking for "Developer: Reload Window".

  python -S .claude/hooks/promptclever-run.py tools/pc_prompt_patch.py [--force]

Runs only inside the VS Code panel (env CLAUDE_CODE_ENTRYPOINT=claude-vscode; --force = anyway) and never when env
PC_PROMPT_PATCH=0 (remove the patch: `node tools/pc_prompt/claude-patch.js --undo`). No node / Claude Code not found → nothing.
Exit 0 always: a hook failure must not block the session; a patch error is shown as the systemMessage."""
import json
import os
import shutil
import subprocess
import sys

PATCH = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'pc_prompt', 'claude-patch.js')


def main():
    if os.environ.get('PC_PROMPT_PATCH') == '0':
        return 0
    if '--force' not in sys.argv and os.environ.get('CLAUDE_CODE_ENTRYPOINT') != 'claude-vscode':
        return 0
    node = shutil.which('node')
    if not node or not os.path.isfile(PATCH):
        return 0
    r = subprocess.run([node, PATCH], cwd=os.path.dirname(PATCH), capture_output=True, text=True,
                       encoding='utf-8', errors='replace', timeout=20)
    lines = [ln.strip() for ln in (r.stdout + r.stderr).splitlines() if ln.strip()]
    errors = [ln for ln in lines if 'ERROR' in ln or 'WARN' in ln] + ([f'node exit {r.returncode}'] if r.returncode else [])
    patched = [ln for ln in lines if ln.endswith(': patched')]
    msg = []
    if patched:
        msg.append('pc_prompt: đã gắn bản vá mới vào Claude Code (' + ', '.join(ln.rsplit(':', 1)[0] for ln in patched)
                   + ') → chạy "Developer: Reload Window" để dùng.')
    if errors:
        msg.append('pc_prompt patch: ' + ' · '.join(errors))
    if msg:
        print(json.dumps({'systemMessage': '\n'.join(msg)}))  # ASCII (\u escapes): the hook's stdout may be cp1252
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception as e:  # never block the session start
        print(json.dumps({'systemMessage': f'pc_prompt patch: {e}'}))
        sys.exit(0)
