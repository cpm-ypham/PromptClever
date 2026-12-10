// Runs INSIDE the Claude Code webview: claude-patch.js appends it (with translate.js as `T`) to its webview/index.js.
// Adds a Vietnamese input above the Claude prompt; typing pauses -> Google translation is written into the prompt.
// Enter = SEND (the prompt's form submit) + empty the VI box and the context box once the send is confirmed (kept when it fails), focus stays in the VI box — only once the translation of the box's
// current text has arrived (✓); before that Enter only starts the translation and sends nothing;
// Shift+Enter = new line; Esc = clear the VI box.
// "Dịch" on/off switch above the box ("on" of pc_prompt-translate.json via suggest_server.py, default Off): Off = the box text goes to the prompt as typed, through
// filter() (identity for now: the hook point of a later prompt filter), and Enter sends it with no translation wait; no reply translation.
// Switching it On opens a popup: endpoint (empty, the Google dict URL only as placeholder: text sent there leaves the machine) +
// timeout (default 3 s, max 5 s), saved by suggest_server.py to pc_prompt-translate.json; requests go through that server.
// Replies: below each text block of an assistant message, a Vietnamese translation block (see "Replies" below).
(function () {
    if (window.__promptTranslate) return;
    window.__promptTranslate = true;

    const DELAY = 300; // ms after the last keystroke (Google itself takes 0.4-1.3 s)
    const cache = new Map(); // line -> English: only edited lines go to Google
    let inflight = null; // AbortController of the running request: a new keystroke cancels it
    const PROMPT = '[class*="messageInput_"][contenteditable]:not([contenteditable="false"])';
    const CONTAINER = '[class*="messageInputContainer_"]';

    const style = document.createElement('style');
    style.textContent = `
[class^="inputContainer_"],[class*=" inputContainer_"]{max-width:1500px!important;} /* Claude's input frame: 680px +50% */
.pt-box{margin:8px 8px 0;position:relative;z-index:1;} /* above Claude's absolute inputContainerBackground_ layer */
.pt-box .pt-field{position:relative;}
.pt-box .pt-drag{height:10px;margin:-4px 0 2px;cursor:move;display:flex;align-items:center;justify-content:center;touch-action:none;}
.pt-box .pt-rsz{position:absolute;top:0;bottom:0;width:7px;cursor:ew-resize;touch-action:none;z-index:2;border-radius:3px;}
.pt-box .pt-rsz.l{left:-8px;} .pt-box .pt-rsz.r{right:-8px;}
.pt-box .pt-rsz:hover{background:var(--vscode-focusBorder);opacity:.5;}
.pt-usage{display:grid;grid-template-columns:1fr 1fr;column-gap:10%;margin:10px 8px 8px;padding:0 8px;user-select:none;position:relative;z-index:1;} /* last child of Claude's input frame: below its toolbar row */
.pt-usage:empty{display:none;}
.pt-u{min-width:0;}
.pt-u-t{display:flex;gap:8px;font-size:13px;white-space:nowrap;}
.pt-u-t span:first-child{overflow:hidden;text-overflow:ellipsis;}
.pt-u-t span:last-child{margin-left:auto;}
.pt-u-bar{height:6px;margin:6px 0 5px;border-radius:3px;background:rgba(127,127,127,.25);overflow:hidden;}
.pt-u-bar > i{display:block;height:100%;border-radius:3px;background:rgba(200,200,200,.75);}
.pt-u-r{font-size:11.5px;opacity:.55;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;}
.pt-u.warn .pt-u-bar > i{background:#f0ad4e;}
.pt-u.crit .pt-u-bar > i{background:var(--vscode-errorForeground,#d9534f);}
.pt-box .pt-drag::before{content:"";width:36px;height:3px;border-radius:2px;background:rgba(127,127,127,.5);}
.pt-box .pt-drag:hover::before{background:var(--vscode-focusBorder);}
.pt-box .pt-opt{display:flex;gap:10px;align-items:center;margin:0 0 3px;font-size:11px;opacity:.8;user-select:none;}
.pt-box .pt-opt .pt-sw{display:inline-flex;gap:5px;align-items:center;cursor:pointer;margin-left:auto;}
.pt-box .pt-opt .pt-sw + .pt-sw{margin-left:4px;}
.pt-box .pt-opt .pt-cfg{margin-left:auto;padding:0 2px;font-size:13px;line-height:1;cursor:pointer;opacity:.8;}
.pt-box .pt-opt .pt-cfg:hover{opacity:1;}
.pt-box .pt-opt .pt-cfg + .pt-sw{margin-left:4px;}
.pt-modal textarea.pt-json{box-sizing:border-box;width:100%;height:min(60vh,420px);padding:6px;resize:vertical;border-radius:4px;outline:none;
  font:12px/1.4 var(--vscode-editor-font-family,monospace);white-space:pre;tab-size:2;
  color:var(--vscode-input-foreground);background:var(--vscode-input-background);border:1px solid var(--vscode-input-border,rgba(127,127,127,.4));}
.pt-modal textarea.pt-json:focus{border-color:var(--vscode-focusBorder);}
.pt-box .pt-label{display:block;font-size:11px;font-weight:600;opacity:.8;user-select:none;}
.pt-box .pt-label.pt-next{margin:8px 0 3px;}
.pt-box .pt-label.pt-final{margin:8px 0 3px;}
/* "Suggest context" input removed (suggestion kept in ctxText):
.pt-box textarea.pt-ctx{display:block;min-height:calc(2.8em + 14px);max-height:100px;padding-right:8px;
  border:1px solid var(--vscode-widget-border,rgba(127,127,127,.4))!important;border-radius:6px;background:var(--vscode-input-background);}
.pt-box textarea.pt-ctx:focus{border-color:var(--vscode-focusBorder)!important;} */
.pt-box .pt-switch{appearance:none;-webkit-appearance:none;position:relative;width:28px;height:16px;margin:0;flex:none;
  border-radius:8px;background:rgba(127,127,127,.45);cursor:pointer;transition:background .15s;outline:none;}
.pt-box .pt-switch::after{content:"";position:absolute;top:2px;left:2px;width:12px;height:12px;border-radius:50%;
  background:#fff;box-shadow:0 1px 2px rgba(0,0,0,.3);transition:transform .15s;}
.pt-box .pt-switch:checked{background:#5cb85c;}
.pt-box .pt-switch:checked::after{transform:translateX(12px);}
.pt-box .pt-switch:focus-visible{box-shadow:0 0 0 1px var(--vscode-focusBorder);}
.pt-box textarea{box-sizing:border-box;width:100%;min-height:30px;max-height:150px;resize:none;overflow-y:auto;
  field-sizing:content;padding:6px 34px 6px 8px;border-radius:6px;font:inherit;line-height:1.4;
  color:var(--vscode-input-foreground);background:var(--vscode-input-background);
  border:1px solid var(--vscode-input-border,var(--vscode-widget-border,transparent));outline:none;}
.pt-box textarea:focus{border-color:var(--vscode-focusBorder);}
.pt-box .pt-status{position:absolute;right:8px;top:6px;font-size:11px;opacity:.75;pointer-events:none;
  max-width:60%;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;}
.pt-box .pt-status.err{color:var(--vscode-errorForeground);opacity:1;}
.pt-vi{margin:6px 0 10px;padding:4px 10px 6px;border-left:3px solid var(--vscode-textLink-foreground);
  background:var(--vscode-textBlockQuote-background,rgba(127,127,127,.08));border-radius:4px;}
.pt-vi-label{font-size:11px;opacity:.6;user-select:none;}
.pt-vi.pt-old > .pt-vi-label{cursor:pointer;}
.pt-vi.pt-old > .pt-vi-label:hover{opacity:1;}
.pt-vi.pt-old:not(.pt-open){padding-bottom:4px;}
.pt-vi.pt-old:not(.pt-open) > :not(.pt-vi-label){display:none;}
.pt-vi-err{font-size:11px;color:var(--vscode-errorForeground);}
.pt-modal{position:fixed;inset:0;z-index:10000;display:flex;align-items:center;justify-content:center;background:rgba(0,0,0,.45);}
.pt-modal .pt-dlg{box-sizing:border-box;width:min(460px,calc(100% - 24px));padding:14px 16px;border-radius:8px;font-size:12px;
  color:var(--vscode-foreground);background:var(--vscode-editorWidget-background,var(--vscode-editor-background));
  border:1px solid var(--vscode-widget-border,rgba(127,127,127,.4));box-shadow:0 4px 18px rgba(0,0,0,.35);}
.pt-modal h3{margin:0 0 8px;font-size:13px;}
.pt-modal label{display:block;margin:8px 0 3px;font-weight:600;}
.pt-modal input{box-sizing:border-box;width:100%;padding:4px 6px;font:inherit;border-radius:4px;outline:none;
  color:var(--vscode-input-foreground);background:var(--vscode-input-background);border:1px solid var(--vscode-input-border,rgba(127,127,127,.4));}
.pt-modal input:focus{border-color:var(--vscode-focusBorder);}
.pt-modal .pt-note{margin:6px 0 0;opacity:.75;white-space:pre-line;word-break:break-all;}
.pt-modal .pt-err{min-height:1.2em;margin:6px 0 0;color:var(--vscode-errorForeground);}
.pt-modal .pt-btns{display:flex;gap:8px;justify-content:flex-end;margin-top:10px;}
.pt-modal button{padding:4px 12px;font:inherit;border:0;border-radius:3px;cursor:pointer;
  color:var(--vscode-button-secondaryForeground);background:var(--vscode-button-secondaryBackground,rgba(127,127,127,.25));}
.pt-modal button.pt-ok{color:var(--vscode-button-foreground);background:var(--vscode-button-background);}
.pt-modal button:disabled{opacity:.5;cursor:default;}`;
    document.head.appendChild(style);

    const box = document.createElement('div');
    box.className = 'pt-box';
    const ta = document.createElement('textarea');
    ta.rows = 1;
    const PLACEHOLDER = {
        on: 'VI → EN: gõ tiếng Việt, dừng tay là bản dịch vào ô prompt (Enter khi có ✓: gửi · Shift+Enter: xuống dòng · Esc: xoá)',
        off: 'Gõ prompt, nội dung vào ô prompt nguyên văn (Enter: gửi · Shift+Enter: xuống dòng · Esc: xoá)',
    };
    const status = document.createElement('span');
    status.className = 'pt-status';
    const field = document.createElement('div');
    field.className = 'pt-field';
    field.append(ta, status);

    // Translate option: On = VI -> EN through the user's endpoint; Off (default) = pass-through (filter()).
    const store = (k, v) => { try { return v === undefined ? localStorage.getItem(k) : localStorage.setItem(k, v); } catch (e) { return null; } };
    let translateOn = store('pt-translate-on') === '1'; // new key: the old 'pt-translate' defaulted to On
    const opt = document.createElement('div');
    opt.className = 'pt-opt';
    // Box layout: "Nhập prompt" label + Dịch switch (right) / VI box / "Gợi ý ngữ cảnh" (no behavior yet) /
    // "Final prompt" label = Claude's own prompt right below the box.
    const LABELS = { input: 'Prompt', ctx: 'Suggest context', final: 'Final prompt' };
    const mkLabel = (text, cls, forEl) => {
        const l = document.createElement(forEl ? 'label' : 'div');
        l.className = 'pt-label' + (cls ? ' ' + cls : '');
        l.textContent = text;
        if (forEl) { forEl.id = forEl.id || 'pt-' + Math.random().toString(36).slice(2, 8); l.htmlFor = forEl.id; }
        return l;
    };
    // "Suggest context" input removed: the suggestion lives in ctxText only, compose() appends it to the prompt.
    // const ctxTa = document.createElement('textarea');
    // ctxTa.rows = 2; // 2 lines by default, grows with the text up to 100px (CSS field-sizing, JS fallback below)
    // ctxTa.className = 'pt-ctx';
    let ctxText = '';
    const label = document.createElement('label');
    label.className = 'pt-sw';
    const sw = document.createElement('input');
    sw.type = 'checkbox';
    sw.setAttribute('role', 'switch');
    sw.className = 'pt-switch';
    sw.checked = translateOn;
    const swText = document.createElement('span');
    swText.textContent = 'Dịch';
    label.append(swText, sw);
    // "Suggest" switch (localStorage 'pt-suggest', default Off): On = the "Suggest context" label + box are shown.
    const sgLabel = document.createElement('label');
    sgLabel.className = 'pt-sw';
    const sgSw = document.createElement('input');
    sgSw.type = 'checkbox';
    sgSw.setAttribute('role', 'switch');
    sgSw.className = 'pt-switch';
    sgSw.checked = store('pt-suggest') === '1';
    const sgText = document.createElement('span');
    sgText.textContent = 'Suggest';
    sgLabel.append(sgText, sgSw);
    // ⚙ button (before Dịch): popup editing the PromptClever config <root>/.claude/promptclever.json (suggest_server /pc-config).
    const cfgBtn = document.createElement('span');
    cfgBtn.className = 'pt-cfg';
    cfgBtn.textContent = '⚙';
    cfgBtn.title = 'Thiết lập PromptClever (.claude/promptclever.json)';
    cfgBtn.setAttribute('role', 'button');
    cfgBtn.addEventListener('click', () => editPcConfig());
    opt.append(mkLabel(LABELS.input, '', ta), cfgBtn, label, sgLabel);
    // const ctxWrap = document.createElement('div');
    // ctxWrap.className = 'pt-ctx-wrap';
    // ctxWrap.append(ctxTa);
    // const ctxLabel = mkLabel(LABELS.ctx, 'pt-next', ctxTa);
    // box.append(opt, field, ctxLabel, ctxWrap, mkLabel(LABELS.final, 'pt-final'));
    box.append(opt, field, mkLabel(LABELS.final, 'pt-final'));
    const usageRow = document.createElement('div'); // 5 h | weekly usage: appended below Claude's toolbar row by placeUsage() once loaded
    usageRow.className = 'pt-usage';
    ta.placeholder = translateOn ? PLACEHOLDER.on : PLACEHOLDER.off;

    // Prompt filter of the Off mode: the box text -> the prompt text. Identity for now.
    const filter = (text) => text;

    let timer = 0, seq = 0, last = { vi: '', en: '' };

    const setStatus = (t, err) => { status.textContent = t; status.classList.toggle('err', !!err); status.title = err ? t : ''; };
    // CSS field-sizing grows the box without JS; otherwise 2 forced layouts per keystroke.
    const autosize = CSS.supports('field-sizing', 'content') ? () => {} : () => { ta.style.height = 'auto'; ta.style.height = Math.min(ta.scrollHeight + 2, 150) + 'px'; };
    // if (!CSS.supports('field-sizing', 'content')) ctxTa.addEventListener('input', () => {
    //     ctxTa.style.height = 'auto';
    //     ctxTa.style.height = Math.min(ctxTa.scrollHeight + 2, 100) + 'px';
    // });
    const findPrompt = () => document.querySelector(PROMPT);
    // Empty the VI box (programmatic: no input event, so the prompt is not rewritten) and the context box when it is auto /
    // shown; `sent` (after Enter) empties the context box always: the next prompt gets its own context.
    const clearBox = (sent) => {
        ta.value = ''; last = { vi: '', en: '' }; autosize();
        // if (sent || ctxAuto || sgSw.checked) { ctxTa.value = ''; ctxTa.style.height = ''; ctxAuto = true; ctxFor = null; }
        ctxText = ''; ctxFor = null;
    };

    function caretToEnd(p) {
        p.focus();
        const r = document.createRange();
        r.selectNodeContents(p);
        r.collapse(false);
        const sel = window.getSelection();
        sel.removeAllRanges();
        sel.addRange(r);
    }

    // Replace the whole prompt through the editing pipeline (fires input -> React state, Ctrl+Z works),
    // then give the focus back to the Vietnamese box unless asked to move to the prompt.
    function writePrompt(en, moveToPrompt) {
        const p = findPrompt();
        if (!p) return setStatus('không thấy ô prompt Claude', true);
        en = compose(en);
        // const had = [ta, ctxTa].find((x) => x === document.activeElement); // focus goes back to the box being typed in
        const had = ta === document.activeElement ? ta : null; // focus goes back to the VI box
        const s = had && had.selectionStart, e = had && had.selectionEnd;
        p.focus();
        const r = document.createRange();
        r.selectNodeContents(p);
        const sel = window.getSelection();
        sel.removeAllRanges();
        sel.addRange(r);
        // insertText drops '\n' in the contenteditable prompt: one insertText per line, insertLineBreak (= Shift+Enter) between.
        const ok = en.split('\n').every((line, i) => (!i || document.execCommand('insertLineBreak'))
            && (!line || document.execCommand('insertText', false, line)));
        if (!ok) {
            p.innerText = en; // innerText turns '\n' into <br>
            p.dispatchEvent(new InputEvent('input', { bubbles: true, inputType: 'insertText', data: en }));
        }
        if (moveToPrompt) caretToEnd(p);
        else if (had) { had.focus(); had.setSelectionRange(s, e); }
    }

    // ---- Suggest: workspace search of suggest_server.py (port + token from the `pts=` / `ptk=` query of this script's URL) ----
    // The context box is filled from the VI box text (identifiers / paths are the same before and after translation)
    // while it is "auto": typing in it makes it manual, emptying it makes it auto again.
    // Suggest On: Final prompt = Prompt (translation) + blank line + Suggest context.
    const [SG_PORT, SG_TOKEN] = (() => {
        for (const el of document.querySelectorAll('script[src*="index.js"], link[href*="index.js"]')) {
            const m = /[?&]pts=(\d+)&ptk=([0-9a-f]{32})/.exec(el.src || el.href);
            if (m) return [+m[1], m[2]];
        }
        return [0, ''];
    })();

    // ---- Translation endpoint: config + requests through suggest_server.py (the webview CSP opens 127.0.0.1 only) ----
    const SG_URL = (p) => `http://127.0.0.1:${SG_PORT}${p}`;
    // Before the first request: the server on SG_PORT must prove it knows SG_TOKEN (HMAC of a fresh nonce), so another
    // program that took the port first never gets a prompt. Failure -> checked again on the next request.
    let sgCheck = null;
    const hex = (b) => [...new Uint8Array(b)].map((x) => x.toString(16).padStart(2, '0')).join('');
    const sgVerify = () => sgCheck || (sgCheck = (async () => {
        const n = hex(crypto.getRandomValues(new Uint8Array(16)));
        const d = await fetch(SG_URL('/ping?n=' + n)).then((r) => r.json());
        const enc = new TextEncoder();
        const key = await crypto.subtle.importKey('raw', enc.encode(SG_TOKEN), { name: 'HMAC', hash: 'SHA-256' }, false, ['sign']);
        if (d.proof !== hex(await crypto.subtle.sign('HMAC', key, enc.encode(n)))) throw new Error(`port ${SG_PORT}: không phải suggest server của workspace này`);
    })().catch((e) => { sgCheck = null; throw e; }));
    // Every request: token header; a body is JSON (Content-Type application/json: never a CORS "simple" request).
    const sgFetch = (p, o = {}) => sgVerify().then(() => fetch(SG_URL(p), Object.assign({}, o, {
        headers: Object.assign({ 'X-PT-Token': SG_TOKEN }, o.body ? { 'Content-Type': 'application/json' } : {}) })));
    let tcfg = null; // {endpoint, timeout} as saved
    const loadCfg = () => (SG_PORT ? sgFetch('/translate-config').then((r) => r.json()).then((c) => (tcfg = T.normConfig(c))) : Promise.reject(new Error('no server')));
    const proxyPost = async (q, sl, tl, signal) => {
        const r = await sgFetch('/translate', { method: 'POST', body: JSON.stringify({ q, sl, tl }), signal });
        const d = await r.json().catch(() => ({}));
        if (!r.ok || typeof d.body !== 'string') throw new Error(d.error || `HTTP ${r.status}`);
        return d.body;
    };
    const topts = (o) => Object.assign({ config: tcfg || { endpoint: '' }, post: proxyPost }, o);
    // Popup shown when the switch is turned On: resolves true once saved, false when cancelled.
    function askConfig() {
        return new Promise((resolve) => {
            const modal = document.createElement('div');
            modal.className = 'pt-modal';
            const dlg = document.createElement('div');
            dlg.className = 'pt-dlg';
            const h = document.createElement('h3');
            h.textContent = 'Bật dịch: endpoint API dịch';
            const mk = (text, input) => { const l = document.createElement('label'); l.textContent = text; l.htmlFor = input.id = 'pt-' + Math.random().toString(36).slice(2, 8); return l; };
            const ep = document.createElement('input');
            ep.type = 'url';
            ep.placeholder = T.SUGGESTED_ENDPOINT;
            ep.value = (tcfg && tcfg.endpoint) || '';
            const to = document.createElement('input');
            to.type = 'number';
            to.min = T.TIMEOUT.min; to.max = T.TIMEOUT.max; to.step = '0.5';
            to.value = (tcfg && tcfg.timeout) || T.TIMEOUT.def;
            const note = document.createElement('div');
            note.className = 'pt-note';
            note.textContent = `Prompt và câu trả lời sẽ được gửi tới endpoint này (ra ngoài máy). Gợi ý: ${T.SUGGESTED_ENDPOINT}\nTimeout ${T.TIMEOUT.min}–${T.TIMEOUT.max} giây`;
            const err = document.createElement('div');
            err.className = 'pt-err';
            const ok = document.createElement('button');
            ok.className = 'pt-ok';
            ok.textContent = 'Lưu';
            const cancel = document.createElement('button');
            cancel.textContent = 'Hủy';
            const btns = document.createElement('div');
            btns.className = 'pt-btns';
            btns.append(cancel, ok);
            dlg.append(h, mk('Endpoint', ep), ep, mk('Timeout (giây)', to), to, note, err, btns);
            modal.append(dlg);
            const close = (v) => { modal.remove(); resolve(v); };
            const save = async () => {
                const endpoint = ep.value.trim(), timeout = Number(to.value);
                if (!T.normConfig({ endpoint }).endpoint) return (err.textContent = 'Endpoint phải là URL https:// (http:// chỉ cho 127.0.0.1 / localhost)');
                if (!(timeout >= T.TIMEOUT.min && timeout <= T.TIMEOUT.max)) return (err.textContent = `Timeout phải từ ${T.TIMEOUT.min} đến ${T.TIMEOUT.max} giây`);
                ok.disabled = true;
                err.textContent = '';
                try {
                    const r = await sgFetch('/translate-config', { method: 'POST', body: JSON.stringify({ endpoint, timeout }) });
                    const d = await r.json().catch(() => ({}));
                    if (!r.ok) throw new Error(d.error || `HTTP ${r.status}`);
                    tcfg = T.normConfig(d);
                    close(true);
                } catch (e) { err.textContent = 'Không lưu được: ' + e.message; ok.disabled = false; }
            };
            ok.addEventListener('click', save);
            cancel.addEventListener('click', () => close(false));
            modal.addEventListener('click', (e) => { if (e.target === modal) close(false); });
            for (const ev of ['keydown', 'keyup', 'keypress']) modal.addEventListener(ev, (e) => {
                e.stopPropagation(); // Claude's type-anywhere handler must not take these keys
                if (ev !== 'keydown' || e.isComposing) return;
                if (e.key === 'Escape') { e.preventDefault(); close(false); } else if (e.key === 'Enter') { e.preventDefault(); save(); }
            });
            if (!SG_PORT) { err.textContent = 'Chưa có suggest server (mở workspace, Reload Window): không lưu được'; ok.disabled = true; }
            document.body.append(modal);
            ep.focus();
        });
    }
    // ⚙ popup: the config file as JSON text; Ctrl+Enter / Lưu saves (server checks it is a JSON object), Esc closes.
    function editPcConfig() {
        const modal = document.createElement('div');
        modal.className = 'pt-modal';
        const dlg = document.createElement('div');
        dlg.className = 'pt-dlg';
        dlg.style.width = 'min(720px,calc(100% - 24px))';
        const h = document.createElement('h3');
        h.textContent = 'Thiết lập PromptClever';
        const ed = document.createElement('textarea');
        ed.className = 'pt-json';
        ed.spellcheck = false;
        ed.disabled = true;
        ed.value = 'Đang tải…';
        const note = document.createElement('div');
        note.className = 'pt-note';
        note.textContent = '.claude/promptclever.json · Ctrl+Enter: lưu · Esc: đóng · hook đọc lại ở lần chạy sau';
        const err = document.createElement('div');
        err.className = 'pt-err';
        const ok = document.createElement('button');
        ok.className = 'pt-ok';
        ok.textContent = 'Lưu';
        ok.disabled = true;
        const cancel = document.createElement('button');
        cancel.textContent = 'Hủy';
        const btns = document.createElement('div');
        btns.className = 'pt-btns';
        btns.append(cancel, ok);
        dlg.append(h, ed, note, err, btns);
        modal.append(dlg);
        const close = () => modal.remove();
        const call = async (o) => {
            const r = await sgFetch('/pc-config', o);
            const d = await r.json().catch(() => ({}));
            if (!r.ok) throw new Error(d.error || `HTTP ${r.status}`);
            return d;
        };
        const save = async () => {
            if (ok.disabled) return;
            try { JSON.parse(ed.value); } catch (e) { return (err.textContent = 'JSON lỗi: ' + e.message); }
            ok.disabled = true;
            err.textContent = '';
            try { await call({ method: 'POST', body: JSON.stringify({ text: ed.value }) }); close(); }
            catch (e) { err.textContent = 'Không lưu được: ' + e.message; ok.disabled = false; }
        };
        ok.addEventListener('click', save);
        cancel.addEventListener('click', close);
        modal.addEventListener('click', (e) => { if (e.target === modal) close(); });
        for (const ev of ['keydown', 'keyup', 'keypress']) modal.addEventListener(ev, (e) => {
            e.stopPropagation(); // Claude's type-anywhere handler must not take these keys
            if (ev !== 'keydown' || e.isComposing) return;
            if (e.key === 'Escape') { e.preventDefault(); close(); }
            else if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) { e.preventDefault(); save(); }
            else if (e.key === 'Tab' && e.target === ed) { e.preventDefault(); document.execCommand('insertText', false, '  '); }
        });
        document.body.append(modal);
        if (!SG_PORT) { ed.value = ''; err.textContent = 'Chưa có suggest server (mở workspace, Reload Window): không đọc / lưu được'; return; }
        call().then((d) => { ed.value = d.text; ed.disabled = false; ok.disabled = false; ed.focus(); ed.setSelectionRange(0, 0); ed.scrollTop = 0; })
            .catch((e) => { ed.value = ''; err.textContent = 'Không đọc được: ' + e.message; });
    }
    // const SG_HINT = SG_PORT ? 'Tự điền file / hàm / đường dẫn nhắc trong prompt (sửa tay được; xoá trống = tự điền lại)'
    //     : 'Chưa có suggest server: mở panel Claude mới (hoặc Reload Window)';
    // ctxAuto stays true now that the context cannot be typed by hand (was false while the box held manual text).
    let ctxAuto = true, ctxFor = null, sgFor = null, sgCtrl = null, sgBusy = null;
    const compose = (en) => (sgSw.checked && ctxText.trim() && en.trim() ? en.replace(/\s+$/, '') + '\n' + ctxText.trim() : en);
    // A suggestion is for the VI text + its English translation once there (the server looks plain English words up as
    // table / route names): asked at the first pause, asked again when the translation arrives.
    const sgEn = (vi) => (translateOn && last.vi === vi ? last.en : '');
    const sgKey = (vi) => vi + '\u0000' + sgEn(vi);
    // -> the running request for this text (null: nothing to wait for).
    function suggest(vi) {
        const key = sgKey(vi), en = sgEn(vi);
        if (!sgSw.checked || !SG_PORT || ctxFor === key) return null;
        if (!ctxAuto) { ctxFor = key; return null; }
        if (sgBusy && sgFor === key) return sgBusy;
        if (sgCtrl) sgCtrl.abort();
        sgFor = key;
        const ctrl = sgCtrl = new AbortController();
        let to = 0;
        // The server answers within ~1 s; provider answers (where.py) still running -> "pending": show what is there, ask again.
        const ask = (n) => {
            clearTimeout(to);
            to = setTimeout(() => ctrl.abort(), 1500);
            return sgFetch('/suggest', { method: 'POST', body: JSON.stringify({ text: vi, en }), signal: ctrl.signal })
                .then((r) => (r.ok ? r.json() : Promise.reject(new Error('HTTP ' + r.status))))
                .then((r) => {
                    if (!r.pending || n >= 20 || !ctxAuto || ta.value !== vi || sgCtrl !== ctrl) return r;
                    clearTimeout(to);
                    ctxText = r.text || '';
                    if (last.vi === vi) writePrompt(last.en, false);
                    return new Promise((res) => setTimeout(res, 100)).then(() => ask(n + 1));
                });
        };
        const p = sgBusy = ask(0)
            .then((r) => {
                if (!ctxAuto || ta.value !== vi) return;
                ctxText = r.text || '';
                // ctxTa.placeholder = r.ready === false ? 'Suggest server đang lập chỉ mục workspace, gõ tiếp để gợi ý lại' : SG_HINT;
                ctxFor = key;
            }, () => {
                if (sgCtrl !== ctrl) return; // replaced by a newer request
                // ctxTa.placeholder = 'Suggest server không trả lời (127.0.0.1:' + SG_PORT + ')';
                ctxFor = key; // no retry loop: the next edit asks again
            })
            .finally(() => {
                clearTimeout(to);
                if (sgBusy === p) { sgBusy = null; sgCtrl = null; }
                if (last.vi === vi && ta.value === vi) writePrompt(last.en, false);
            });
        return p;
    }

    // Send what the prompt holds through Claude's own <form onSubmit> (same path as its Enter / send button).
    // One submit only: if the prompt is not emptied, the status says so instead of submitting twice.
    // onSent runs only once the prompt was emptied (= really sent); `sending` blocks a second Enter until then.
    let sending = false;
    function submitPrompt(onSent) {
        const p = findPrompt();
        if (!p || !p.textContent.trim()) return setStatus('chưa gửi được: không thấy ô prompt', true);
        sending = true;
        setTimeout(() => { // let React commit the input state of writePrompt first
            const before = p.textContent;
            const form = p.closest('form');
            if (form && form.requestSubmit) form.requestSubmit();
            else {
                p.focus();
                for (const type of ['keydown', 'keypress', 'keyup']) {
                    p.dispatchEvent(new KeyboardEvent(type, { key: 'Enter', code: 'Enter', keyCode: 13, which: 13, bubbles: true, cancelable: true }));
                }
                ta.focus();
            }
            setTimeout(() => {
                sending = false;
                if (p.isConnected && p.textContent === before) setStatus('chưa gửi được: nhấn Enter trong ô prompt', true);
                else { setStatus('✓ đã gửi'); if (onSent) onSent(); }
            }, 1000);
        }, 50);
    }

    async function run() {
        const vi = ta.value;
        const my = ++seq;
        if (!vi.trim()) return setStatus('');
        suggest(vi); // parallel to the translation, local: ~5 ms
        if (vi === last.vi) return;
        if (!translateOn) { // synchronous (no await before): send() relies on `last` being set on return
            last = { vi, en: filter(vi) };
            writePrompt(last.en, false);
            return setStatus('');
        }
        setStatus('…');
        if (inflight) inflight.abort();
        const ctrl = inflight = new AbortController();
        try {
            const r = await T.translate(vi, topts({ cache, signal: ctrl.signal }));
            if (my !== seq) return; // newer keystrokes started another run
            last = { vi, en: r.text };
            writePrompt(r.text, false);
            suggest(vi); // again with the English text (prose -> table / route names)
            setStatus('✓');
            if (pending === vi) { pending = null; send(); } // Enter was pressed before the translation arrived
        } catch (err) {
            if (my === seq && !ctrl.signal.aborted) { pending = null; setStatus('⚠ ' + err.message, true); }
        } finally {
            if (inflight === ctrl) inflight = null;
        }
    }

    // Open the TLS connection before the first real request (saves ~0.3 s on the first translation).
    let warmed = 0;
    ta.addEventListener('focus', () => {
        if (!translateOn || Date.now() - warmed < 60000) return;
        warmed = Date.now();
        T.translate('xin chào', topts({ cache })).catch(() => {});
    });

    // Enter = send once the translation of the box's current text has arrived (last.vi === box, non-empty English).
    // Not there yet: `pending` = this text, the translation starts now (if not already running), the status says to wait,
    // and run() sends by itself when it arrives — no second Enter. Any edit, Esc, the switch or an error cancels it.
    // A Vietnamese IME (Telex / Unikey / EVKey) may still be composing on Enter: the check then waits for compositionend.
    const FIXUP = 600;
    let sentAt = 0, wantSend = false, pending = null, edits = 0;
    function send() {
        clearTimeout(timer);
        if (sending) return; // the previous Enter is still being checked
        const vi = ta.value;
        if (!vi.trim()) return setStatus('');
        if (!translateOn && vi !== last.vi) run(); // pass-through: sets `last` at once, nothing to wait for
        if (vi !== last.vi || !last.en.trim()) {
            if (vi === last.vi) return setStatus('bản dịch rỗng: sửa nội dung rồi Enter', true);
            pending = vi;
            if (!inflight) run(); // every input aborts inflight, so a running request is for this text
            return setStatus('⏳ chờ bản dịch, xong sẽ tự gửi');
        }
        const sg = suggest(vi); // Suggest On: the context of this text must be in the prompt before it goes
        if (sg) {
            pending = vi;
            sg.finally(() => { if (pending === vi && ta.value === vi) send(); });
            return setStatus('⏳ chờ gợi ý, xong sẽ tự gửi');
        }
        pending = null;
        const p = findPrompt();
        if (!p || p.textContent !== compose(last.en)) writePrompt(last.en, false); // usually already there: skip the rewrite
        const mine = edits;
        submitPrompt(() => { if (edits === mine) clearBox(true); }); // cleared only once sent, and not over newer typing
        sentAt = Date.now(); // sent: IME fix-ups of this box are ignored for FIXUP ms
    }
    ta.addEventListener('input', () => {
        autosize();
        clearTimeout(timer);
        if (Date.now() - sentAt < FIXUP) return; // IME fix-up of the box just sent: never a second send
        edits++;
        if (wantSend) return; // composing: compositionend sends
        pending = null; // the text changed after Enter: no auto-send of the new text
        if (inflight) { inflight.abort(); inflight = null; }
        setStatus('');
        timer = setTimeout(run, DELAY);
    });
    // Switching the option re-fills the prompt from the box text in the new mode. On = popup first (endpoint + timeout);
    // cancelled / not saved -> stays Off.
    let asking = false;
    // persist: also saved as "on" in pc_prompt-translate.json (the webview's localStorage does not survive a VS Code restart).
    const setTranslate = (on, focus = true, persist = true) => {
        translateOn = sw.checked = on;
        store('pt-translate-on', on ? '1' : '0');
        if (persist && SG_PORT) sgFetch('/translate-config', { method: 'POST', body: JSON.stringify({ on }) }).catch(() => {});
        ta.placeholder = translateOn ? PLACEHOLDER.on : PLACEHOLDER.off;
        clearTimeout(timer);
        if (inflight) { inflight.abort(); inflight = null; }
        last = { vi: '', en: '' };
        pending = null;
        setStatus('');
        if (ta.value.trim()) run();
        if (on) scanReplies();
        if (focus) ta.focus();
    };
    sw.addEventListener('change', async () => {
        if (!sw.checked) return setTranslate(false);
        sw.checked = false; // On only once the popup is saved
        if (asking) return;
        asking = true;
        try {
            await loadCfg().catch(() => {});
            if (await askConfig()) setTranslate(true);
        } finally { asking = false; }
    });
    // Start state = "on" of pc_prompt-translate.json (needs a saved endpoint). The server may still be starting
    // (VS Code just opened): retried for ~15 s; never answered -> Off for this panel, the file is left as is.
    (async () => {
        for (let i = 0; SG_PORT && i < 10; i++) {
            try {
                const raw = await sgFetch('/translate-config').then((r) => r.json());
                tcfg = T.normConfig(raw);
                const on = !!(raw.on && tcfg.endpoint);
                if (on !== translateOn) setTranslate(on, false, false);
                return;
            } catch (e) { await new Promise((r) => setTimeout(r, 1500)); }
        }
        if (translateOn) setTranslate(false, false, false);
    })();
    ta.addEventListener('compositionend', () => {
        if (!wantSend) return;
        wantSend = false;
        setTimeout(send, 0); // after the input event that commits the composed text
    });
    ta.addEventListener('keydown', (e) => {
        e.stopPropagation(); // Claude's own shortcuts must not see keys typed here
        const enter = e.key === 'Enter' || e.keyCode === 13;
        if (enter && !e.shiftKey && (e.isComposing || e.keyCode === 229)) {
            e.preventDefault();
            wantSend = true;
            setTimeout(() => { if (wantSend) { wantSend = false; send(); } }, 300); // no compositionend came
            return;
        }
        if (e.isComposing) return;
        if (enter && !e.shiftKey) { e.preventDefault(); send(); }
        else if (e.key === 'Escape') { e.preventDefault(); wantSend = false; pending = null; clearBox(); setStatus(''); }
    });
    for (const ev of ['keyup', 'keypress']) ta.addEventListener(ev, (e) => e.stopPropagation());
    // Context box: keys stay in it (otherwise Claude's type-anywhere handler moves them into its prompt).
    // for (const ev of ['keydown', 'keyup', 'keypress']) ctxTa.addEventListener(ev, (e) => e.stopPropagation());
    // Inline + !important: the box must be visible whatever the webview CSS does (the stylesheet rule alone was not).
    const imp = (el, css) => Object.entries(css).forEach(([k, v]) => el.style.setProperty(k, v, 'important'));
    // imp(ctxWrap, { display: 'block', border: '1px solid rgba(127,127,127,.5)', 'border-radius': '6px',
    //     background: 'var(--vscode-input-background, rgba(127,127,127,.08))', 'min-height': '46px', overflow: 'hidden' });
    // imp(ctxTa, { display: 'block', width: '100%', 'min-height': '44px', 'max-height': '100px', border: '0', margin: '0',
    //     background: 'transparent', color: 'var(--vscode-input-foreground, inherit)', visibility: 'visible', opacity: '1' });
    // const showCtx = () => {
    //     // The context box stays in the DOM (holds the suggestion that compose() appends) but is never shown:
    //     // the same text is already in "Final prompt".
    //     ctxLabel.style.setProperty('display', 'none', 'important');
    //     ctxWrap.style.setProperty('display', 'none', 'important');
    // };
    // showCtx();
    // ctxTa.placeholder = SG_HINT;
    sgSw.addEventListener('change', () => {
        store('pt-suggest', sgSw.checked ? '1' : '0');
        // showCtx();
        if (sgSw.checked && ta.value.trim()) suggest(ta.value); // fills the context, then rewrites the prompt
        if (last.vi) writePrompt(last.en, false); // Off: the prompt drops the context
    });
    // Typed in the context box: manual (no auto fill) until emptied; the prompt follows after a pause.
    // ctxTa.addEventListener('input', () => {
    //     ctxAuto = !ctxTa.value.trim();
    //     ctxFor = ctxAuto ? null : sgKey(ta.value);
    //     clearTimeout(ctxTimer);
    //     ctxTimer = setTimeout(() => { if (last.vi) writePrompt(last.en, false); else if (ctxAuto && ta.value.trim()) suggest(ta.value); }, DELAY);
    // });
    // ctxTa.addEventListener('focus', () => ctxWrap.style.setProperty('border-color', 'var(--vscode-focusBorder)', 'important'));
    // ctxTa.addEventListener('blur', () => ctxWrap.style.setProperty('border-color', 'rgba(127,127,127,.5)', 'important'));

    // React re-renders the input area (new session, view switch): keep the box mounted right above it.
    // Usage row = last child of Claude's input frame, below its toolbar row (+ / clock / model / Auto / send);
    // a re-render may drop or reorder it, so mount() calls this again. Placed only once data is loaded.
    function placeUsage() {
        const f = usageKey && box.closest(FRAME);
        if (f && f.lastElementChild !== usageRow) f.append(usageRow);
    }
    function mount() {
        const p = findPrompt();
        if (!p) return;
        const c = p.closest(CONTAINER) || p.parentElement;
        if (c.previousSibling !== box && c.parentElement) c.parentElement.insertBefore(box, c);
        const f = box.closest(FRAME);
        if (f) place(f);
        placeUsage();
        // "Final prompt" = Claude's own input: same border as the context box (focus colour while focused inside).
        if (!c.dataset.ptBorder) {
            c.dataset.ptBorder = '1';
            const edge = (on) => c.style.setProperty('border-color', on ? 'var(--vscode-focusBorder)' : 'rgba(127,127,127,.5)', 'important');
            // Same inset as the box's fields: 8px sides, 3px below the "Final prompt" label.
            imp(c, { 'border-width': '1px', 'border-style': 'solid', 'border-radius': '6px',
                'margin-top': '0', 'margin-left': '8px', 'margin-right': '8px' });
            edge(c.contains(document.activeElement));
            c.addEventListener('focusin', () => edge(true));
            c.addEventListener('focusout', (e) => { if (!c.contains(e.relatedTarget)) edge(false); });
        }
    }

    // ---- Drag: the grip above the box moves Claude's whole input frame inside the panel. Position in localStorage
    // 'pt-pos2' ({x, y, w} px, position:fixed in the webview viewport = the panel; the offsetParent can be wider than the
    // panel), re-applied by mount() after each re-render and on resize, clamped to the panel; moves are tracked on window
    // (a re-render that moves the grip drops pointer capture); double-click the grip = back to Claude's default place.
    const FRAME = '[class^="inputContainer_"],[class*=" inputContainer_"]';
    const drag = document.createElement('div');
    drag.className = 'pt-drag';
    drag.title = 'Kéo để di chuyển khung · nhấp đúp: về chỗ cũ';
    box.prepend(drag);
    let pos = null;
    try { pos = JSON.parse(store('pt-pos2') || 'null'); } catch (e) { pos = null; }
    function place(f) {
        let want = { position: '', left: '', top: '', width: '', right: '', bottom: '', margin: '' };
        if (pos) {
            const vw = document.documentElement.clientWidth, vh = document.documentElement.clientHeight;
            const w = Math.min(pos.w, vw);
            pos.x = Math.max(0, Math.min(pos.x, vw - w));
            pos.y = Math.max(0, Math.min(pos.y, vh - f.offsetHeight));
            want = { position: 'fixed', left: pos.x + 'px', top: pos.y + 'px', width: w + 'px', right: 'auto', bottom: 'auto', margin: '0px' };
        }
        for (const k in want) if (f.style[k] !== want[k]) f.style[k] = want[k];
    }
    drag.addEventListener('pointerdown', (e) => {
        const f = box.closest(FRAME);
        if (!f || e.button !== 0) return;
        e.preventDefault();
        const fr = f.getBoundingClientRect();
        const dx = e.clientX - fr.left, dy = e.clientY - fr.top;
        track((ev) => {
            const cur = box.closest(FRAME) || f; // re-render: the frame element may be new
            pos = { x: ev.clientX - dx, y: ev.clientY - dy, w: Math.min(fr.width, document.documentElement.clientWidth) };
            place(cur);
        });
    });
    // Pointer moves on window until release, then the position is saved.
    function track(move) {
        const up = () => {
            window.removeEventListener('pointermove', move, true);
            window.removeEventListener('pointerup', up, true);
            window.removeEventListener('pointercancel', up, true);
            if (pos) store('pt-pos2', JSON.stringify(pos));
        };
        window.addEventListener('pointermove', move, true);
        window.addEventListener('pointerup', up, true);
        window.addEventListener('pointercancel', up, true);
    }
    // Resize: left / right edge handles of the box change the frame width (min MIN_W px, inside the panel); like a drag
    // the frame becomes position:fixed (pos, saved in 'pt-pos2'); double-click the grip = Claude's default place + width.
    const MIN_W = 320;
    for (const side of ['l', 'r']) {
        const h = document.createElement('div');
        h.className = 'pt-rsz ' + side;
        h.title = 'Kéo để đổi chiều ngang · nhấp đúp thanh kéo trên: về mặc định';
        box.append(h);
        h.addEventListener('pointerdown', (e) => {
            const f = box.closest(FRAME);
            if (!f || e.button !== 0) return;
            e.preventDefault();
            const fr = f.getBoundingClientRect(), x0 = e.clientX;
            track((ev) => {
                const vw = document.documentElement.clientWidth, d = ev.clientX - x0;
                let x = fr.left, w;
                if (side === 'r') w = Math.max(MIN_W, Math.min(fr.width + d, vw - fr.left));
                else { w = Math.max(MIN_W, Math.min(fr.width - d, fr.right)); x = fr.right - w; }
                pos = { x, y: fr.top, w };
                place(box.closest(FRAME) || f);
            });
        });
    }
    drag.addEventListener('dblclick', () => {
        pos = null;
        store('pt-pos2', '');
        const f = box.closest(FRAME);
        if (f) place(f);
    });
    window.addEventListener('resize', () => { const f = box.closest(FRAME); if (f) place(f); });

    // ---- Usage row (below Claude's toolbar row, see placeUsage): "Usage 5h" | "Usage weekly" used % + bar + reset time, from suggest_server.py
    // GET /usage (opt-in tokens.usage_api, cached there). Empty (hidden) when off or no server; a failed request keeps
    // the last values. Refreshed every USAGE_MS while the panel is visible and when it becomes visible again.
    const USAGE_MS = 60000; // local request only: the server calls Anthropic at most every USAGE_TTL (30 s)
    // "Resets at 3:30 AM" within 24 h, else "Resets Fri, Dec 11 at 7:00 AM" (same wording as Claude's usage panel).
    const fmtReset = (iso) => {
        const d = new Date(iso);
        if (!iso || isNaN(d)) return '';
        const hm = d.toLocaleTimeString('en-US', { hour: 'numeric', minute: '2-digit' });
        return 'Resets ' + (d - Date.now() < 864e5 ? ''
            : d.toLocaleDateString('en-US', { weekday: 'short', month: 'short', day: 'numeric' }) + ' ') + 'at ' + hm;
    };
    // One column: name + % (right) / bar / reset line.
    const uCell = (name, w) => {
        const pct = w && typeof w.pct === 'number' ? Math.round(w.pct) : null;
        const c = document.createElement('div');
        c.className = 'pt-u' + (pct === null ? '' : pct >= 90 ? ' crit' : pct >= 70 ? ' warn' : '');
        const t = document.createElement('div');
        t.className = 'pt-u-t';
        const n = document.createElement('span');
        n.textContent = name;
        const v = document.createElement('span');
        v.textContent = pct === null ? '—' : pct + '%';
        t.append(n, v);
        const bar = document.createElement('div');
        bar.className = 'pt-u-bar';
        const i = document.createElement('i');
        i.style.width = Math.min(100, pct || 0) + '%';
        bar.append(i);
        const r = document.createElement('div');
        r.className = 'pt-u-r';
        r.textContent = w ? fmtReset(w.resets_at) : '';
        c.append(t, bar, r);
        return c;
    };
    // The row is placed (placeUsage) only after an answer with data (never empty / "—" cells while loading) and
    // rebuilt only when that data changed. No data yet (server starting, Anthropic call failed / running) = keep what
    // is shown, ask again after FAST_MS (doubling up to USAGE_MS: 0.25, 0.5, 1, 2 s … — the server is up ~0.5 s after
    // VS Code starts, a local request is cheap); off (tokens.usage_api false) = row removed, no
    // polling, checked again only when the panel becomes visible. One request at a time.
    // First call USAGE_DELAY ms after the panel loads (sgVerify pings the server first);
    // a hidden panel is not asked but re-checked every RETRY_MS (visibilitychange is not reliable in a webview).
    const RETRY_MS = 5000, FAST_MS = 250, USAGE_DELAY = 100;
    let usageKey = '', usageTimer = 0, usageBusy = false, usageWait = FAST_MS, usageStarted = false;
    const nextUsage = (ms) => { clearTimeout(usageTimer); usageTimer = ms ? setTimeout(loadUsage, ms) : 0; };
    function loadUsage() {
        usageStarted = true;
        if (!SG_PORT || usageBusy) return;
        if (document.hidden) return nextUsage(RETRY_MS);
        usageBusy = true;
        sgFetch('/usage').then((r) => {
            if (!r.ok) throw new Error('HTTP ' + r.status); // e.g. an older server without /usage: retry, not "off"
            return r.json();
        }).then((d) => {
            if (d.enabled === false) { usageRow.remove(); usageKey = ''; return nextUsage(0); }
            const ws = d.windows || {};
            if (!ws.five_hour && !ws.seven_day) throw new Error('no data');
            const key = JSON.stringify(ws);
            if (key !== usageKey) {
                usageKey = key;
                usageRow.replaceChildren(uCell('Session (5hr)', ws.five_hour), uCell('Weekly (7 day)', ws.seven_day));
            }
            placeUsage();
            usageWait = FAST_MS;
            nextUsage(USAGE_MS);
        }).catch((e) => {
            box.dataset.ptUsage = 'error: ' + e.message; // visible in the webview DevTools (Elements: .pt-box)
            console.warn('[pt-usage]', e.message, '- retry in', usageWait / 1000, 's');
            nextUsage(usageWait);
            usageWait = Math.min(usageWait * 2, USAGE_MS);
        })
            .finally(() => { usageBusy = false; });
    }
    nextUsage(USAGE_DELAY);
    document.addEventListener('visibilitychange', () => { if (usageStarted && !document.hidden && !usageTimer) loadUsage(); });

    // ---- Replies: English answer -> Vietnamese block appended below each markdown text block ----
    // A text block = span[class*=root_] (Claude's markdown root) inside [data-assistant-message]. It is translated once its
    // text has not changed for STABLE ms (streaming done) and it is on screen (opening a long session must not fire
    // hundreds of requests); one reply at a time. Code blocks are left out, inline code / links / math are kept as is.
    const MSG = '[data-assistant-message]';
    const STABLE = 1200;
    const BLOCK = /^(P|LI|H[1-6]|TD|TH|BLOCKQUOTE|DIV|UL|OL|TABLE|THEAD|TBODY|TR|PRE|HR|DETAILS|SUMMARY|SECTION)$/;
    const KEEP = /^(CODE|KBD|A|IMG|SVG|MATH)$/; // copied unchanged into the translation
    const viCache = new Map();
    const replies = new WeakMap(); // markdown span -> { seen, done, timer, visible, pending, out }
    let replyQueue = Promise.resolve();
    localStorage.removeItem('pt-hide-vi');

    // Vietnamese text needs no EN → VI pass: ≥ 30% of its words carry a Vietnamese-only letter (ă â đ ê ô ơ ư or a tone mark).
    // English with a quoted Vietnamese phrase stays below that; a Vietnamese line with code names stays above it.
    const VI_CHAR = /[àáảãạăằắẳẵặâầấẩẫậđèéẻẽẹêềếểễệìíỉĩịòóỏõọôồốổỗộơờớởỡợùúủũụưừứửữựỳýỷỹỵ]/iu;
    const isVi = (s) => {
        const words = s.match(/\p{L}{2,}/gu) || [];
        return words.length > 0 && words.filter((w) => VI_CHAR.test(w)).length / words.length >= 0.3;
    };
    const needsVi = (s) => /[A-Za-z]{2}/.test(s) && !isVi(s);
    // In a block that is Vietnamese as a whole, a short run without Vietnamese letters is a term ("Cookie jar", "Script"),
    // not English prose: only a sentence-long run (>= 8 words) is translated there.
    const pickRuns = (runs) => {
        const plain = runs.map((r) => r.text.replace(/ZQ[YBE]\d+[YBE]QZ/g, ' '));
        const viBlock = isVi(plain.join(' '));
        return runs.filter((r, i) => needsVi(plain[i]) && (!viBlock || (plain[i].match(/\p{L}{2,}/gu) || []).length >= 8));
    };

    const isMarkdown = (el) => el.tagName === 'SPAN' && /(^|\s)root_/.test(el.className) && !el.closest('.pt-vi')
        && !el.parentElement.closest('span[class*="root_"]') && !el.closest('[class*="tool"]')
        && !!el.querySelector(':scope > p, :scope > ul, :scope > ol, :scope > h1, :scope > h2, :scope > h3, :scope > h4, :scope > table, :scope > blockquote');

    const io = new IntersectionObserver((entries) => {
        for (const e of entries) {
            const st = replies.get(e.target);
            if (!st) continue;
            st.visible = e.isIntersecting;
            if (st.visible && st.pending) { st.pending = false; scheduleReply(e.target, 0); }
        }
    });

    // Inline runs = maximal sibling sequences of text / inline elements inside one block; each run = one line to translate.
    function inlineRuns(el, out) {
        let cur = [];
        const flush = () => { if (cur.length) out.push(cur); cur = []; };
        for (const n of [...el.childNodes]) {
            if (n.nodeType === 1 && BLOCK.test(n.tagName)) { flush(); if (n.tagName !== 'PRE') inlineRuns(n, out); }
            else if (n.nodeType === 1 || n.nodeType === 3) cur.push(n);
        }
        flush();
        return out;
    }
    // Tokens Google leaves alone: ZQY{n}YQZ = kept node, ZQB{n}BQZ … ZQE{n}EQZ = bold / italic span around translated text.
    const WRAP = /^(STRONG|B|EM|I|DEL|S)$/;
    function serialize(n, keep, tags) {
        if (n.nodeType === 3) return n.nodeValue.replace(/\s+/g, ' ');
        if (n.nodeType !== 1) return '';
        if (n.tagName === 'BR') return ' ';
        if (KEEP.test(n.tagName) || n.classList.contains('katex')) { keep.push(n.cloneNode(true)); return `ZQY${keep.length - 1}YQZ`; }
        const inner = [...n.childNodes].map((c) => serialize(c, keep, tags)).join('');
        if (!WRAP.test(n.tagName) || !inner.trim()) return inner;
        tags.push(n.tagName);
        const i = tags.length - 1;
        return ` ZQB${i}BQZ ${inner} ZQE${i}EQZ `;
    }
    function fill(text, keep, tags) {
        const frag = document.createDocumentFragment();
        const stack = [{ el: frag, n: -1 }];
        const re = /Z\s*Q\s*([YBE])\s*(\d+)\s*\1\s*Q\s*Z/gi;
        const parts = [];
        let at = 0, m;
        while ((m = re.exec(text))) { parts.push({ t: text.slice(at, m.index) }, { k: m[1].toUpperCase(), n: +m[2] }); at = re.lastIndex; }
        parts.push({ t: text.slice(at) });
        parts.forEach((p, i) => {
            const top = stack[stack.length - 1];
            if (p.t !== undefined) {
                let s = p.t.replace(/\s{2,}/g, ' ');
                if (parts[i - 1] && parts[i - 1].k === 'B') s = s.trimStart(); // no space just inside <strong>
                if (parts[i + 1] && parts[i + 1].k === 'E') s = s.trimEnd();
                if (s) top.el.append(document.createTextNode(s));
            } else if (p.k === 'Y') {
                if (keep[p.n]) top.el.append(keep[p.n].cloneNode(true));
            } else if (p.k === 'B' && tags[p.n]) {
                const w = document.createElement(tags[p.n]);
                top.el.append(w);
                stack.push({ el: w, n: p.n });
            } else if (p.k === 'E' && top.n === p.n) stack.pop(); // unmatched end token: ignored
        });
        return frag;
    }

    async function renderReply(span) {
        const st = replies.get(span);
        if (!translateOn) return; // Dịch Off: nothing leaves the machine
        const txt = span.textContent;
        if (!st || !span.isConnected || txt !== st.seen || txt === st.done) return;
        const clone = span.cloneNode(true);
        clone.removeAttribute('data-may-hold-math');
        clone.querySelectorAll('pre').forEach((p) => p.remove());
        const keep = [], tags = [];
        const runs = pickRuns(inlineRuns(clone, []).map((nodes) => ({ nodes, text: nodes.map((n) => serialize(n, keep, tags)).join('').replace(/\s{2,}/g, ' ').trim() }))); // Vietnamese lines stay as written
        if (!runs.length) { st.done = txt; st.empty = true; if (st.out) st.out.remove(); return; }
        const out = document.createDocumentFragment();
        try {
            const r = await T.translate(runs.map((x) => x.text).join('\n'), topts({ cache: viCache, sl: 'auto', tl: 'vi' }));
            const lines = r.text.split('\n');
            if (lines.length !== runs.length) throw new Error('số dòng dịch không khớp');
            // sl=auto returns a line Google detects as Vietnamese unchanged: nothing translated -> no VI box.
            const same = (a, b) => a.replace(/\s+/g, ' ').trim() === b.replace(/\s+/g, ' ').trim();
            if (runs.every((run, i) => same(run.text, lines[i]))) { st.done = txt; st.empty = true; if (st.out) st.out.remove(); return; }
            runs.forEach((run, i) => {
                run.nodes[0].before(fill(lines[i], keep, tags));
                run.nodes.forEach((n) => n.remove());
            });
            out.append(clone);
            st.done = txt;
        } catch (err) {
            const e = document.createElement('div');
            e.className = 'pt-vi-err';
            e.textContent = '⚠ ' + err.message;
            out.append(e);
        }
        if (span.textContent !== txt || !span.isConnected) return;
        const box = ensureOut(span, st);
        box.replaceChildren(box.firstChild, out);
    }

    // Translation box below a block: label + body. Older blocks (pt-old) are collapsed until the label is clicked.
    function ensureOut(span, st) {
        if (st.out && st.out.isConnected && st.out.previousElementSibling === span) return st.out;
        if (st.out) st.out.remove();
        const out = document.createElement('div');
        out.className = 'pt-vi';
        out.ptOwner = span;
        const label = document.createElement('div');
        label.className = 'pt-vi-label';
        label.addEventListener('click', () => {
            if (!out.classList.contains('pt-old')) return;
            const open = out.classList.toggle('pt-open');
            label.textContent = LABEL_OLD + (open ? ' ▾ Ẩn' : ' ▸ Hiện');
            if (open && st.done !== span.textContent) {
                st.seen = span.textContent;
                replyQueue = replyQueue.then(() => renderReply(span)).catch(() => {});
            }
        });
        out.append(label);
        span.after(out);
        st.out = out;
        return out;
    }
    const LABEL_OLD = 'Bản dịch VI';
    function setOld(st, old) {
        const out = st.out;
        if (!out || out.classList.contains('pt-old') === old) return;
        out.classList.toggle('pt-old', old);
        out.classList.remove('pt-open');
        out.firstChild.textContent = old ? LABEL_OLD + ' ▸ Hiện' : 'Bản dịch VI';
    }

    function scheduleReply(span, delay) {
        const st = replies.get(span);
        clearTimeout(st.timer);
        st.timer = setTimeout(() => {
            if (span !== newest) return; // older blocks translate only on click
            if (!st.visible) { st.pending = true; return; }
            replyQueue = replyQueue.then(() => renderReply(span)).catch(() => {});
        }, delay);
    }

    // The newest assistant text block is translated automatically and shown open;
    // older blocks get a collapsed box, translated on demand when its label is clicked.
    let newest = null;
    function scanReplies() {
        if (!translateOn) return; // Dịch Off: no reply translation boxes
        const spans = [...document.querySelectorAll(`${MSG} span[class*="root_"]`)].filter((s) => replies.has(s) || isMarkdown(s)); // known blocks: no re-test
        const last = spans[spans.length - 1] || null;
        if (last !== newest && newest && replies.has(newest)) clearTimeout(replies.get(newest).timer);
        newest = last;
        for (const span of spans) {
            let st = replies.get(span);
            if (!st) { st = { seen: '', done: '', timer: 0, visible: false, pending: false, out: null, empty: false }; replies.set(span, st); io.observe(span); }
            if (span === newest) {
                setOld(st, false);
                const txt = span.textContent;
                if (txt !== st.seen) { st.seen = txt; scheduleReply(span, STABLE); }
            } else if (!st.empty && !(st.out && st.out.classList.contains('pt-old') && st.out.isConnected && st.out.previousElementSibling === span)
                && needsVi(span.textContent)) { // already collapsed in place: skip (textContent of a long reply is costly)
                ensureOut(span, st);
                setOld(st, true);
            }
        }
        // React replaced a text block: drop its orphan translation.
        for (const out of document.querySelectorAll('.pt-vi')) if (!out.ptOwner || !out.ptOwner.isConnected) out.remove();
    }

    // Mutations only inside our own nodes (status text, VI box, translation blocks) need no work.
    const isOwn = (n) => { const el = n.nodeType === 1 ? n : n.parentElement; return !!el && (box.contains(el) || !!el.closest('.pt-vi')); };
    // mount() (cheap, a missing box is visible) once per frame; scanReplies() (walks every reply) at most every SCAN ms,
    // so a streaming reply (one mutation per token) does not rescan the whole session each frame.
    const SCAN = 200;
    let mountQ = false, scanT = 0;
    new MutationObserver((recs) => {
        if (recs.every((r) => isOwn(r.target))) return;
        if (!mountQ) { mountQ = true; requestAnimationFrame(() => { mountQ = false; mount(); }); }
        if (!scanT) scanT = setTimeout(() => { scanT = 0; scanReplies(); }, SCAN);
    }).observe(document.body, { childList: true, subtree: true, characterData: true });
    mount();
    scanReplies();
})();
