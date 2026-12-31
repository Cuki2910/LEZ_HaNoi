"""Một đợt chạy duy nhất. Bốn pilot cũ chỉ còn trong lịch sử Git và dữ liệu cũ."""
from datetime import datetime, timedelta
from pathlib import Path

QUERIES = (
    "vùng phát thải thấp Hà Nội",
    "cấm xe máy xăng Vành đai 1",
    "LEZ Hà Nội",
    "hạn chế xe xăng Hoàn Kiếm",
    "Vành đai 1 hỗ trợ đổi xe",
    "Chỉ thị 20 Hà Nội xe máy",
    "#lezhanoi",
    "#camxexanghanoi",
)
PHASE = "dot_2026-07-01_10_v2"
RUN_ID = 20260701
DAYS = 10
PILOTS = {
    RUN_ID: ("2026-07-01", ("thí điểm vùng phát thải thấp Hà Nội", QUERIES[3])),
}
FACEBOOK_QUERIES = tuple(dict.fromkeys(PILOTS[RUN_ID][1] + QUERIES + (
    "vùng lõi Hoàn Kiếm",
    "vùng phát thải thấp Hoàn Kiếm",
    "cấm xe xăng Hà Nội",
    "cấm xe Hồ Gươm",
    "cấm xe phố cổ Hà Nội từ 19h",
    "dắt xe về nhà Hoàn Kiếm",
    "xe buýt miễn phí Vành đai 1",
    "xe ôm công nghệ xăng Hoàn Kiếm",
)))
DATA = Path(__file__).resolve().parents[2] / "data" / PHASE
# Dashboard bỏ qua các lượt GitHub Actions của đợt trước.
RUNS_SINCE = "2026-12-31T10:55:00Z"


def window(pilot):
    start = datetime.fromisoformat(PILOTS[pilot][0] + "T00:00:00+07:00")
    return start, start + timedelta(days=DAYS)
