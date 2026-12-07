'use strict';
// Vietnamese -> English prompt translation. No VS Code dependency: used by extension.js and as a CLI.
// Engine: the endpoint the user set (Google translate_a format), see CONFIG_FILE below; none set -> error, nothing sent.
// CLI: node translate.js [--no-mask] "text"  (or text on stdin)

// Spans that must reach the output unchanged (code, paths, identifiers): longest / most specific first.
const PROTECT = [
    /```[\s\S]*?```/g,                                   // fenced code
    /`[^`\n]+`/g,                                        // inline code
    /\{\{[\s\S]*?\}\}|\{%[\s\S]*?%\}/g,                  // Twig
    /\bhttps?:\/\/[^\s)"'<>]+/g,                         // URL
    /(?:[A-Za-z]:)?[\w.$~-]*(?:[\\/][\w.$~-]+)+[\\/]?/g, // path / route: a/b, app\x\y.php, /demo/
    /\$[A-Za-z_]\w*(?:(?:->|::|\.)\w+)*/g,              // $var, $this->x->y
    /\b\w+(?:->|::)\w+(?:(?:->|::)\w+)*(?:\(\))?/g,     // obj->fn, Class::fn
    /\b[A-Za-z_]\w*\(\)/g,                               // fn()
    /\b[A-Za-z]\w*\.[A-Za-z]\w*(?:\.\w+)*\b/g,           // file.ext, a.b.c
    /\b[A-Za-z0-9]*_[A-Za-z0-9_]*\b/g,                   // snake_case
    /\b[a-z]+[A-Z][A-Za-z0-9]*\b|\b[A-Z][a-z0-9]+[A-Z][A-Za-z0-9]*\b/g, // camelCase / PascalCase
    /(?:^|(?<=\s))--?[A-Za-z][\w-]*(?:[ =][A-Za-z0-9_.\/-]+(?![^\s,.;:!?)]))?/g, // --flag [value]: value = ASCII word only
];

const TOKEN = (i) => `ZQX${i}XQZ`;
const TOKEN_RE = /Z\s*Q\s*X\s*(\d+)\s*X\s*Q\s*Z/gi;

function mask(text) {
    const kept = [];
    let out = text;
    for (const re of PROTECT) {
        out = out.replace(re, (m) => {
            if (/^ZQX\d+XQZ$/.test(m) || !m.trim()) return m;
            kept.push(m);
            return TOKEN(kept.length - 1);
        });
    }
    return { text: out, kept };
}

function unmask(text, kept) {
    // Nested tokens (a span masked inside an earlier one) resolve by repeating.
    let out = text;
    for (let i = 0; i < 3 && TOKEN_RE.test(out); i++) {
        TOKEN_RE.lastIndex = 0;
        out = out.replace(TOKEN_RE, (m, n) => (kept[+n] !== undefined ? kept[+n] : m));
    }
    TOKEN_RE.lastIndex = 0;
    return out;
}

// Split long text on paragraph / line boundaries: Google gtx rejects very long q.
function chunks(text, max = 4000) {
    if (text.length <= max) return [text];
    const parts = [];
    let cur = '';
    for (const line of text.split(/(?<=\n)/)) {
        if (cur.length + line.length > max && cur) { parts.push(cur); cur = ''; }
        if (line.length > max) {
            for (let i = 0; i < line.length; i += max) parts.push(line.slice(i, i + max));
        } else cur += line;
    }
    if (cur) parts.push(cur);
    return parts;
}

// The user's endpoint (no default: text sent there leaves the machine): pc_prompt-translate.json in the PromptClever folder
// {"endpoint": "<url>", "timeout": <s>}, written by the panel's "Dịch" popup through suggest_server.py.
// Request: `<endpoint>&sl=..&tl=..` (or `?sl=`), POST `q=<text>`; Google translate_a format:
//   /translate_a/single (gtx): one q -> [[["en","vi",…],…],…]
//   otherwise (e.g. /translate_a/t dict-chrome-ex): one q per line -> ["text", …] (sl=auto: [["text","vi"], …])
const CONFIG_FILE = 'pc_prompt-translate.json';
const TIMEOUT = { def: 3, min: 1, max: 5 }; // s
const SUGGESTED_ENDPOINT = 'https://clients5.google.com/translate_a/t?client=dict-chrome-ex';

// https:// only; http:// only to this machine (127.0.0.1 / localhost): a prompt never crosses the network in plaintext.
// Same check in suggest_server.py ENDPOINT_RE.
const ENDPOINT_RE = /^(https:\/\/[^\s]+|http:\/\/(127\.0\.0\.1|localhost)(:\d+)?([/?#][^\s]*)?)$/i;
function normConfig(c) {
    const endpoint = String((c && c.endpoint) || '').trim();
    let timeout = Number(c && c.timeout);
    if (!Number.isFinite(timeout) || timeout <= 0) timeout = TIMEOUT.def;
    timeout = Math.min(TIMEOUT.max, Math.max(TIMEOUT.min, timeout));
    return { endpoint: ENDPOINT_RE.test(endpoint) && endpoint.length <= 500 ? endpoint : '', timeout };
}

// Node only (extension commands, CLI): the config file of the PromptClever folder = two levels above the source folder
// (source.json of an installed copy names it). The webview passes opts.config (read through suggest_server.py).
function loadConfig() {
    if (typeof require !== 'function' || typeof window !== 'undefined') return normConfig(null);
    const fs = require('fs'), path = require('path');
    let dir = __dirname;
    try { dir = JSON.parse(fs.readFileSync(path.join(__dirname, 'source.json'), 'utf8')).dir || dir; } catch (e) { /* not installed */ }
    try { return normConfig(JSON.parse(fs.readFileSync(path.join(dir, '..', '..', CONFIG_FILE), 'utf8'))); } catch (e) { return normConfig(null); }
}

const perLineOf = (url) => !/\/translate_a\/single\b/.test(url);
function parseBody(d, perLine) {
    if (!perLine) return Array.isArray(d) && Array.isArray(d[0]) ? d[0].map((s) => (s && s[0]) || '').join('') : null;
    return Array.isArray(d) ? d.map((x) => (Array.isArray(x) ? x[0] : x)) : null;
}

// Direct request (Node). post(qs, sl, tl, signal) -> response body text.
function directPost(cfg) {
    return async (qs, sl, tl, signal) => {
        const res = await fetch(`${cfg.endpoint}${cfg.endpoint.includes('?') ? '&' : '?'}sl=${encodeURIComponent(sl)}&tl=${encodeURIComponent(tl)}`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/x-www-form-urlencoded;charset=UTF-8' },
            body: qs.map((q) => 'q=' + encodeURIComponent(q)).join('&'),
            signal,
        });
        const body = await res.text();
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        return body;
    };
}

async function callEndpoint(cfg, post, text, signal, sl, tl) {
    // perLine: blank lines are not sent (re-inserted), each line keeps its own leading / trailing whitespace.
    const perLine = perLineOf(cfg.endpoint);
    const lines = text.split('\n');
    const sent = perLine ? lines.filter((l) => l.trim()) : [text];
    const body = await post(sent.map((q) => q.trim()), sl, tl, signal);
    let out;
    try { out = parseBody(JSON.parse(body), perLine); } catch (e) { out = null; }
    if (!perLine) {
        if (typeof out !== 'string') throw new Error('unexpected response');
        return out;
    }
    if (!Array.isArray(out) || out.length !== sent.length || out.some((x) => typeof x !== 'string')) throw new Error('unexpected response');
    let k = 0;
    return lines.map((l) => (l.trim() ? l.match(/^\s*/)[0] + out[k++] + l.match(/\s*$/)[0] : l)).join('\n');
}

// sl / tl: source / target language (default vi -> en; the reply translation of inject.js uses auto -> vi: a forced sl=en
// rewrites a Vietnamese line into a Vietnamese paraphrase, sl=auto returns it unchanged).
// opts.config {endpoint, timeout} (default: loadConfig()), opts.post (default: direct fetch; the webview: suggest server proxy).
async function remote(text, { config, post, signal, sl = 'vi', tl = 'en' } = {}) {
    const cfg = normConfig(config || loadConfig());
    if (!cfg.endpoint) throw new Error('chưa cấu hình endpoint dịch (bật "Dịch" trong panel)');
    const send = post || directPost(cfg);
    // Keep leading / trailing whitespace of each chunk: Google trims it.
    const out = [];
    for (const c of chunks(text)) {
        const lead = c.match(/^\s*/)[0];
        const trail = c.slice(lead.length).match(/\s*$/)[0];
        const body = c.trim();
        let tr = '';
        if (body) {
            const sig = AbortSignal.any([AbortSignal.timeout(cfg.timeout * 1000), ...(signal ? [signal] : [])]);
            try { tr = await callEndpoint(cfg, send, body, sig, sl, tl); } catch (e) {
                if (signal && signal.aborted) throw new Error('aborted');
                throw new Error(e.name === 'TimeoutError' || /timed? ?out/i.test(e.message) ? `quá ${cfg.timeout}s` : e.message);
            }
        }
        out.push(lead + tr + trail);
    }
    return { text: out.join('') };
}

async function translateRaw(text, opts) {
    const m = opts.mask !== false ? mask(text) : { text, kept: [] };
    const r = await remote(m.text, opts);
    return unmask(r.text, m.kept);
}

// opts.cache (a Map, kept by the caller across calls): translate only the lines not seen before, in one request;
// while typing, only the line being edited goes to Google. Lines whose count Google changed -> whole text instead.
async function translate(text, opts = {}) {
    if (!text || !text.trim()) return { text: '' };
    const cache = opts.cache;
    if (!cache) return { text: await translateRaw(text, opts) };
    const lines = text.split('\n');
    const todo = [...new Set(lines.filter((l) => l.trim() && !cache.has(l)))];
    if (todo.length) {
        const en = (await translateRaw(todo.join('\n'), opts)).split('\n');
        if (en.length === todo.length) todo.forEach((l, i) => cache.set(l, en[i]));
        else {
            const whole = await translateRaw(text, opts);
            if (whole.split('\n').length !== lines.length) return { text: whole };
            whole.split('\n').forEach((e, i) => { if (lines[i].trim()) cache.set(lines[i], e); });
        }
        if (cache.size > 500) cache.delete(cache.keys().next().value); // oldest first
    }
    return { text: lines.map((l) => (l.trim() ? cache.get(l) : l)).join('\n') };
}

module.exports = { translate, mask, unmask, normConfig, loadConfig, TIMEOUT, SUGGESTED_ENDPOINT };

// CLI only under Node (the same file is also bundled into the Claude Code webview by claude-patch.js).
if (typeof require !== 'undefined' && require.main === module) {
    const opts = {};
    const words = [];
    for (const a of process.argv.slice(2)) {
        if (a === '--no-mask') opts.mask = false;
        else if (a === '--help' || a === '-h') {
            console.log('node translate.js [--no-mask] "text" (or stdin)');
            process.exit(0);
        } else words.push(a);
    }
    const run = (text) => translate(text, opts).then((r) => {
        process.stdout.write(r.text + '\n');
    }).catch((e) => { console.error(e.message); process.exit(1); });
    if (words.length) run(words.join(' '));
    else { let s = ''; process.stdin.setEncoding('utf8'); process.stdin.on('data', (d) => { s += d; }); process.stdin.on('end', () => run(s)); }
}
