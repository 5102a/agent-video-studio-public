"""Loopback workbench and local job API. No remote URLs or generic file server."""

import hashlib
import json
import os
import re
import tempfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from uuid import uuid4

from .project import _object
from .workspace import Workspace

STATIC = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"),
          "/studio.css": ("studio.css", "text/css"),
          "/edit.html": ("edit.html", "text/html"), "/edit.js": ("edit.js", "text/javascript"),
          "/edit.css": ("edit.css", "text/css")}


def _interval(header, size):
    match = re.fullmatch(r"bytes=([0-9]*)-([0-9]*)", header)
    if not match or not any(match.groups()):
        raise ValueError("Invalid range")
    left, right = match.groups()
    if left:
        start = int(left)
        end = min(size, int(right)+1) if right else size
    else:
        start, end = max(0, size-int(right)), size
    if start >= end:
        raise ValueError("Unsatisfiable range")
    return start, end


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(15)

    def log_message(self, *args):
        # Requests may contain private project IDs. Job records live in SQLite.
        pass

    def _headers(self, status, kind, size, extra=None):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        if size is not None:
            self.send_header("Content-Length", str(size))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; object-src 'none'; "
                         "base-uri 'none'; frame-ancestors 'none'; form-action 'none'")
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()

    def _json(self, obj, status=200, *, extra=None):
        data = json.dumps(obj, allow_nan=False).encode()
        self._headers(status, "application/json", len(data), extra)
        if self.command != "HEAD":
            self.wfile.write(data)

    def _poll(self, revision, read):
        # A fresh server identity invalidates every previous in-memory snapshot.
        version = revision()
        key = json.dumps([self.server.instance, self.path, version]).encode()
        tag = '"' + hashlib.sha256(key).hexdigest() + '"'
        if self.headers.get("If-None-Match") == tag:
            self._headers(304, "application/json", None, {"ETag": tag})
        else:
            body = read()
            # A concurrent commit between the two reads invalidates this tag.
            self._json(body, extra={"ETag": tag} if revision() == version else None)

    def _media(self, path):
        with path.open("rb") as stream:
            size = os.fstat(stream.fileno()).st_size
            start, end, code = 0, size, 200
            extra = {"Accept-Ranges": "bytes"}
            if "Range" in self.headers:
                try:
                    start, end = _interval(self.headers["Range"], size)
                except ValueError:
                    self._headers(416, "text/plain", 0, {"Content-Range": f"bytes */{size}"})
                    return
                code = 206
                extra["Content-Range"] = f"bytes {start}-{end-1}/{size}"
            kind = {".mp4": "video/mp4", ".wav": "audio/wav", ".jpg": "image/jpeg"}[path.suffix.lower()]
            self._headers(code, kind, end-start, extra)
            if self.command == "HEAD":
                return
            stream.seek(start)
            remaining = end-start
            while remaining:
                block = stream.read(min(remaining, 256*1024))
                if not block:
                    break
                self.wfile.write(block)
                remaining -= len(block)

    def _dispatch(self):
        port = self.server.server_port
        hosts = [f"127.0.0.1:{port}"]
        if port == 80:
            hosts.append("127.0.0.1")
        host = self.headers.get_all("Host", [])
        origin = self.headers.get_all("Origin", [])
        page = self.path.split("?", 1)[0] if self.path.startswith("/edit.html?") else self.path
        landing = (self.command == "GET" and page in ("/", "/edit.html")
                   and self.headers.get("Sec-Fetch-Mode") == "navigate"
                   and self.headers.get("Sec-Fetch-Dest") == "document")
        if (len(host) != 1 or host[0] not in hosts
                or (origin and (len(origin) != 1 or origin[0] not in ["http://" + h for h in hosts]))
                or (not landing and self.headers.get("Sec-Fetch-Site") not in (None, "none", "same-origin"))):
            self._json({"error": "Local access only"}, 403)
            return
        space = self.server.workspace
        path = self.path
        if self.command == "POST":
            if (self.headers.get("X-AVS-Client") != "studio"
                    or self.headers.get_content_type() != "application/json"
                    or self.headers.get("Transfer-Encoding") or len(self.headers.get_all("Content-Length", [])) != 1):
                self._json({"error": "Expected a local JSON request"}, 403)
                return
            size = int(self.headers["Content-Length"])
            if not 1 <= size <= 4096:
                raise ValueError("Invalid body size")
            data = json.loads(self.rfile.read(size).decode("utf-8"), object_pairs_hook=_object)
            if path.startswith("/api/edit/"):
                self._json(space.edit(path[10:], data), 202)
                return
            if path == "/api/jobs" and isinstance(data, dict) and set(data) == {
                    "project", "action", "request_id"}:
                self._json(space.submit(**data), 202)
                return
            match = re.fullmatch("/api/jobs/([a-f0-9]{32})/cancel", path)
            if match and data == {}:
                self._json(space.queue.cancel(match[1]))
                return
            raise ValueError("Invalid operation")
        if page in STATIC:
            filename, kind = STATIC[page]
            data = (Path(__file__).parent / "web" / filename).read_bytes()
            self._headers(200, kind + "; charset=utf-8", len(data))
            if self.command != "HEAD":
                self.wfile.write(data)
        elif path.startswith("/api/edit/"):
            key, item, label = space._current(path[10:])
            self._poll(lambda: (key, label, space.queue.revision()),
                       lambda: space._editor(key, item, label))
        elif path == "/api/projects":
            rows = space.catalog()  # Always validate the append-only manifest.
            self._poll(lambda: len(rows), lambda: rows)
        elif path == "/api/jobs":
            self._poll(space.queue.revision, space.queue.jobs)
        elif path.startswith("/api/jobs/"):
            self._json(space.queue.job(path[10:]))
        elif file := space.media(path):
            self._media(file)
        else:
            self._json({"error": "Not found"}, 404)

    def do_GET(self):
        try:
            self._dispatch()
        except (ConnectionError, TimeoutError):
            pass
        except (ValueError, RecursionError, OSError):
            self._json({"error": "Invalid or unavailable request"}, 400)

    do_HEAD = do_POST = do_GET


