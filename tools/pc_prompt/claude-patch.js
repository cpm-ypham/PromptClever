'use strict';
// Patch the installed Claude Code VS Code extension(s) so its prompt panel gets the VI -> EN box of inject.js:
//   webview/index.js  + block (translate.js + inject.js) between markers
//   extension.js      CSP of the webview + connect-src for 127.0.0.1:<port> (suggest server, also the proxy of the translation endpoint)
// Idempotent; a Claude Code update installs a new folder -> extension.js re-patches it on start.
// CLI: node claude-patch.js [--undo] [--check]
const fs = require('fs');
const os = require('os');
const path = require('path');

const MARK_S = '/*prompt-translate:start*/';
const MARK_E = '/*prompt-translate:end*/';
const CSP_ANCHOR = 'content="default-src \'none\'; ${';
// Embedded into Claude Code's extension.js (by toString, between the /*pt:s*/ /*pt:e*/ markers that PT_RM removes):
// no comments, backticks or `$` inside. Same values in this extension (ptq(k, root)) and in Claude Code's panel HTML:
//   'port'  -> suggest server port = 41000 + sha1(workspace path) % 8000
//   'csp'   -> "connect-src http://127.0.0.1:<port>; " (that one port only, not every local service)
//   'token' -> HMAC-SHA256(~/.pc_prompt-key, workspace path) (32 hex): the suggest server answers only requests carrying it
//              (X-PT-Token) and proves it knows it on /ping?n=<nonce>; the key file is created once (random, mode 600)
//   'q'     -> "&pts=<port>&ptk=<token>" for the index.js URL
// Computed inside Claude Code when it builds the panel HTML: a panel restored before this extension activated gets them too.
function ptq(k, root) {
    try {
        if (root === undefined) {
            var f = require('vscode').workspace.workspaceFolders;
            if (!f || !f[0] || f[0].uri.scheme !== 'file') return '';
            root = f[0].uri.fsPath;
        }
        var c = require('crypto'), fs = require('fs'), r = String(root).toLowerCase();
        var port = 41000 + c.createHash('sha1').update(r).digest().readUInt16BE(0) % 8000;
        if (k === 'port') return port;
        if (k === 'csp') return 'connect-src http://127.0.0.1:' + port + '; ';
        var file = require('path').join(require('os').homedir(), '.pc_prompt-key');
        try { fs.writeFileSync(file, c.randomBytes(32).toString('hex'), { flag: 'wx', mode: 384 }); } catch (e) { }
        var tok = c.createHmac('sha256', fs.readFileSync(file, 'utf8').trim()).update(r).digest('hex').slice(0, 32);
        return k === 'token' ? tok : '&pts=' + port + '&ptk=' + tok;
    } catch (e) { return ''; }
}
const ptExpr = (k) => '/*pt:s*/(' + ptq.toString() + ')("' + k + '")/*pt:e*/';
const suggestPort = (root) => ptq('port', root);
const suggestToken = (root) => ptq('token', root);
const CSP_ADD = '${' + ptExpr('csp') + '}';
const CSP_OLD = [ // earlier patches: removed
    'connect-src http://127.0.0.1:*; ',
    'connect-src https://clients5.google.com https://translate.googleapis.com http://127.0.0.1:*; ',
    'connect-src https://clients5.google.com https://translate.googleapis.com; ',
];
// Cache-bust: the panel's <script src> of webview/index.js gets ?v=<panel load time>, so a newly opened panel
// never runs a cached copy of an older patch. No match (Claude Code changed its HTML) -> skipped, not an error.
// ptExpr('q') adds the port + token of its window's suggest server for inject.js.
const SRC_BUST = '?v=${Date.now()}${' + ptExpr('q') + '}';
const SRC_RE = /(<script id="\$\{\w+\}" nonce="\$\{\w+\}" src="\$\{\w+\})"/;
// Claude Code >= 2.1.3xx: index.js is fetched by <link rel="modulepreload"> + a script added on load, both from one
// webview URI built in getHtmlForWebview -> the query goes on that URI (`c=e.asWebviewUri(l)`), so both get it.
const URI_BUST = '.with({query:"v="+Date.now()+' + ptExpr('q') + '})';
// Removal of the marked parts of any earlier ptq version (SRC / URI forms first: the CSP form matches inside them).
const PT_RM = [[/\?v=\$\{Date\.now\(\)\}\$\{\/\*pt:s\*\/[\s\S]*?\/\*pt:e\*\/\}"/g, '"'],
    [/\.with\(\{query:"v="\+Date\.now\(\)\+\/\*pt:s\*\/[\s\S]*?\/\*pt:e\*\/\}\)/g, ''],
    [/\$\{\/\*pt:s\*\/[\s\S]*?\/\*pt:e\*\/\}/g, '']];
const PTS_OLD = '(function(){try{var f=require("vscode").workspace.workspaceFolders;if(!f||!f[0]||f[0].uri.scheme!=="file")return"";'
    + 'return"&pts="+(41000+require("crypto").createHash("sha1").update(f[0].uri.fsPath.toLowerCase()).digest().readUInt16BE(0)%8000)}catch(e){return""}})()';
const BUST_OLD = ['?v=${Date.now()}${' + PTS_OLD + '}"', '.with({query:"v="+Date.now()+' + PTS_OLD + '})',
    '?v=${Date.now()}"', '.with({query:"v="+Date.now()})', // earlier patches: removed
    '?v=${Date.now()}${globalThis.__ptSuggest||""}"', '.with({query:"v="+Date.now()+(globalThis.__ptSuggest||"")})'];
const URI_RE = /(\b([\w$]+)=[\w$]+\.Uri\.joinPath\(this\.extensionUri,"webview","index\.js"\),[\w$]+=[\w$]+\.asWebviewUri\(\2\))/;

// Extension folders of VS Code and its forks (Antigravity, Cursor, Windsurf …): every one that exists is patched.
const EDITORS = ['.vscode', '.vscode-insiders', '.antigravity-ide', '.antigravity', '.cursor', '.windsurf'];
function editorRoots() {
    return EDITORS.map((e) => path.join(os.homedir(), e, 'extensions')).filter((r) => fs.existsSync(r));
}

function claudeDirs(roots = editorRoots()) {
    return [].concat(...roots.map((root) => {
        try {
            return fs.readdirSync(root).filter((d) => d.startsWith('anthropic.claude-code-')).map((d) => path.join(root, d))
                .filter((d) => fs.existsSync(path.join(d, 'webview', 'index.js')) && fs.existsSync(path.join(d, 'extension.js')));
        } catch (e) { return []; }
    }));
}

// src = folder of translate.js + inject.js (default: this one; the extension passes the repo folder of source.json).
function block(src = __dirname) {
    const t = fs.readFileSync(path.join(src, 'translate.js'), 'utf8');
    // __PT_BUILD__ = inject.js mtime (stable: re-running the patch on an unchanged file changes nothing).
    const uiFile = path.join(src, 'inject.js');
    const ui = fs.readFileSync(uiFile, 'utf8').split('__PT_BUILD__').join(fs.statSync(uiFile).mtime.toTimeString().slice(0, 8));
    return `\n${MARK_S}\n;(function(){var module={exports:{}};var exports=module.exports;\n${t}\nvar T=module.exports;\n${ui}\n})();\n${MARK_E}\n`;
}

function strip(s) {
    const i = s.indexOf(MARK_S);
    if (i < 0) return s;
    const j = s.indexOf(MARK_E, i);
    return s.slice(0, i).replace(/\n$/, '') + (j < 0 ? '' : s.slice(j + MARK_E.length).replace(/^\n/, ''));
}

function write(file, before, after) {
    if (before === after) return false;
    const bak = file + '.pt-orig';
    if (!fs.existsSync(bak)) fs.writeFileSync(bak, before); // first touch: keep Anthropic's original
    // Atomic: another editor window patching at the same time never reads a half-written (empty) file.
    const tmp = `${file}.pt-tmp-${process.pid}`;
    fs.writeFileSync(tmp, after);
    fs.renameSync(tmp, file);
    return true;
}

// Unpatched content of file; empty / patch-only content (lost original) -> the .pt-orig backup.
function base(file, s) {
    const b = strip(s);
    const bak = file + '.pt-orig';
    return b.trim() || !fs.existsSync(bak) ? b : fs.readFileSync(bak, 'utf8');
}

// -> [{ dir, changed, error }]
function patchAll({ undo = false, check = false, src } = {}) {
    const blk = undo ? '' : block(src);
    return claudeDirs().map((dir) => {
        const r = { dir: path.join(path.basename(path.dirname(path.dirname(dir))), path.basename(dir)), changed: false, error: '' };
        try {
            const web = path.join(dir, 'webview', 'index.js');
            const ext = path.join(dir, 'extension.js');
            const w0 = fs.readFileSync(web, 'utf8');
            const e0 = fs.readFileSync(ext, 'utf8');
            const w1 = base(web, w0) + blk;
            let e1 = e0;
            for (const [re, to] of PT_RM) e1 = e1.replace(re, to);
            for (const add of CSP_OLD) e1 = e1.split(CSP_ANCHOR.replace('${', add + '${')).join(CSP_ANCHOR);
            for (const b of BUST_OLD) e1 = e1.split(b).join(b.endsWith('"') ? '"' : '');
            if (!undo) {
                const n = e1.split(CSP_ANCHOR).length - 1;
                if (n !== 1) throw new Error(`CSP anchor found ${n}× in extension.js (expected 1): Claude Code changed, patch not applied`);
                e1 = e1.replace(CSP_ANCHOR, () => CSP_ANCHOR.replace('${', () => CSP_ADD + '${'));
            }
            if (!undo) {
                const busted = SRC_RE.test(e1) || URI_RE.test(e1);
                e1 = e1.replace(SRC_RE, (m, a) => a + SRC_BUST + '"').replace(URI_RE, (m) => m + URI_BUST);
                if (!busted) r.warn = 'no cache-bust anchor: a reload may run a cached index.js';
            }
            r.changed = w1 !== w0 || e1 !== e0;
            if (check || !r.changed) return r;
            write(ext, e0, e1);
            write(web, w0, w1);
            if (undo) for (const f of [ext, web]) fs.rmSync(f + '.pt-orig', { force: true });
        } catch (e) { r.error = e.message; }
        return r;
    });
}

module.exports = { patchAll, claudeDirs, editorRoots, suggestPort, suggestToken, ptq, strip };

if (require.main === module) {
    const undo = process.argv.includes('--undo');
    const check = process.argv.includes('--check');
    const res = patchAll({ undo, check });
    if (!res.length) console.log(`Claude Code extension not found in ~/{${EDITORS.join(',')}}/extensions`);
    for (const r of res) {
        console.log(`${r.dir}: ${r.error ? 'ERROR ' + r.error : r.changed ? (check ? 'needs ' : '') + (undo ? 'unpatched' : 'patched') : 'up to date'}${r.warn ? ' (WARN ' + r.warn + ')' : ''}`);
    }
    if (res.some((r) => r.changed && !check)) console.log('→ VS Code: Developer: Reload Window');
    process.exit(res.some((r) => r.error) ? 1 : 0);
}
