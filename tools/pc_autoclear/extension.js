// URI handler for the Stop hook (.claude/promptclever/hooks/pc_tokens.py): no hook can run /clear,
// so the hook opens vscode://local.claude-autoclear/run?title=…&session=…&ws=…&prompt=… and this opens a new Claude conversation.
//   /run  → only when the Claude tab of the asking session (label = its title, `ai-title` / `custom-title` of the transcript)
//           is found exactly once AND is the tab in front: a new tab with fresh context (handoff injected by SessionStart
//           startup) — claude-vscode.primaryEditor.open with `prompt` pre-filled in its input (not sent), or
//           claude-vscode.newConversation without `prompt` — then the old tab is closed after CLOSE_DELAY_MS.
//           Other window (ws differs), no / several tabs with that title, or the user is in another tab → nothing happens:
//           .tmp/auto_clear.flag removed (no handoff leaks into a later new chat), session dropped from .tmp/auto_clear_done.json
//           (the hook retries on a later Stop).
//           &submit=1 (task queue, config task.auto_submit): after the old tab is closed and SUBMIT_DELAY_MS, only when the
//           VS Code window has the focus and a Claude tab is in front → claude-vscode.focus + Enter via PowerShell SendKeys
//           (hidden window; Claude Code has no submit command) → the pre-filled prompt is sent.
//   /ping → only writes the log (install check)
// Every call is logged to <workspace>/.tmp/autoclear.log (last LOG_KEEP lines kept).
const vscode = require('vscode');
const fs = require('fs');
const path = require('path');

const CLOSE_DELAY_MS = 1000;
const SUBMIT_DELAY_MS = 1500;  // new panel loaded with its pre-filled prompt
const childProcess = require('child_process');
const LOG_KEEP = 200;

function workspaceRoot() {
    const folders = vscode.workspace.workspaceFolders;
    return folders && folders.length ? folders[0].uri.fsPath : '';
}

function log(text) {
    const root = workspaceRoot();
    if (!root) {
        return;
    }
    try {
        const file = path.join(root, '.tmp', 'autoclear.log');
        fs.appendFileSync(file, new Date().toISOString() + ' ' + text + '\n');
        const lines = fs.readFileSync(file, 'utf8').split('\n');
        if (lines.length > LOG_KEEP * 1.5) {  // rotate in batches, not on every call
            fs.writeFileSync(file, lines.slice(-LOG_KEEP - 1).join('\n'));
        }
    } catch (e) {
        // log is best effort
    }
}

function samePath(a, b) {
    const norm = function (p) { return path.resolve(p).replace(/[\\/]+$/, '').toLowerCase(); };
    return !!a && !!b && norm(a) === norm(b);
}

function isClaudeTab(tab) {
    return tab && tab.input instanceof vscode.TabInputWebview && tab.input.viewType.indexOf('claudeVSCodePanel') !== -1;
}

// Tab label = session title, cut with "…" when long
function labelMatches(label, title) {
    if (!label || !title) {
        return false;
    }
    if (label === title) {
        return true;
    }
    const cut = label.replace(/(…|\.\.\.)$/, '');
    return cut !== label && cut.length > 0 && title.indexOf(cut) === 0;
}

function claudeTabsTitled(title) {
    const found = [];
    vscode.window.tabGroups.all.forEach(function (g) {
        g.tabs.forEach(function (t) {
            if (isClaudeTab(t) && labelMatches(t.label, title)) {
                found.push(t);
            }
        });
    });
    return found;
}

function isInFront(tab) {
    return tab.isActive && tab.group === vscode.window.tabGroups.activeTabGroup;
}

function sleep(ms) {
    return new Promise(function (resolve) { setTimeout(resolve, ms); });
}

