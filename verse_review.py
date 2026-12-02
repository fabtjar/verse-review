"""Verse Review: browse Verse changes since the last lore check-in, and leave line comments for agents.

Commands (run from anywhere inside a lore project, or pass --project <path>):
  open      start the local server if needed and open the diff page
  comments  print open comments with their code (for agents)
  done ID.. delete comments that have been implemented
  diff      print a plain unified diff of the Verse changes
  serve     run the server (used by `open`)
"""
import argparse
import datetime
import difflib
import html
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

TOOL_DIR = Path(__file__).resolve().parent
# Folder holding your UEFN projects; by default the tool lives in <projects>/_Tools/verse-review.
PROJECTS_DIR = Path(os.environ.get("VERSE_REVIEW_PROJECTS") or TOOL_DIR.parent.parent)
COMMENTS_DIR = TOOL_DIR / "comments"
PORT = 8765
CONTEXT = 4
SNIPPET_CONTEXT = 2

LORE_CANDIDATES = [
    os.environ.get("LORE_EXE", ""),
    r"C:\Program Files\Epic Games\Fortnite\FortniteGame\Binaries\Win64\lore.exe",
]


def find_lore():
    for c in LORE_CANDIDATES:
        if c and os.path.isfile(c):
            return c
    sys.exit("lore.exe not found; set LORE_EXE")


LORE = find_lore()
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def run_lore(root, *args):
    out = subprocess.run(
        [LORE, "-P", *args], cwd=root, capture_output=True, text=True,
        encoding="utf-8", errors="replace", creationflags=NO_WINDOW,
    )
    return out.stdout


def find_project_root(start):
    p = Path(start).resolve()
    for d in [p, *p.parents]:
        if (d / ".lore").is_dir():
            return d
    sys.exit(f"No lore project found at or above {start}")


def list_projects():
    return sorted(d.name for d in PROJECTS_DIR.iterdir() if (d / ".lore").is_dir())


# ---------- lore ----------

_me_cache = {}


def lore_me(root):
    """My lore identities: local history shows creators by ID, remote history by name."""
    if "ids" not in _me_cache:
        info = run_lore(root, "auth", "info")
        _me_cache["ids"] = {m.strip() for m in re.findall(r"^(?:ID|Name):\s*(.+)$", info, re.M)}
    return _me_cache["ids"]


def history(root, count=80):
    revs, cur = [], None
    for line in run_lore(root, "--local", "history", str(count)).splitlines():
        if line.startswith("Revision  :"):
            cur = {"rev": int(line.split(":", 1)[1]), "msg": "", "creator": ""}
            revs.append(cur)
        elif cur is not None:
            if line.startswith("Creator   :"):
                cur["creator"] = line.split(":", 1)[1].strip()
            elif line.startswith("    ") and not cur["msg"]:
                cur["msg"] = line.strip()
    return revs


def is_checkin(r):
    return not r["msg"].startswith("[Automatic Backup]")


def lore_state(root):
    revs = history(root)
    if not revs:
        sys.exit("lore history is empty")
    me = lore_me(root)
    base = next((r for r in revs if is_checkin(r)), revs[-1])
    mine = next((r for r in revs if is_checkin(r) and r["creator"] in me), None)
    return {"head": revs[0], "base": base, "my_checkin": mine["rev"] if mine else 0}


CHANGE_RE = re.compile(r"^\s*([AMD])\s+(.+)$")
_revdiff_cache = {}
_blob_cache = {}


def parse_changes(text):
    return {m.group(2).strip(): m.group(1) for m in map(CHANGE_RE.match, text.splitlines()) if m}


def scan_working(root):
    return parse_changes(run_lore(root, "status", "--scan", "Content"))


def changed_verse_files(root, base, head, scan=None):
    files = {}
    if base["rev"] != head["rev"]:
        key = (str(root), base["rev"], head["rev"])
        if key not in _revdiff_cache:
            _revdiff_cache[key] = parse_changes(run_lore(root, "revision", "diff", str(base["rev"]), "--target", str(head["rev"])))
        files.update(_revdiff_cache[key])
    for p, st in (scan if scan is not None else scan_working(root)).items():
        files.setdefault(p, st)
    return {p: s for p, s in files.items() if p.endswith(".verse")}


