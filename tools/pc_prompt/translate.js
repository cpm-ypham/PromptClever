'use strict';
// Vietnamese -> English prompt translation. No VS Code dependency: used by extension.js and as a CLI.
// Engine: Google Translate (free endpoint, no key, no AI tokens).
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

// Free Google endpoints; Google rate-limits each one per IP (HTTP 429 / "Sorry" page), so on failure try the next.
// The one that answered last is tried first next time.
const ENDPOINTS = [
    {   // Chrome dictionary extension: one q per line -> ["text", …] (sl=auto: [["text","vi"], …]); each line detected on its own
        url: 'https://clients5.google.com/translate_a/t?client=dict-chrome-ex',
        perLine: true,
        parse: (d) => (Array.isArray(d) ? d.map((x) => (Array.isArray(x) ? x[0] : x)) : null),
    },
    {   // gtx: [[["en","vi",…],…],…]
        url: 'https://translate.googleapis.com/translate_a/single?client=gtx&dt=t',
        parse: (d) => (Array.isArray(d) && Array.isArray(d[0]) ? d[0].map((s) => (s && s[0]) || '').join('') : null),
    },
];
let preferred = 0;

async function callEndpoint(ep, text, signal, sl, tl) {
    // perLine: blank lines are not sent (re-inserted), each line keeps its own leading / trailing whitespace.
    const lines = text.split('\n');
    const sent = ep.perLine ? lines.filter((l) => l.trim()) : [text];
    const res = await fetch(`${ep.url}&sl=${sl}&tl=${tl}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/x-www-form-urlencoded;charset=UTF-8' },
        body: sent.map((q) => 'q=' + encodeURIComponent(q.trim())).join('&'),
        signal,
    });
    const body = await res.text();
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    let out;
    try { out = ep.parse(JSON.parse(body)); } catch (e) { out = null; }
    if (!ep.perLine) {
        if (typeof out !== 'string') throw new Error('unexpected response');
        return out;
    }
    if (!Array.isArray(out) || out.length !== sent.length || out.some((x) => typeof x !== 'string')) throw new Error('unexpected response');
    let k = 0;
    return lines.map((l) => (l.trim() ? l.match(/^\s*/)[0] + out[k++] + l.match(/\s*$/)[0] : l)).join('\n');
}

// One endpoint at a time; one that fails (429 "Sorry" page) starts the next at once.
// No parallel hedging: measured 2026-12-03 it was not faster (median 969 vs 899 ms, both endpoints are slow
// together) and doubled the requests, i.e. the 429 risk.
function googleOne(text, timeoutMs, signal, sl, tl) {
    return new Promise((resolve, reject) => {
        const ctrls = [];
        const errors = [];
        let next = 0, done = false;
        const finish = (fn, v) => {
            if (done) return;
            done = true;
            ctrls.forEach((c) => c.abort());
            fn(v);
        };
        const start = () => {
            if (done || next >= ENDPOINTS.length) return;
            const i = (preferred + next++) % ENDPOINTS.length;
            const ep = ENDPOINTS[i];
            const c = new AbortController();
            ctrls.push(c);
            const sig = AbortSignal.any([c.signal, AbortSignal.timeout(timeoutMs), ...(signal ? [signal] : [])]);
            callEndpoint(ep, text, sig, sl, tl).then((out) => { preferred = i; finish(resolve, out); }, (e) => {
                if (done) return;
                if (signal && signal.aborted) return finish(reject, new Error('aborted'));
                errors.push(`${new URL(ep.url).hostname}: ${e.message}`);
                if (errors.length >= ENDPOINTS.length) finish(reject, new Error(`Google Translate failed (${errors.join('; ')})`));
                else start();
            });
        };
        start();
    });
}

// sl / tl: source / target language (default vi -> en; the reply translation of inject.js uses auto -> vi: a forced sl=en
// rewrites a Vietnamese line into a Vietnamese paraphrase, sl=auto returns it unchanged).
async function google(text, { timeoutMs = 15000, signal, sl = 'vi', tl = 'en' } = {}) {
    // Keep leading / trailing whitespace of each chunk: Google trims it.
    const out = [];
    for (const c of chunks(text)) {
        const lead = c.match(/^\s*/)[0];
        const trail = c.slice(lead.length).match(/\s*$/)[0];
        const body = c.trim();
        out.push(lead + (body ? await googleOne(body, timeoutMs, signal, sl, tl) : '') + trail);
    }
    return { text: out.join('') };
}

async function translateRaw(text, opts) {
    const m = opts.mask !== false ? mask(text) : { text, kept: [] };
    const r = await google(m.text, opts);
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

module.exports = { translate, mask, unmask };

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
