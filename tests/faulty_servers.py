"""HTTP and FTP servers that misbehave on purpose (local, no network needed)."""

from __future__ import annotations

import http.server
import re
import socket
import socketserver
import threading
import time


class _Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def do_GET(self):
        srv, name = self.server, self.path.lstrip("/")
        rng = self.headers.get("Range")
        with srv.lock:
            n = len(srv.requests)
            srv.requests.append((name, rng))
        fault = srv.policy(n, name, rng) or {}
        data = srv.files.get(name)
        self.close_connection = True
        status = fault.get("status") or (404 if data is None else 0)
        if status:
            self.send_response(status)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        body = data
        if rng and not fault.get("no_range"):
            a, b = (int(x) for x in re.match(r"bytes=(\d+)-(\d+)", rng).groups())
            b = min(b, len(data) - 1)
            body = data[a:b + 1]
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {a}-{b}/{len(data)}")
        else:
            self.send_response(200)
        for key, value in fault.get("headers", {}).items():
            self.send_header(key, value)
        if not fault.get("no_length"):
            self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        body = body[:int(len(body) * fault.get("cut", 1))]
        step = 65536
        for i in range(0, len(body), step):
            self.wfile.write(body[i:i + step])
            if fault.get("slow"):
                time.sleep(fault["slow"])


class FaultyServer(socketserver.ThreadingTCPServer):
    """``policy(n, name, range)`` is asked before each answer and returns what goes wrong
    with it: ``status``, ``no_range``, ``no_length``, ``cut`` (the part that is sent),
    ``slow`` (seconds per 64 KiB), ``headers``."""

    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 128

    def __init__(self, files):
        super().__init__(("127.0.0.1", 0), _Handler)
        self.files, self.requests, self.lock = files, [], threading.Lock()
        self.policy = lambda n, name, rng: {}

    def handle_error(self, request, client_address):
        return

    def url(self, name):
        return f"http://127.0.0.1:{self.server_address[1]}/{name}"

    def __enter__(self):
        threading.Thread(target=self.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *exc):
        self.shutdown()
        self.server_close()


class _FtpHandler(socketserver.StreamRequestHandler):
    def say(self, text):
        self.wfile.write(text.encode() + b"\r\n")

    def handle(self):
        data, rest, listener = self.server.data, 0, None
        with self.server.lock:
            self.server.open += 1
        try:
            self.say("220 ready")
            for raw in self.rfile:
                cmd, _, arg = raw.decode().strip().partition(" ")
                if cmd == "USER":
                    self.say("331 password")
                elif cmd == "PASS":
                    self.say("230 ok")
                elif cmd == "TYPE":
                    self.say("200 ok")
                elif cmd == "SIZE":
                    self.say(f"213 {len(data)}")
                elif cmd == "REST":
                    rest = int(arg)
                    self.say("350 ok")
                elif cmd == "EPSV":
                    listener = socket.create_server(("127.0.0.1", 0))
                    self.say(f"229 ok (|||{listener.getsockname()[1]}|)")
                elif cmd == "RETR":
                    self.say("150 here it comes")
                    conn, _ = listener.accept()
                    listener.close()
                    try:
                        with conn:
                            conn.sendall(data[rest:])
                        self.say("226 done")
                    except OSError:
                        # What vsftpd and pyftpdlib answer when the client hangs up.
                        self.say("426 connection closed; transfer aborted")
                    rest = 0
                elif cmd == "QUIT":
                    self.say("221 bye")
                    return
                else:
                    self.say("502 what?")
        except OSError:
            pass
        finally:
            with self.server.lock:
                self.server.open -= 1


class FtpServer(socketserver.ThreadingTCPServer):
    """One file, with ``REST``, for any path. ``open`` counts control connections."""

    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 128

    def __init__(self, data):
        super().__init__(("127.0.0.1", 0), _FtpHandler)
        self.data, self.open, self.lock = data, 0, threading.Lock()

    def handle_error(self, request, client_address):
        return

    @property
    def port(self):
        return self.server_address[1]

    __enter__ = FaultyServer.__enter__
    __exit__ = FaultyServer.__exit__