class StudioServer(ThreadingHTTPServer):
    allow_reuse_address = os.name != "nt"
    workspace = None

    def server_close(self):
        super().server_close()
        if self.workspace is not None:
            self.workspace.queue.close()
            self.workspace = None


def create_server(root, port=17946):
    server = StudioServer(("127.0.0.1", port), Handler)
    try:
        server.instance = uuid4().hex
        server.workspace = Workspace(root)
        return server
    except BaseException:
        server.server_close()
        raise


def stop(root):
    """Signal only the instance named in this workspace. No network shutdown route."""
    state = Path(root).resolve(strict=True) / ".avs-studio"
    if state.resolve() != state:
        raise ValueError("Redirected state directory")
    owner = json.loads((state / "service.json").read_text(encoding="utf-8"))
    token = owner.get("instance")
    if not isinstance(token, str) or not re.fullmatch("[a-f0-9]{32}", token):
        raise ValueError("No active service")
    (state / ("stop-" + token)).touch(exist_ok=False)


def serve(root, port=17946):
    with create_server(root, port) as server:
        state = server.workspace.state
        instance = uuid4().hex
        signal = state / ("stop-" + instance)
        info = state / "service.json"
        url = f"http://127.0.0.1:{server.server_port}/"
        record = {"instance": instance, "pid": os.getpid(), "url": url}
        with tempfile.NamedTemporaryFile("w", dir=state, delete=False, encoding="utf-8") as tmp:
            json.dump(record, tmp)
        os.replace(tmp.name, info)
        print(url, flush=True)
        server.timeout = 1
        try:
            while not signal.exists():
                server.handle_request()
        except KeyboardInterrupt:
            pass
        finally:
            if info.is_file() and info.read_text(encoding="utf-8") == json.dumps(record):
                info.unlink()
            signal.unlink(missing_ok=True)
