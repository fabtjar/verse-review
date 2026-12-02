"""Local server for the Verse Review page. Exits on its own once no page has polled it for a while."""
import json
import os
import sys
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))
import verse_review as vd  # noqa: E402

IDLE_EXIT = 120
STARTUP_GRACE = 90

last_seen = time.time()
started = time.time()
version = vd.code_version()


def project_root(name):
    if name not in vd.list_projects():
        raise ValueError(f"Unknown project {name!r}")
    return vd.PROJECTS_DIR / name


_verse_lists = {}
VERSE_LIST_TTL = 30


def verse_files(root):
    """Verse file list per project, re-walked at most every VERSE_LIST_TTL seconds."""
    cached = _verse_lists.get(root)
    if not cached or time.time() - cached[0] > VERSE_LIST_TTL:
        paths = [os.path.join(d, f) for d, _, fs in os.walk(root / "Content") for f in fs if f.endswith(".verse")]
        cached = _verse_lists[root] = (time.time(), paths)
    return cached[1]


def verse_signature(root):
    """Cheap change signature: Verse file mtimes, the comments file and lore's head."""
    sig = 0.0
    paths = verse_files(root)
    for p in paths:
        try:
            sig += os.stat(p).st_mtime
        except OSError:
            sig += 1
    sig += len(paths)
    cp = vd.comments_path(root)
    if cp.exists():
        sig += cp.stat().st_mtime * 3
    head = vd.history(root, 1)
    return f"{sig:.3f}-{head[0]['rev'] if head else 0}"


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send_json(self, obj, code=200):
        body = json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def read_json(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}")

    def handle_safe(self, fn):
        global last_seen
        last_seen = time.time()
        try:
            fn()
        except Exception as e:
            traceback.print_exc()
            self.send_json({"error": str(e)}, 500)

    def do_GET(self):
        self.handle_safe(self._get)

    def do_POST(self):
        self.handle_safe(self._post)

    def _get(self):
        url = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        if url.path == "/":
            body = (vd.TOOL_DIR / "page.html").read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif url.path == "/api/ping":
            self.send_json({"ok": True, "version": version})
        elif url.path == "/api/projects":
            self.send_json({"projects": vd.list_projects()})
        elif url.path == "/api/diff":
            data, _, _ = vd.build_page_data(project_root(q["project"]))
            self.send_json(data)
        elif url.path == "/api/signature":
            self.send_json({"sig": verse_signature(project_root(q["project"]))})
        else:
            self.send_json({"error": "not found"}, 404)

    def _post(self):
        url = urlparse(self.path)
        if url.path == "/api/shutdown":
            self.send_json({"ok": True})
            threading.Thread(target=self.server.shutdown, daemon=True).start()
            return
        body = self.read_json()
        root = project_root(body["project"])
        if url.path == "/api/comments/add":
            state, versions = vd.state_and_versions(root)
            v = next((v for v in versions if v["path"] == body["file"]), None)
            if v is None:
                raise ValueError("File no longer has changes; refresh the page")
            c = vd.add_comment(root, state, v, body["side"], int(body["start"]), int(body["end"]), body["text"])
            self.send_json({"comment": c})
        elif url.path == "/api/comments/edit":
            vd.edit_comment(root, int(body["id"]), body["text"])
            self.send_json({"ok": True})
        elif url.path == "/api/comments/delete":
            vd.delete_comments(root, {int(body["id"])})
            self.send_json({"ok": True})
        else:
            self.send_json({"error": "not found"}, 404)


def watchdog(server):
    while True:
        time.sleep(5)
        idle = time.time() - last_seen
        if time.time() - started > STARTUP_GRACE and idle > IDLE_EXIT:
            server.shutdown()
            return


def main():
    server = ThreadingHTTPServer(("127.0.0.1", vd.PORT), Handler)
    threading.Thread(target=watchdog, args=(server,), daemon=True).start()
    print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] serving on {vd.PORT}", flush=True)
    server.serve_forever()
    print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] stopped", flush=True)


if __name__ == "__main__":
    main()
