"""Checks before reporting done (skill /verify): PromptClever core + the project's plugin.

  python .claude/promptclever/skills/verify/scripts/verify.py              # changed files of every repo (root, core, config `verify.repos`)
  python .claude/promptclever/skills/verify/scripts/verify.py <file> ...   # only these files (whole file = "added")
  python .claude/promptclever/skills/verify/scripts/verify.py --touched <file> ...  # changed files among these (Stop hook)

Core checks: rules of .claude/rules.json (use "verify") on ADDED lines only (old code is not reported) + its selftest,
UTF-8 BOM (config `verify.bom_suffixes`), tools index (every project / core tool named in CLAUDE.md, a .claude/rules/ rule or its folder's README.md, every skill script in
its skill), docs sync (W: a changed hook / tool / skill script / agent named by a .md none of which changed with it),
pc-naming (W), stale paths (W). Project checks: the plugin of config `verify.plugin` (a .py with init / pre / per_file /
after_files / post / POST_LABEL; see .claude/tools/verify_project.py), run at fixed points of the output order.
Exit 1 when a check fails. Warnings (W) do not fail. A failing check prints the tool / command that fixes it.
"""
import importlib.util
import pathlib
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

sys.stdout.reconfigure(encoding='utf-8')
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[3] / 'tools'))
import pc_config  # noqa: E402  project root, .claude/promptclever.json, repos
ROOT = pc_config.ROOT
CORE = pc_config.CORE
SKIP = re.compile(pc_config.get('verify.skip', r'(^|/)(node_modules|\.tmp|\.claude)/'))
INFRA = re.compile(r'(^|/)\.claude/(?!codebase/)')  # dropped by SKIP from app checks; still php -l + rules scoped to .claude
BOM_SUFFIXES = tuple(pc_config.get('verify.bom_suffixes', []))

sys.path.insert(0, str(pathlib.Path(__file__).parent))
from rules_lib import load_rules, match_rules, selftest  # noqa: E402  patterns: .claude/rules.json (use "verify")


class _NoPlugin:
    POST_LABEL = ''

    def init(self, core): pass
    def pre(self, files, infra): return 0
    def per_file(self, p, added, relpath, in_infra): return 0, 0
    def after_files(self): pass
    def post(self, files): return 0, 0


def load_plugin():
    rel = pc_config.get('verify.plugin')
    if not rel or not (ROOT / rel).is_file():
        return _NoPlugin()
    spec = importlib.util.spec_from_file_location('verify_plugin', ROOT / rel)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _run(cmd, cwd):
    p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding='utf-8', errors='replace')
    return p.returncode, (p.stdout + p.stderr).strip()


POOL = ThreadPoolExecutor(max_workers=8)
JOBS = {}


def spawn(cmd, cwd=ROOT):
    """Start a command in the background once (same cmd + cwd = same job); run() waits for it.
    Checks start every command up front (prefetch) and read the results in their usual order → same output, ~parallel time."""
    key = (tuple(str(c) for c in cmd), str(cwd))
    if key not in JOBS:
        JOBS[key] = POOL.submit(_run, cmd, cwd)
    return JOBS[key]


def run(cmd, cwd=ROOT):
    return spawn(cmd, cwd).result()


def repos():
    return pc_config.repos(pc_config.get('verify.repos', []))


def changed():
    """{abs path: set of added line numbers | None (whole file)}"""
    out = {}
    for repo in repos():
        spawn(['git', 'status', '--porcelain', '-uall'], repo)
        spawn(['git', 'diff', 'HEAD', '--unified=0', '--no-color'], repo)
    for repo in repos():
        _, st = run(['git', 'status', '--porcelain', '-uall'], repo)
        for line in st.splitlines():
            # run() strips the output: the first line may have lost the leading space of ' M' (columns shift by one)
            m = re.match(r'\s*(\S{1,2})\s+(.*)$', line)
            if not m:
                continue
            code, rel = m.group(1), m.group(2).strip().strip('"')
            if ' -> ' in rel:
                rel = rel.split(' -> ')[1]
            path = (repo / rel).resolve()
            if 'D' in code or not path.is_file():
                continue
            if any(r != repo and r.is_relative_to(repo) and path.is_relative_to(r) for r in repos()):
                continue  # files of a nested repo: read from that repo
            out[path] = None if code == '??' else set()
        _, diff = run(['git', 'diff', 'HEAD', '--unified=0', '--no-color'], repo)
        cur = None
        for line in diff.splitlines():
            if line.startswith('+++ b/'):
                cur = (repo / line[6:]).resolve()
            elif line.startswith('@@') and cur in out and out[cur] is not None:
                m = re.search(r'\+(\d+)(?:,(\d+))?', line)
                start, n = int(m.group(1)), int(m.group(2) or 1)
                out[cur].update(range(start, start + n))
    return out