def read_at(root, path, rev):
    """File content at a revision; revisions never change, so results are cached."""
    key = (str(root), path, rev)
    if key not in _blob_cache:
        _blob_cache[key] = _read_at(root, path, rev)
    return _blob_cache[key]


def _read_at(root, path, rev):
    with tempfile.TemporaryDirectory() as d:
        tmp = os.path.join(d, "old.verse")
        run_lore(root, "file", "write", "--path", path, "--revision", str(rev), "--output", tmp)
        if not os.path.exists(tmp):
            return ""
        return Path(tmp).read_text(encoding="utf-8-sig", errors="replace")


def read_disk(root, path):
    p = Path(root) / path
    return p.read_text(encoding="utf-8-sig", errors="replace") if p.exists() else ""


def load_versions(root, state, scan=None):
    files = sorted(changed_verse_files(root, state["base"], state["head"], scan).items())
    with ThreadPoolExecutor(8) as ex:
        olds = list(ex.map(lambda f: "" if f[1] == "A" else read_at(root, f[0], state["base"]["rev"]), files))
    out = []
    for (path, status), old in zip(files, olds):
        new = "" if status == "D" else read_disk(root, path)
        if old != new:
            out.append({"path": path, "status": status, "old": old, "new": new})
    return out


def state_and_versions(root):
    """lore state and the working-tree scan are independent; run them side by side."""
    with ThreadPoolExecutor(2) as ex:
        scan_f = ex.submit(scan_working, root)
        state = lore_state(root)
        versions = load_versions(root, state, scan_f.result())
    return state, versions


# ---------- comments ----------

_comments_lock = threading.Lock()


def comments_path(root):
    return COMMENTS_DIR / f"{Path(root).name}.json"


def load_comments(root):
    p = comments_path(root)
    if not p.exists():
        return []
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except ValueError:
        return []


def save_comments(root, comments):
    COMMENTS_DIR.mkdir(exist_ok=True)
    p = comments_path(root)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(comments, indent=2), encoding="utf-8")
    os.replace(tmp, p)


def prune_comments(root, state):
    """Delete comments written before my latest check-in."""
    with _comments_lock:
        comments = load_comments(root)
        keep = [c for c in comments if c.get("rev", 0) >= state["my_checkin"]]
        if len(keep) != len(comments):
            save_comments(root, keep)
        return keep


def side_text(version, side):
    return version["old"] if side == "old" else version["new"]


def add_comment(root, state, version, side, start, end, text):
    lines = side_text(version, side).splitlines()
    start, end = max(1, min(start, end)), min(len(lines), max(start, end))
    with _comments_lock:
        comments = load_comments(root)
        next_id = max([c["id"] for c in comments] + [0]) + 1
        c = {
            "id": next_id,
            "file": version["path"],
            "side": side,
            "start": start,
            "end": end,
            "code": "\n".join(lines[start - 1:end]),
            "before": "\n".join(lines[max(0, start - 1 - SNIPPET_CONTEXT):start - 1]),
            "after": "\n".join(lines[end:end + SNIPPET_CONTEXT]),
            "text": text,
            "rev": state["my_checkin"],
            "created": datetime.datetime.now().isoformat(timespec="seconds"),
        }
        comments.append(c)
        save_comments(root, comments)
        return c


def edit_comment(root, cid, text):
    with _comments_lock:
        comments = load_comments(root)
        for c in comments:
            if c["id"] == cid:
                c["text"] = text
        save_comments(root, comments)


def delete_comments(root, ids):
    with _comments_lock:
        comments = load_comments(root)
        keep = [c for c in comments if c["id"] not in ids]
        save_comments(root, keep)
        return len(comments) - len(keep)


def locate(comment, text):
    """Current (start, end) of the commented code, or None if it can no longer be found."""
    lines = text.splitlines()
    code = comment["code"].split("\n")
    n = len(code)
    s = comment["start"]
    if lines[s - 1:s - 1 + n] == code:
        return s, s + n - 1
    hits = [i + 1 for i in range(len(lines) - n + 1) if lines[i:i + n] == code]
    if not hits:
        return None
    best = min(hits, key=lambda h: abs(h - s))
    return best, best + n - 1


