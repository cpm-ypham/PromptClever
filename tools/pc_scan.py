#!/usr/bin/env python
"""Scan a tree once into SQLite; report by folder / file type later without rescanning.

  python pc_scan.py scan   [--root DIR] [--exclude a,b] [--db FILE]   quick scan (seconds), replaces the DB
  python pc_scan.py report [prefix] [--top N]                          totals + file types of a folder ('' = all)
  python pc_scan.py dirs   [prefix] [--depth N]                        per sub-folder totals
  python pc_scan.py sql    "SELECT ..."                                free query (tables: meta, dirs, stats)
  python pc_scan.py recon  <module dir> [--force] [--full]             step-1 recon of one module, built once, cached
                                                                    in .tmp/recon/<module>.md (<=200 lines printed):
                                                                    tree 3 levels + LOC, composer/package, config KEYS
                                                                    (no values), routes, DB tables + main columns,
                                                                    20 most-edited files (git log of that module)

Defaults: root = current dir, DB = <root>/.tmp/scan.db, exclude = .git,.tmp,.vscode,_scratch,_bk
(a name without '/' is skipped at any depth; 'a/b' = that root-relative folder only).
Tables: dirs(path PK, parent, depth) one row per folder ('' = root);
        stats(dir, ext, files, bytes, PK(dir, ext)) files directly inside `dir` grouped by extension.
Rollup of a folder = SUM over stats WHERE dir = prefix OR dir LIKE prefix || '/%'.
"""
import argparse
import json
import os
import re
import sqlite3
import subprocess
import sys
import time

DEFAULT_EXCLUDE = ".git,.tmp,.vscode,_scratch,_bk"


def scan(root, exclude, db):
    root = os.path.abspath(root)
    names = {x for x in exclude if "/" not in x}
    paths = {x.strip("/") for x in exclude if "/" in x}
    os.makedirs(os.path.dirname(db), exist_ok=True)
    tmp = db + ".new"
    if os.path.exists(tmp):
        os.remove(tmp)
    con = sqlite3.connect(tmp)
    con.executescript("""
        CREATE TABLE meta(k TEXT PRIMARY KEY, v TEXT);
        CREATE TABLE dirs(path TEXT PRIMARY KEY, parent TEXT, depth INTEGER);
        CREATE TABLE stats(dir TEXT, ext TEXT, files INTEGER, bytes INTEGER, PRIMARY KEY(dir, ext));
    """)
    t0 = time.time()
    stack = [""]
    nd = nf = 0
    while stack:
        rel = stack.pop()
        full = os.path.join(root, rel) if rel else root
        con.execute("INSERT INTO dirs VALUES(?,?,?)",
                    (rel, rel.rpartition("/")[0] if rel else None, rel.count("/") + 1 if rel else 0))
        nd += 1
        agg = {}
        try:
            with os.scandir(full) as it:
                for e in it:
                    try:
                        if e.is_dir(follow_symlinks=False):
                            sub = rel + "/" + e.name if rel else e.name
                            if e.name not in names and sub not in paths:
                                stack.append(sub)
                        elif e.is_file(follow_symlinks=False):
                            ext = os.path.splitext(e.name)[1].lower() or "(none)"
                            a = agg.setdefault(ext, [0, 0])
                            a[0] += 1
                            a[1] += e.stat(follow_symlinks=False).st_size
                            nf += 1
                    except OSError:
                        pass
        except OSError:
            continue
        con.executemany("INSERT INTO stats VALUES(?,?,?,?)", [(rel, x, v[0], v[1]) for x, v in agg.items()])
    secs = time.time() - t0
    con.executemany("INSERT INTO meta VALUES(?,?)", [
        ("root", root), ("exclude", ",".join(sorted(exclude))),
        ("scanned_at", time.strftime("%Y-%m-%d %H:%M:%S")), ("seconds", "%.1f" % secs)])
    con.execute("CREATE INDEX i_stats_ext ON stats(ext)")
    con.commit()
    con.close()
    os.replace(tmp, db)
    print("scanned %s: %d folders, %d files in %.1fs -> %s" % (root, nd - 1, nf, secs, db))


