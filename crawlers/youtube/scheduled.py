"""One search page per tick. Keep private snapshots out of public Actions logs."""
import json
import os
import sys
import time
import zlib
from contextlib import closing, redirect_stdout
from datetime import UTC, datetime, timedelta
from pathlib import Path

from cryptography.fernet import Fernet

from .crawl_youtube import PILOTS, YouTubeAPIError, crawl_video, discover, discover_channels, open_db


def collect(db, pilot, *, max_videos=25, budget_seconds=180):
    db.execute("CREATE TABLE IF NOT EXISTS scans(video_id TEXT PRIMARY KEY, scanned_at TEXT)")
    since = (datetime.now(UTC) - timedelta(days=7)).isoformat()
    pending = db.execute("""
        SELECT video_id FROM videos LEFT JOIN scans USING(video_id)
        WHERE candidate=1 AND coalesce(comment_count, 0) > 0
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
    restore = sys.argv[1:] == ["restore"]
    for pilot in PILOTS:
        path = folder / f"pilot_{pilot}.sqlite"
        sealed = path.with_suffix(".enc")
        if sealed.exists() or restore:
            with path.open("xb") as out:
                out.write(zlib.decompress(cipher.decrypt(sealed.read_bytes())))
        if restore:
            continue
        with closing(open_db(path)) as db:
            if db.execute("PRAGMA quick_check").fetchone() != ("ok",):
                raise ValueError("Invalid snapshot")
            with db:
                cutoff = datetime.now(UTC) - timedelta(days=26)
                db.execute("""DELETE FROM comments WHERE crawled_at < ? OR video_id IN
                           (SELECT video_id FROM videos WHERE crawled_at < ?)""",
                           (cutoff.isoformat(), cutoff.isoformat()))
                db.execute("DELETE FROM videos WHERE crawled_at < ?", (cutoff.isoformat(),))
            manual = os.environ["GITHUB_EVENT_NAME"] == "workflow_dispatch"
            if (manual and os.getenv("RECOVERY") != "true") or (
                int(os.environ["GITHUB_RUN_NUMBER"]) - 1
            ) % len(PILOTS) == pilot - 1:
                with open(os.devnull, "w") as sink, redirect_stdout(sink):
                    try:
                        searched = discover(db, False, pilot, resume=True)
                        discover_channels(db, pilot, max_pages=2 if searched else 3)
                        collect(db, pilot)
                    except YouTubeAPIError as exc:
                        if str(exc) not in {"quotaExceeded", "HTTP 429"}:
                            raise
                        quota_hit = True
                    else:
                        quota_hit = False
                if quota_hit:
                    print(f"Quota exhausted on pilot {pilot}, keeping partial progress")
                else:
                    print(f"Updated pilot {pilot}")
            count, candidates = db.execute("SELECT count(*), total(candidate) FROM videos").fetchone()
            comments, replies = db.execute("SELECT count(*), count(parent_comment_id) FROM comments").fetchone()
            assert not db.execute("PRAGMA foreign_key_check").fetchone()
            print(f"Pilot {pilot}: {count} videos, {int(candidates)} candidates, {comments-replies} roots, {replies} replies")
            db.execute("VACUUM")
        sealed.write_bytes(cipher.encrypt(zlib.compress(path.read_bytes())))


if __name__ == "__main__":
    main()
