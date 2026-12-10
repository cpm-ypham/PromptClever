"""Plain text for views that neither render markdown nor keep runs of spaces (Claude Code hook messages).

Markdown tables and space-aligned tables (≥ 2 lines of ≥ 3 cells split by 2+ spaces) are redrawn as `a │ b │ c`
rows padded with figure / punctuation / hair spaces (never collapsed) to the real advance widths of the UI font
(Segoe UI Italic: the VS Code hook message font, measured 2026-12-10); no PIL / font → widths estimated.
`**` is dropped. First column left-aligned, numeric columns right-aligned.

  from pc_plain import to_plain, box          # import only
  python .claude/promptclever/tools/pc_plain.py < text   # filter: stdin → plain stdout
"""
import re
import sys
from pathlib import Path

FIG, PUNCT, HAIR = '\u2007', '\u2008', '\u200a'  # digit / '.' / hair width
UI_FONTS = ('C:/Windows/Fonts/segoeuii.ttf', 'C:/Windows/Fonts/segoeui.ttf')
NUM = re.compile(r'^[-+$~≈]*\d[\d.,:/]*\s*(%|[kKMGB]B?|ms|s|h|m|d|x|×)?$')
MD_SEP = re.compile(r'^\|?[\s:|-]+\|?$')
_font = None


def ui_font():
    global _font
    if _font is None:
        _font = False
        try:
            from PIL import ImageFont
            for p in UI_FONTS:
                if Path(p).is_file():
                    _font = ImageFont.truetype(p, 200)
                    break
        except Exception:  # noqa: BLE001  no PIL / unreadable font → estimate
            pass
    return _font


def text_width(s):
    """Width of s in digit widths (exact from the UI font when available, else estimated)."""
    f = ui_font()
    if f:
        return f.getlength(s) / f.getlength('0')
    w = 0.0
    for ch in s:
        c = ch.lower()
        if ch.isdigit() or ch in ('$', FIG):
            w += 1
        elif ch in '.,' or ch == PUNCT:
            w += 0.45
        elif c in 'iljtrf' or ch in '()/ ':
            w += 0.55
        elif c in 'mw':
            w += 1.5
        elif ch.isupper():
            w += 1.1
        else:
            w += 0.9
    return w


def pad(s, width, left):
    """s padded to width (digit widths) with figure + punctuation (+ hair) spaces."""
    need = max(0.0, width - text_width(s))
    fill = FIG * int(need)
    rest = need - int(need)
    if ui_font():
        pw, hw = text_width(PUNCT), text_width(HAIR)
        fill += PUNCT * int(rest / pw)
        fill += HAIR * round((rest - int(rest / pw) * pw) / hw) if hw > 0 else ''
    else:
        fill += PUNCT * round(rest / 0.45)
    return s + fill if left else fill + s


def box(grid, right=None):
    """Rows of `a │ b │ c`; grid[0] = header. right[i] True → column i right-aligned (default: numeric columns)."""
    n = max(len(r) for r in grid)
    grid = [list(r) + [''] * (n - len(r)) for r in grid]
    if right is None:
        right = [i > 0 and sum(bool(NUM.match(r[i])) for r in grid[1:]) * 2 > sum(bool(r[i]) for r in grid[1:])
                 for i in range(n)]
    w = [max(text_width(r[i]) for r in grid) for i in range(n)]
    return [' │ '.join(pad(c, w[i], not right[i]) for i, c in enumerate(r)).rstrip(FIG + PUNCT + HAIR) for r in grid]


def _md_cells(line):
    return [c.strip() for c in line.strip().strip('|').split('|')]


def _spaced_cells(line):
    return [c for c in re.split(r' {2,}', line.strip()) if c]


def _fixed_width(lines):
    """Cells of a space-aligned block cut at the character columns that are blank in every line
    (so a header 'p90 tok/call' over two right-aligned columns still splits)."""
    lines = [ln.replace('\t', '    ') for ln in lines]
    width = max(len(ln) for ln in lines)
    blank = [all(x >= len(ln) or ln[x] == ' ' for ln in lines) for x in range(width)]
    spans, x = [], 0
    while x < width:
        if blank[x]:
            x += 1
            continue
        start = x
        while x < width and not blank[x]:
            x += 1
        spans.append((start, x))
    rows = [[ln[a:b].strip() for a, b in spans] for ln in lines]
    # a span with text only in the header ('used w/o hint' over a right-aligned column) joins the next span
    for k in range(len(spans) - 2, -1, -1):
        if not any(r[k] for r in rows[1:]):
            for r in rows:
                r[k:k + 2] = [' '.join(c for c in r[k:k + 2] if c)]
    return rows


def to_plain(text):
    lines, out, i = text.split('\n'), [], 0
    while i < len(lines):
        if lines[i].lstrip().startswith('|'):
            j = i
            while j < len(lines) and lines[j].lstrip().startswith('|'):
                j += 1
            out += box([_md_cells(ln) for ln in lines[i:j] if not MD_SEP.match(ln.strip())])
            i = j
            continue
        j = i
        while j < len(lines) and len(_spaced_cells(lines[j])) >= 3 and not lines[j].lstrip().startswith(('- ', '* ')):
            j += 1
        if j - i >= 2:
            out += box(_fixed_width(lines[i:j]))
            i = j
            continue
        out.append(lines[i])
        i += 1
    return '\n'.join(out).replace('**', '')


if __name__ == '__main__':
    sys.stdout.buffer.write(to_plain(sys.stdin.buffer.read().decode('utf-8', 'replace')).encode('utf-8'))
