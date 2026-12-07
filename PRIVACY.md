# Privacy and risks (read before installing)

Summary in [README.md](README.md#privacy-in-short). Tiếng Việt: [README.vi.md](README.vi.md#quyền-riêng-tư-và-rủi-ro).

- **`tools/pc_prompt/` is experimental and not installed by default.** It patches Claude Code's own extension files
  (`webview/index.js`, and the webview CSP in `extension.js`) to add a translate box. This is not a supported extension
  point: a Claude Code update can break it, it may conflict with Anthropic's terms, and it widens what the webview
  (which holds your logged-in session) may connect to (`127.0.0.1:<port>` of its suggest server). `install.js` refuses to run
  without `--accept-risks`; `install.js --uninstall` restores the original files.
  While installed, saving `tools/pc_prompt/inject.js` / `translate.js` re-patches the panel: code pulled into this repo
  (`git pull`) runs in the logged-in Claude panel with no review step, so review `tools/pc_prompt/` changes before pulling.
  The suggest server answers only requests carrying a per-workspace token (`ptk=`, HMAC of a random key in
  `~/.pc_prompt-key`) and proves that token before the panel sends anything, so another program on the predictable port
  (hash of the workspace path) or another extension's webview cannot change the endpoint or read prompts; a program
  running as your user can still read the key file.
- **Prompt text and replies sent through `pc_prompt` go to the translation endpoint you set** (translation is Off until
  you set one in the panel's "Dịch" popup: `https://` only, `http://` only to 127.0.0.1 / localhost; the suggested one,
  Google `dict-chrome-ex`, is unofficial: no account, no contract). Code, table names and anything else you type leave
  your machine. Do not use it on code you may not share with a third party.
- **Usage API (off by default; the shipped config has no `tokens.usage_api` key).** The only network call of the core,
  and the only place that reads your credentials. With `tokens.usage_api: true`, `hooks/pc_tokens.py` reads the login
  token of `~/.claude/.credentials.json` (in memory only, never printed or stored) to call `/api/oauth/usage`, an
  undocumented endpoint that may change at any time. Off: no credentials read, the status line uses only what Claude
  Code passes to it. Leave it off unless you need the exact 5 h / weekly reset times.
- **Air-gapped / offline-only mode**: `"offline": true` in `.claude/promptclever.json` (or env `PROMPTCLEVER_OFFLINE=1`)
  → no network call and no credentials read even when `tokens.usage_api` is on, and no transcript of another project
  is read (the plan-quota totals of `pc_tokens.py` then count this project only). Enforced in `tools/pc_claude.py`, the
  only module touching Claude Code's files. It does not cover the opt-in `tools/pc_prompt/` extension: do not install it.
- **Audit trail**: every decision a hook returns (shell / scope deny or warn, verify / docs block on Stop) is one JSON
  line in `.tmp/promptclever-audit.jsonl` (time, hook, decision, tool, input ≤ 300 chars, reason);
  `python .claude/promptclever/tools/pc_audit.py [--days 7] [--hook pc_shell] [--decision deny]` summarizes it.
  `"audit": false` turns it off.
- Everything else reads local files only (transcripts of `~/.claude/projects/` through `tools/pc_claude.py`, the project)
  and writes only under the project (`.claude/`, `.tmp/`). No network call.
