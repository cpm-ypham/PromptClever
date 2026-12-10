# Prompt Translate (VI → EN)

VS Code extension (also Antigravity, Cursor, Windsurf and other VS Code forks): translate a Vietnamese prompt to English before sending it to Claude Code.
Script + a translation endpoint the user sets (Google `translate_a` format, e.g. the free one, no key, no AI tokens; translation Off until set). No dependencies, no build step.

> **Experimental, not installed by default — read before installing.** This extension patches Claude Code's own
> extension files (panel script + webview CSP): not a supported extension point, may break on any Claude Code update,
> may conflict with Anthropic's terms, and lets the logged-in webview connect to `127.0.0.1:<port>` (its suggest server only).
> Saving `inject.js` / `translate.js` in the repo re-patches the panel: pulled code runs in the logged-in panel unreviewed.
> **With "Dịch" On, everything you type in the box (and replies you translate) is sent to the endpoint you set** (e.g. an unofficial Google Translate one) —
> do not use it on code you may not share with a third party. `install.js` needs `--accept-risks`;
> `install.js --uninstall` restores Claude Code's files.

## Install / update

```
node .claude/promptclever/tools/pc_prompt/install.js --accept-risks      # copy into every editor with Claude Code + patch Claude Code's panel, then "Developer: Reload Window" (once per editor)
node .claude/promptclever/tools/pc_prompt/install.js --uninstall
```

`install.js` copies the extension into each editor's `extensions` folder that holds Claude Code (none → `~/.vscode/extensions`).
`install.js` also writes `source.json` (this folder) into the installed copy: the extension then patches from this folder's
`translate.js` / `inject.js` and re-patches on each save of them (status bar "đã vá bản mới"), so `install.js` is needed only
for `extension.js` / `claude-patch.js` / `package.json` changes. The patch also adds `?v=<load time>` to the panel's URL of
`webview/index.js` (older Claude Code: its `<script src>`; 2.1.3xx+: the `asWebviewUri` of `getHtmlForWebview`, shared by the
`modulepreload` link and the script added on load): every newly opened Claude panel (new tab, new window, Reload Window) loads
the latest patch, never a cached one; a panel already open keeps its code. Neither anchor found → `claude-patch.js` prints `WARN`.
**Without the extension** (the panel only: VI box, usage row, Suggest, reply translation; the `Ctrl+Alt+T` commands need the extension):
two PromptClever SessionStart hooks do its work — `tools/pc_prompt_patch.py` runs `claude-patch.js` at each session start (patched →
one line asking for "Developer: Reload Window"; the panel already open keeps its code) and `tools/pc_suggest_start.py` starts the
suggest server. Uninstall the extension from the Extensions view (that does not remove the patch); remove the patch: `node claude-patch.js --undo`.
`__PT_BUILD__` in `inject.js` is replaced by its file time (HH:MM:SS) when patched: print it in the panel to see which build runs.

## VI box inside the Claude Code panel (main use)