def connect(db):
    if not os.path.exists(db):
        sys.exit("No DB at %s; run: python pc_scan.py scan" % db)
    return sqlite3.connect(db)


def norm(p):
    return p.strip("/\\").replace("\\", "/")


def where(prefix, col="dir"):
    p = norm(prefix)
    if not p:
        return "1=1", []
    esc = p.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return "(%s = ? OR %s LIKE ? ESCAPE '\\')" % (col, col), [p, esc + "/%"]


def human(n):
    if n < 1024:
        return "%d B" % n
    for u in ("KB", "MB", "GB"):
        n /= 1024.0
        if n < 1024 or u == "GB":
            return "%.1f %s" % (n, u)


def header(con):
    m = dict(con.execute("SELECT k, v FROM meta"))
    print("scan %s (%ss) root=%s exclude=%s" % (m["scanned_at"], m["seconds"], m["root"], m["exclude"] or "-"))


def report(db, prefix, top):
    con = connect(db)
    header(con)
    p = norm(prefix)
    w, a = where(p)
    wd, ad = where(p, "path")
    nd = con.execute("SELECT COUNT(*) FROM dirs WHERE " + wd, ad).fetchone()[0] - 1
    rows = con.execute("SELECT ext, SUM(files), SUM(bytes) FROM stats WHERE " + w +
                       " GROUP BY ext ORDER BY 2 DESC", a).fetchall()
    tf = sum(r[1] for r in rows)
    tb = sum(r[2] for r in rows)
    print("scope '%s': %d sub-folders, %d files, %s, %d types\n" % (p, max(nd, 0), tf, human(tb), len(rows)))
    print("%-12s %10s %7s %12s" % ("type", "files", "%", "size"))
    for ext, f, b in rows[:top]:
        print("%-12s %10d %6.1f%% %12s" % (ext, f, 100.0 * f / tf if tf else 0, human(b)))
    if len(rows) > top:
        print("... %d more types (--top N)" % (len(rows) - top))


def dirs(db, prefix, depth):
    con = connect(db)
    header(con)
    p = norm(prefix)
    base = p.count("/") + 1 if p else 0
    w, a = where(p, "path")
    subs = [r[0] for r in con.execute("SELECT path FROM dirs WHERE " + w + " AND depth = ? ORDER BY path",
                                      a + [base + depth])]
    print("\n%-50s %9s %9s %12s" % ("folder", "sub-dirs", "files", "size"))
    for s in subs:
        ws, as_ = where(s)
        wd, ad = where(s, "path")
        f, b = con.execute("SELECT COALESCE(SUM(files),0), COALESCE(SUM(bytes),0) FROM stats WHERE " + ws, as_).fetchone()
        d = con.execute("SELECT COUNT(*) FROM dirs WHERE " + wd, ad).fetchone()[0] - 1
        print("%-50s %9d %9d %12s" % (s, d, f, human(b)))


RECON_SKIP_DIRS = {".git", "node_modules", "vendor", "build", "dist", "cache", "logs", "log", "uploads",
                   "media", "storage", ".tmp", ".idea", ".vscode", "__pycache__"}
RECON_SKIP_EXT = {".map", ".png", ".jpg", ".jpeg", ".gif", ".svg", ".ico", ".webp", ".bmp", ".woff", ".woff2",
                  ".ttf", ".eot", ".otf", ".pdf", ".zip", ".gz", ".rar", ".xlsx", ".xls", ".csv", ".mp4", ".pyc"}
RECON_LOC_EXT = {".php", ".js", ".ts", ".py", ".html", ".twig", ".css", ".scss", ".sql", ".json", ".md"}
RECON_MAX = 200
KEY_RES = [re.compile(p) for p in (r"define\(\s*['\"](\w+)", r"\$_\[\s*['\"](\w+)", r"^\s*['\"](\w+)['\"]\s*=>", r"^([A-Za-z_]\w*)\s*=")]