def resolve_comments(root, comments, versions):
    by_path = {v["path"]: v for v in versions}
    out = []
    for c in comments:
        c = dict(c)
        v = by_path.get(c["file"])
        text = side_text(v, c["side"]) if v else (read_disk(root, c["file"]) if c["side"] == "new" else "")
        loc = locate(c, text) if text else None
        c["cur_start"], c["cur_end"] = loc if loc else (None, None)
        c["in_diff"] = v is not None
        out.append(c)
    return out


# ---------- Verse highlighting ----------

KEYWORDS = set("""if then else for loop break return set var block race sync spawn branch rush
class struct enum interface module using option case defer where and or not array map of
external continue let is in""".split())
TYPES = set("""int float string char char32 logic void any comparable type tuple rational
agent player entity component vector3 rotation transform message""".split())
CONSTS = set("true false Self Super self".split())

TOKEN_RE = re.compile(r"""
  (?P<comment>\#.*$)
 |(?P<string>"(?:\\.|[^"\\])*"?)
 |(?P<effect><(?:decides|transacts|suspends|computes|converges|reads|writes|allocates|public|private|protected|internal|override|native|abstract|final|unique|concrete|localizes|no_rollback|epic_internal|varies|predicts|constructor|castable|final_super|persistable|scoped\{[^}]*\})>)
 |(?P<path>\(/[\w.\-/]+:\))
 |(?P<number>\b\d+(?:\.\d+)?\b)
 |(?P<word>[A-Za-z_]\w*)
 |(?P<op>:=|:|=|\?|\[|\]|<=|>=|<>|\+=|-=|\*=|/=|[+\-*/<>])
 |(?P<ws>\s+)
 |(?P<other>.)
""", re.X)

TOKEN_CLASS = {"comment": "cm", "string": "str", "effect": "ef", "number": "nu", "path": "pa", "op": "op"}


def tokenize(line):
    toks = []
    for m in TOKEN_RE.finditer(line):
        kind, text, cls = m.lastgroup, m.group(), ""
        if kind == "word":
            if text in KEYWORDS:
                cls = "kw"
            elif text in TYPES:
                cls = "ty"
            elif text in CONSTS:
                cls = "co"
            elif text[0].isupper():
                cls = "fn" if m.end() < len(line) and line[m.end()] in "([" else "id"
            elif "_" in text and text.islower():
                cls = "ty"
        else:
            cls = TOKEN_CLASS.get(kind, "")
        toks.append((m.start(), m.end(), cls))
    return toks


def render_line(line, changed=None):
    if not line:
        return ""
    marks = [False] * len(line)
    for s, e in changed or []:
        for i in range(s, min(e, len(line))):
            marks[i] = True
    out = []
    for s, e, cls in tokenize(line):
        i = s
        while i < e:
            j = i
            while j < e and marks[j] == marks[i]:
                j += 1
            text = html.escape(line[i:j])
            if cls:
                text = f'<span class="{cls}">{text}</span>'
            if marks[i]:
                text = f'<span class="ch">{text}</span>'
            out.append(text)
            i = j
    return "".join(out)


def intraline(a, b):
    sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
    if sm.ratio() < 0.5:
        return None, None
    ra, rb = [], []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag != "equal":
            if i2 > i1:
                ra.append((i1, i2))
            if j2 > j1:
                rb.append((j1, j2))
    return ra, rb


# ---------- Diff rendering ----------

def build_rows(old, new):
    """Rows: (kind, old_no, old_html, new_no, new_html), kind in eq/del/add/mod."""
    a, b = old.splitlines(), new.splitlines()
    sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
    rows = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            for k in range(i2 - i1):
                rows.append(("eq", i1 + k + 1, render_line(a[i1 + k]), j1 + k + 1, render_line(b[j1 + k])))
        elif tag == "delete":
            for k in range(i1, i2):
                rows.append(("del", k + 1, render_line(a[k]), None, None))
        elif tag == "insert":
            for k in range(j1, j2):
                rows.append(("add", None, None, k + 1, render_line(b[k])))
        else:
            for k in range(max(i2 - i1, j2 - j1)):
                oi, nj = i1 + k, j1 + k
                ol = a[oi] if oi < i2 else None
                nl = b[nj] if nj < j2 else None
                if ol is not None and nl is not None:
                    ra, rb = intraline(ol, nl)
                    rows.append(("mod", oi + 1, render_line(ol, ra), nj + 1, render_line(nl, rb)))
                elif ol is not None:
                    rows.append(("del", oi + 1, render_line(ol), None, None))
                else:
                    rows.append(("add", None, None, nj + 1, render_line(nl)))
    added = sum(1 for r in rows if r[0] in ("add", "mod"))
    removed = sum(1 for r in rows if r[0] in ("del", "mod"))
    return rows, added, removed


