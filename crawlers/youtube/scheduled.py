"""Một đợt duy nhất, vài trang tìm kiếm mỗi lượt. Không ghi nội dung thu thập vào log công khai."""
import json
import os
import sys
import time
import zlib
from contextlib import closing, redirect_stdout
from datetime import UTC, datetime, timedelta
from pathlib import Path

from cryptography.fernet import Fernet

from crawlers.lez_hanoi.pilots import PHASE, RUN_ID
from crawlers.lez_hanoi.filter import priority

from .crawl_youtube import (
    SEARCH_ORDERS, YouTubeAPIError, crawl_video, discover, discover_channels, open_db, youtube_queries,
)

SEARCH_PAGES = 8
QUOTA = {"quotaExceeded", "HTTP 429"}


def collect(db, pilot, *, max_videos=25, budget_seconds=180):
    db.execute("CREATE TABLE IF NOT EXISTS scans(video_id TEXT PRIMARY KEY, scanned_at TEXT)")
    since = (datetime.now(UTC) - timedelta(days=7)).isoformat()
    db.create_function("priority", 2, priority)
    pending = db.execute("""
        SELECT video_id FROM videos LEFT JOIN scans USING(video_id)
        WHERE candidate=1 AND (comment_count IS NULL OR comment_count > 0)
          AND priority(title,description)
          AND (scanned_at IS NULL OR scanned_at < ?)
        ORDER BY scanned_at IS NOT NULL, scanned_at, coalesce(comment_count, 0) DESC
        LIMIT ?
    """, (since, max_videos)).fetchall()
    started = time.monotonic()
    for idx, (vid,) in enumerate(pending):
        if idx > 0 and time.monotonic() - started >= budget_seconds:
            break
        try:
            crawl_video(db, vid, False, pilot)
        except YouTubeAPIError as exc:
            if str(exc) not in {"videoNotFound", "commentsDisabled"}:
                raise
        with db:
            db.execute("INSERT OR REPLACE INTO scans VALUES (?,?)", (vid, datetime.now(UTC).isoformat()))


def main():
    cipher = Fernet(os.environ["YT_SNAPSHOT_KEY"])
    folder = Path("snapshot")
    folder.mkdir(exist_ok=True)
    path = folder / f"{PHASE}.sqlite"
    sealed = path.with_suffix(".enc")
    restore = sys.argv[1:] == ["restore"]
    if sealed.exists() or restore:
        with path.open("xb") as out:
            out.write(zlib.decompress(cipher.decrypt(sealed.read_bytes())))
    if restore:
        return
    with closing(open_db(path)) as db:
        if db.execute("PRAGMA quick_check").fetchone() != ("ok",):
            raise ValueError("Invalid snapshot")
        with db:
            cutoff = (datetime.now(UTC) - timedelta(days=26)).isoformat()
            db.execute("""DELETE FROM comments WHERE crawled_at < ? OR video_id IN
                       (SELECT video_id FROM videos WHERE crawled_at < ?)""", (cutoff, cutoff))
            db.execute("DELETE FROM videos WHERE crawled_at < ?", (cutoff,))
        message = "Updated"
        with open(os.devnull, "w") as sink, redirect_stdout(sink):
            try:
                searched = 0
                while searched < SEARCH_PAGES and discover(db, False, RUN_ID, resume=True):
                    searched += 1
                discover_channels(db, RUN_ID, max_pages=2 if searched else 6)
            except YouTubeAPIError as exc:
                if str(exc) not in QUOTA:
                    raise
                message = "Quota exhausted, keeping partial progress"
            else:
                try:
                    collect(db, RUN_ID)
                except YouTubeAPIError as exc:
                    if str(exc) not in QUOTA:
                        raise
                    message = "Quota exhausted, keeping partial progress"
        print(message)
        count, candidates = db.execute("SELECT count(*), total(candidate) FROM videos").fetchone()
        comments, replies = db.execute("SELECT count(*), count(parent_comment_id) FROM comments").fetchone()
        done = db.execute("SELECT count(*) FROM search_state WHERE done=1").fetchone()[0]
        total = len(youtube_queries(RUN_ID)) * len(SEARCH_ORDERS)
        assert not db.execute("PRAGMA foreign_key_check").fetchone()
        print(f"{PHASE}: {count} videos, {int(candidates)} candidates, {comments-replies} roots, "
              f"{replies} replies, searches {done}/{total}")
        db.execute("VACUUM")
    temp = sealed.with_suffix(".tmp")
    temp.write_bytes(cipher.encrypt(zlib.compress(path.read_bytes())))
    temp.replace(sealed)


if __name__ == "__main__":
    main()
