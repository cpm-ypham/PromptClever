'use strict';
const vscode = require('vscode');
const fs = require('fs');
const path = require('path');
const { translate } = require('./translate');
const { patchAll } = require('./claude-patch');

async function run(text) {
    const mask = vscode.workspace.getConfiguration('promptTranslate').get('maskCode', true);
    return vscode.window.withProgress(
        { location: vscode.ProgressLocation.Window, title: 'Translating VI → EN…' },
        () => translate(text, { mask }),
    );
}

async function toClipboard(text) {
    const r = await run(text);
    await vscode.env.clipboard.writeText(r.text);
    const short = r.text.length > 120 ? r.text.slice(0, 117) + '…' : r.text;
    vscode.window.setStatusBarMessage(`$(check) Prompt EN copied: ${short}`, 8000);
}

// Input box -> English in the clipboard, ready to paste into the Claude Code prompt.
async function fromInput() {
    const text = await vscode.window.showInputBox({
        prompt: 'Prompt tiếng Việt → tiếng Anh, kết quả vào clipboard',
        placeHolder: 'Nhập prompt tiếng Việt…',
        ignoreFocusOut: true,
    });
    if (text) await toClipboard(text);
}

async function fromClipboard() {
    const text = await vscode.env.clipboard.readText();
    if (!text.trim()) return vscode.window.showWarningMessage('Clipboard trống.');
    await toClipboard(text);
}