def tools_index():
    """E per tool no agent can find: project tools (config `verify.tools_dirs`) and core tools named neither in
    CLAUDE.md nor in a rule of .claude/rules/ (a path-scoped rule loads it where it is needed) nor in the README.md
    of its folder (the full tool table, Read before first use),
    skill scripts (project + core skills) not named inside their skill."""
    errors = 0
    rules = sorted((ROOT / '.claude' / 'rules').glob('*.md'))
    claude_md = '\n'.join(p.read_text(encoding='utf-8') for p in [ROOT / 'CLAUDE.md', *rules])
    for d in [*pc_config.get('verify.tools_dirs', []), CORE.relative_to(ROOT).as_posix() + '/tools']:
        readme = ROOT / d / 'README.md'
        named = claude_md + (readme.read_text(encoding='utf-8') if readme.is_file() else '')
        for p in sorted((ROOT / d).glob('*')):
            if p.is_file() and p.name not in named:
                errors += 1
                print(f'E tools index: {d}/{p.name} not named in CLAUDE.md, a .claude/rules/ rule or {d}/README.md (when to use it)')
    for skill in [*sorted((ROOT / '.claude/skills').iterdir()), *sorted((CORE / 'skills').glob('*'))]:
        scripts = skill / 'scripts'
        if not scripts.is_dir():
            continue
        docs = [f for f in skill.rglob('*') if f.is_file() and '__pycache__' not in f.parts]
        for p in sorted(scripts.glob('*')):
            if not p.is_file() or not re.search(r'\.(py|php|js|mjs|sh)$', p.name):
                continue
            if not any(p.name in f.read_text(encoding='utf-8', errors='replace') for f in docs if f != p):
                errors += 1
                print(f'E tools index: {p.relative_to(ROOT).as_posix()} not named in {skill.name}/SKILL.md (when to run it)')
    return errors


def pc_naming(files):
    """W once, listing every changed entry directly under .claude/promptclever/{hooks,tools}/ not named pc_<snake_case>
    (file or folder). Rule: .claude/promptclever/README.md § Naming."""
    base = ROOT / '.claude' / 'promptclever'
    bad = set()
    for p in files:
        if not p.is_relative_to(base):
            continue
        parts = p.relative_to(base).parts
        if len(parts) < 2 or parts[0] not in ('hooks', 'tools') or '__pycache__' in parts or parts[1] in ('README.md', 'hooks.json'):
            continue
        if not re.fullmatch(r'pc_[a-z0-9_]+(\.[a-z]+)?', parts[1]):
            bad.add(f'{parts[0]}/{parts[1]}')
    if bad:
        print(f'W pc-naming: {len(bad)} PromptClever entr(ies) not named pc_<snake_case>: '
              + ', '.join(sorted(bad)) + ' (.claude/promptclever/README.md § Naming)')
    return 1 if bad else 0


