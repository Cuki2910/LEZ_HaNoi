from datetime import datetime, timedelta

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
PILOTS = {
    1: ("2024-12-12", (QUERIES[0], QUERIES[2])),
    2: ("2025-07-12", ("cấm xe xăng Hà Nội", QUERIES[1])),
    3: ("2026-07-01", ("thí điểm vùng phát thải thấp Hà Nội", QUERIES[3])),
    4: ("2026-12-21", ("mở rộng vùng phát thải thấp Hà Nội", "xe ôm công nghệ xăng Hoàn Kiếm")),
}


def window(pilot):
    start = datetime.fromisoformat(PILOTS[pilot][0] + "T00:00:00+07:00")
    return start, start + timedelta(days=7)
