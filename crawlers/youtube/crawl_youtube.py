"""YouTube Data API v3, chuyển từ electric_bus sang LEZ Hà Nội."""
import argparse
import json
import os
import re
import sqlite3
import time
import urllib.parse
import urllib.request
from contextlib import closing
from datetime import UTC, datetime
from itertools import islice
from pathlib import Path
from urllib.error import HTTPError, URLError

from crawlers.lez_hanoi.filter import matches
from crawlers.lez_hanoi.pilots import PILOTS, QUERIES, window
from crawlers.lez_hanoi.records import author_hash, ensure_columns

DATA = Path(__file__).resolve().parents[2] / "data/youtube"
BASE_URL = "https://www.googleapis.com/youtube/v3"
_last_call_at = 0.0
_ROTATE_REASONS = {"quotaExceeded", "dailyLimitExceeded"}
_KEY_SPLIT_RE = re.compile(r"[\s,;]+")
_NUMBERED_KEY_RE = re.compile(r"^YOUTUBE_API_KEY_(\d+)$")
_exhausted_keys: set[str] = set()
_key_index = 0
_key_index_initialized = False


class YouTubeAPIError(Exception):
    pass


def _load_api_keys() -> list[str]:
    candidates: list[str] = []
    multi = os.environ.get("YOUTUBE_API_KEYS", "")
    if multi:
        candidates.extend(_KEY_SPLIT_RE.split(multi))
    single = os.environ.get("YOUTUBE_API_KEY", "")
    if single:
        candidates.append(single)
    numbered = []
    for name, value in os.environ.items():
        match = _NUMBERED_KEY_RE.match(name)
        if match and value:
            numbered.append((int(match.group(1)), value))
    numbered.sort(key=lambda item: item[0])
    candidates.extend(value for _, value in numbered)

    keys: list[str] = []
    seen: set[str] = set()
    for raw in candidates:
        cleaned = raw.strip().strip('"').strip("'")
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            keys.append(cleaned)
    if not keys:
        raise SystemExit("Thiếu YOUTUBE_API_KEY hoặc YOUTUBE_API_KEYS")
    return keys


def _next_available_key(keys: list[str]) -> tuple[int, str] | None:
    total = len(keys)
    for offset in range(total):
        idx = (_key_index + offset) % total
        key = keys[idx]
        if key not in _exhausted_keys:
            return idx, key
    return None


def _api_get(path, **params):
    global _last_call_at, _key_index, _key_index_initialized
    keys = _load_api_keys()
    if not _key_index_initialized:
        run_num = os.environ.get("GITHUB_RUN_NUMBER", "").strip()
        _key_index = int(run_num) % len(keys) if run_num.isdecimal() else 0
        _key_index_initialized = True
    url = f"{BASE_URL}/{path}?{urllib.parse.urlencode(params)}"
    while True:
        picked = _next_available_key(keys)
        if picked is None:
            raise YouTubeAPIError("quotaExceeded")
        idx, key = picked
        req = urllib.request.Request(url, headers={"X-Goog-Api-Key": key})
        rotated = False
        for attempt in range(3):
            time.sleep(max(0, 3 - (time.monotonic() - _last_call_at)))
            try:
                with urllib.request.urlopen(req, timeout=30) as resp:
                    _key_index = idx
                    return json.load(resp)
            except HTTPError as exc:
                if exc.code not in (408, 429, 500, 502, 503, 504):
                    try:
                        error = json.load(exc)["error"]
                        reason = error.get("errors", [{}])[0].get("reason", error.get("status"))
                    except (ValueError, KeyError, TypeError):
                        reason = f"HTTP {exc.code}"
                    if reason in _ROTATE_REASONS:
                        _exhausted_keys.add(key)
                        _key_index = (idx + 1) % len(keys)
                        rotated = True
                        break
                    raise YouTubeAPIError(reason) from None
                if attempt == 2:
                    raise YouTubeAPIError(f"HTTP {exc.code}") from None
            except (URLError, TimeoutError, ConnectionError):
                if attempt == 2:
                    raise YouTubeAPIError("networkError") from None
            finally:
                _last_call_at = time.monotonic()
            time.sleep(5 * 2**attempt)
        if not rotated:
            raise YouTubeAPIError("quotaExceeded")