def docs_sync(files, docs_changed):
    """W per changed hook / tool / skill script / agent file when docs name it but none of them changed with it
    (CLAUDE.md, CLAUDE-ABOUT.md, .claude/**/*.md except generated rules/). Stop hook asks once to update them."""
    infra = [p for p in files if p.is_relative_to(ROOT) and p.suffix in ('.py', '.php', '.js', '.mjs', '.sh', '.md')
             and re.match(r'(\.claude/(hooks|tools|agents|skills/[^/]+/scripts)|\.claude/promptclever/(hooks|tools|skills/[^/]+/scripts))/', p.relative_to(ROOT).as_posix())]
    if not infra:
        return 0
    docs = [ROOT / 'CLAUDE.md', ROOT / 'CLAUDE-ABOUT.md']
    docs += [p for p in (ROOT / '.claude').rglob('*.md') if 'rules' not in p.relative_to(ROOT / '.claude').parts[:1]]
    docs += [p for p in (ROOT / '.claude' / 'promptclever').rglob('*.md') if '.git' not in p.parts]
    text = {d: d.read_text(encoding='utf-8', errors='replace') for d in docs if d.is_file()}
    warnings = 0
    for p in infra:
        if p.name == 'README.md':
            continue  # a README is itself the doc of its folder; its bare name is in every doc
        naming = [d for d, t in text.items() if d != p and p.name in t]
        if naming and not any(d.resolve() in docs_changed for d in naming):
            warnings += 1
            print(f'W docs-sync: {p.relative_to(ROOT).as_posix()} changed, docs naming it unchanged: '
                  + ', '.join(d.relative_to(ROOT).as_posix() for d in naming)
                  + ' → update them if its behavior / options / output changed'
                  + ('; CLAUDE-ABOUT.md only if its role changed (no options / thresholds there)'
                     if any(d.name == 'CLAUDE-ABOUT.md' for d in naming) else ''))
    return warnings


PATH_TOKEN = re.compile(r'(?<![\w/.$-])((?:' + '|'.join([*map(re.escape, pc_config.get('verify.path_dirs', [])), r'\.claude', 'promptclever'])
                        + r')/[\w./-]*\w'
                        r'\.(?:php|py|md|json|sql|html|twig|js|css|txt|sh|ps1|xml))(?![\w/-])')
DOC_EXT = ('.md', '.json', '.py', '.php', '.sh')
DOC_SKIP = re.compile(r'(^|/)(' + '|'.join([*map(re.escape, pc_config.get('verify.doc_skip', [])), '__pycache__', r'\.tmp']) + ')/')


def doc_files():
    """CLAUDE.md, CLAUDE-ABOUT.md + .claude/** docs / config / infra code (not the generated codebase map)."""
    out = [ROOT / n for n in ('CLAUDE.md', 'CLAUDE-ABOUT.md') if (ROOT / n).is_file()]
    return out + [p for p in (ROOT / '.claude').rglob('*') if p.suffix in DOC_EXT and p.is_file()
                  and not DOC_SKIP.search(p.relative_to(ROOT).as_posix())]


def stale_paths(files):
    """W stale-path: (b) a file git sees deleted / renamed away (every repo) still named in doc_files(), with the
    same-name file git sees new as its likely new place (a move); (a) an added line of a changed CLAUDE*.md /
    .claude file naming a repo path that does not exist. `where.py <name>` lists every line naming a file."""
    gone, new = set(), {}
    for repo in repos():
        base = '' if repo == ROOT else repo.relative_to(ROOT).as_posix() + '/'
        _, st = run(['git', 'status', '--porcelain', '-uall'], repo)
        for line in st.splitlines():
            # run() strips the output: the first line may have lost the leading space of ' M' (columns shift by one)
            m = re.match(r'\s*(\S{1,2})\s+(.*)$', line)
            if not m:
                continue
            code, rel = m.group(1), m.group(2).strip().strip('"')
            if ' -> ' in rel:
                old, rel = rel.split(' -> ', 1)
                gone.add(base + old)
            if 'D' in code:
                gone.add(base + rel)
            elif '?' in code or 'A' in code or 'R' in code:
                new.setdefault(rel.rsplit('/', 1)[-1], set()).add(base + rel)
    warnings = 0
    if gone:
        text = {d: d.read_text(encoding='utf-8', errors='replace') for d in doc_files()}
        for g in sorted(gone):
            rx = re.compile(r'(?<![\w/.-])' + re.escape(g) + r'(?![\w/-])')
            hits = [f'{d.relative_to(ROOT).as_posix()}:{i}' for d, t in text.items() if g in t
                    for i, ln in enumerate(t.splitlines(), 1) if rx.search(ln)]
            if hits:
                warnings += 1
                name = g.rsplit('/', 1)[-1]
                moved = sorted(n for n in new.get(name, ()) if n != g)
                print(f"W [stale-path] {g} deleted" + (f" (moved to {', '.join(moved[:3])}?)" if moved else '')
                      + f" but still named at {', '.join(hits[:8])}" + (' …' if len(hits) > 8 else '')
                      + f' → where.py {name}')
    missing = []
    for p, added in files.items():
        rel = p.relative_to(ROOT).as_posix() if p.is_relative_to(ROOT) else ''
        if not rel or p.suffix not in DOC_EXT or DOC_SKIP.search(rel) or not (rel.startswith('.claude/') or p.name.startswith('CLAUDE')):
            continue
        try:
            lines = p.read_text(encoding='utf-8', errors='replace').splitlines()
        except OSError:
            continue
        for i, ln in enumerate(lines, 1):
            if added is not None and i not in added:
                continue
            missing += [(rel, i, tok) for tok in PATH_TOKEN.findall(ln) if tok not in gone and not (ROOT / tok).exists()]
    if missing:  # gitignored paths (per-machine .claude/local.json, generated files) are absent on purpose
        res = subprocess.run(['git', 'check-ignore', '--stdin'], capture_output=True, cwd=str(ROOT),
                             input=''.join(t + '\n' for t in {t for _, _, t in missing}).encode())  # bytes: text mode sends \r\n on Windows
        ignored = set(res.stdout.decode('utf-8', 'replace').split())
        for rel, i, tok in missing:
            if tok not in ignored:
                warnings += 1
                print(f'W {rel}:{i}: [stale-path] {tok} does not exist → where.py {tok.rsplit("/", 1)[-1]} (moved?) or fix the path')
    return warnings


