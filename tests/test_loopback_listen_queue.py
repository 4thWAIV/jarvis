"""The engine's and JARVIS's loopback servers accept a burst of connections
at once: a package run's research opens one per search together, and a listen
queue of socketserver's default 5 dropped the rest until their connect timed
out (Errno 60, job-92f211c7409f)."""
import http.client
import socket
import threading
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler

from jarvis.loopback_http import LoopbackHTTPServer, LoopbackThreadingHTTPServer


def test_the_listen_queue_is_the_system_s():
    assert LoopbackHTTPServer.request_queue_size == socket.SOMAXCONN
    assert LoopbackThreadingHTTPServer.request_queue_size == socket.SOMAXCONN


class _Slow(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *args):
        pass


def test_forty_connections_opened_at_once_all_connect():
    server = LoopbackThreadingHTTPServer(("127.0.0.1", 0), _Slow)
    port = server.server_address[1]
    # Not serving yet: every connection must wait in the listen queue.
    def connect(_):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        conn.connect()
        return conn
    with ThreadPoolExecutor(max_workers=40) as pool:
        conns = list(pool.map(connect, range(40)))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        for conn in conns:
            conn.request("GET", "/")
            assert conn.getresponse().read() == b"ok"
            conn.close()
    finally:
        server.shutdown()
        server.server_close()