A textarea sits right above the Claude Code prompt. Type Vietnamese; 0.3 s after the last keystroke the English translation
replaces the prompt content. Speed: a Google request takes 0.4–1.3 s (median ~0.9 s, measured 2026-12-03), so only lines not
translated before are sent (per-line cache), a new keystroke aborts the running request, and focusing the box pre-opens the connection. `Enter` = **send**, only once the translation of the box's current text has arrived (status ✓): fill the prompt with it + submit (Claude's own `<form onSubmit>` via `requestSubmit()`; no form → a synthetic Enter) + once the send is confirmed (Claude's prompt emptied within 1 s) the VI box ("Prompt") and the Suggest context are emptied, focus stays in the VI box for the next prompt; a prompt not emptied 1 s after the single submit shows "chưa gửi được" and both boxes keep their text (Enter is ignored during that 1 s check; text typed in it is never cleared). No translation yet (still typing, request running) → the translation starts now (if not running), the status shows "⏳ chờ bản dịch, xong sẽ tự gửi" and it is **sent by itself** when it arrives (no second Enter); an edit of the box, Esc, the switch or a translation error cancels that auto-send; empty VI box + Enter does nothing. Vietnamese IME (Telex / Unikey / EVKey): Enter while composing waits for
`compositionend` (300 ms fallback) before that check; input within 600 ms after a send is ignored (no second send). `Shift+Enter` = new line, `Esc` = clear the VI box.
`Ctrl+Z` in the prompt undoes a replacement. @-mention chips in the prompt are replaced too.

**Layout** (above Claude's input, `z-index` over its background layer): drag grip / "Prompt" label + ⚙ button (popup editing `.claude/promptclever.json` as JSON via `GET` / `POST /pc-config`, saved only when a JSON object; Ctrl+Enter saves, Esc closes) + Dịch / Suggest switches (right) /
VI box (grows to 150px) / "Final prompt" label = Claude's own prompt (given the same 1px border, focus colour while focused) / Claude's toolbar row
(+ / clock / model / Auto / send) / usage row = last child of Claude's input frame (re-appended by `mount()` after a re-render, once loaded), 2 columns "Session (5hr)" | "Weekly (7 day)"
(name + used % / bar, grey / ≥ 70% orange / ≥ 90% red / "Resets at …"; from `suggest_server.py` `GET /usage` = `pc_claude.usage()`, cached 30 s (a request during the
call gets the last values), first call 0.1 s after the panel loads, then every 60 s while visible (hidden → re-checked every 5 s), inserted
only after the first answer with data (no data / HTTP error / server not up yet → retry after 0.25 s, doubling up to 60 s), DOM rebuilt only on change, no polling while off; shown only with `tokens.usage_api: true` in `.claude/promptclever.json`). Line breaks
of the box reach the prompt as Shift+Enter breaks (`insertLineBreak`), never joined lines.

**Suggest on / off** (switch right of Dịch, `localStorage` key `pt-suggest`, default Off): On appends the suggestion (kept in a variable, no input box: the text is already in "Final prompt"; the old box is commented out in `inject.js`)
so **Final prompt = Prompt (translated) + line break + Suggest context**; Off leaves the
prompt with the translation only. The suggestion is filled automatically (0.3 s after the last keystroke, from the VI box text, in
parallel with the translation) by the local suggest server; a send empties it. Enter while a suggestion is running waits for it
("⏳ chờ gợi ý, xong sẽ tự gửi") then sends.

**Suggest server** (`suggest_server.py`, Python 3 stdlib, no install): the SessionStart hook `tools/pc_suggest_start.py` starts it
when none listens on the port (detached, `--detach`: runs until killed / reboot, each server writes its pid to `~/.pc_prompt-servers.json` (one per workspace); on VS Code start the extension keeps a
listed one still running with that `--root` and kills every other `suggest_server.py`; every server also exits
when `suggest_server.py` is edited or its `--root` folder is gone; `pc_abbench.py` sets `PC_PROMPT_AUTOSTART=0`; stderr → `.tmp/pc_prompt-suggest.log`), so the usage row,
Suggest and translation work with the extension disabled; `extension.js` also starts one per VS Code window on
`127.0.0.1:<port>` (port = hash of the workspace path, 41000–48999), passes port + token to the panel as `pts=` / `ptk=` in the query of its
`webview/index.js` URL (computed by the patched `getHtmlForWebview` inside Claude Code itself, same formula, so a panel restored
before this extension activated has it too; no workspace folder → none, the box says so), restarts it when gone (start: token-proving `/ping` of the port first, spawn at once when none answers, stale-process scan afterwards;
restart ~2.5 s after `suggest_server.py` is edited (fs.watch, the server polls its file every 1 s) or the child exits cleanly; check every minute; the same workspace in 2 windows
shares one), and the server exits when its stdin closes (extension host gone). Settings: `promptTranslate.suggest` (default true),
`promptTranslate.python` (default `python` / `python3`). Security: binds 127.0.0.1 only, `Host` must be `127.0.0.1|localhost:<port>`
(DNS rebinding), browser requests only from a `vscode-webview://` origin (other web pages get 403); every route but `/ping`
needs header `X-PT-Token` = HMAC-SHA256(random key `~/.pc_prompt-key`, workspace path) (env `PC_PROMPT_TOKEN` of the server,
`ptk=` of the panel), a POST `Content-Type: application/json` (no CORS "simple" request), `POST /translate-config` / `/pc-config` an Origin too
(the panel only, not another process). Before its first request the panel checks the server proves the token
(`/ping?n=<nonce>` → HMAC): a program that took the predictable port first gets nothing; the extension's own restart does the same check.
Only writes: `pc_prompt-translate.json`, `.claude/promptclever.json` (⚙ popup).
Index: files from `git ls-files -co --exclude-standard` per repo (nested repos / submodules included, also a nested repo the parent `.gitignore` ignores, e.g. `.claude/promptclever`; no git → walk), skipping
`vendor`, `node_modules`, `dist`, `build`, `cache`, `storage`, `.tmp`…; definitions (function / class / def / const …) of code files
≤ 400 KB by one regex; first build ~0.5 s warm (e.g. 2 451 files, 5 322 names), re-listed in the background after 20 s,
only changed files re-parsed; a query takes 1–5 ms. Lookup = exact names only (prose → file ranking lost to simpler baselines,
measured 2026-12-01): paths / file names / route-like `a/b` (file, stem or folder), code-shaped identifiers (snake_case,
camelCase, `$var`, `name(`, `a->b->fn` / `A::fn` — only the last segment is looked up, earlier ones rank definitions in
matching paths first), anything in backticks or a one-word quote (quoted prose: its code-shaped names only); ≤ 4 hits per name,
≤ 10 names. Error / trace locations first (≤ 3, prompt order): `x.php on line 40`, `x.php(40)`, `File "x.py", line 40`,
`x.js:40` naming exactly one workspace file → term `path:line` (generic line: the nearest definition above it); quoted words
on such a line are skipped (an error message quotes values, not names). **Step mode** (first word of the prompt = a keyword of `.claude/pc_prompt.json` `"scopes": {word: folder}`, colon optional, and / or `|` segments `{scope} {route|file} | {task} | {expect} | {test}`): ≤ 5 lines, no header, one step per line (no step numbers), only the detected ones — `scope: <folder>`, `file: <the context lines below joined with ' · ', file lines first>`, `task:` / `expect:` (segments 2, 3; the usual case, typed without `|`: the English text (Vietnamese until it arrives) minus the scope word, names, identifiers and test data, cut at the first expected-result marker `→` / `result:` / `expected` / `so that` / `should` / `must` / `kết quả` / `sao cho` / `phải`; no marker → no `expect`), `test:` (segment 4+, else URL / `/code/` / `x_id=n` / date found in the prompt); the scope sends route-like names (no extension) to providers as `<folder name>:<name>` (e.g. `portal:common/home`) and keeps generic hits inside the folder when any. Otherwise: output ≤ 5 lines incl. the `Relevant Context:` header, each ≤ 160 chars (cut after the last whole ` · ` / `, ` part, marked `…`): locations first, then prompt order; generic definitions of one file merged (`- path: a() 10-40, b() 50-80`, end line from `pc_blocks.py`), a file name skipped when another line already points into it; overflow → one last line naming the rest (`more()` of a provider).
The panel asks again once the translation arrives, with `"en"` (English text) in the body: providers' `words(en, skip)`
add a short line per plain word naming a project thing (Vietnamese prose has no code names; the English one often does).
CLI: `--query "…" --en "…"`.
**Providers** (project adapter, generic hook): `.claude/pc_prompt.json` `{"providers": ["<module>.py", …], "scopes": {word: folder}}` → modules loaded
in-process at start (index kept in memory), API `setup(root)`, `refresh()` (workspace file changed), `terms(text)` (extra names,
e.g. `bảng store`), `brief(name)` → condensed line(s) (used instead of `answer` when present), optional `context(names, en, text)` → `{"lines": {name: line(s), '' = drop}, "extra": [lines]}` (the prompt as a whole: intent + relations between its names; queued after the answers on the same worker, within the same budget; `extra` replaces `words()`), `answer(name)` → text ('' = nothing; `path:line` = an error location), optional `words(en, skip)` → lines, `run(args)` (full command line), `more(names)` (hint for answers cut by
size). Each name also goes to the providers (`$this->a->b` / `A::b` as `a->b`); a non-empty answer replaces its generic line
(a close-names-only answer does not when the index found the name). They run on ONE worker thread (not thread-safe): answers are cached
per name until any listed file changes (mtime / size, checked on the 20 s re-list), queued names no longer in the prompt are
cancelled; `/suggest` waits ≤ 0.9 s, then returns what it has + `"pending": n` and `inject.js` shows it and asks again (≤ 20×)
until complete. e.g. `.claude/tools/where/where_suggest.py` `brief()` = one line per thing a name is (route → `@controller[:method range]` · models · views · perm; model function → signature + `path:start-end` · callers · filters; system method / helper → signature + range · callers; table → pk, column count, CREATE TABLE lines, models; `table.column` → writers, readers; config / language key → where set / used; `path:line` → `@file:line` + enclosing block + source line; unknown → close names; text-only word over 50 files → nothing); `words()` = table names (their brief line), route folders and route leaves (common words skipped); `more()` = `- more: where.py <names>`; answers ~0.1–0.5 s per new name, cached ~0 ms; `POST /where {"args"}` = any where.py command (`--show`, `--outline`, `--and` …), the full detail on demand. `/ping` lists providers + errors.
Test: `python suggest_server.py --root . --query "fix renderReply in inject.js"` (cold + cached timing) · `--where "--outline x.py"`.

**Width**: `inject.js` raises Claude's input frame (`inputContainer_*`) from `max-width:680px` to `1020px` (+50%); a narrower panel still caps it at the panel width.
**Drag**: the grip bar on top of the box moves the whole input frame anywhere inside the Claude panel (not outside it: the panel is a webview);
the frame becomes `position:fixed` in the webview viewport (= the panel); the position is kept in the webview's `localStorage` key `pt-pos2`, re-applied after re-renders / resizes and clamped to the panel; double-click the grip = back to the default place at the bottom.

**Dịch on / off** (toggle switch above the box, green = on, remembered as `"on"` in `pc_prompt-translate.json` through the suggest server, so it survives a VS Code restart; default **Off**):
Off = no translation request at all (prompt and replies); 0.3 s after the last keystroke the box text goes into the prompt as typed, through `filter()` in
`inject.js` (identity today: the hook point for a prompt filter), and `Enter` sends at once (no ✓ to wait for); no "Bản dịch VI" blocks.
Switching it On opens a popup: **Endpoint** (empty; `https://clients5.google.com/translate_a/t?client=dict-chrome-ex` only as a
suggestion — the text sent there leaves the machine) + **Timeout** (seconds, default 3, 1–5). "Lưu" (Enter) saves it through the suggest
server to `.claude/promptclever/pc_prompt-translate.json` (`{"endpoint", "timeout"}`, gitignored) and turns the switch On; "Hủy" (Esc,
click outside) keeps it Off. No suggest server → nothing can be saved, the switch stays Off. A switch stored On whose file has no
endpoint is set back to Off on load. Switching the option re-fills the prompt from the box text in the new mode.
Endpoint format (Google `translate_a`): the request is `<endpoint>&sl=..&tl=..` (`?` when the URL has none), POST `q=…`;
an URL with `/translate_a/single` (gtx) gets one `q` and answers `[[["en","vi"],…]]`, any other one `q` per line and answers
`["text", …]` / `[["text","vi"], …]`. The webview never calls it directly: `POST /translate` of the suggest server forwards to the
configured endpoint only (never a URL given by the caller) with its timeout, so the CSP opens `127.0.0.1:<port>` only.
Endpoint: `https://` only; `http://` only to `127.0.0.1` / `localhost` (no prompt in plaintext on the network).

## Vietnamese block below each English reply

The newest markdown text block of an assistant reply (`[data-assistant-message] span[class*=root_]`, not tool output) gets a
"Bản dịch VI" block appended right below it: same markdown, text translated EN → VI, code blocks left out, inline code / links /
math copied unchanged, bold / italic kept (token pairs around them). A block is translated once its text has not changed for
1.2 s (streaming done) and it is on screen (opening a long session does not fire one request per old reply); one reply at a time,
per-line cache. The newest block's translation is always open; older blocks get a collapsed "Bản dịch VI ▸ Hiện" box, translated
on first click (already translated ones open at once), "▾ Ẩn" collapses it again.
In a block that is Vietnamese as a whole, a run without Vietnamese letters is translated only from 8 words up (short terms such as table cells stay). Vietnamese text is not translated: a line (and, for older blocks, the whole block) where ≥ 30% of the words carry a Vietnamese-only
letter (ă â đ ê ô ơ ư or a tone mark) stays as written; a block with no English line left gets no "Bản dịch VI" box at all.
The rest is sent with `sl=auto` (dict endpoint: one `q` per line, each detected on its own): a forced `sl=en` made Google rewrite a
Vietnamese line into a Vietnamese paraphrase; with `auto` Google returns it unchanged, and a block whose lines all come back
unchanged gets no box either.
Claude's "Copy response" still copies the English original.

How: `claude-patch.js` patches the installed Claude Code extension (every `~/{.vscode,.vscode-insiders,.antigravity-ide,.antigravity,.cursor,.windsurf}/extensions/anthropic.claude-code-*`, i.e. VS Code and its forks; `--undo` / uninstall in one editor unpatches all of them):
- `webview/index.js` + one block between `/*prompt-translate:start*/ … :end*/` = `translate.js` + `inject.js`;
- `extension.js`: the webview CSP gets `connect-src http://127.0.0.1:<port>` (that workspace's suggest server only, port computed in the panel HTML like `pts=`; also the proxy of the translation endpoint; default `'none'` blocks the fetch).
  Only that port is opened (a `127.0.0.1:*` of an earlier patch is replaced) (earlier patches with the two Google hosts are replaced on re-patch, i.e. `install.js --accept-risks`); the CSP anchor must occur exactly once, else nothing is patched and a warning is shown.

Originals are kept as `*.pt-orig` on first patch. On VS Code start the extension re-applies the patch (a Claude Code update installs a fresh
folder) and offers "Reload Window". Commands "Gắn ô dịch vào Claude Code" / "Gỡ ô dịch khỏi Claude Code" (the latter also sets
`promptTranslate.patchClaude` = false); CLI `node claude-patch.js [--check] [--undo]`; `install.js --uninstall` unpatches.

## Commands (Ctrl+Shift+P → "Prompt Translate")

| Command | Key | Result |
|---|---|---|
| Dịch ô prompt Claude (tại chỗ) | `Ctrl+Alt+T` while the Claude Code prompt is focused | the prompt text is replaced by its translation (`Ctrl+Z` undoes); works through VS Code's selectAll / copy / paste forwarding to the focused webview, the user's clipboard is restored after 1.5 s |
| Dịch prompt (nhập → clipboard) | `Ctrl+Alt+T` elsewhere | input box → English in the clipboard → `Ctrl+V` into the Claude prompt |
| Dịch clipboard | `Ctrl+Alt+Shift+T` | clipboard replaced by its translation |
| Dịch vùng chọn | `Ctrl+Alt+T` with a selection, context menu | selection (or whole document) replaced in place |

## Code masking

Before translation, code spans are replaced by placeholders and restored after: backticks / fenced code, `{{ }}` / `{% %}`, URLs,
paths / routes, `$var`, `a->b` / `A::b`, `fn()`, `file.ext`, snake_case, camelCase, `--flag value`. Setting `promptTranslate.maskCode` (default on).
Prompt text is sent only to the endpoint of `pc_prompt-translate.json` (no endpoint → error "chưa cấu hình endpoint dịch", nothing sent; no fallback to another host), aborted after its timeout ("quá Ns"). Text over 4000 chars is split on line boundaries.

## CLI (same code)

```
node .claude/promptclever/tools/pc_prompt/translate.js "Sửa hàm getItems, giữ nguyên \`config_project_id\`"
echo "…" | node .claude/promptclever/tools/pc_prompt/translate.js --no-mask
```
