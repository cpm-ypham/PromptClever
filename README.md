# PromptClever

[![test](https://github.com/cpm-ypham/PromptClever/actions/workflows/test.yml/badge.svg)](https://github.com/cpm-ypham/PromptClever/actions/workflows/test.yml)
[![Measured latency](https://img.shields.io/badge/measured%20latency-2.2%20s%2Fprompt%20%28median%29-blue)](MEASUREMENTS.md#hook-latency)
[![Replay-tested](https://img.shields.io/badge/replay--tested-21k%20shell%20calls-brightgreen)](MEASUREMENTS.md#guards-replays-of-past-transcripts)
[![License: MIT](https://img.shields.io/badge/license-MIT-yellow)](LICENSE)
[![Python stdlib only](https://img.shields.io/badge/python-stdlib%20only-3776AB?logo=python&logoColor=white)](#quick-start)

**Numbers first: [MEASUREMENTS.md](MEASUREMENTS.md)** — how each default was measured (hook latency per prompt, replays
of past transcripts, features removed because they did not pay off). Summary:

| Metric (one reference project) | Value |
|---|---|
| Hook time per prompt | median 2.2 s · P95 3.6 s (15 prompts, 103 tool calls) |
| Hook time per tool call | median 168 ms · P95 1 033 ms |
| Largest guard replay | 21 030 past shell calls (`shell.deny_decl`) |
| Heredoc guard replay | 16 204 shell calls: 1 real hang denied, 0 false positives |
| Plain-name grep guard | 48 denied, each checked against a real `grep -rnF`: 0 missing lines |
| Runtime dependencies | none (Python 3 standard library, hooks run as `python -S`) |

Guards every step of the Claude Code agent loop, and turns every correction into a rule that stays.

Most Claude Code setups are prompts: rules the model may or may not remember. PromptClever moves what must happen into
hooks that the harness runs, and measures whether they help:

- **Before a call**: shell guard (broken heredocs / here-strings that hang, searches of files that have an index),
  script-edit hint (inline `sed -i` / `python -c` edits of source files).
- **After a call**: call budget (serial read-only calls, re-reads, split edits, grep-then-read-range, with the $ they cost),
  skill router (nudges the right skill from the file touched).
- **On Stop**: runs the project's verify step (blocks at most 2×), tokens and API $ of the turn and of the 5 h / weekly
  quota windows, auto `/clear` when restarting is cheaper.
- **On a prompt**: due reminders to re-measure a shipped change; the prompt log of the skill router.
- **Across sessions**: handoff written on Stop / PreCompact and injected after `/clear` / compaction, keeping the
  user's directives of the session.
- **Self-measure on past transcripts**: token cost, search calls, rules loaded, wasted calls,
  stale memory, hook timing before / after a change.

Python 3 standard library only; every hook runs as `python -S` (no `site`, ~20 ms saved per call).
Optional: [ripgrep](https://github.com/BurntSushi/ripgrep) (`rg` on PATH) makes the text pass of `/where` faster
(~0.1–0.2 s per query on a ~1,700-file project); without it the same scan runs in Python, same output.
Install: Windows `winget install BurntSushi.ripgrep.MSVC` · macOS `brew install ripgrep` · Debian / Ubuntu `apt install ripgrep`.

## When to use / when not to use

Use it when:

- you work in one project with Claude Code every day and pay per token or hit the 5 h / weekly quota;
- the same corrections come back ("don't grep that", "run the checks first") and you want them enforced, not remembered;
- the project has a verify step (lint, tests) that should run before Claude reports a change as done;
- you want numbers (cost per prompt, wasted calls, hook time) before and after a change of your setup.

Do not use it (or use only the tools, without hooks) when:

- you run Claude Code rarely or for one-off tasks: ~2 s of hook time per prompt buys little there;
- latency matters more than cost (pair programming at speed, demos);
- your policy forbids reading `~/.claude` (transcripts) at all: even with `offline: true` the self-measure tools and
  the token hook read this project's transcripts;
- another tool already owns the same hook events with blocking decisions (see Troubleshooting → conflicts);
- you need a supported product: this is extracted from one project, with numbers from that project only.

## Quick start

As a Claude Code plugin (in Claude Code, from the project):

```
/plugin marketplace add cpm-ypham/promptclever
/plugin install promptclever@promptclever
/promptclever:setup          # copies the core into .claude/promptclever, wires the hooks (backup; `rollback` undoes it)
```

Or without the plugin system:

```
git clone https://github.com/cpm-ypham/promptclever.git .claude/promptclever   # in your project root
python .claude/promptclever/tools/pc_setup.py              # dry run: what it would add (nothing written)
python .claude/promptclever/tools/pc_setup.py --install    # apply (backup first; --rollback undoes it)
```

Cost: the hooks add about 2.4 s per prompt (median 2.2 s, P95 3.6 s), measured on one project over 15 prompts
(`MEASUREMENTS.md`); the `/where` hint after a grep (P95 1.5 s) is off unless config `where.hint: true`.
Pin a release with `git checkout v<version>` (`git ls-remote --tags origin` lists the published ones; `tools/pc_version.py`).

Then start a new Claude Code session. Guards start in their safe mode (notes, logs); turn one to `deny` in
`.claude/promptclever.json` only after its log shows it helps on your project.

## Docs

| read | for |
|---|---|
| this README | what it is, install, privacy, daily use |
| `hooks/README.md` | every hook at a glance (event, effect, default, config), then the full reference |
| `tools/README.md` | options and output of every tool |
| `tests/README.md` | fixture tests, latency budgets |
| `MEASUREMENTS.md` | the numbers behind the defaults: hook latency per prompt, replays, removed features |
| `CHANGELOG.md` | what changed and when |
| `.tmp/promptclever-audit.jsonl` (`tools/pc_audit.py`) | every deny / warn / block a hook returned, with its reason |

## Privacy and risks (read before installing)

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
  Google `dict-chrome-ex`, is unofficial: no account, no contract). Code, table names and anything else you type leave your machine. Do not use it on code you may not share
  with a third party.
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

## Installation and usage (English)

### Requirements

- Claude Code (CLI or the VS Code extension), Python 3 on `PATH` as `python`, git.
- Optional: `rg` (faster `/where`), Node.js (only for the VS Code extensions `tools/pc_prompt/`, `tools/pc_autoclear/`).

### Install

Run every command from the project root.

```
git clone https://github.com/cpm-ypham/promptclever.git .claude/promptclever
python .claude/promptclever/tools/pc_setup.py            # dry run: lists what it would create / add
python .claude/promptclever/tools/pc_setup.py --install  # apply
```

`--install` puts in place: `.claude/promptclever.json` (config), `.claude/pc_prompt.json`, the hook runners
`.claude/hooks/promptclever-*.py`, the hooks in `.claude/settings.json` (plus a status line when the project has none),
`/.tmp/` in `.gitignore`, and the skills in `.claude/skills/`. Existing values and project files are never overwritten.
Start a new Claude Code session: hooks load only at session start.

As a plugin: `/plugin marketplace add cpm-ypham/promptclever` (`.claude-plugin/marketplace.json`), then
`/plugin install promptclever@promptclever`. Its `hooks/hooks.json` runs `tools/pc_setup.py --auto` at every session
start, which only reports what is missing (one line, nothing written); `/promptclever:setup` (`commands/setup.md`,
arguments `dry` / `check` / `rollback`) applies it. Session start applies it unasked only when the project's
`.claude/promptclever.json` has `"setup": {"auto_write": true}`. Update: `/plugin marketplace update promptclever`,
then `/promptclever:setup` again.

### Check, update, repair

```
python .claude/promptclever/tools/pc_setup.py --check     # exit 1 when something is missing or stale
git -C .claude/promptclever pull                          # update the core
python .claude/promptclever/tools/pc_setup.py --install   # then refresh the copies and add new hooks
python .claude/promptclever/tools/pc_hooktest.py          # run every hook on fixtures: time, output, problems
```

### Configure

`.claude/promptclever.json` holds the project values; its `_doc` key explains each one: skills not copied
(`skills.exclude`), nested git repos (`repos`), the project checks of `/verify` (`verify.plugin`), the project map of
`/where` (`where.plugin`), defaults of `/learn`. Read by `tools/pc_config.py`; keys you leave out keep their default.
Project data (`.claude/rules.json`, `.claude/reminders.json`, `.claude/skills/triggers.json`) is created by the tools that
write it; you do not need to create it.

### Daily use

- **Hooks** run on their own; their hints explain themselves. Detail: `hooks/README.md`.
- **Skills** (type in Claude Code): `/verify` before reporting a change as done · `/where <term>` where a name / table /
  route is used · `/learn` turn a correction into a checked rule · `/token` cost report · `/tool` tool usage ·
  `/skill-report` how well the skill router works · `/clean-tmp` clean `.tmp/`.
- **Tools** (`tools/`, options with `--help` or `tools/README.md`): `pc_blocks.py <file> [name]` exact code blocks ·
  `pc_handoff.py` session handoff · `pc_costbench.py`, `pc_waste.py`, `pc_grepbench.py`, `pc_rulesload.py`,
  `pc_memcheck.py` self-measure on past transcripts · `pc_hooktest.py --save` before editing a hook, run again after ·
  `pc_report.py --html` before / after dashboard of the standard metrics · `tests/run.py` fixture tests + hook latency.
- **VS Code extensions** (optional): `node .claude/promptclever/tools/pc_prompt/install.js` (Vietnamese prompt → English),
  then "Developer: Reload Window"; `tools/pc_autoclear/` auto `/clear` (see its folder).

### Uninstall

Remove the PromptClever hooks from `.claude/settings.json` (commands containing `promptclever`), then delete
`.claude/promptclever/`, `.claude/hooks/promptclever-*.py`, `.claude/promptclever.json`, `.claude/pc_prompt.json` and the
skill copies in `.claude/skills/`.

### Troubleshooting

- **High latency.** `python .claude/promptclever/tools/pc_hooktime.py --days 7` lists hook time per hook, tool call
  and prompt (P95 included); compare with `MEASUREMENTS.md`. Usual causes: the `/where` hint after a grep (`where.hint:
  false`), the plain-name grep guard on a large tree (`shell.deny_name.max_files` lower, or `false`), a slow `python`
  start (antivirus scanning `python.exe` on Windows: exclude the interpreter). `python .claude/promptclever/tests/run.py`
  shows which hook is over its latency budget on fixtures.
- **A hook does not run.** Hooks load only at session start: open a new session. Then
  `python .claude/promptclever/tools/pc_setup.py --check` (missing runner / hook entries / config) and
  `python .claude/promptclever/tools/pc_hooktest.py` (runs each hook, shows output and errors). `/hooks` in Claude Code
  lists what is wired. The runner `.claude/hooks/promptclever-run.py` skips silently when `.claude/promptclever/` is
  missing (fresh clone without the core) and needs `python` or `python3` on `PATH`. Guards in `log` mode only write
  their log: that is not "not running".
- **Something was denied / Stop was blocked and you do not know why.** `python .claude/promptclever/tools/pc_audit.py`
  (reason of every decision). Switch the guard to `mode: "warn"` or `"log"` in `.claude/promptclever.json`, or add the
  opt-out marker `pc:grep-ok` to one command. `/verify` blocks Stop at most 2×; what is left is in
  `.tmp/verify_unresolved.json` and the handoff.
- **Conflicts with other plugins / hooks.** Claude Code runs all hooks of one event in parallel and a single `deny`
  wins, so another guard can block what PromptClever allows (and the reverse): check the other plugin's hooks with
  `/hooks`. Installed both as a plugin and from `settings.json`: the plugin's `hooks/hooks.json` only runs setup, so
  nothing runs twice; skills then show twice (`promptclever:<name>` and the project copy). A status line of another
  tool is kept (`--install` adds one only when none exists). `pc_setup.py --install` never overwrites keys another tool
  wrote; `--rollback` restores the backup of the last install.

## Cài đặt và sử dụng (Tiếng Việt)

**Số liệu trước hết: [MEASUREMENTS.md](MEASUREMENTS.md)** (cách đo từng mặc định, replay transcript cũ, tính năng đã gỡ vì không có lợi).

### Khi nào nên dùng / không nên dùng

Nên dùng khi: làm việc hằng ngày với Claude Code trên một dự án và trả tiền theo token hoặc chạm hạn mức 5 h / tuần;
cùng một lời sửa cứ lặp lại và muốn nó được ép, không phải nhớ; dự án có bước kiểm tra (lint, test) cần chạy trước khi
Claude báo xong; muốn có số liệu (chi phí mỗi prompt, lượt gọi thừa, thời gian hook) trước / sau khi đổi thiết lập.

Không nên dùng (hoặc chỉ dùng tool, không cài hook) khi: dùng Claude Code thỉnh thoảng hoặc cho việc một lần (khoảng 2 s
hook mỗi prompt không đáng); độ trễ quan trọng hơn chi phí; chính sách cấm đọc `~/.claude` (transcript), vì kể cả
`offline: true` thì hook token và tool tự đo vẫn đọc transcript của chính dự án; công cụ khác đã giữ cùng sự kiện hook với
quyết định chặn; cần sản phẩm có hỗ trợ (tách từ một dự án, số liệu chỉ của dự án đó).

| Số liệu (đo trên một dự án tham chiếu, `MEASUREMENTS.md`) | Giá trị |
|---|---|
| Thời gian hook mỗi prompt | trung vị 2,2 s · P95 3,6 s (15 prompt, 103 lần gọi tool) |
| Thời gian hook mỗi lần gọi tool | trung vị 168 ms · P95 1 033 ms |
| Lần replay guard lớn nhất | 21 030 lệnh shell cũ (`shell.deny_decl`) |
| Replay guard heredoc | 16 204 lệnh shell: chặn 1 lần treo thật, 0 chặn nhầm |
| Guard grep tên thuần | chặn 48 lần, mỗi lần đối chiếu với `grep -rnF` thật: không thiếu dòng nào |
| Phụ thuộc khi chạy | không có (chỉ thư viện chuẩn Python 3, hook chạy bằng `python -S`) |

### Quyền riêng tư và rủi ro (đọc trước khi cài)

- **`tools/pc_prompt/` là thử nghiệm, không cài mặc định.** Nó sửa file của extension Claude Code (`webview/index.js`,
  CSP webview trong `extension.js`) để thêm ô dịch. Đây không phải điểm mở rộng được hỗ trợ: Claude Code cập nhật có thể
  làm hỏng nó, có thể trái điều khoản của Anthropic, và nó mở rộng nơi webview (đang giữ phiên đăng nhập) được kết nối tới
  (`127.0.0.1:<port>` của suggest server). `install.js` chỉ chạy khi có `--accept-risks`; `install.js --uninstall` trả file gốc.
  Khi đã cài, mỗi lần lưu `tools/pc_prompt/inject.js` / `translate.js` panel được vá lại: code mới từ `git pull` chạy ngay
  trong panel Claude đang đăng nhập mà không qua bước duyệt, nên xem thay đổi của `tools/pc_prompt/` trước khi pull.
  Suggest server chỉ trả lời request có token riêng của workspace (`ptk=`, HMAC từ khoá ngẫu nhiên trong `~/.pc_prompt-key`)
  và chứng minh token đó trước khi panel gửi gì, nên process khác chiếm port (port đoán được: hash đường dẫn workspace) hay
  webview của extension khác không đổi được endpoint, không đọc được prompt; process chạy dưới user của bạn vẫn đọc được file khoá.
- **Prompt và câu trả lời đi qua `pc_prompt` được gửi tới endpoint dịch bạn nhập** (dịch tắt cho tới khi nhập endpoint trong popup "Dịch": chỉ `https://`, `http://` chỉ cho 127.0.0.1 / localhost; endpoint gợi ý của Google không chính thức, không tài khoản, không hợp đồng). Code, tên bảng và mọi thứ bạn gõ rời khỏi máy. Không dùng với code không được chia sẻ cho bên thứ ba.
- **Usage API (mặc định tắt; config cài sẵn không có khoá `tokens.usage_api`).** Đây là lần gọi mạng duy nhất của lõi và chỗ duy nhất đọc thông tin đăng nhập. Với `tokens.usage_api: true`, `hooks/pc_tokens.py` đọc token đăng nhập trong `~/.claude/.credentials.json` (chỉ trong bộ nhớ, không in, không lưu) để gọi `/api/oauth/usage`, một endpoint không công khai, có thể đổi bất cứ lúc nào. Tắt: không đọc credentials. Chỉ bật khi cần đúng giờ reset của hạn mức 5 h / tuần.
- **Chế độ air-gapped / offline**: `"offline": true` trong `.claude/promptclever.json` (hoặc env `PROMPTCLEVER_OFFLINE=1`) → không gọi mạng, không đọc credentials kể cả khi bật `tokens.usage_api`, không đọc transcript của dự án khác (tổng hạn mức của `pc_tokens.py` khi đó chỉ tính dự án này). Ép tại `tools/pc_claude.py`. Không áp dụng cho extension tuỳ chọn `tools/pc_prompt/`: đừng cài nó.
- **Audit trail**: mọi quyết định hook trả về (shell / scope chặn hoặc cảnh báo, verify / docs chặn Stop) là một dòng JSON trong `.tmp/promptclever-audit.jsonl` (thời gian, hook, quyết định, tool, input ≤ 300 ký tự, lý do); `python .claude/promptclever/tools/pc_audit.py [--days 7] [--hook pc_shell] [--decision deny]` tóm tắt. `"audit": false` để tắt.
- Phần còn lại chỉ đọc file trên máy và chỉ ghi trong dự án (`.claude/`, `.tmp/`). Không gọi mạng.

### Yêu cầu

- Claude Code (CLI hoặc extension VS Code), Python 3 gọi được bằng lệnh `python`, git.
- Không bắt buộc: `rg` (giúp `/where` nhanh hơn), Node.js (chỉ cần cho các extension VS Code trong `tools/pc_prompt/`,
  `tools/pc_autoclear/`).

### Cài đặt

Chạy mọi lệnh tại thư mục gốc của dự án.

```
git clone https://github.com/cpm-ypham/promptclever.git .claude/promptclever
python .claude/promptclever/tools/pc_setup.py            # chạy thử: liệt kê những gì sẽ tạo / thêm
python .claude/promptclever/tools/pc_setup.py --install  # cài thật
```

`--install` đặt vào dự án: `.claude/promptclever.json` (cấu hình), `.claude/pc_prompt.json`, các hook runner
`.claude/hooks/promptclever-*.py`, các hook trong `.claude/settings.json` (thêm status line nếu dự án chưa có),
`/.tmp/` trong `.gitignore` và các skill trong `.claude/skills/`. Giá trị đã có và file của dự án không bao giờ bị ghi đè.
Mở phiên Claude Code mới: hook chỉ được nạp khi bắt đầu phiên.

Chi phí: các hook thêm khoảng 2,4 s mỗi prompt (trung vị 2,2 s, P95 3,6 s; riêng gợi ý `/where` P95 1,5 s), đo trên
một dự án (`MEASUREMENTS.md`). Mỗi commit có tag `v<version>` (SemVer, `tools/pc_version.py`): ghim một bản cố định
bằng `git -C .claude/promptclever checkout v<version>` thay vì `git pull` từ `main`.

Dạng plugin: `.claude-plugin/plugin.json` + `hooks/hooks.json` chạy `tools/pc_setup.py --auto` mỗi khi bắt đầu phiên,
chỉ báo những gì còn thiếu (một dòng, không ghi gì). Chỉ tự ghi khi `.claude/promptclever.json` của dự án có
`"setup": {"auto_write": true}`; nếu không, tự chạy `--install`.

### Kiểm tra, cập nhật, sửa lỗi cài đặt

```
python .claude/promptclever/tools/pc_setup.py --check     # exit 1 khi thiếu hoặc lỗi thời
git -C .claude/promptclever pull                          # cập nhật core
python .claude/promptclever/tools/pc_setup.py --install   # rồi làm mới các bản sao và thêm hook mới
python .claude/promptclever/tools/pc_hooktest.py          # chạy thử mọi hook: thời gian, output, lỗi
```

### Cấu hình

`.claude/promptclever.json` chứa các giá trị riêng của dự án; khoá `_doc` giải thích từng mục: skill không chép
(`skills.exclude`), các git repo lồng (`repos`), phần kiểm tra riêng của `/verify` (`verify.plugin`), bản đồ dự án của
`/where` (`where.plugin`), mặc định của `/learn`. Do `tools/pc_config.py` đọc; khoá bỏ trống thì dùng mặc định.
Dữ liệu dự án (`.claude/rules.json`, `.claude/reminders.json`, `.claude/skills/triggers.json`) do chính tool ghi nó tạo ra,
không cần tạo tay.

### Sử dụng hằng ngày

- **Hook** tự chạy; gợi ý của hook tự giải thích. Chi tiết: `hooks/README.md`.
- **Skill** (gõ trong Claude Code): `/verify` trước khi báo xong một thay đổi · `/where <từ>` tên / bảng / route được dùng ở đâu ·
  `/learn` biến một lần sửa sai thành rule được kiểm tra · `/token` báo cáo chi phí · `/tool` thống kê tool ·
  `/skill-report` skill router hoạt động thế nào · `/clean-tmp` dọn `.tmp/`.
- **Tool** (`tools/`, tuỳ chọn xem `--help` hoặc `tools/README.md`): `pc_blocks.py <file> [tên]` lấy đúng khối code ·
  `pc_handoff.py` bàn giao phiên · `pc_costbench.py`, `pc_waste.py`, `pc_grepbench.py`, `pc_rulesload.py`,
  `pc_memcheck.py` tự đo trên transcript cũ · `pc_hooktest.py --save` trước khi sửa hook, chạy lại sau khi sửa ·
  `pc_report.py --html` dashboard trước / sau theo bộ chỉ số chuẩn · `tests/run.py` test fixture + độ trễ hook.
- **Extension VS Code** (không bắt buộc): `node .claude/promptclever/tools/pc_prompt/install.js` (prompt tiếng Việt → tiếng Anh),
  rồi "Developer: Reload Window"; `tools/pc_autoclear/` tự `/clear` (xem thư mục của nó).

### Gỡ cài đặt

Xoá các hook PromptClever trong `.claude/settings.json` (lệnh có chứa `promptclever`), rồi xoá `.claude/promptclever/`,
`.claude/hooks/promptclever-*.py`, `.claude/promptclever.json`, `.claude/pc_prompt.json` và các bản sao skill trong
`.claude/skills/`.

### Xử lý sự cố

- **Độ trễ cao**: `pc_hooktime.py --days 7` (thời gian theo hook / lần gọi tool / prompt, có P95), so với `MEASUREMENTS.md`.
  Nguyên nhân thường gặp: gợi ý `/where` sau grep (`where.hint: false`), guard grep tên thuần trên cây lớn
  (giảm `shell.deny_name.max_files` hoặc `false`), `python` khởi động chậm (antivirus quét `python.exe`: loại trừ nó).
  `tests/run.py` chỉ ra hook vượt ngân sách độ trễ.
- **Hook không chạy**: hook chỉ nạp khi mở phiên mới. Rồi `pc_setup.py --check`, `pc_hooktest.py`; `/hooks` trong Claude
  Code liệt kê hook đã gắn. Runner bỏ qua im lặng khi thiếu `.claude/promptclever/`, cần `python` hoặc `python3` trên
  `PATH`. Guard ở chế độ `log` chỉ ghi log, không phải "không chạy".
- **Bị chặn / Stop bị block mà không rõ lý do**: `pc_audit.py`. Đổi guard sang `mode: "warn"` / `"log"`, hoặc thêm
  `pc:grep-ok` vào một lệnh. `/verify` chặn Stop tối đa 2 lần; phần còn lại ở `.tmp/verify_unresolved.json` và handoff.
- **Xung đột với plugin / hook khác**: các hook cùng sự kiện chạy song song, chỉ cần một `deny` là bị chặn; xem hook của
  plugin kia bằng `/hooks`. Cài cả dạng plugin lẫn `settings.json`: `hooks/hooks.json` chỉ chạy setup nên không chạy đôi;
  skill hiện hai lần (`promptclever:<name>` và bản sao). Status line của công cụ khác được giữ nguyên; `--install` không
  ghi đè khoá công cụ khác đã ghi; `--rollback` trả lại bản sao lưu.

## Layout

```
.claude-plugin/plugin.json   plugin manifest (skeleton)
hooks/                       hook scripts + README.md (what each does, how it was measured)
tools/                       self-measure and support tools + README.md (options, output); tools/pc_claude.py = the only
                             module reading Claude Code's own files (transcripts, credentials, usage API, hook JSON)
tests/                       run.py + fixtures/*.json: every hook in a temp project (no real data), result + P95 latency;
                             CI on Linux / macOS / Windows (.github/workflows/test.yml)
skills/<name>/               generic skills (SKILL.md + scripts/): the source; tools/pc_skills.py copies each SKILL.md
                             into the project's .claude/skills/<name>/ (SessionStart --sync), where Claude Code finds skills
install/<path>              every file PromptClever needs outside the core, at its project path (.claude/promptclever.json,
                             .claude/pc_prompt.json, .claude/hooks/promptclever-*.py): only what the core owns
                             first (its code, the schema of its config); tools/pc_setup.py puts them in place (json:
                             missing keys only; code: marked copy, updated). Project data written while working
                             (rules.json by /learn, reminders.json, skills/triggers.json) is never shipped: the core
                             runs without it and the writer creates it
tools/pc_scan.py         folder / file-type statistics (SQLite cache)
tools/pc_version.py      automatic SemVer patch + tag on every commit (0.1.1, 0.1.2 …)
tools/pc_autoclear/      VS Code extension: auto /clear in the same panel
tools/pc_prompt/         VS Code extension + CLI: Vietnamese prompt → English (endpoint set by the user, 0 AI token), reply → Vietnamese
```

## Naming

Every entry directly under `hooks/` and `tools/` (file or folder, except `README.md` and the plugin's `hooks/hooks.json`, a fixed name) is named `pc_<snake_case>`
(`pc_router.py`, `pc_handoff.py`, `pc_reminder.py`, `pc_autoclear/`): the prefix tells PromptClever apart
from a project's own hooks / tools, and one style for all keeps every script importable (a `-` cannot be imported).
VS Code extension ids (`local.claude-autoclear`) are not file names and keep their id.

The project's `verify` step warns (`pc-naming`) on a changed entry that does not match `pc_[a-z0-9_]+`.

## Status

Extracted from a real project (a PHP MVC app); the project still wires the hooks in its own
`.claude/settings.json` (`python -S "$CLAUDE_PROJECT_DIR/.claude/promptclever/hooks/<file>"`), and the project-specific parts
(code index, page checks, framework skills, rules) stay in that project's `.claude/` as an adapter.

Install: see Quick start / Installation. Known: an installed plugin also lists its `skills/` (namespaced
`promptclever:<name>`) next to the project copies.

Before a public release:

1. Done: project-specific values in one config file (`promptclever.json`): skill / verify script paths of
   `pc_router.py`, the schema-dump list of `pc_shell.py`, the transcript folder of `pc_rulesload.py`,
   the language of user-facing messages, correction / directive words per language (`tools/pc_words.py`).
2. Done: `hooks/hooks.json` (setup only; the other hooks run from settings.json, no double run), root from `CLAUDE_PROJECT_DIR` in `pc_setup.py`.
3. Ship the generic skills under `skills/` (done: `skill-report`, `token`, `tool`, `clean-tmp`, `learn`, `verify` with
   its project plugin from `.claude/promptclever.json` `verify.plugin`, `where` with its project provider), installed by
   `tools/pc_skills.py` (wired as a SessionStart hook: `--sync`). Project values of the moved skills: `tools/pc_config.py`.
4. Done: fixture tests `tests/run.py` (every hook in a temp project, false positive + false negative cases, installer
   install / rerun / broken JSON / rollback, P95 latency per hook vs budget), CI on Linux / macOS / Windows;
   installer preflight + backup + verify + rollback; Claude Code access behind `tools/pc_claude.py`; scope `mode: warn`;
   metrics + dashboard `tools/pc_report.py`; English messages of pc_tokens (project wording in config `tokens`);
   sanitized real-transcript regression fixtures (`tests/harvest.py` → `tests/fixtures/real_shell.json`); subagent
   calls checked by the scope guard. Left: a second project's numbers.
5. Done: versioning — every commit bumps the SemVer patch of `.claude-plugin/plugin.json` and is tagged `v<version>`
   (`tools/pc_version.py`; contributors run `python tools/pc_version.py --install-hook` once per clone, which also sets
   `push.followTags`, plus a commit-msg hook refusing an empty / "no message" message); the early "no message"
   commits are squashed. Left: move the experimental `tools/pc_prompt/` to its own repo (it patches the logged-in
   panel from this repo's files, see Privacy and risks).
