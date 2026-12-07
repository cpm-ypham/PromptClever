"""Fixture tests of the PromptClever hooks and installer: functional result + latency (P95) per hook.

Every run builds a throwaway project in a temp folder (its own copy of this core, its own .claude/promptclever.json,
its own Claude Code config dir via CLAUDE_CONFIG_DIR), so a test never reads the user's transcripts, credentials or
project, and runs the same on Windows, Linux and macOS (CI: .github/workflows/test.yml).

  python tests/run.py                     # all fixtures + installer cases
  python tests/run.py --only scope        # fixture files / case names containing the text
  python tests/run.py --runs 7            # timing runs per case (P95 of them; default 5)
  python tests/run.py --strict-latency    # a P95 over its budget fails the run (default: reported only)
  python tests/run.py --json out.json     # machine-readable results (metrics / dashboard)

Fixture file tests/fixtures/<name>.json = list of cases:
  {"name", "hook": "hooks/pc_shell.py [args]", "budget": "normal|fs|code|stop",
   "config": {…merged into promptclever.json}, "files": {"rel/path": "text"},
   "transcript": [rows] (written to a .jsonl, its path set as payload.transcript_path),
   "subagent": {"id", "rows", "via": "path" | "agent_id"} (subagent transcript next to it; payload gets its path or agent_id),
   "payload": {…hook stdin}, "expect": {…}}
expect: exit (default 0) · decision "deny" | "ask" | null (= no permissionDecision) · silent true (no stdout) ·
  contains / not_contains [texts of stdout] · context [texts of additionalContext] · files {rel: text it must contain}
A case also fails on a Traceback in stderr or a stdout starting with "{" that is not JSON (Claude Code drops it).
Latency budgets (ms, P95; config tests.budgets overrides): normal 50 · fs 150 · code 300 · stop 2000.
Python start-up alone is ~20-40 ms (Windows more), counted in every hook's time as Claude Code runs it.
Exit 1 on any failure.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.stdout.reconfigure(encoding='utf-8', errors='replace')

CORE = Path(__file__).resolve().parents[1]
FIXTURES = CORE / 'tests' / 'fixtures'
BUDGETS = {'normal': 50, 'fs': 150, 'code': 300, 'stop': 2000}
SKIP = shutil.ignore_patterns('.git', '__pycache__', 'node_modules', 'tests', '*.vsix', '*.xlsx', '~$*')


def p95(values):
    s = sorted(values)
    return s[min(len(s) - 1, int(round(0.95 * (len(s) - 1))))]


def deep_merge(dst, src):
    for k, v in src.items():
        if isinstance(v, dict) and isinstance(dst.get(k), dict):
            deep_merge(dst[k], v)
        else:
            dst[k] = v
    return dst


class Project:
    """Temp project: <tmp>/proj/.claude/promptclever (core copy) + <tmp>/claude (CLAUDE_CONFIG_DIR)."""

    def __init__(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='pc-test-'))
        self.root = self.tmp / 'proj'
        self.core = self.root / '.claude' / 'promptclever'
        shutil.copytree(CORE, self.core, ignore=SKIP)
        self.config_dir = self.tmp / 'claude'
        self.config_dir.mkdir()
        self.base_config = json.loads((CORE / 'install' / '.claude' / 'promptclever.json').read_text(encoding='utf-8'))

    def env(self):
        env = dict(os.environ, CLAUDE_PROJECT_DIR=str(self.root), CLAUDE_CONFIG_DIR=str(self.config_dir),
                   PYTHONIOENCODING='utf-8', CLAUDE_HOOK_TEST='1')
        env.pop('PYTHONPATH', None)
        return env

    def prepare(self, case):
        """Fresh project state for one case: config, files, transcript, .tmp emptied."""
        shutil.rmtree(self.root / '.tmp', ignore_errors=True)
        shutil.rmtree(self.tmp / 'transcript', ignore_errors=True)
        cfg = deep_merge(json.loads(json.dumps(self.base_config)), case.get('config') or {})
        (self.root / '.claude' / 'promptclever.json').write_text(json.dumps(cfg), encoding='utf-8')
        for rel, text in (case.get('files') or {}).items():
            p = self.root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text, encoding='utf-8')
        payload = json.loads(json.dumps(case.get('payload') or {}).replace('{ROOT}', self.root.as_posix()))
        payload.setdefault('session_id', 'test-' + case['name'].replace(' ', '-')[:30])
        payload.setdefault('cwd', str(self.root))
        if 'transcript' in case:
            t = self.tmp / 'transcript.jsonl'
            # compact separators like Claude Code writes them (readers pre-filter lines on '"type":"user"')
            t.write_text(''.join(json.dumps(r, ensure_ascii=False, separators=(',', ':')) + '\n'
                                 for r in case['transcript']), encoding='utf-8')
            payload['transcript_path'] = str(t)
        sub = case.get('subagent')  # {"id", "rows", "via": "path" (own transcript) | "agent_id" (session transcript)}
        if sub:
            s = self.tmp / 'transcript' / 'subagents' / f'agent-{sub["id"]}.jsonl'
            s.parent.mkdir(parents=True, exist_ok=True)
            s.write_text(''.join(json.dumps(r, ensure_ascii=False, separators=(',', ':')) + '\n'
                                 for r in sub['rows']), encoding='utf-8')
            if sub.get('via', 'path') == 'path':
                payload['transcript_path'] = str(s)
            else:
                payload['agent_id'] = sub['id']
        return json.dumps(payload, ensure_ascii=False).encode('utf-8')

    def run(self, hook, raw):
        parts = hook.split()
        # through the runner of settings.json, as in a session (bytecode cache, its start-up counted)
        argv = [sys.executable, '-S', str(self.core / 'install' / '.claude' / 'hooks' / 'promptclever-run.py')] + parts
        t0 = time.perf_counter()
        r = subprocess.run(argv, input=raw, capture_output=True, env={**self.env(), 'PROMPTCLEVER_CORE': str(self.core)},
                           cwd=str(self.root), timeout=120)
        ms = (time.perf_counter() - t0) * 1000
        return r.returncode, r.stdout.decode('utf-8', 'replace'), r.stderr.decode('utf-8', 'replace'), ms

    def close(self):
        shutil.rmtree(self.tmp, ignore_errors=True)


def check(case, code, out, err, root):
    exp = case.get('expect') or {}
    bad = []
    if code != exp.get('exit', 0):
        bad.append(f'exit {code} (want {exp.get("exit", 0)})')
    if 'Traceback' in err:
        bad.append('Traceback: ' + err.strip().splitlines()[-1][:160])
    data = {}
    text = out.strip()
    if text.startswith('{'):
        try:
            data = json.loads(text)
        except ValueError:
            bad.append('stdout starts with { but is not JSON')
    spec = data.get('hookSpecificOutput') or {}
    if 'decision' in exp and spec.get('permissionDecision') != exp['decision']:
        bad.append(f'decision {spec.get("permissionDecision")!r} (want {exp["decision"]!r})')
    if exp.get('silent') and text:
        bad.append('output where silence expected: ' + text[:120])
    for s in exp.get('contains', []):
        if s not in out:
            bad.append(f'missing text {s!r}')
    for s in exp.get('not_contains', []):
        if s in out:
            bad.append(f'unexpected text {s!r}')
    for s in exp.get('context', []):
        if s not in (spec.get('additionalContext') or ''):
            bad.append(f'additionalContext lacks {s!r}')
    for rel, s in (exp.get('files') or {}).items():
        p = root / rel
        if not p.is_file() or s not in p.read_text(encoding='utf-8', errors='replace'):
            bad.append(f'{rel} lacks {s!r}')
    return bad


def run_fixtures(only, runs, budgets):
    results = []
    proj = Project()
    try:
        for fx in sorted(FIXTURES.glob('*.json')):
            for case in json.loads(fx.read_text(encoding='utf-8')):
                name = f'{fx.stem}: {case["name"]}'
                if only and only not in name:
                    continue
                times, bad = [], []
                for i in range(max(1, runs)):
                    raw = proj.prepare(case)
                    code, out, err, ms = proj.run(case['hook'], raw)
                    times.append(ms)
                    if i == 0:
                        bad = check(case, code, out, err, proj.root)
                budget = budgets.get(case.get('budget', 'normal'), budgets['normal'])
                results.append({'name': name, 'hook': case['hook'], 'ok': not bad, 'problems': bad,
                                'p95_ms': round(p95(times)), 'budget': case.get('budget', 'normal'),
                                'budget_ms': budget, 'slow': p95(times) > budget})
    finally:
        proj.close()
    return results


def setup_cases(only):
    """Installer: install into an empty project, idempotent rerun, preflight on broken JSON, rollback."""
    if only and only not in 'setup':
        return []
    out = []

    def case(name, fn):
        proj = Project()
        try:
            bad = fn(proj)
        except Exception as e:  # a crash of the case itself
            bad = [f'{type(e).__name__}: {e}']
        finally:
            proj.close()
        out.append({'name': f'setup: {name}', 'hook': 'tools/pc_setup.py', 'ok': not bad, 'problems': bad,
                    'p95_ms': 0, 'budget': '-', 'budget_ms': 0, 'slow': False})

    def install(proj, *args):
        return proj.run('tools/pc_setup.py ' + ' '.join(args), b'')

    def fresh(proj):
        code, out_, err, _ = install(proj, '--install')
        bad = [] if code == 0 else [f'install exit {code}: {(out_ + err)[-200:]}']
        s = json.loads((proj.root / '.claude' / 'settings.json').read_text(encoding='utf-8'))
        if 'PreToolUse' not in s.get('hooks', {}):
            bad.append('settings.json has no PreToolUse hooks')
        if '/.tmp/' not in (proj.root / '.gitignore').read_text(encoding='utf-8'):
            bad.append('.gitignore lacks /.tmp/')
        if not list((proj.root / '.tmp' / 'pc_setup-backup').glob('*/manifest.json')):
            bad.append('no backup written before the install')
        code, out_, _, _ = install(proj, '--check')
        if code != 0:
            bad.append('--check after install not clean: ' + out_.strip()[-200:])
        return bad

    def keeps_user_settings(proj):
        st = proj.root / '.claude' / 'settings.json'
        st.write_text(json.dumps({'model': 'x', 'hooks': {}, 'statusLine': {'type': 'command', 'command': 'mine'}}),
                      encoding='utf-8')
        install(proj, '--install')
        s = json.loads(st.read_text(encoding='utf-8'))
        return [] if s.get('model') == 'x' and s['statusLine']['command'] == 'mine' else ['user settings changed']

    def broken_json(proj):
        st = proj.root / '.claude' / 'settings.json'
        st.write_text('{ not json', encoding='utf-8')
        code, out_, _, _ = install(proj, '--install')
        bad = [] if code == 2 and 'error:' in out_ else [f'exit {code}, want 2 with error: line']
        if st.read_text(encoding='utf-8') != '{ not json':
            bad.append('broken settings.json was overwritten')
        if (proj.root / '.gitignore').exists():
            bad.append('.gitignore written although preflight failed')
        return bad

    def manual_rollback(proj):
        gi = proj.root / '.gitignore'
        gi.write_text('node_modules/\n', encoding='utf-8')
        install(proj, '--install')
        code, out_, _, _ = install(proj, '--rollback')
        bad = [] if code == 0 else [f'rollback exit {code}: {out_.strip()}']
        if gi.read_text(encoding='utf-8') != 'node_modules/\n':
            bad.append('.gitignore not restored')
        if (proj.root / '.claude' / 'settings.json').exists():
            bad.append('settings.json created by the install not removed')
        return bad

    def auto_report_only(proj):
        cfg = proj.root / '.claude' / 'promptclever.json'
        if cfg.is_file():
            cfg.unlink()
        st = proj.root / '.claude' / 'settings.json'
        before = st.read_text(encoding='utf-8') if st.is_file() else None
        code, out_, err, _ = install(proj, '--auto')
        bad = [] if code == 0 else [f'--auto exit {code}: {(out_ + err)[-200:]}']
        if 'nothing changed' not in out_:
            bad.append('--auto did not report: ' + out_.strip()[-200:])
        if (st.read_text(encoding='utf-8') if st.is_file() else None) != before or cfg.is_file():
            bad.append('--auto without setup.auto_write changed the project')
        cfg.write_text(json.dumps({'setup': {'auto_write': True}}), encoding='utf-8')
        code, out_, err, _ = install(proj, '--auto')
        if code != 0 or not st.is_file() or 'PreToolUse' not in json.loads(st.read_text(encoding='utf-8')).get('hooks', {}):
            bad.append(f'--auto with setup.auto_write did not install (exit {code}): {(out_ + err)[-200:]}')
        return bad

    for name, fn in (('--auto reports only unless setup.auto_write', auto_report_only),
                     ('fresh install + check', fresh), ('user settings kept', keeps_user_settings),
                     ('broken settings.json → nothing written', broken_json), ('--rollback restores', manual_rollback)):
        case(name, fn)
    return out


def main(argv):
    only = argv[argv.index('--only') + 1] if '--only' in argv else ''
    runs = int(argv[argv.index('--runs') + 1]) if '--runs' in argv else 5
    budgets = dict(BUDGETS)
    try:
        budgets.update(json.loads((CORE.parents[0] / 'promptclever.json').read_text(encoding='utf-8'))
                       .get('tests', {}).get('budgets', {}))
    except (OSError, ValueError):
        pass
    start = []
    for _ in range(max(3, runs)):
        t0 = time.perf_counter()
        subprocess.run([sys.executable, '-S', '-c', 'pass'])
        start.append((time.perf_counter() - t0) * 1000)
    print(f'python -S start-up on this machine: P95 {round(p95(start))} ms (part of every hook time below)')
    results = run_fixtures(only, runs, budgets) + setup_cases(only)
    failed = [r for r in results if not r['ok']]
    slow = [r for r in results if r['slow']]
    width = max((len(r['name']) for r in results), default=10)
    for r in results:
        mark = 'ok  ' if r['ok'] else 'FAIL'
        timing = f"{r['p95_ms']:>5} ms / {r['budget_ms']} {r['budget']}" + (' SLOW' if r['slow'] else '') if r['budget_ms'] else ''
        print(f"{mark} {r['name']:<{width}}  {timing}")
        for p in r['problems']:
            print(f'       - {p}')
    print(f'{len(results)} case(s), {len(failed)} failed, {len(slow)} over the latency budget (P95 of {runs} runs)')
    if '--json' in argv:
        Path(argv[argv.index('--json') + 1]).write_text(json.dumps(results, indent=1), encoding='utf-8')
    return 1 if failed or ('--strict-latency' in argv and slow) else 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
