"""uv run --with cryptography python -m crawlers.dashboard"""
from collections import Counter
from contextlib import closing
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
from threading import Event, Lock, Thread
import time
import zlib

from cryptography.fernet import Fernet

from .lez_hanoi.pilots import PILOTS, window

ROOT = Path(__file__).resolve().parents[1]
HOST = "127.0.0.1:8767"
FB_DATA = ROOT / "data/facebook"
YT_DATA = ROOT / "data/youtube"
CRON_MINUTES = (3, 8, 13, 18, 23, 28, 33, 38, 43, 48, 53, 58)

_state_lock = Lock()
_refresh_lock = Lock()
_last_refresh = 0.0
_state: dict = {}
_wake_events: dict[str, Event] = {}


def gh(*args):
    return subprocess.check_output(
        ["gh", *args],
        cwd=ROOT,
        text=True,
        timeout=25,
        stderr=subprocess.DEVNULL,
    )


def _next_cron_tick_ms(now: datetime | None = None) -> int:
    current = now or datetime.now(UTC)
    base = current.replace(second=0, microsecond=0)
    for minute in CRON_MINUTES:
        candidate = base.replace(minute=minute)
        if candidate > current:
            return int(candidate.timestamp() * 1000)
    nxt = (base + timedelta(hours=1)).replace(minute=CRON_MINUTES[0])
    return int(nxt.timestamp() * 1000)


def _iso_duration_s(start_iso: str | None, end_iso: str | None) -> int | None:
    if not start_iso or not end_iso:
        return None
    try:
        t0 = datetime.fromisoformat(start_iso.replace("Z", "+00:00"))
        t1 = datetime.fromisoformat(end_iso.replace("Z", "+00:00"))
        return max(0, int((t1 - t0).total_seconds()))
    except ValueError:
        return None


def _open_ro(path: Path):
    return sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)


def _table_names(db: sqlite3.Connection) -> set[str]:
    return {
        row[0]
        for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type IN ('table', 'view')"
        )
    }


@lru_cache(maxsize=4)
def counts(run):
    cipher = Fernet((ROOT / ".secrets/youtube.key").read_bytes().strip())
    rows = {}
    with TemporaryDirectory() as folder:
        gh("run", "download", str(run), "-n", "youtube-pilots", "-D", folder)
        for p in PILOTS:
            blob = (Path(folder) / f"pilot_{p}.enc").read_bytes()
            with closing(sqlite3.connect(":memory:")) as db:
                db.deserialize(zlib.decompress(cipher.decrypt(blob)))
                tables = _table_names(db)
                videos = candidates = comments = replies = scanned = 0
                if "videos" in tables:
                    videos, candidates = db.execute(
                        "SELECT count(*), coalesce(sum(candidate), 0) FROM videos"
                    ).fetchone()
                if "comments" in tables:
                    comments, replies = db.execute(
                        "SELECT count(*), count(parent_comment_id) FROM comments"
                    ).fetchone()
                if "scans" in tables:
                    scanned = db.execute("SELECT count(*) FROM scans").fetchone()[0]
                rows[str(p)] = {
                    "videos": int(videos or 0),
                    "candidates": int(candidates or 0),
                    "comments": int(comments or 0),
                    "roots": int((comments or 0) - (replies or 0)),
                    "replies": int(replies or 0),
                    "scanned": int(scanned or 0),
                }
    return rows


def youtube_cloud():
    info = json.loads(gh("api", "repos/Cuki2910/LEZ_HaNoi/actions/workflows/youtube.yml"))
    active = info.get("state") == "active"
    runs = json.loads(
        gh(
            "run",
            "list",
            "-w",
            "youtube.yml",
            "-b",
            "main",
            "-L",
            "10",
            "--json",
            "databaseId,createdAt,updatedAt,status,conclusion,event",
        )
    )
    if not runs:
        return {
            "active": active,
            "status": "empty",
            "active_step": None,
            "time": None,
            "event": None,
            "id": None,
            "sample": None,
            "next_tick": _next_cron_tick_ms() if active else None,
            "rows": {},
            "runs": [],
        }

    latest = runs[0]
    success = next((r for r in runs if r.get("conclusion") == "success"), None)
    status = latest.get("conclusion") or latest.get("status")
    active_step = None
    if status == "in_progress":
        jobs = json.loads(gh("run", "view", str(latest["databaseId"]), "--json", "jobs"))
        for job in jobs.get("jobs", []):
            for step in job.get("steps", []):
                if step.get("status") == "in_progress":
                    active_step = step.get("name")
                    if step.get("name") == "Search YouTube":
                        status = "crawling"
                    break

    history = [
        {
            "id": r.get("databaseId"),
            "status": r.get("status"),
            "conclusion": r.get("conclusion"),
            "event": r.get("event"),
            "createdAt": r.get("createdAt"),
            "updatedAt": r.get("updatedAt"),
            "duration_s": _iso_duration_s(r.get("createdAt"), r.get("updatedAt")),
        }
        for r in runs[:8]
    ]
    return {
        "active": active,
        "status": status,
        "active_step": active_step,
        "time": latest.get("createdAt"),
        "event": latest.get("event"),
        "id": latest.get("databaseId"),
        "sample": success.get("updatedAt") if success else None,
        "next_tick": _next_cron_tick_ms() if active else None,
        "rows": counts(success["databaseId"]) if success else {},
        "runs": history,
    }


