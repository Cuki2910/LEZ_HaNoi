"""uv run --with cryptography python -m crawlers.dashboard"""
from bisect import bisect_left, bisect_right
from collections import Counter
from contextlib import closing
from datetime import UTC, datetime, timedelta, timezone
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
from urllib.parse import parse_qs, urlparse
import zlib

from cryptography.fernet import Fernet

from .lez_hanoi.pilots import DATA, PHASE, PILOTS, RUN_ID, RUNS_SINCE, window

ROOT = Path(__file__).resolve().parents[1]
HOST = "127.0.0.1:8767"
FB_DATA = DATA / "facebook"
ARTIFACT = f"youtube-{PHASE}"
CRON_MINUTES = (3, 8, 13, 18, 23, 28, 33, 38, 43, 48, 53, 58)
VN_TZ = timezone(timedelta(hours=7))
CHART_RANGES = {"1h": 3600, "6h": 6 * 3600, "24h": 24 * 3600}

_state_lock = Lock()
_refresh_lock = Lock()
_last_refresh = 0.0
_state: dict = {}
_timestamps: dict[str, tuple[float, ...]] = {"facebook": (), "youtube": ()}
_wake_events: dict[str, Event] = {}


def _parse_ts_sec(text: str | None) -> float | None:
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(str(text).strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=VN_TZ)
    return dt.astimezone(timezone.utc).timestamp()


def _build_series(rng: str, now_sec: float | None = None) -> dict:
    chosen = rng if rng in ("1h", "6h", "24h", "all") else "6h"
    with _state_lock:
        ts_map = {
            "facebook": _timestamps.get("facebook", ()),
            "youtube": _timestamps.get("youtube", ()),
        }
    now = now_sec if now_sec is not None else time.time()
    if chosen in CHART_RANGES:
        start = now - CHART_RANGES[chosen]
    else:
        earliest = [arr[0] for arr in ts_map.values() if arr]
        start = min(earliest) if earliest else (now - 3600.0)
    start = min(start, now - 120.0)
    n = 60
    step = (now - start) / n
    edges = [start + step * (i + 1) for i in range(n)]
    base: dict[str, int] = {}
    series: dict[str, list[int]] = {}
    window_delta: dict[str, int] = {}
    recent_per_hour: dict[str, int] = {}
    totals: dict[str, int] = {}
    cutoff_15m = now - 900.0
    for p, arr in ts_map.items():
        b = bisect_left(arr, start)
        vals = [bisect_right(arr, edge) for edge in edges]
        base[p] = b
        series[p] = vals
        window_delta[p] = vals[-1] - b
        recent_per_hour[p] = (len(arr) - bisect_left(arr, cutoff_15m)) * 4
        totals[p] = len(arr)
    return {
        "range": chosen,
        "start": int(start * 1000),
        "now": int(now * 1000),
        "times": [int(edge * 1000) for edge in edges],
        "base": base,
        "series": series,
        "window_delta": window_delta,
        "recent_per_hour": recent_per_hour,
        "totals": totals,
    }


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
    ts_list: list[float] = []
    with TemporaryDirectory() as folder:
        gh("run", "download", str(run), "-n", ARTIFACT, "-D", folder)
        for p in PILOTS:
            blob = (Path(folder) / f"{PHASE}.enc").read_bytes()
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
                    for (crawled_at,) in db.execute(
                        "SELECT crawled_at FROM comments WHERE crawled_at IS NOT NULL"
                    ):
                        parsed_ts = _parse_ts_sec(crawled_at)
                        if parsed_ts is not None:
                            ts_list.append(parsed_ts)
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
    return rows, tuple(sorted(ts_list))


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
    runs = [r for r in runs if r["createdAt"] >= RUNS_SINCE]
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
            "rows": {str(RUN_ID): dict.fromkeys(
                ("videos", "candidates", "comments", "roots", "replies", "scanned"), 0)},
            "runs": [],
            "_timestamps": (),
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
    yt_rows, yt_ts = counts(success["databaseId"]) if success else ({}, ())
    return {
        "active": active,
        "status": status,
        "active_step": active_step,
        "time": latest.get("createdAt"),
        "event": latest.get("event"),
        "id": latest.get("databaseId"),
        "sample": success.get("updatedAt") if success else None,
        "next_tick": _next_cron_tick_ms() if active else None,
        "rows": yt_rows,
        "runs": history,
        "_timestamps": yt_ts,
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
    fb_ts: list[float] = []
    watch_posts = 0
    watch_comments = 0
    latest_mtime = 0
    for p in PILOTS:
        expanded_path = FB_DATA / "expanded.sqlite"
        watch_path = FB_DATA / "watch.sqlite"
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
                for (crawled_at,) in db.execute(
                    f"SELECT crawled_at FROM {comment_src} WHERE crawled_at IS NOT NULL"
                ):
                    parsed_ts = _parse_ts_sec(crawled_at)
                    if parsed_ts is not None:
                        fb_ts.append(parsed_ts)

        rows[str(p)] = {
            "db_name": db_path.name,
            "found": int(q_counts.total()),
            "sampled": int(q_counts.get("sampled") or 0),
            "pending": int((q_counts.get("pending") or 0) + (q_counts.get("deferred") or 0)),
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
        "_timestamps": tuple(sorted(fb_ts)),
    }


SOURCES = (
    ("youtube_cloud", youtube_cloud, 12),
    ("facebook_local", facebook_local, 5),
)


def poll(name, source, interval):
    event = _wake_events[name]
    while True:
        try:
            raw = source()
            ts = raw.pop("_timestamps", None)
            fresh = dict(raw, checked=int(time.time() * 1000))
            with _state_lock:
                _state[name] = fresh
                if ts is not None:
                    if name == "youtube_cloud":
                        _timestamps["youtube"] = tuple(ts)
                    elif name == "facebook_local":
                        _timestamps["facebook"] = tuple(ts)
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
        parsed = urlparse(self.path)
        path = parsed.path
        if path == "/status":
            rng = parse_qs(parsed.query).get("range", ["6h"])[0]
            growth = _build_series(rng)
            with _state_lock:
                payload = dict(
                    _state,
                    growth=growth,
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
