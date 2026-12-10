"""Run one PromptClever hook / tool (own git repo at .claude/promptclever, may be absent) from settings.json.
Source: .claude/promptclever/install/.claude/hooks/promptclever-run.py, put in place by tools/pc_setup.py.
  python -S .claude/hooks/promptclever-run.py <path under .claude/promptclever> [args…]
Missing core (repo cloned without it) -> exit 0 silently, so its hooks are skipped instead of failing
(a missing script makes python exit 2, which blocks the tool / Stop).
Present -> runs the script in this process: same argv, stdin, stdout, exit code. A script whose name is a free module
name runs from its cached bytecode (__pycache__, run_module) instead of being compiled on every call (~5 ms for a
400-line hook); os.path, not pathlib, keeps start-up light. Env PROMPTCLEVER_CORE = core folder (tests).
Env PC_SKIP = `all` or script names (`pc_shell,pc_router`) -> those exit 0 silently (arms of tools/pc_abbench.py)."""
import os
import runpy
import sys

if len(sys.argv) < 2:
    sys.exit(0)
if os.environ.get('PC_SKIP'):
    _base = os.path.splitext(os.path.basename(sys.argv[1]))[0]
    if {s.strip() for s in os.environ['PC_SKIP'].split(',')} & {'all', _base, _base + '.py'}:
        sys.exit(0)
core = os.environ.get('PROMPTCLEVER_CORE') or os.path.join(
    os.path.dirname(os.path.dirname(os.path.realpath(__file__))), 'promptclever')
script = os.path.join(core, *sys.argv[1].replace('\\', '/').split('/'))
if not os.path.isfile(script):
    sys.exit(0)
sys.argv = [script] + sys.argv[2:]
sys.path[0] = os.path.dirname(script)
name, ext = os.path.splitext(os.path.basename(script))
if ext == '.py' and name.isidentifier() and name not in sys.modules and name not in sys.builtin_module_names:
    runpy.run_module(name, run_name='__main__', alter_sys=True)
else:
    runpy.run_path(script, run_name='__main__')