def fetch_page(path, **params):
    data = _api_get(path, **params)
    token = data.get("nextPageToken")
    if token and token == params.get("pageToken"):
        raise YouTubeAPIError("repeatedPageToken")
    return data.get("items", []), token


def pages(path, **params):
    while True:
        items, token = fetch_page(path, **params)
        yield items
        if not token:
            return
        params["pageToken"] = token


def discover(db, smoke, pilot, *, resume=False):
    start, end = window(pilot)
    focus = PILOTS[pilot][1]
    seen = set()
    queries = focus if smoke else tuple(dict.fromkeys(focus + QUERIES))
    token = None
    selected = queries
    if resume:
        db.execute("CREATE TABLE IF NOT EXISTS cursor (query TEXT, token TEXT)")
        row = db.execute("SELECT query, token FROM cursor").fetchone()
        query, token = row if row and row[0] in queries else (queries[0], None)
        selected = (query,)
    for query in selected:
        params = dict(part="id", type="video", q=query, relevanceLanguage="vi",
                      order="relevance" if smoke else "date", maxResults=25 if smoke else 50,
                      publishedAfter=start.isoformat(), publishedBefore=end.isoformat())
        while True:
            if token:
                params["pageToken"] = token
            try:
                batch, token = fetch_page("search", **params)
            except YouTubeAPIError as exc:
                if not (resume and token and str(exc) == "invalidPageToken"):
                    raise
                batch, token = [], None
            ids = [item["id"]["videoId"] for item in batch if item["id"]["videoId"] not in seen]
            print(query, len(batch), "kết quả,", len(ids), "ID mới")
            if ids:
                data = _api_get("videos", part="snippet,statistics", id=",".join(ids))
                with db:
                    for item in data["items"]:
                        vid, s = item["id"], item["snippet"]
                        seen.add(vid)
                        if not start <= datetime.fromisoformat(s["publishedAt"]) < end:
                            continue
                        title, desc = s["title"], s.get("description", "")
                        candidate = matches(title=title, description=desc)
                        count = item.get("statistics", {}).get("commentCount")
                        db.execute(
                            """INSERT OR REPLACE INTO videos (
                                video_id, title, description, published_at, query,
                                candidate, comment_count, crawled_at, channel_id
                            ) VALUES (?,?,?,?,?,?,?,?,?)""",
                            (vid, title, desc, s["publishedAt"], query, candidate,
                             count, datetime.now(UTC).isoformat(), s.get("channelId")),
                        )
                        if candidate:
                            print(vid, count, title)
            if resume:
                following = query if token else queries[(queries.index(query) + 1) % len(queries)]
                with db:
                    db.execute("DELETE FROM cursor")
                    db.execute("INSERT INTO cursor VALUES (?,?)", (following, token))
                return
            if smoke or not token:
                break
    print("Đã kiểm tra", len(seen), "video riêng biệt")