DEF_RE = re.compile(r"^\s*[\w<>]+.*(\(.*\).*[:=]|:= class|:= struct|:= enum|:= interface)")


def hunk_header(lines, line_no):
    for i in range(min(line_no, len(lines)) - 1, -1, -1):
        s = lines[i]
        if DEF_RE.match(s) and not s.lstrip().startswith("#"):
            return s.strip()
    return ""


def num_attrs(on, nn):
    return (f' data-o="{on}"' if on else "") + (f' data-n="{nn}"' if nn else "")


def render_file(idx, version, comments=()):
    rows, added, removed = build_rows(version["old"], version["new"])
    new_lines = version["new"].splitlines()
    changed = [i for i, r in enumerate(rows) if r[0] != "eq"]
    # Commented lines stay visible, with context, like changes.
    for c in comments:
        start, end, col = (c["start"], c["end"], 1) if c["side"] == "old" else (c["cur_start"], c["cur_end"], 3)
        if start:
            changed += [i for i, r in enumerate(rows) if r[col] and start <= r[col] <= end]
    keep = set()
    for i in changed:
        keep.update(range(max(0, i - CONTEXT), min(len(rows), i + CONTEXT + 1)))

    split, inline = [], []

    def split_row(kind, on, oh, nn, nh, extra=""):
        lc = "del" if kind in ("del", "mod") else ""
        rc = "add" if kind in ("add", "mod") else ""
        return (
            f'<tr class="r {kind} {extra}"{num_attrs(on, nn)}>'
            f'<td class="ln {lc}" data-side="old">{on or ""}</td><td class="cd {lc} {"empty" if on is None else ""}">{oh or ""}</td>'
            f'<td class="ln {rc}" data-side="new">{nn or ""}</td><td class="cd {rc} {"empty" if nn is None else ""}">{nh or ""}</td></tr>'
        )

    def inline_row(cls, on, nn, sign, code, extra=""):
        side = "old" if cls == "del" else "new"
        return (
            f'<tr class="r {cls or "eq"} {extra}"{num_attrs(on, nn)}>'
            f'<td class="ln {cls}" data-side="{side}">{on or ""}</td><td class="ln {cls}" data-side="{side}">{nn or ""}</td>'
            f'<td class="sg {cls}">{sign}</td><td class="cd {cls}">{code or ""}</td></tr>'
        )

    def inline_run(run):
        out = [inline_row("del", r[1], None, "&minus;", r[2]) for r in run if r[1] is not None]
        out += [inline_row("add", None, r[3], "+", r[4]) for r in run if r[3] is not None]
        return out

    i, gid, run = 0, 0, []
    while i < len(rows):
        if i in keep:
            r = rows[i]
            split.append(split_row(*r))
            if r[0] == "eq":
                inline.extend(inline_run(run))
                run = []
                inline.append(inline_row("", r[1], r[3], "", r[4]))
            else:
                run.append(r)
            i += 1
        else:
            inline.extend(inline_run(run))
            run = []
            j = i
            while j < len(rows) and j not in keep:
                j += 1
            gid += 1
            g = f"{idx}-{gid}"
            hidden = rows[i:j]
            ctx = hunk_header(new_lines, rows[j][3] or 1) if j < len(rows) else ""
            gap = (
                f'<tr class="gap" data-g="{g}"><td colspan="4"><button class="gapbtn">'
                f'&#8597; {len(hidden)} unchanged lines</button><span class="gapc"></span>'
                f'<span class="ctx">{render_line(ctx)}</span></td></tr>'
            )
            split.append(gap)
            inline.append(gap)
            for r in hidden:
                split.append(split_row(*r, extra=f"hid g{g}"))
                inline.append(inline_row("", r[1], r[3], "", r[4], extra=f"hid g{g}"))
            i = j
    inline.extend(inline_run(run))

    return {
        "idx": idx,
        "path": version["path"],
        "status": version["status"],
        "added": added,
        "removed": removed,
        "split": "".join(split),
        "inline": "".join(inline),
    }


