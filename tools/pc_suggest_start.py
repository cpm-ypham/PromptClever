#!/usr/bin/env python3
"""SessionStart hook: start the pc_prompt suggest server of this project when none listens on its port.

The Claude Code panel (inject.js: usage row, Suggest box, translation proxy) talks to tools/pc_prompt/suggest_server.py.
The VS Code extension (pc_prompt/extension.js) starts it per window; this hook starts it too, so the panel keeps working
when the extension is disabled. Port + token = the same formula as claude-patch.js ptq() (sha1 / HMAC of the lower-cased
workspace path, key ~/.pc_prompt-key), so the panel finds this server exactly as it finds the extension's.

  python -S .claude/hooks/promptclever-run.py tools/pc_suggest_start.py

Runs only inside the VS Code panel (env CLAUDE_CODE_ENTRYPOINT=claude-vscode; --force = anyway) and never when env
PC_PROMPT_AUTOSTART=0. Port already listening (the extension's server, or one started earlier) → nothing.
Else the server starts detached (`--detach`: no stdin watch, it outlives this hook and the session; the extension
treats it as its own because it proves the same token) with stderr in <root>/.tmp/pc_prompt-suggest.log
(system temp folder when .tmp/ is missing). Prints nothing, exit 0 always: a hook failure must not block the session."""
import hashlib
import hmac
import os
import secrets
import socket
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SERVER = os.path.join(HERE, 'pc_prompt', 'suggest_server.py')
KEY_FILE = os.path.join(os.path.expanduser('~'), '.pc_prompt-key')


def port_token(root):
    """claude-patch.js ptq('port') / ptq('token') for this root."""
    r = str(root).lower().encode('utf-8')
    port = 41000 + int.from_bytes(hashlib.sha1(r).digest()[:2], 'big') % 8000
    try:  # created once, exclusive, like ptq() (flag 'wx', mode 0600)
        fd = os.open(KEY_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'w') as f:
            f.write(secrets.token_hex(32))
    except FileExistsError:
        pass
    with open(KEY_FILE, encoding='utf-8') as f:
        key = f.read().strip()
    return port, hmac.new(key.encode('utf-8'), r, 'sha256').hexdigest()[:32]


def listening(port):
    try:
        with socket.create_connection(('127.0.0.1', port), timeout=0.5):
            return True
    except OSError:
        return False


def start(root, port, token):
    log_dir = os.path.join(root, '.tmp')
    log = open(os.path.join(log_dir if os.path.isdir(log_dir) else tempfile.gettempdir(), 'pc_prompt-suggest.log'),
               'w', encoding='utf-8')
    kw = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=log, close_fds=True, cwd=root,
              env=dict(os.environ, PC_PROMPT_TOKEN=token))
    cmd = [sys.executable, SERVER, '--root', root, '--port', str(port), '--detach']
    try:
        if os.name == 'nt':  # own process group, no console; leave the hook's job object so its end does not kill it
            flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
            try:
                subprocess.Popen(cmd, creationflags=flags | subprocess.CREATE_BREAKAWAY_FROM_JOB, **kw)
            except OSError:  # the job forbids breakaway
                subprocess.Popen(cmd, creationflags=flags, **kw)
        else:
            subprocess.Popen(cmd, start_new_session=True, **kw)
    finally:
        log.close()


def main():
    if os.environ.get('PC_PROMPT_AUTOSTART') == '0':
        return 0
    if '--force' not in sys.argv and os.environ.get('CLAUDE_CODE_ENTRYPOINT') != 'claude-vscode':
        return 0
    root = os.path.abspath(os.environ.get('CLAUDE_PROJECT_DIR') or os.getcwd())
    if not os.path.isfile(SERVER):
        return 0
    port, token = port_token(root)
    if not listening(port):
        start(root, port, token)
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception as e:  # never block the session start
        print(f'pc_suggest_start: {e}', file=sys.stderr)
        sys.exit(0)
