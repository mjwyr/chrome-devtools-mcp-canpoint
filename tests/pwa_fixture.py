"""A local installable PWA with no external network dependency."""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import struct
import threading
import zlib


def icon_png():
    def chunk(name, data):
        return struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name + data))
    pixels = (b"\x00" + bytes([32, 128, 224, 255]) * 192) * 192
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 192, 192, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(pixels)) + chunk(b"IEND", b""))


@contextmanager
def pwa_site():
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/manifest.json":
                content_type = "application/manifest+json"
                body = json.dumps({"id": "/", "name": "Canpoint PWA integration test", "short_name": "PWA test",
                                   "start_url": "/", "scope": "/", "display": "standalone",
                                   "icons": [{"src": "/icon.png", "sizes": "192x192", "type": "image/png"}]}).encode()
            elif self.path == "/icon.png":
                content_type, body = "image/png", icon_png()
            elif self.path == "/sw.js":
                content_type, body = "text/javascript", b"self.addEventListener('fetch', e => e.respondWith(fetch(e.request)));"
            else:
                content_type = "text/html"
                body = b'<html><head><title>PWA test</title><link rel="manifest" href="/manifest.json"></head><body><h1>PWA test</h1><script>navigator.serviceWorker.register("/sw.js")</script></body></html>'
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