def main():
    if sys.argv[1:2] == ['--touched']:
        # Stop hook: changed files limited to the ones edited in the session, still added lines only
        touched = {pathlib.Path(f).resolve() for f in sys.argv[2:]}
        chg = changed()
        files = {p: l for p, l in chg.items() if p in touched}
    elif len(sys.argv) > 1:
        files = chg = {pathlib.Path(f).resolve(): None for f in sys.argv[1:]}
    else:
        files = chg = changed()
    # docs_sync works on .claude/ too (SKIP drops it from the code checks); a doc counts as updated when git sees it changed
    all_files, docs_changed, raw = set(files), set(chg), files
    files = {p: l for p, l in files.items() if not SKIP.search(p.as_posix())}
    infra = {p: l for p, l in raw.items() if INFRA.search(p.as_posix()) and '__pycache__' not in p.parts}
    errors = warnings = 0

    project = load_plugin()
    project.init(sys.modules[__name__])
    print(f'== {len(files)} changed file(s), {len(infra)} in .claude/')
    errors += project.pre(files, infra)
    for e in selftest():
        errors += 1
        print('E rules.json', e)
    rules = load_rules('verify')
    infra_rules = [r for r in rules if 'claude' in r.get('scope', '')]  # app rules on .claude tools = noise (smoke.php names the patterns)

    for p, added in [*files.items(), *infra.items()]:
        posix = p.as_posix()
        try:
            lines = p.read_text(encoding='utf-8').splitlines()
        except (UnicodeDecodeError, OSError):
            continue
        if p.suffix in BOM_SUFFIXES and p.read_bytes()[:3] == b'\xef\xbb\xbf':
            errors += 1
            print(f'E {posix}: UTF-8 BOM')
        relpath = p.relative_to(ROOT).as_posix() if p.is_relative_to(ROOT) else posix
        for i, text in enumerate(lines, 1):
            if added is not None and i not in added:
                continue
            for r in match_rules(infra_rules if p in infra else rules, relpath, text):
                print(f"{r['level']} {relpath}:{i}: [{r['id']}] {r['msg']} ({r.get('doc', '-')})")
                if r['level'] == 'E':
                    errors += 1
                else:
                    warnings += 1
        e, w = project.per_file(p, added, relpath, p in infra)
        errors += e
        warnings += w
    project.after_files()

    e, w = project.post(files)
    errors += e
    warnings += w
    errors += tools_index()
    warnings += docs_sync(all_files, docs_changed)
    warnings += pc_naming(all_files)
    warnings += stale_paths(raw)
    print('-- ' + (project.POST_LABEL + ', ' if project.POST_LABEL else '') + 'tools index, docs sync, pc naming, stale paths')

    print(f'== {errors} error(s), {warnings} warning(s)')
    sys.exit(1 if errors else 0)


if __name__ == '__main__':
    main()