// Editor selection (or the whole document when nothing is selected) replaced by its translation.
async function fromSelection() {
    const ed = vscode.window.activeTextEditor;
    if (!ed) return fromInput();
    const ranges = ed.selections.filter((s) => !s.isEmpty);
    const targets = ranges.length ? ranges
        : [new vscode.Range(ed.document.positionAt(0), ed.document.positionAt(ed.document.getText().length))];
    const results = [];
    for (const r of targets) results.push((await run(ed.document.getText(r))).text);
    await ed.edit((b) => targets.forEach((r, i) => b.replace(r, results[i])));
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const exec = (id) => vscode.commands.executeCommand(id);

// Claude Code prompt box (a webview): VS Code forwards selectAll / copy / paste to the focused webview,
// so: select all -> copy -> translate -> paste over it (Ctrl+Z undoes). The user's clipboard is restored after.
async function inPrompt() {
    const clip = vscode.env.clipboard;
    const old = await clip.readText();
    const sentinel = `⁣prompt-translate-${Date.now()}`;
    await clip.writeText(sentinel);
    await exec('editor.action.selectAll');
    await exec('editor.action.clipboardCopyAction');
    let text = sentinel;
    for (let i = 0; i < 30 && text === sentinel; i++) { // the webview copies asynchronously
        await sleep(50);
        text = await clip.readText();
    }
    if (text === sentinel || !text.trim()) {
        await clip.writeText(old);
        return vscode.window.showWarningMessage(text === sentinel
            ? 'Không đọc được ô prompt: bấm vào ô prompt Claude trước rồi nhấn Ctrl+Alt+T.'
            : 'Ô prompt trống.');
    }
    let r;
    try { r = await run(text); } catch (e) { await clip.writeText(old); throw e; }
    await clip.writeText(r.text);
    await exec('editor.action.clipboardPasteAction');
    setTimeout(async () => { // restore unless the user copied something meanwhile
        if ((await clip.readText()) === r.text) await clip.writeText(old);
    }, 1500);
}

function guard(fn) {
    return async (...a) => {
        try { await fn(...a); } catch (e) { vscode.window.showErrorMessage(`Prompt Translate: ${e.message}`); }
    };
}

// Keep the VI box injected into Claude Code (new Claude Code versions install a fresh, unpatched folder).
// source.json (written by install.js) = the repo folder: patches use its translate.js / inject.js, so a saved edit
// reaches the next opened Claude panel without install.js; missing -> the copies installed with this extension.
function sourceDir() {
    try {
        const d = JSON.parse(fs.readFileSync(path.join(__dirname, 'source.json'), 'utf8')).dir;
        return fs.existsSync(path.join(d, 'inject.js')) && fs.existsSync(path.join(d, 'translate.js')) ? d : undefined;
    } catch (e) { return undefined; }
}

// Re-patch on save of translate.js / inject.js in the repo folder (debounced, no reload prompt):
// a Claude panel opened afterwards (new tab / window) loads it; panels already open keep their code.
function watchSource(context) {
    const src = sourceDir();
    if (!src) return;
    let t = 0;
    try {
        const w = fs.watch(src, (ev, file) => {
            if (file !== 'inject.js' && file !== 'translate.js') return;
            clearTimeout(t);
            t = setTimeout(() => {
                const res = patchAll({ src });
                const err = res.filter((r) => r.error);
                if (err.length) vscode.window.showWarningMessage(`Prompt Translate: ${err.map((r) => `${r.dir}: ${r.error}`).join('; ')}`);
                else if (res.some((r) => r.changed)) vscode.window.setStatusBarMessage('Prompt Translate: đã vá bản mới, mở panel Claude mới để dùng', 5000);
            }, 300);
        });
        context.subscriptions.push({ dispose: () => { clearTimeout(t); w.close(); } });
    } catch (e) { /* folder gone: patches keep the installed copies */ }
}

async function syncClaudePatch(undo) {
    const res = patchAll({ undo, src: sourceDir() });
    const err = res.filter((r) => r.error);
    if (err.length) vscode.window.showWarningMessage(`Prompt Translate: ${err.map((r) => `${r.dir}: ${r.error}`).join('; ')}`);
    if (!res.some((r) => r.changed)) {
        if (undo) vscode.window.showInformationMessage('Claude Code không có bản vá Prompt Translate.');
        return;
    }
    const pick = await vscode.window.showInformationMessage(
        undo ? 'Đã gỡ ô dịch khỏi Claude Code.' : 'Đã gắn ô dịch VI → EN vào Claude Code.', 'Reload Window');
    if (pick) await exec('workbench.action.reloadWindow');
}

// Suggest server (suggest_server.py): one per window, port = suggestPort(workspace path); the patched Claude Code
// computes the same port + token into its panel's index.js URL (claude-patch.js ptq), whatever the activation order.
// The token goes to the server in env PC_PROMPT_TOKEN (not argv: visible to other processes).
// The same workspace in 2 windows shares one server; a minute check restarts it when its owner window closed.
// stdin stays open: the server exits when this extension host is gone.
// Fastest start: /ping of the own port first (~25 ms): a server proving the token is kept, else one spawns at once;
// the stale-process scan (PowerShell CIM, ~1 s) runs afterwards, off the critical path.
// Restart without the minute wait: the server exits on its own when suggest_server.py is edited (it polls every 1 s),
// so an edit (fs.watch) or a clean exit of the child is followed by a check + spawn within ~2.5 s.
const { suggestPort, suggestToken } = require('./claude-patch');
// ~/.pc_prompt-servers.json (written by suggest_server.py) lists the last server of each workspace.
// Kept: a listed pid still running with that --root, and every process of this workspace on this port (the one bound
// there proved the token; a second one exits by itself). Every other suggest_server.py process is killed
// (orphans of the SessionStart hook / pc_abbench copies, old code).
const SERVERS_FILE = path.join(require('os').homedir(), '.pc_prompt-servers.json');
const serversKey = (r) => (process.platform === 'win32' ? path.resolve(r).toLowerCase() : path.resolve(r));
function killStale(root, port) {
    let reg = {};
    try { reg = JSON.parse(fs.readFileSync(SERVERS_FILE, 'utf8')) || {}; } catch (e) { /* none yet */ }
    const win = process.platform === 'win32';
    const [bin, args] = win
        ? ['powershell.exe', ['-NoProfile', '-NonInteractive', '-Command',
            "Get-CimInstance Win32_Process -Filter \"CommandLine like '%suggest_server.py%'\" | ForEach-Object { \"$($_.ProcessId) $($_.CommandLine)\" }"]]
        : ['ps', ['-eo', 'pid=,args=']];
    require('child_process').execFile(bin, args, { windowsHide: true, timeout: 15000, maxBuffer: 8 << 20 }, (err, out) => {
        let n = 0;
        const mine = serversKey(root);
        for (const line of String(out || '').split(/\r?\n/)) {
            const m = /^\s*(\d+)\s+(.*suggest_server\.py.*)$/.exec(line);
            const r = m && /\s--root\s+(?:"([^"]+)"|(\S+))/.exec(m[2]);
            if (!r) continue; // also the lookup command itself
            const key = serversKey(r[1] || r[2]);
            if (reg[key] && +reg[key].pid === +m[1]) continue;
            const p = /\s--port\s+(\d+)/.exec(m[2]);
            if (key === mine && p && +p[1] === port) continue;
            try { process.kill(+m[1]); n++; } catch (e) { /* gone / not ours */ }
        }
        if (n) vscode.window.setStatusBarMessage(`Prompt Translate: đã tắt ${n} suggest server cũ`, 5000);
    });
}
function startSuggest(context) {
    const cfg = vscode.workspace.getConfiguration('promptTranslate');
    const folder = (vscode.workspace.workspaceFolders || [])[0];
    if (!cfg.get('suggest', true) || !folder || folder.uri.scheme !== 'file') return;
    const root = folder.uri.fsPath, port = suggestPort(root);
    const script = path.join(sourceDir() || __dirname, 'suggest_server.py');
    if (!fs.existsSync(script)) return;
    const python = cfg.get('python') || (process.platform === 'win32' ? 'python' : 'python3');
    const token = suggestToken(root), crypto = require('crypto');
    let child = null, stopped = false, warned = false, recheck = 0;
    const spawn = () => {
        if (child || stopped) return;
        const c = child = require('child_process').spawn(python, [script, '--root', root, '--port', String(port)],
            { stdio: ['pipe', 'ignore', 'pipe'], windowsHide: true, env: Object.assign({}, process.env, { PC_PROMPT_TOKEN: token }) });
        let err = '';
        c.stderr.on('data', (d) => { err += d; });
        c.on('error', (e) => { err = e.message; });
        c.on('close', (code) => {
            if (child === c) child = null;
            if (stopped) return;
            if (!code) return check(500); // source edited / port held by this workspace's server elsewhere
            if (!warned) {
                warned = true;
                vscode.window.setStatusBarMessage(`Prompt Translate: suggest server không chạy (${python}): ${err.trim().split('\n').pop() || code}`, 10000);
            }
        });
    };
    // cb(true) only when the server on the port proves this workspace's token (HMAC of a fresh nonce), like the panel.
    const ping = (cb) => {
        const n = crypto.randomBytes(16).toString('hex');
        require('http').get({ host: '127.0.0.1', port, path: '/ping?n=' + n, timeout: 1500 }, (r) => {
            let b = '';
            r.setEncoding('utf8').on('data', (d) => { b += d; }).on('end', () => {
                let d = {};
                try { d = JSON.parse(b); } catch (e) { /* not ours */ }
                cb(r.statusCode === 200 && d.proof === crypto.createHmac('sha256', token).update(n).digest('hex'));
            });
        }).on('error', () => cb(false)).on('timeout', function () { this.destroy(); });
    };
    const check = (ms) => { // debounced: ping, spawn when nothing answers
        clearTimeout(recheck);
        recheck = setTimeout(() => { if (!child && !stopped) ping((ok) => { if (!ok) spawn(); }); }, ms);
    };
    ping((ok) => { if (!ok) spawn(); killStale(root, port); });
    let w = null;
    try { w = fs.watch(script, () => check(2500)); } catch (e) { /* minute check only */ }
    const t = setInterval(() => check(0), 60000);
    context.subscriptions.push({ dispose() { stopped = true; clearInterval(t); clearTimeout(recheck); if (w) w.close(); if (child) child.kill(); } });
}

function activate(context) {
    startSuggest(context);
    const reg = (id, fn) => context.subscriptions.push(vscode.commands.registerCommand(id, guard(fn)));
    reg('promptTranslate.patchClaude', () => syncClaudePatch(false));
    reg('promptTranslate.unpatchClaude', () => {
        vscode.workspace.getConfiguration('promptTranslate').update('patchClaude', false, vscode.ConfigurationTarget.Global);
        return syncClaudePatch(true);
    });
    if (vscode.workspace.getConfiguration('promptTranslate').get('patchClaude', true)) {
        guard(() => syncClaudePatch(false))();
        watchSource(context);
    }
    reg('promptTranslate.input', fromInput);
    reg('promptTranslate.clipboard', fromClipboard);
    reg('promptTranslate.selection', fromSelection);
    reg('promptTranslate.inPrompt', inPrompt);
}

module.exports = { activate, deactivate() {} };