def youtube_local():
    rows: dict = {}
    has_lez = False
    latest_mtime = 0
    for p in PILOTS:
        lez_path = YT_DATA / f"pilot_{p}/lez.sqlite"
        smoke_path = YT_DATA / f"pilot_{p}/smoke.sqlite"
        if lez_path.exists():
            db_path = lez_path
            has_lez = True
        elif smoke_path.exists():
            db_path = smoke_path
        else:
            rows[str(p)] = {
                "videos": 0,
                "candidates": 0,
                "comments": 0,
                "roots": 0,
                "replies": 0,
                "db_name": None,
                "updated_at": None,
            }
            continue
        mtime_ms = int(db_path.stat().st_mtime * 1000)
        latest_mtime = max(latest_mtime, mtime_ms)
        with closing(_open_ro(db_path)) as db:
            tables = _table_names(db)
            videos = candidates = comments = replies = 0
            if "videos" in tables:
                videos, candidates = db.execute(
                    "SELECT count(*), coalesce(sum(candidate), 0) FROM videos"
                ).fetchone()
            if "comments" in tables:
                comments, replies = db.execute(
                    "SELECT count(*), count(parent_comment_id) FROM comments"
                ).fetchone()
            rows[str(p)] = {
                "videos": int(videos or 0),
                "candidates": int(candidates or 0),
                "comments": int(comments or 0),
                "roots": int((comments or 0) - (replies or 0)),
                "replies": int(replies or 0),
                "db_name": db_path.name,
                "updated_at": mtime_ms,
            }
    return {
        "dataset": "lez" if has_lez else "smoke",
        "updated_at": latest_mtime or None,
        "rows": rows,
    }


