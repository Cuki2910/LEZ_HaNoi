"""Localhost only. Read the crawler's checkpoints without using its browser."""
import json
import sqlite3
import time
from contextlib import closing
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Lock
from pathlib import Path

from crawlers.lez_hanoi.pilots import FACEBOOK_QUERIES, PILOTS

from .watchdog import CONTROL, DATA, FRAME, PROGRESS, atomic

HOST = "127.0.0.1:8766"


def report():
    state = json.loads(PROGRESS.read_text()) if PROGRESS.exists() else {"status": "Chưa chạy"}
    rows = []
    for pilot, (date, _) in PILOTS.items():
        path = DATA / ("expanded.sqlite" if state.get("expanded") else "watch.sqlite")
        stats = Counter()
        if path.exists():
            with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True)) as db:
                tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if "queue" in tables:
                    stats.update(dict(db.execute("SELECT state,count(*) FROM queue GROUP BY state")))
                    stats["found"] = stats.total()
                if "searches" in tables:
                    stats["searched"] = db.execute("SELECT count(*) FROM searches WHERE state='ok'").fetchone()[0]
                    stats["partial"] = db.execute("SELECT count(*) FROM searches WHERE state='partial'").fetchone()[0]
                if "posts" in tables:
                    stats["read"] = db.execute("SELECT count(*) FROM posts").fetchone()[0]
                if "comments" in tables:
                    stats["comments"], stats["replies"] = db.execute(
                        "SELECT count(*),count(parent_comment_id) FROM comments").fetchone()
        rows.append(dict(stats, pilot=pilot, date=date))
    log = DATA / "incidents.jsonl"
    errors = Counter()
    if log.exists():
        for line in log.read_text().splitlines():
            if line.endswith("}"):
                errors[json.loads(line)["reason"]] += 1
    return dict(state, rows=rows, errors=errors, queries=len(FACEBOOK_QUERIES), preview=FRAME.exists(), now=time.time())


class Handler(BaseHTTPRequestHandler):
    timeout = 5
    control_lock = Lock()

    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.headers.get("Host") != HOST or self.headers.get("Sec-Fetch-Site") not in (None,"none","same-origin"):
            return self.send_error(403)
        path = self.path.split("?")[0]
        if path == "/":
            data, kind = Path(__file__).with_name("monitor.html").read_bytes(), "text/html; charset=utf-8"
        elif path == "/status":
            data, kind = json.dumps(report()).encode(), "application/json"
        elif path == "/preview":
            try:
                data, kind = FRAME.read_bytes(), "image/jpeg"
            except FileNotFoundError:
                return self.send_error(404)
        else:
            return self.send_error(404)
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        if (self.headers.get("Host") != HOST or self.headers.get("Origin") != "http://" + HOST
                or self.path not in ("/pause", "/run", "/stop")):
            return self.send_error(403)
        with self.control_lock:
            atomic(CONTROL, self.path[1:].encode())
        self.send_response(204)
        self.end_headers()


if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", 8766), Handler).serve_forever()
