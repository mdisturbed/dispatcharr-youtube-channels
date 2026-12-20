"""Local HTTP server that plays a channel's stored videos back to back with ffmpeg.

Single-threaded by design: Dispatcharr gives a plugin service one thread and asks plugins not
to create their own. Each viewer's socket is handed straight to an ffmpeg process, so no video
data passes through Python.
"""
from __future__ import annotations

import math
import os
import subprocess
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from .config import key
from .schedule import now_playing

MAX_ENTRIES = 2000


def loops_for(total_seconds: float, n_items: int) -> int:
    """How many times to repeat the playlist so one tune-in can run for a day."""
    if total_seconds <= 0 or n_items <= 0:
        return 1
    want = math.ceil(86400 / total_seconds) + 1
    return max(1, min(want, MAX_ENTRIES // n_items))


def _quote(path: str) -> str:
    return "'" + path.replace("'", "'\\''") + "'"


def concat_script(items, index: int, offset: float, loops: int = 3) -> str:
    live = [(i, it) for i, it in enumerate(items) if it.duration and it.duration > 0]
    start = next((n for n, (i, _) in enumerate(live) if i == index), 0)
    order = [it for _, it in live[start:] + live[:start]]
    lines = ["ffconcat version 1.0"]
    for n, it in enumerate(order * max(1, loops)):
        lines.append(f"file {_quote(it.path)}")
        if n == 0 and offset > 0:
            lines.append(f"inpoint {offset:.3f}")
    return "\n".join(lines) + "\n"


def ffmpeg_args(script_path: str) -> list:
    return ["ffmpeg", "-hide_banner", "-loglevel", "error", "-re", "-f", "concat", "-safe", "0",
            "-i", script_path, "-c", "copy", "-f", "mpegts", "pipe:1"]


STREAM_HEADERS = (b"HTTP/1.0 200 OK\r\nContent-Type: video/mp2t\r\n"
                  b"Cache-Control: no-store\r\nConnection: close\r\n\r\n")


class _Server(HTTPServer):
    allow_reuse_address = True

    def __init__(self, *a, **kw):
        self.handed_off = set()
        super().__init__(*a, **kw)

    def shutdown_request(self, request):
        if id(request) in self.handed_off:          # ffmpeg owns the connection now
            self.handed_off.discard(id(request))
            request.close()
        else:
            super().shutdown_request(request)

    def handle_error(self, request, client_address):   # a rude client must not spam the log
        pass


class PlayoutServer:
    def __init__(self, lib_loader, port: int, work_dir, clock=time.time, log=None):
        self._lib_loader, self._clock = lib_loader, clock
        self._want_port = port
        self.work_dir = Path(work_dir)
        self._log = log or (lambda msg: None)
        self._procs: list = []                       # (channel key, Popen, script path)
        self._lock = threading.Lock()
        self._httpd = None
        self.port = None
        self.address = None

    def bind(self, retries: int = 5, wait: float = 1.0) -> None:
        """Open the listening socket. Retries because a previous leader may still be closing."""
        self.work_dir.mkdir(parents=True, exist_ok=True)
        for stale in self.work_dir.glob("*.ffconcat"):
            stale.unlink(missing_ok=True)
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"
            timeout = 10                             # a silent client cannot block the loop

            def log_message(self, *args):
                pass

            def _text(self, code: int, body: str):
                data = body.encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(data)

            def do_HEAD(self):
                self.do_GET()

            def do_GET(self):
                path = self.path.split("?", 1)[0].rstrip("/")
                if path == "/health":
                    return self._text(200, "ok")
                if not path.startswith("/ch/"):
                    return self._text(404, "not found")
                outer._serve(self, key(path[len("/ch/"):]))

        last = None
        for attempt in range(max(1, retries)):
            try:
                self._httpd = _Server(("127.0.0.1", self._want_port), Handler)
                break
            except OSError as exc:
                last = exc
                time.sleep(wait)
        else:
            raise last
        self.address = self._httpd.server_address
        self.port = self.address[1]

    def serve_until(self, stop_event, tick=None, poll: float = 1.0) -> None:
        """Accept viewers until stop_event is set. tick() runs about once per poll."""
        self._httpd.timeout = poll
        while not stop_event.is_set():
            try:
                self._httpd.handle_request()
            except Exception as exc:
                self._log(f"playout: {exc}")
            self._reap()
            if tick is not None:
                tick()

    def close(self) -> None:
        with self._lock:
            procs, self._procs = self._procs, []
        for _, proc, script in procs:
            try:
                proc.kill()
                proc.wait(timeout=5)
            except Exception:
                pass
            Path(script).unlink(missing_ok=True)
        if self._httpd is not None:
            self._httpd.server_close()
            self._httpd = None

    def _reap(self) -> None:
        with self._lock:
            live = []
            for entry in self._procs:
                if entry[1].poll() is None:
                    live.append(entry)
                else:
                    Path(entry[2]).unlink(missing_ok=True)
            self._procs = live

    def active(self) -> dict:
        self._reap()
        out: dict = {}
        with self._lock:
            for chan_key, _, _ in self._procs:
                out[chan_key] = out.get(chan_key, 0) + 1
        return out

    def _serve(self, handler, chan_key: str) -> None:
        try:
            lib = self._lib_loader()
        except Exception as exc:                       # state unreadable: say so, do not hang
            return handler._text(503, f"library unavailable: {exc}")
        if not lib.has(chan_key):
            return handler._text(404, "unknown channel")
        cs = lib.channel(chan_key)
        cur = now_playing(cs.items, cs.anchor, self._clock())
        if cur is None:
            return handler._text(503, "no videos stored for this channel yet")
        if not os.path.isfile(cs.items[cur[0]].path):
            return handler._text(503, f"video file missing: {cs.items[cur[0]].path}")
        if handler.command == "HEAD":
            handler.send_response(200)
            handler.send_header("Content-Type", "video/mp2t")
            handler.end_headers()
            return
        present = [it for it in cs.items if os.path.isfile(it.path)]
        idx = present.index(cs.items[cur[0]])
        total = sum(it.duration for it in present if it.duration > 0)
        script = self.work_dir / f"{chan_key}-{uuid.uuid4().hex}.ffconcat"
        try:
            script.write_text(concat_script(present, idx, cur[1], loops_for(total, len(present))),
                              encoding="utf-8")
            handler.wfile.write(STREAM_HEADERS)
            handler.wfile.flush()
            sock = handler.connection
            sock.settimeout(None)
            os.set_blocking(sock.fileno(), True)       # ffmpeg needs a blocking socket
            proc = subprocess.Popen(ffmpeg_args(str(script)), stdout=sock.fileno(),
                                    stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
        except OSError as exc:
            script.unlink(missing_ok=True)
            self._log(f"playout {chan_key}: {exc}")
            return
        handler.server.handed_off.add(id(handler.request))
        with self._lock:
            self._procs.append((chan_key, proc, str(script)))
