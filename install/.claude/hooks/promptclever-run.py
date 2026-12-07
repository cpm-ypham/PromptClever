"""Run one PromptClever hook / tool (own git repo at .claude/promptclever, may be absent) from settings.json.
Source: .claude/promptclever/install/.claude/hooks/promptclever-run.py, put in place by tools/pc_setup.py.
  python -S .claude/hooks/promptclever-run.py <path under .claude/promptclever> [args…]
Missing core (repo cloned without it) -> exit 0 silently, so its hooks are skipped instead of failing
(a missing script makes python exit 2, which blocks the tool / Stop).
Present -> runs the script in this process: same argv, stdin, stdout, exit code."""
import pathlib, runpy, sys

if len(sys.argv) < 2:
    sys.exit(0)
script = pathlib.Path(__file__).resolve().parents[1] / 'promptclever' / sys.argv[1]
if not script.is_file():
    sys.exit(0)
sys.argv = [str(script)] + sys.argv[2:]
sys.path[0] = str(script.parent)
runpy.run_path(str(script), run_name='__main__')
