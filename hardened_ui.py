import os
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

DIRECTORY = os.path.expanduser("~/samaritan")

class HardenedHandler(SimpleHTTPRequestHandler):
    def end_headers(self):
        self.send_header("Content-Security-Policy", "default-src 'self' 'unsafe-inline' http://127.0.0.1:8082")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "strict-origin-when-cross-origin")
        super().end_headers()

    def log_message(self, *args):
        return

if __name__ == "__main__":
    handler = partial(HardenedHandler, directory=DIRECTORY)
    ThreadingHTTPServer(("127.0.0.1", 8083), handler).serve_forever()