def build_page_data(root):
    state, versions = state_and_versions(root)
    comments = resolve_comments(root, prune_comments(root, state), versions)
    files = [render_file(i, v, [c for c in comments if c["file"] == v["path"]]) for i, v in enumerate(versions)]
    head = state["head"]
    return {
        "project": Path(root).name,
        "base": state["base"],
        "head": head,
        "files": files,
        "comments": comments,
        "generated": datetime.datetime.now().strftime("%H:%M:%S"),
    }, versions, state


# ---------- CLI ----------

def server_url(root=None):
    q = f"?project={urllib.request.quote(Path(root).name)}" if root else ""
    return f"http://127.0.0.1:{PORT}/{q}"


def server_ping():
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/ping", timeout=0.7) as r:
            return json.loads(r.read())
    except Exception:
        return None


def code_version():
    return str(max((TOOL_DIR / f).stat().st_mtime for f in ("verse_review.py", "server.py", "page.html")))


def ensure_server():
    info = server_ping()
    if info and info.get("version") == code_version():
        return
    if info:
        try:
            urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{PORT}/api/shutdown", method="POST"), timeout=2)
        except Exception:
            pass
        time.sleep(0.5)
    exe = Path(sys.executable)
    pyw = exe.with_name("pythonw.exe")
    flags = 0x00000008 | 0x00000200 | NO_WINDOW  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    log = open(TOOL_DIR / "server.log", "a", encoding="utf-8")
    subprocess.Popen(
        [str(pyw if pyw.exists() else exe), str(TOOL_DIR / "server.py")],
        cwd=str(TOOL_DIR), stdin=subprocess.DEVNULL, stdout=log, stderr=log,
        creationflags=flags, close_fds=True,
    )
    for _ in range(50):
        time.sleep(0.1)
        if server_ping():
            return
    sys.exit("Server did not start; see server.log")


def cmd_open(root):
    ensure_server()
    os.startfile(server_url(root))
    print(f"Opened {server_url(root)}")


def cmd_comments(root):
    data, versions, state = build_page_data(root)
    comments = data["comments"]
    if not comments:
        print("No open comments.")
        return
    print(f"{len(comments)} open comment(s) on {data['project']} (base r{state['base']['rev']}):\n")
    for c in comments:
        where = f"{c['file']}"
        if c["side"] == "old":
            where += f"  [OLD code: lines {c['start']}-{c['end']} of the checked-in r{state['base']['rev']} version, not the working file]"
        elif c["cur_start"]:
            where += f"  lines {c['cur_start']}-{c['cur_end']}"
        else:
            where += f"  [code no longer found; was lines {c['start']}-{c['end']}]"
        print(f"=== Comment {c['id']}: {where}")
        print(f"Comment: {c['text']}")
        print("Code:")
        for l in c["before"].split("\n") if c["before"] else []:
            print(f"    {l}")
        for l in c["code"].split("\n"):
            print(f">   {l}")
        for l in c["after"].split("\n") if c["after"] else []:
            print(f"    {l}")
        print()


def cmd_done(root, ids):
    n = delete_comments(root, set(ids))
    print(f"Deleted {n} comment(s).")


def cmd_diff(root):
    state, versions = state_and_versions(root)
    if not versions:
        print("No Verse changes.")
    for v in versions:
        sys.stdout.writelines(difflib.unified_diff(
            v["old"].splitlines(True), v["new"].splitlines(True),
            f"{v['path']}@r{state['base']['rev']}", f"{v['path']} (working)", n=3,
        ))
        print()


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["open", "comments", "done", "diff", "serve"])
    ap.add_argument("ids", nargs="*", type=int)
    ap.add_argument("--project", default=os.getcwd())
    args = ap.parse_args()
    if args.command == "serve":
        import server
        server.main()
        return
    root = find_project_root(args.project)
    {"open": lambda: cmd_open(root), "comments": lambda: cmd_comments(root),
     "done": lambda: cmd_done(root, args.ids), "diff": lambda: cmd_diff(root)}[args.command]()


if __name__ == "__main__":
    main()
