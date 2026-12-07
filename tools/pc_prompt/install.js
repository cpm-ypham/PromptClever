'use strict';
// Install / update the extension (copy, no vsce) into the extensions folder of every editor (VS Code, Antigravity,
// Cursor …) that has Claude Code installed; none -> ~/.vscode/extensions. Then: Developer: Reload Window.
// node install.js --accept-risks | --uninstall
if (!process.argv.includes('--accept-risks') && !process.argv.includes('--uninstall')) {
    console.error([
        "pc_prompt is experimental. It patches Claude Code's extension files (panel script + webview CSP:",
        "  may break on a Claude Code update, may conflict with Anthropic's terms, opens Google + 127.0.0.1 to the webview)",
        'and sends the text you translate to unofficial Google Translate endpoints (it leaves your machine).',
        'Read tools/pc_prompt/README.md, then run: node install.js --accept-risks   (undo: node install.js --uninstall)'].join('\n'));
    process.exit(1);
}
const fs = require('fs');
const os = require('os');
const path = require('path');

const pkg = require('./package.json');
const { editorRoots, claudeDirs } = require('./claude-patch');
const prefix = `${pkg.publisher}.${pkg.name}-`;
const FILES = ['package.json', 'extension.js', 'translate.js', 'inject.js', 'claude-patch.js', 'suggest_server.py', 'README.md'];
let roots = editorRoots().filter((r) => claudeDirs([r]).length);
if (!roots.length) roots = [path.join(os.homedir(), '.vscode', 'extensions')];

for (const root of editorRoots()) {
    for (const d of fs.readdirSync(root)) {
        // + the id before the publisher became `promptclever` (2026-12-05), so an update never leaves two copies running
        if (d.startsWith(prefix) || d.startsWith(`ftrackv2.${pkg.name}-`)) { fs.rmSync(path.join(root, d), { recursive: true, force: true }); console.log('removed', path.join(root, d)); }
    }
}

// The editor lists installed extensions in extensions.json; an entry of ours whose folder is gone
// (removed above, or the pre-`promptclever` id) makes it warn "Unable to read file …/package.json" on every start.
function pruneRegistry(root) {
    const file = path.join(root, 'extensions.json');
    let list;
    try { list = JSON.parse(fs.readFileSync(file, 'utf8')); } catch (e) { return; }
    if (!Array.isArray(list)) return;
    const ours = (id) => id === `${pkg.publisher}.${pkg.name}` || id === `ftrackv2.${pkg.name}`;
    const kept = list.filter((e) => !(e && e.identifier && ours(String(e.identifier.id).toLowerCase())
        && !fs.existsSync(path.join(root, e.relativeLocation || ''))));
    if (kept.length === list.length) return;
    fs.writeFileSync(file, JSON.stringify(kept));
    console.log('pruned', list.length - kept.length, 'stale entry(ies) from', file);
}
if (process.argv.includes('--uninstall')) {
    for (const root of editorRoots()) pruneRegistry(root);
    for (const r of require('./claude-patch').patchAll({ undo: true })) console.log(r.dir, r.error || (r.changed ? 'unpatched' : 'clean'));
    process.exit(0);
}
const dests = roots.map((root) => path.join(root, prefix + pkg.version));
for (const dest of dests) {
    fs.mkdirSync(dest, { recursive: true });
    for (const f of FILES) fs.copyFileSync(path.join(__dirname, f), path.join(dest, f));
    // The repo folder: the extension patches from its translate.js / inject.js and re-patches when they are saved.
    fs.writeFileSync(path.join(dest, 'source.json'), JSON.stringify({ dir: __dirname }) + '\n');
}
// Patch Claude Code now: left to extension.js on start, the panel would load the old block first (2 reloads needed).
for (const r of require(path.join(dests[0], 'claude-patch')).patchAll()) console.log(r.dir, r.error ? 'ERROR ' + r.error : r.changed ? 'patched' : 'up to date');
for (const root of editorRoots()) pruneRegistry(root);
for (const dest of dests) console.log('installed', dest);
console.log('→ each editor: Developer: Reload Window');