// Enter into the focused Claude input; skipped when the user switched window / tab meanwhile
async function submit() {
    await sleep(SUBMIT_DELAY_MS);
    const tab = vscode.window.tabGroups.activeTabGroup.activeTab;
    if (!vscode.window.state.focused || !isClaudeTab(tab)) {
        log('submit: skipped (window not focused or no Claude tab in front)');
        return;
    }
    await vscode.commands.executeCommand('claude-vscode.focus');
    await sleep(200);
    childProcess.execFile('powershell.exe', ['-NoProfile', '-NonInteractive', '-Command',
        "(New-Object -ComObject WScript.Shell).SendKeys('~')"], { windowsHide: true }, function (err) {
        log(err ? 'submit: error ' + err.message : 'submit: Enter sent');
    });
}

function describeTabs() {
    return vscode.window.tabGroups.all.map(function (g) {
        return g.viewColumn + ':[' + g.tabs.map(function (t, i) {
            return i + (t.isActive ? '*' : '') + (isClaudeTab(t) ? 'C' : '') + '"' + t.label + '"';
        }).join(', ') + ']';
    }).join(' ');
}

// Clear not done: no handoff for a later new chat, let the hook try again on a later Stop of that session
function cancel(ws, session, reason) {
    log('run: skipped (' + reason + ')');
    if (!ws) {
        return;
    }
    try {
        fs.unlinkSync(path.join(ws, '.tmp', 'auto_clear.flag'));
    } catch (e) {
        // no flag
    }
    if (!session) {
        return;
    }
    try {
        const file = path.join(ws, '.tmp', 'auto_clear_done.json');
        const done = JSON.parse(fs.readFileSync(file, 'utf8'));
        fs.writeFileSync(file, JSON.stringify(done.filter(function (s) { return s !== session; })));
    } catch (e) {
        // no done list
    }
}

exports.activate = function (context) {
    context.subscriptions.push(vscode.window.registerUriHandler({
        handleUri: async function (uri) {
            if (uri.path === '/ping') {
                log('ping');
                return;
            }
            if (uri.path !== '/run') {
                return;
            }
            const q = new URLSearchParams(uri.query);
            const title = q.get('title') || '';
            const session = q.get('session') || '';
            const ws = q.get('ws') || '';
            const prompt = q.get('prompt') || '';
            try {
                log('run: title "' + title + '" session ' + session + ' before ' + describeTabs());
                if (ws && !samePath(ws, workspaceRoot())) {
                    cancel(ws, session, 'other window: ' + workspaceRoot());
                    return;
                }
                const matches = claudeTabsTitled(title);
                if (matches.length !== 1) {
                    cancel(ws, session, matches.length + ' Claude tab(s) titled like the session');
                    return;
                }
                if (!isInFront(matches[0])) {
                    cancel(ws, session, 'session tab "' + matches[0].label + '" not in front');
                    return;
                }
                const label = matches[0].label;
                if (prompt) {
                    // new Claude tab with the prompt pre-filled in its input (same handler as vscode://anthropic.claude-code/open?prompt=)
                    await vscode.commands.executeCommand('claude-vscode.primaryEditor.open', undefined, prompt);
                    log('run: primaryEditor.open ok (prompt)');
                } else {
                    await vscode.commands.executeCommand('claude-vscode.newConversation');
                    log('run: newConversation ok');
                }
                // let the Stop hook of the old session finish before its tab goes away
                await new Promise(function (resolve) { setTimeout(resolve, CLOSE_DELAY_MS); });
                log('run: after  ' + describeTabs());
                const old = claudeTabsTitled(title).filter(function (t) { return t.label === label && !t.isActive; });
                if (old.length === 1) {
                    await vscode.window.tabGroups.close(old[0]);
                    log('run: closed old tab "' + label + '"');
                } else {
                    log('run: old tab not closed (' + old.length + ' match)');
                }
                if (prompt && q.get('submit') === '1') {
                    await submit();
                }
            } catch (e) {
                log('run: error ' + e.message);
                vscode.window.showErrorMessage('Claude Auto Clear: ' + e.message);
            }
        }
    }));
};

exports.deactivate = function () {};
