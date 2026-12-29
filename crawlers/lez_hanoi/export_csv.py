"""Xuất dữ liệu Facebook và YouTube từ SQLite sang CSV (UTF-8, RFC 4180)."""
import argparse
from contextlib import closing
import csv
from pathlib import Path
import sqlite3

from .pilots import PILOTS

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "data"


def _open_ro(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{path}?mode=ro", uri=True)


def _table_names(db: sqlite3.Connection) -> set[str]:
    return {
        row[0]
        for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type IN ('table', 'view')"
        )
    }


def _columns(db: sqlite3.Connection, table: str) -> list[str]:
    return [row[1] for row in db.execute(f"PRAGMA table_info({table})")]


def _write_csv(dest: Path, headers: list[str], rows) -> int:
    dest.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with dest.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(headers)
        for row in rows:
            writer.writerow(row)
            count += 1
    return count


def _export_query(db: sqlite3.Connection, sql: str, params: tuple, dest: Path) -> int:
    cursor = db.execute(sql, params)
    headers = [desc[0] for desc in cursor.description]
    return _write_csv(dest, headers, cursor)


def export_facebook(data_dir: Path = DATA) -> dict[str, int]:
    totals = {"posts": 0, "comments": 0}
    for pilot in PILOTS:
        folder = data_dir / "facebook" / f"pilot_{pilot}"
        db_path = folder / "expanded.sqlite"
        if not db_path.exists():
            print(f"[facebook pilot_{pilot}] Bỏ qua: không tìm thấy {db_path}")
            continue
        with closing(_open_ro(db_path)) as db:
            tables = _table_names(db)
            posts_count = _export_query(
                db,
                "SELECT * FROM posts ORDER BY post_published_at, post_id",
                (),
                folder / "posts.csv",
            )
            comment_src = "checked_comments" if "checked_comments" in tables else "comments"
            comments_count = _export_query(
                db,
                f"SELECT * FROM {comment_src} ORDER BY post_id, posted_at, comment_id",
                (),
                folder / "comments.csv",
            )
        totals["posts"] += posts_count
        totals["comments"] += comments_count
        print(
            f"[facebook pilot_{pilot}] posts.csv={posts_count}, "
            f"comments.csv={comments_count} (nguồn: {comment_src})"
        )
    print(
        f"[facebook TỔNG] posts={totals['posts']}, comments={totals['comments']}"
    )
    return totals


def export_youtube(data_dir: Path = DATA) -> dict[str, int]:
    totals = {"videos": 0, "comments": 0}
    for pilot in PILOTS:
        folder = data_dir / "youtube" / f"pilot_{pilot}"
        db_path = folder / "lez.sqlite"
        if not db_path.exists():
            print(f"[youtube pilot_{pilot}] Bỏ qua: không tìm thấy {db_path}")
            continue
        with closing(_open_ro(db_path)) as db:
            video_cols = _columns(db, "videos")
            if "pilot_id" in video_cols:
                videos_sql = "SELECT * FROM videos ORDER BY published_at, video_id"
                videos_params = ()
            else:
                videos_sql = "SELECT ? AS pilot_id, * FROM videos ORDER BY published_at, video_id"
                videos_params = (pilot,)
            videos_count = _export_query(
                db, videos_sql, videos_params, folder / "videos.csv"
            )

            comment_cols = _columns(db, "comments")
            if "pilot_id" in comment_cols:
                comments_sql = "SELECT * FROM comments ORDER BY video_id, posted_at, comment_id"
                comments_params = ()
            else:
                comments_sql = (
                    "SELECT ? AS pilot_id, * FROM comments ORDER BY video_id, posted_at, comment_id"
                )
                comments_params = (pilot,)
            comments_count = _export_query(
                db, comments_sql, comments_params, folder / "comments.csv"
            )
        totals["videos"] += videos_count
        totals["comments"] += comments_count
        print(
            f"[youtube pilot_{pilot}] videos.csv={videos_count}, "
            f"comments.csv={comments_count}"
        )
    print(
        f"[youtube TỔNG] videos={totals['videos']}, comments={totals['comments']}"
    )
    return totals


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--source",
        choices=("all", "facebook", "youtube"),
        default="all",
        help="Nguồn dữ liệu cần xuất (mặc định: all)",
    )
    args = parser.parse_args()
    if args.source in ("all", "facebook"):
        export_facebook()
    if args.source in ("all", "youtube"):
        export_youtube()


if __name__ == "__main__":
    main()