def facebook_local():
    progress_path = FB_DATA / "progress.json"
    progress = {}
    if progress_path.exists():
        try:
            progress = json.loads(progress_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            progress = {}
    status = str(progress.get("status") or "Chưa chạy")
    at = progress.get("at")
    live = (status == "Đang chạy") and bool(at) and (time.time() - float(at) < 90)

    rows: dict = {}
    watch_posts = 0
    watch_comments = 0
    latest_mtime = 0
    for p in PILOTS:
        expanded_path = FB_DATA / f"pilot_{p}/expanded.sqlite"
        watch_path = FB_DATA / f"pilot_{p}/watch.sqlite"
        if watch_path.exists():
            with closing(_open_ro(watch_path)) as wdb:
                wtables = _table_names(wdb)
                if "posts" in wtables:
                    watch_posts += int(wdb.execute("SELECT count(*) FROM posts").fetchone()[0] or 0)
                if "comments" in wtables:
                    watch_comments += int(wdb.execute("SELECT count(*) FROM comments").fetchone()[0] or 0)

        db_path = expanded_path if expanded_path.exists() else watch_path
        if not db_path.exists():
            rows[str(p)] = {
                "db_name": None,
                "found": 0,
                "sampled": 0,
                "pending": 0,
                "off_topic": 0,
                "unverified": 0,
                "no_visible_comments": 0,
                "outside": 0,
                "error": 0,
                "searched_ok": 0,
                "searched_partial": 0,
                "posts": 0,
                "checked": 0,
                "roots": 0,
                "replies": 0,
                "comments_raw": 0,
                "updated_at": None,
            }
            continue

        mtime_ms = int(db_path.stat().st_mtime * 1000)
        latest_mtime = max(latest_mtime, mtime_ms)
        q_counts: Counter = Counter()
        searched_ok = searched_partial = 0
        posts = checked = replies = comments_raw = 0
        with closing(_open_ro(db_path)) as db:
            tables = _table_names(db)
            if "queue" in tables:
                q_counts.update(dict(db.execute("SELECT state, count(*) FROM queue GROUP BY state")))
            if "searches" in tables:
                s_counts = dict(db.execute("SELECT state, count(*) FROM searches GROUP BY state"))
                searched_ok = int(s_counts.get("ok") or 0)
                searched_partial = int(s_counts.get("partial") or 0)
            if "posts" in tables:
                posts = int(db.execute("SELECT count(*) FROM posts").fetchone()[0] or 0)
            if "comments" in tables:
                comments_raw = int(db.execute("SELECT count(*) FROM comments").fetchone()[0] or 0)
            comment_src = "checked_comments" if "checked_comments" in tables else ("comments" if "comments" in tables else None)
            if comment_src:
                checked, replies = db.execute(
                    f"SELECT count(*), count(parent_comment_id) FROM {comment_src}"
                ).fetchone()
                checked = int(checked or 0)
                replies = int(replies or 0)

        rows[str(p)] = {
            "db_name": db_path.name,
            "found": int(q_counts.total()),
            "sampled": int(q_counts.get("sampled") or 0),
            "pending": int(q_counts.get("pending") or 0),
            "off_topic": int(q_counts.get("off_topic") or 0),
            "unverified": int(q_counts.get("unverified") or 0),
            "no_visible_comments": int(q_counts.get("no_visible_comments") or 0),
            "outside": int(q_counts.get("outside") or 0),
            "error": int(q_counts.get("error") or 0),
            "searched_ok": searched_ok,
            "searched_partial": searched_partial,
            "posts": posts,
            "checked": checked,
            "roots": checked - replies,
            "replies": replies,
            "comments_raw": comments_raw,
            "updated_at": mtime_ms,
        }

    incidents_path = FB_DATA / "incidents.jsonl"
    inc_counts: Counter = Counter()
    if incidents_path.exists():
        for line in incidents_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            stripped = line.strip()
            if not stripped.startswith("{"):
                continue
            try:
                reason = json.loads(stripped).get("reason")
                if reason:
                    inc_counts[str(reason)] += 1
            except json.JSONDecodeError:
                continue

    return {
        "status": status,
        "live": live,
        "step": progress.get("step"),
        "pilot": progress.get("pilot"),
        "query": progress.get("query"),
        "expanded": bool(progress.get("expanded")),
        "at": int(float(at) * 1000) if at else None,
        "restart": progress.get("restart"),
        "updated_at": latest_mtime or None,
        "watch_posts": watch_posts,
        "watch_comments": watch_comments,
        "incidents_total": int(inc_counts.total()),
        "incidents": inc_counts.most_common(4),
        "rows": rows,
    }


SOURCES = (
    ("youtube_cloud", youtube_cloud, 12),
    ("youtube_local", youtube_local, 10),
    ("facebook_local", facebook_local, 5),
)


def poll(name, source, interval):
    event = _wake_events[name]
    while True:
        try:
            fresh = dict(source(), checked=int(time.time() * 1000))
            with _state_lock:
                _state[name] = fresh
        except Exception as exc:
            with _state_lock:
                prev = dict(_state.get(name) or {})
                prev["error"] = type(exc).__name__
                _state[name] = prev
        event.wait(interval)
        event.clear()


def _pilots_meta() -> dict:
    meta = {}
    for p in PILOTS:
        start, end = window(p)
        end_inclusive = end - timedelta(days=1)
        meta[str(p)] = {
            "start": start.date().isoformat(),
            "end": end_inclusive.date().isoformat(),
        }
    return meta


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send_headers(self, code: int, mime: str, length: int):
        self.send_response(code)
        self.send_header("Content-Type", mime)
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(length))
        self.end_headers()

    def do_GET(self):
        if self.headers.get("Host") != HOST or self.headers.get("Sec-Fetch-Site") == "cross-site":
            return self.send_error(403)
        path = self.path.split("?", 1)[0]
        if path == "/status":
            with _state_lock:
                payload = dict(
                    _state,
                    pilots=_pilots_meta(),
                    server_time=int(time.time() * 1000),
                )
            content = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            mime = "application/json; charset=utf-8"
        elif path == "/":
            content = Path(__file__).with_suffix(".html").read_bytes()
            mime = "text/html; charset=utf-8"
        else:
            return self.send_error(404)
        self._send_headers(200, mime, len(content))
        self.wfile.write(content)

    def do_POST(self):
        global _last_refresh
        path = self.path.split("?", 1)[0]
        if (
            self.headers.get("Host") != HOST
            or self.headers.get("Origin") != f"http://{HOST}"
            or path != "/refresh"
        ):
            return self.send_error(403)
        with _refresh_lock:
            now = time.monotonic()
            throttled = (now - _last_refresh) < 3.0
            if not throttled:
                _last_refresh = now
                for event in _wake_events.values():
                    event.set()
        content = json.dumps({"triggered": not throttled, "throttled": throttled}).encode("utf-8")
        self._send_headers(202, "application/json; charset=utf-8", len(content))
        self.wfile.write(content)


def main():
    for name, source, interval in SOURCES:
        _wake_events[name] = Event()
        Thread(target=poll, args=(name, source, interval), daemon=True).start()
    ThreadingHTTPServer(("127.0.0.1", 8767), Handler).serve_forever()


if __name__ == "__main__":
    main()