def recon_walk(mod):
    """One filtered walk: [(rel, ext, loc)] and the folders seen."""
    files = []
    for dp, dn, fn in os.walk(mod):
        dn[:] = sorted(d for d in dn if d not in RECON_SKIP_DIRS)
        for f in sorted(fn):
            ext = os.path.splitext(f)[1].lower()
            low = f.lower()
            if ext in RECON_SKIP_EXT or low.endswith((".min.js", ".min.css")):
                continue
            full = os.path.join(dp, f)
            loc = 0
            try:
                if ext in RECON_LOC_EXT and os.path.getsize(full) < 2000000:
                    with open(full, "rb") as h:
                        loc = h.read().count(b"\n") + 1
            except OSError:
                pass
            files.append((os.path.relpath(full, mod).replace("\\", "/"), ext, loc))
    return files


def sec_tree(files):
    agg = {}
    for rel, _, loc in files:
        parts = rel.split("/")[:-1]
        for d in range(1, min(len(parts), 3) + 1):
            k = "/".join(parts[:d])
            a = agg.setdefault(k, [0, 0])
            a[0] += 1
            a[1] += loc
    out = ["%-48s %6s %8s" % ("folder (depth<=3)", "files", "LOC")]
    for k in sorted(agg):
        out.append("%-48s %6d %8d" % ("  " * k.count("/") + k.split("/")[-1], agg[k][0], agg[k][1]))
    if len(out) > 70:  # keep it short: depth 2 only
        out = [out[0]] + [l for k, l in zip(sorted(agg), out[1:]) if k.count("/") < 2]
    root = [f for f in files if "/" not in f[0]]
    out.append("root files: " + ", ".join("%s(%d)" % (f[0], f[2]) for f in root[:25]))
    return out


def sec_manifest(mod):
    out = []
    for name in ("composer.json", "package.json"):
        p = os.path.join(mod, name)
        if not os.path.isfile(p):
            continue
        try:
            j = json.load(open(p, encoding="utf-8-sig"))
        except Exception as e:
            out.append("%s: unreadable (%s)" % (name, e))
            continue
        out.append("%s: name=%s" % (name, j.get("name", "-")))
        for k in ("require", "dependencies", "devDependencies", "require-dev"):
            if j.get(k):
                out.append("  %s: %s" % (k, ", ".join("%s %s" % kv for kv in j[k].items())))
        if j.get("scripts"):
            out.append("  scripts: " + ", ".join(j["scripts"]))
    return out or ["(no composer.json / package.json)"]


def sec_config(mod, files):
    """Config files: key names only, never values."""
    out = []
    for rel, ext, _ in files:
        base = rel.rsplit("/", 1)[-1].lower()
        if not (base.startswith("config") and ext in (".php", ".json", ".ini") or base.startswith(".env") or base.endswith(".env")):
            continue
        keys = []
        try:
            for line in open(os.path.join(mod, rel), encoding="utf-8", errors="replace"):
                for r in KEY_RES:
                    m = r.search(line)
                    if m and m.group(1) not in keys:
                        keys.append(m.group(1))
                        break
        except OSError:
            continue
        out.append("%s: %s%s" % (rel, ", ".join(keys[:40]), " …+%d" % (len(keys) - 40) if len(keys) > 40 else ""))
    return out or ["(no config files)"]


def sec_routes(files):
    groups = {}
    for rel, ext, _ in files:
        if ext != ".php":
            continue
        parts = rel.split("/")
        if "controller" in parts[:-1]:
            i = parts.index("controller")
            groups.setdefault("/".join(parts[i + 1:-1]), []).append(parts[-1][:-4])
    out = ["route = <dir>/<file>; method after the last '/' (default index)"]
    for d in sorted(groups):
        out.append("%s/: %s" % (d or ".", ", ".join(groups[d])))
    return out if len(out) > 1 else ["(no controller/ dir)"]