def discover_channels(db, pilot, *, min_videos=2, max_pages=3):
    """Quét uploads playlist của kênh có >=min_videos ứng viên (rẻ gấp 100 lần search.list)."""
    start, end = window(pilot)
    with db:
        db.execute("""CREATE TABLE IF NOT EXISTS channel_scans (
            channel_id TEXT PRIMARY KEY, playlist_id TEXT, next_token TEXT,
            done INTEGER DEFAULT 0, updated_at TEXT)""")
    missing = [
        r[0] for r in db.execute(
            "SELECT video_id FROM videos WHERE candidate=1 AND (channel_id IS NULL OR channel_id='') LIMIT 50"
        )
    ]
    if missing:
        data = _api_get("videos", part="snippet", id=",".join(missing))
        with db:
            for item in data.get("items", []):
                cid = item.get("snippet", {}).get("channelId")
                if cid:
                    db.execute("UPDATE videos SET channel_id=? WHERE video_id=?", (cid, item["id"]))
    row = db.execute(
        """SELECT v.channel_id, cs.playlist_id, cs.next_token
           FROM videos v
           LEFT JOIN channel_scans cs ON cs.channel_id = v.channel_id
           WHERE v.candidate=1 AND v.channel_id IS NOT NULL AND v.channel_id != ''
             AND coalesce(cs.done, 0) = 0
           GROUP BY v.channel_id
           HAVING count(*) >= ?
           ORDER BY count(*) DESC, v.channel_id
           LIMIT 1""",
        (min_videos,),
    ).fetchone()
    if not row:
        return 0
    cid, playlist_id, token = row
    now_iso = datetime.now(UTC).isoformat()
    if not playlist_id:
        data = _api_get("channels", part="contentDetails", id=cid)
        items = data.get("items", [])
        if not items:
            with db:
                db.execute(
                    "INSERT OR REPLACE INTO channel_scans VALUES (?,?,?,?,?)",
                    (cid, None, None, 1, now_iso),
                )
            return 0
        playlist_id = items[0]["contentDetails"]["relatedPlaylists"]["uploads"]
    known = {r[0] for r in db.execute("SELECT video_id FROM videos")}
    new_ids = []
    done = False
    for _ in range(max_pages):
        params = dict(part="snippet", playlistId=playlist_id, maxResults=50)
        if token:
            params["pageToken"] = token
        batch, token = fetch_page("playlistItems", **params)
        if not batch:
            done = True
            break
        all_older = True
        parsed_any = False
        for item in batch:
            s = item.get("snippet", {})
            vid = s.get("resourceId", {}).get("videoId")
            pub_raw = s.get("publishedAt")
            if not pub_raw:
                all_older = False
                continue
            pub = datetime.fromisoformat(pub_raw)
            parsed_any = True
            if pub >= start:
                all_older = False
            if start <= pub < end and vid and vid not in known:
                known.add(vid)
                new_ids.append(vid)
        if not token or (parsed_any and all_older):
            done = True
            break
    inserted = 0
    for i in range(0, len(new_ids), 50):
        chunk = new_ids[i:i + 50]
        data = _api_get("videos", part="snippet,statistics", id=",".join(chunk))
        with db:
            for item in data.get("items", []):
                vid, s = item["id"], item["snippet"]
                if not start <= datetime.fromisoformat(s["publishedAt"]) < end:
                    continue
                title, desc = s["title"], s.get("description", "")
                candidate = matches(title=title, description=desc)
                count = item.get("statistics", {}).get("commentCount")
                before = db.total_changes
                db.execute(
                    """INSERT OR IGNORE INTO videos (
                        video_id, title, description, published_at, query,
                        candidate, comment_count, crawled_at, channel_id
                    ) VALUES (?,?,?,?,?,?,?,?,?)""",
                    (vid, title, desc, s["publishedAt"], f"channel:{cid}",
                     candidate, count, datetime.now(UTC).isoformat(), s.get("channelId")),
                )
                inserted += db.total_changes - before
    with db:
        db.execute(
            "INSERT OR REPLACE INTO channel_scans VALUES (?,?,?,?,?)",
            (cid, playlist_id, None if done else token, int(done), datetime.now(UTC).isoformat()),
        )
    return inserted


def open_db(path):
    db = sqlite3.connect(path)
    db.executescript("""
        PRAGMA foreign_keys = ON;
        CREATE TABLE IF NOT EXISTS videos (
            video_id TEXT PRIMARY KEY, title TEXT, description TEXT, published_at TEXT,
            query TEXT, candidate INTEGER, comment_count INTEGER, crawled_at TEXT);
        CREATE TABLE IF NOT EXISTS comments (
            comment_id TEXT PRIMARY KEY, video_id TEXT REFERENCES videos,
            parent_comment_id TEXT, comment_text TEXT, posted_at TEXT,
            likes_count INTEGER, crawled_at TEXT);
    """)
    ensure_columns(db, "videos", (("channel_id", "TEXT"),))
    ensure_columns(
        db,
        "comments",
        (
            ("author_key", "TEXT"),
            ("comment_type", "TEXT"),
            ("thread_id", "TEXT"),
            ("reply_depth", "INTEGER"),
        ),
    )
    return db


