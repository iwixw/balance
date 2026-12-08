from hmac import compare_digest
from http.cookies import SimpleCookie
from http.server import ThreadingHTTPServer
from pathlib import Path
from secrets import token_urlsafe
from threading import Thread

import app

server = None
session_cookie = token_urlsafe(32)


class MobileHandler(app.BalanceHandler):
    def authorized(self):
        cookies = SimpleCookie(self.headers.get("Cookie", ""))
        session = cookies.get("balance_session")
        if (
            self.headers.get("Host") == f"127.0.0.1:{self.server.server_port}"
            and session is not None
            and compare_digest(session.value.encode(), session_cookie.encode())
        ):
            return True
        self.send_error(403)
        return False

    def do_GET(self):
        if self.authorized():
            super().do_GET()

    def do_POST(self):
        if self.authorized():
            super().do_POST()


def start(files_dir, assets_dir):
    global server
    if server is None:
        app.DATABASE = Path(files_dir) / "balance.sqlite3"
        app.ROOT = Path(assets_dir)
        app.initialize()
        server = ThreadingHTTPServer(("127.0.0.1", 0), MobileHandler)
        Thread(target=server.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{server.server_port}"


def authentication():
    return session_cookie