def sec_schema(mod, files):
    out = []
    ct = re.compile(r"CREATE TABLE\s+(?:IF NOT EXISTS\s+)?[`\"]?(\w+)[`\"]?", re.I)
    col = re.compile(r"^\s*[`\"]?(\w+)[`\"]?\s+[a-z]+", re.I)
    skip = {"PRIMARY", "KEY", "UNIQUE", "CONSTRAINT", "INDEX", "FOREIGN", "FULLTEXT", "CHECK", "ENGINE"}
    for rel, ext, _ in files:
        if ext != ".sql":
            continue
        cur = None
        cols = []
        tables = []
        for line in open(os.path.join(mod, rel), encoding="utf-8", errors="replace"):
            m = ct.search(line)
            if m:
                cur, cols = m.group(1), []
                continue
            if cur:
                if line.lstrip().startswith(")"):
                    tables.append("%s(%s%s)" % (cur, ",".join(cols[:8]), ",+%d" % (len(cols) - 8) if len(cols) > 8 else ""))
                    cur = None
                    continue
                c = col.match(line)
                if c and c.group(1).upper() not in skip:
                    cols.append(c.group(1))
        if tables:
            out.append("%s: %d tables" % (rel, len(tables)))
            out.extend("  " + t for t in tables)
    return out or ["(no .sql schema)"]


def sec_hot(mod, n=20):
    try:
        r = subprocess.run(["git", "-C", mod, "log", "--name-only", "--pretty=format:", "-n", "500"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    except Exception as e:
        return ["(git failed: %s)" % e]
    if r.returncode != 0:
        return ["(not a git repo of its own: %s)" % r.stderr.strip()[:80]]
    cnt = {}
    for l in r.stdout.splitlines():
        l = l.strip()
        if l and os.path.splitext(l)[1].lower() not in RECON_SKIP_EXT and not l.endswith((".min.js", ".min.css")) \
                and not set(l.split("/")) & RECON_SKIP_DIRS:
            cnt[l] = cnt.get(l, 0) + 1
    top = sorted(cnt.items(), key=lambda kv: -kv[1])[:n]
    return ["%4d  %s" % (c, p) for p, c in top] or ["(no history)"]


def recon(root, module, force, full):
    """Step-1 recon of one module, built once and cached in <root>/.tmp/recon/<module>.md."""
    mod = os.path.join(os.path.abspath(root), module)
    if not os.path.isdir(mod):
        sys.exit("No such module dir: " + mod)
    out_f = os.path.join(os.path.abspath(root), ".tmp", "recon", norm(module).replace("/", "_") + ".md")
    if force or not os.path.exists(out_f):
        files = recon_walk(mod)
        parts = [("TREE", sec_tree(files)), ("MANIFEST", sec_manifest(mod)), ("CONFIG (keys only)", sec_config(mod, files)),
                 ("ROUTES", sec_routes(files)), ("DB SCHEMA", sec_schema(mod, files)),
                 ("HOT FILES (git log, 500 commits)", sec_hot(mod))]
        lines = ["# recon %s  (%s)" % (module, time.strftime("%Y-%m-%d %H:%M"))]
        for title, body in parts:
            lines += ["", "## " + title] + body
        os.makedirs(os.path.dirname(out_f), exist_ok=True)
        open(out_f, "w", encoding="utf-8", newline="\n").write("\n".join(lines) + "\n")
    text = open(out_f, encoding="utf-8").read().splitlines()
    shown = text if full else text[:RECON_MAX]
    print("\n".join(shown))
    if len(text) > len(shown):
        print("... %d more lines (--full, or read %s)" % (len(text) - len(shown), out_f))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["scan", "report", "dirs", "sql", "recon"])
    ap.add_argument("arg", nargs="?", default="")
    ap.add_argument("--root", default=os.getcwd())
    ap.add_argument("--db", default="")
    ap.add_argument("--exclude", default=DEFAULT_EXCLUDE)
    ap.add_argument("--top", type=int, default=30)
    ap.add_argument("--depth", type=int, default=1)
    ap.add_argument("--force", action="store_true", help="recon: rebuild the cached file")
    ap.add_argument("--full", action="store_true", help="recon: print more than 200 lines")
    o = ap.parse_args()
    db = o.db or os.path.join(os.path.abspath(o.root), ".tmp", "scan.db")
    if o.cmd == "recon":
        recon(o.root, o.arg, o.force, o.full)
    elif o.cmd == "scan":
        scan(o.root, {x.strip() for x in o.exclude.split(",") if x.strip()}, db)
    elif o.cmd == "report":
        report(db, o.arg, o.top)
    elif o.cmd == "dirs":
        dirs(db, o.arg, o.depth)
    else:
        for r in connect(db).execute(o.arg):
            print(*r, sep="\t")


if __name__ == "__main__":
    main()
