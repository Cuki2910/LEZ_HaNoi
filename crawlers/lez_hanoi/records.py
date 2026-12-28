"""Tiện ích chuẩn hóa, ẩn danh tác giả và nâng cấp cột SQLite dùng chung."""
import hashlib
import os
import sqlite3
import unicodedata


def salted_hash(value: str, salt: str) -> str:
    """Băm định danh tác giả bằng SHA-256 kèm salt để không lưu dữ liệu thô."""
    if not salt:
        raise ValueError("salted_hash cần salt khác rỗng")
    normalized = unicodedata.normalize("NFC", str(value or "")).strip().casefold()
    return hashlib.sha256((salt + normalized).encode("utf-8")).hexdigest()


def author_hash(value: str, *env_names: str) -> str | None:
    """Trả mã băm có salt nếu có cả giá trị và biến salt trong môi trường."""
    raw = str(value or "").strip()
    if not raw:
        return None
    for name in env_names:
        salt = os.environ.get(name, "").strip()
        if salt:
            return salted_hash(raw, salt)
    return None


def ensure_columns(
    db: sqlite3.Connection,
    table: str,
    columns: tuple[tuple[str, str], ...],
) -> None:
    """Bổ sung cột còn thiếu cho bảng SQLite cũ mà không làm mất dữ liệu."""
    existing = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
    for name, col_type in columns:
        if name not in existing:
            db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {col_type}")
