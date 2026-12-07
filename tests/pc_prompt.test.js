'use strict';
// pc_prompt JS: endpoint validation (translate.js), claude-patch.js on a fake Claude Code extension.js
// (port-only CSP, pts / ptk query, idempotent, undo, removal of an earlier patch). Run: node tests/pc_prompt.test.js
const assert = require('assert');
const fs = require('fs');
const os = require('os');
const path = require('path');

const home = fs.mkdtempSync(path.join(os.tmpdir(), 'pt-home-'));
os.homedir = () => home; // the key file ~/.pc_prompt-key goes to a temp folder
const src = path.join(__dirname, '..', 'tools', 'pc_prompt');
const T = require(path.join(src, 'translate.js'));
const P = require(path.join(src, 'claude-patch.js'));

for (const [ep, ok] of [['https://x.y/t?a=1', true], ['http://x.y/t', false], ['http://127.0.0.1:8080/t', true],
    ['http://localhost', true], ['http://127.0.0.1.evil.com/t', false], ['http://localhost@evil.com/t', false], ['ftp://x', false]]) {
    assert.strictEqual(!!T.normConfig({ endpoint: ep }).endpoint, ok, ep);
}

const root = '/ws/Proj';
const port = P.suggestPort(root), tok = P.suggestToken(root);
assert.ok(port >= 41000 && port < 49000);
assert.match(tok, /^[0-9a-f]{32}$/);
assert.strictEqual(P.suggestToken(root.toLowerCase()), tok, 'same token for the same path, any case');
assert.notStrictEqual(P.suggestToken('/other'), tok);

// fake extension folder ~/.vscode/extensions/anthropic.claude-code-9.9.9
const ext = path.join(home, '.vscode', 'extensions', 'anthropic.claude-code-9.9.9');
fs.mkdirSync(path.join(ext, 'webview'), { recursive: true });
const PTS_OLD = '(function(){try{var f=require("vscode").workspace.workspaceFolders;if(!f||!f[0]||f[0].uri.scheme!=="file")return"";'
    + 'return"&pts="+(41000+require("crypto").createHash("sha1").update(f[0].uri.fsPath.toLowerCase()).digest().readUInt16BE(0)%8000)}catch(e){return""}})()';
const orig = 'h=`<meta content="default-src \'none\'; ${a}"><script id="${i}" nonce="${n}" src="${s}"></script>`;';
const oldPatched = 'h=`<meta content="default-src \'none\'; connect-src http://127.0.0.1:*; ${a}"><script id="${i}" nonce="${n}" src="${s}?v=${Date.now()}${'
    + PTS_OLD + '}"></script>`;';
fs.writeFileSync(path.join(ext, 'extension.js'), oldPatched);
fs.writeFileSync(path.join(ext, 'webview', 'index.js'), 'app();');

let r = P.patchAll();
assert.deepStrictEqual(r.map((x) => x.error), ['']);
const e1 = fs.readFileSync(path.join(ext, 'extension.js'), 'utf8');
assert.ok(!e1.includes('127.0.0.1:*'), 'wildcard port removed');
assert.ok(!e1.includes(PTS_OLD), 'earlier query removed');
// the patched template literal, evaluated with a fake vscode workspace -> CSP of one port + pts / ptk query
const Module = require('module');
const load = Module._load;
Module._load = (req, ...a) => (req === 'vscode' ? { workspace: { workspaceFolders: [{ uri: { scheme: 'file', fsPath: root } }] } } : load(req, ...a));
const html = new Function('require', 'a', 'i', 'n', 's', 'let h;' + e1 + 'return h;')(require, 'A', 'I', 'N', 'S');
Module._load = load;
assert.ok(html.includes(`connect-src http://127.0.0.1:${port}; A`), html.slice(0, 200));
assert.ok(new RegExp(`src="S\\?v=\\d+&pts=${port}&ptk=${tok}"`).test(html), html);

assert.ok(P.patchAll().every((x) => !x.changed), 'idempotent');
P.patchAll({ undo: true });
assert.strictEqual(fs.readFileSync(path.join(ext, 'extension.js'), 'utf8'), orig, 'undo restores the original');
assert.strictEqual(fs.readFileSync(path.join(ext, 'webview', 'index.js'), 'utf8'), 'app();');

fs.rmSync(home, { recursive: true, force: true });
console.log('pc_prompt js: ok');
