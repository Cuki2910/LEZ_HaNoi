"""Xuất CSV của đợt hiện tại.

Mặc định ghi mọi bài và bình luận vào raw/. Thêm --clean để ghi clean/ theo labels.csv
(source,item_id,decision,label,reason,evidence). Lọc theo bài, bình luận đi theo bài.
"""
import argparse
from contextlib import closing
import csv
from pathlib import Path
import sqlite3

from .pilots import DATA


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


SOURCES = {
    "facebook": ("expanded.sqlite", "posts", "post_id", "post_published_at"),
    "youtube": ("lez.sqlite", "videos", "video_id", "published_at"),
}


def _write_csv(dest: Path, headers: list[str], rows: list) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    with dest.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(headers)
        writer.writerows(rows)


def load_labels(path: Path) -> dict[tuple[str, str], dict]:
    with path.open(encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    labels = {(row["source"], row["item_id"]): row for row in rows}
    if len(labels) != len(rows) or any(row["decision"] not in ("keep", "drop") for row in rows):
        raise ValueError("labels.csv có dòng trùng hoặc quyết định không hợp lệ")
    return labels


def export(source: str, clean: bool = False, data: Path = DATA) -> tuple[int, int]:
    filename, table, key, stamp = SOURCES[source]
    path = data / source / filename
    if not path.exists():
        print(f"[{source}] Bỏ qua: không tìm thấy {path}")
        return 0, 0
    with closing(_open_ro(path)) as db:
        tables = _table_names(db)
        if table not in tables:
            print(f"[{source}] Chưa có bài")
            return 0, 0
        comments = "checked_comments" if "checked_comments" in tables else "comments"
        where = " WHERE candidate=1" if clean and source == "youtube" else ""
        items = db.execute(f"SELECT * FROM {table}{where} ORDER BY {stamp}, {key}")
        item_cols = [col[0] for col in items.description]
        items = items.fetchall()
        rows = db.execute(f"SELECT * FROM {comments} ORDER BY {key}, posted_at, comment_id")
        cols = [col[0] for col in rows.description]
        rows = rows.fetchall()
    if clean:
        labels = load_labels(data / "labels.csv")
        at = item_cols.index(key)
        missing = [item[at] for item in items if (source, item[at]) not in labels]
        if missing:
            raise ValueError(f"[{source}] {len(missing)} bài chưa có nhãn, ví dụ {missing[0]}")
        items = [item + (labels[source, item[at]]["label"],) for item in items
                 if labels[source, item[at]]["decision"] == "keep"]
        item_cols.append("label")
        kept = {item[at] for item in items}
        at = cols.index(key)
        rows = [row for row in rows if row[at] in kept]
    folder = data / ("clean" if clean else "raw") / source
    _write_csv(folder / f"{table}.csv", item_cols, items)
    _write_csv(folder / "comments.csv", cols, rows)
    print(f"[{source}] {folder.parent.name}: {len(items)} bài, {len(rows)} bình luận")
    return len(items), len(rows)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", choices=("all", *SOURCES), default="all")
    parser.add_argument("--clean", action="store_true", help="Chỉ xuất bài đạt trong labels.csv")
    args = parser.parse_args()
    for source in SOURCES if args.source == "all" else (args.source,):
        export(source, args.clean)


if __name__ == "__main__":
    main()
