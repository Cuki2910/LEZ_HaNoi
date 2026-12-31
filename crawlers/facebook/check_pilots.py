"""Kiểm tra dữ liệu Facebook của đợt hiện tại đã lưu, không mở trình duyệt."""
import argparse
from contextlib import closing
from datetime import datetime
import sqlite3

from crawlers.lez_hanoi.pilots import FACEBOOK_QUERIES as queries, PILOTS

from .watchdog import DATA, window, fb


def check(expanded=False):
    ids = set()
    for pilot in PILOTS:
        path = DATA / ("expanded.sqlite" if expanded else "watch.sqlite")
        start, end = window(pilot)
        with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True)) as db:
            assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
            searches = dict(db.execute("SELECT query,state FROM searches"))
            remaining = db.execute("SELECT count(*) FROM queue WHERE state IN ('error','pending','deferred')").fetchone()[0]
            if expanded:
                print("Truy vấn", list(searches.values()), "Chờ hoặc lỗi", remaining)
            else:
                assert searches == dict.fromkeys(queries, "ok") and not remaining
            posts = {}
            for pid, post, body, stamp in db.execute(
                "SELECT pilot_id,post_id,post_context,post_published_at FROM posts"
            ):
                published = datetime.fromisoformat(stamp)
                assert pid == pilot and start <= published < end
                assert fb.matches(body=body) or fb.core_zone(body[:600])
                posts[post] = published
            count = replies = early = 0
            for pid, post, cid, parent, stamp, text in db.execute(
                "SELECT pilot_id,post_id,comment_id,parent_comment_id,posted_at,comment_text FROM comments"
            ):
                assert pid == pilot and start <= datetime.fromisoformat(stamp) < end
                early += datetime.fromisoformat(stamp) < posts[post]
                assert cid and cid not in ids and text.strip()
                ids.add(cid)
                count += 1
                replies += bool(parent)
            missing = db.execute("""SELECT count(*) FROM comments c LEFT JOIN comments p
                ON p.comment_id=c.parent_comment_id AND p.post_id=c.post_id
                WHERE c.parent_comment_id IS NOT NULL AND p.comment_id IS NULL""").fetchone()[0]
            print(pilot, len(posts), count, replies, "Thiếu bình luận gốc", missing, "Sai thứ tự", early)
            if expanded:
                print("Qua kiểm tra", db.execute("SELECT count(*),count(parent_comment_id) FROM checked_comments").fetchone())
    print(len(ids), "bình luận riêng biệt")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--expanded", action="store_true")
    check(parser.parse_args().expanded)