def save_comment(db, vid, item, parent=None):
    s = item["snippet"]
    # comments.list có thể chỉ trả parentId cho phản hồi.
    if s.get("parentId") != parent or s.get("videoId", vid if parent else None) != vid:
        raise ValueError("Bình luận không khớp video hoặc bình luận gốc")
    parent_id = s.get("parentId")
    author_channel = s.get("authorChannelId")
    raw_author = author_channel.get("value", "") if isinstance(author_channel, dict) else ""
    comment_type = "reply" if parent_id else "top_level"
    thread_id = parent_id or item["id"]
    reply_depth = 1 if parent_id else 0
    db.execute(
        """INSERT OR REPLACE INTO comments (
            comment_id, video_id, parent_comment_id, comment_text, posted_at,
            likes_count, crawled_at, author_key, comment_type, thread_id, reply_depth
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
        (item["id"], vid, parent_id, s["textDisplay"], s["publishedAt"],
         s.get("likeCount", 0), datetime.now(UTC).isoformat(),
         author_hash(raw_author, "YT_HANDLE_SALT"), comment_type, thread_id, reply_depth),
    )


def crawl_video(db, vid, smoke, pilot):
    start, end = window(pilot)
    row = db.execute("SELECT published_at FROM videos WHERE video_id=? AND candidate=1", (vid,)).fetchone()
    if not row or not start <= datetime.fromisoformat(row[0]) < end:
        raise ValueError(f"{vid} không thuộc danh sách ứng viên pilot {pilot}")
    threads = pages("commentThreads", videoId=vid, part="snippet,replies", textFormat="plainText",
                    maxResults=20 if smoke else 100)
    for batch in islice(threads, 1 if smoke else None):
        for thread in batch:
            s = thread["snippet"]
            top = s["topLevelComment"]
            if not start <= datetime.fromisoformat(top["snippet"]["publishedAt"]) < end:
                continue
            with db:
                save_comment(db, vid, top)
            if s.get("totalReplyCount"):
                inline = thread.get("replies", {}).get("comments", [])
                replies = [inline] if len(inline) == s["totalReplyCount"] else pages(
                    "comments", parentId=top["id"], part="snippet", textFormat="plainText", maxResults=100)
                for group in islice(replies, 1 if smoke else None):
                    with db:
                        for reply in group:
                            if start <= datetime.fromisoformat(reply["snippet"]["publishedAt"]) < end:
                                save_comment(db, vid, reply, top["id"])
    total, replies = db.execute(
        "SELECT count(*), count(parent_comment_id) FROM comments WHERE video_id=?", (vid,)
    ).fetchone()
    print(vid, total - replies, "bình luận gốc,", replies, "phản hồi trong DB")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--smoke", action="store_true", help="Chạy mẫu riêng cho từng pilot")
    parser.add_argument("--pilot", type=int, choices=PILOTS, help="Mặc định tìm cả bốn pilot")
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("search", help="Tìm ứng viên LEZ")
    collect = actions.add_parser("comments", help="Lấy bình luận cho video đã duyệt")
    collect.add_argument("video_ids", nargs="+")
    args = parser.parse_args()
    if args.action == "comments" and not args.pilot:
        parser.error("Cần chọn --pilot khi lấy bình luận")
    for pilot in [args.pilot] if args.pilot else PILOTS:
        folder = DATA / f"pilot_{pilot}"
        folder.mkdir(parents=True, exist_ok=True)
        print(f"Pilot {pilot} từ {PILOTS[pilot][0]}")
        with closing(open_db(folder / ("smoke.sqlite" if args.smoke else "lez.sqlite"))) as db:
            if args.action == "search":
                discover(db, args.smoke, pilot)
                continue
            for vid in args.video_ids:
                try:
                    crawl_video(db, vid, args.smoke, pilot)
                except YouTubeAPIError as exc:
                    if str(exc) not in {"commentsDisabled", "videoNotFound"}:
                        raise
                    print(vid, exc)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, YouTubeAPIError, sqlite3.Error) as exc:
        raise SystemExit(f"YouTube: {exc}") from None
