# LEZ Hà Nội · Crawler

Workspace này chỉ phục vụ việc tìm bài, kiểm tra chủ đề và thu thập bình luận công khai về vùng phát thải thấp Hà Nội. YouTube chạy theo bốn tuần pilot, tính theo giờ Việt Nam.

## Thư mục

- `crawlers/lez_hanoi/` chứa bộ lọc Python và biểu thức Boolean v3 dùng chung.
- `crawlers/youtube/` dùng YouTube Data API v3. Facebook, TikTok, Threads và báo điện tử hiện chỉ có thư mục.
- `data/<nguồn>/` lưu dữ liệu và tiến độ riêng từng nguồn, ví dụ `data/news/` cho báo điện tử.
- `.env` và `.secrets/` dành cho khóa API và phiên đăng nhập. Git bỏ qua cả hai cùng với `data/`.

## Kiểm tra bộ lọc

Mở `LEZ_HaNoi.code-workspace` trong VS Code. Chạy từ thư mục gốc với Python 3.12, chỉ cần thư viện chuẩn.

```sh
.venv/bin/python -m crawlers.lez_hanoi.filter
```

Kết quả mong đợi là `16 tests OK`. Khi cần tạo lại môi trường, chạy `python3.12 -m venv .venv`.

## Chọn bài trước khi lấy bình luận

```python
from crawlers.lez_hanoi.filter import matches

candidate = matches(title="Hà Nội thí điểm vùng phát thải thấp")
```

Chỉ truyền nội dung gốc qua `title`, `body`, `caption`, `description` và `hashtags`. Loại tên nguồn, quảng cáo và tin liên quan. Nếu hàm trả về `True`, cần xác nhận chủ đề chính là LEZ Vành đai 1 Hà Nội trước khi lấy bình luận. Không dùng bộ lọc này để loại từng bình luận.

## Chạy thử YouTube

| Pilot | Ngày bắt đầu | Ngày kết thúc | Trọng tâm tìm kiếm |
|---|---|---|---|
| 1 | 12/12/2024 | 18/12/2024 | Tên chính thức của LEZ |
| 2 | 12/07/2025 | 18/07/2025 | Cấm xe xăng, xe máy xăng |
| 3 | 01/07/2026 | 07/07/2026 | Bắt đầu thí điểm |
| 4 | 21/12/2026 | 27/12/2026 | Mở rộng LEZ và tài xế công nghệ |

Video, bình luận gốc và phản hồi phải đăng trong cùng tuần, tính cả ngày đầu và ngày cuối. Mỗi pilot lưu trong `data/youtube/pilot_<số>/`. File `data/youtube/smoke.sqlite` cũ nằm ngoài bốn đợt này.

Đặt `YOUTUBE_API_KEY` trong `.env`. Lệnh tìm kiếm mặc định chạy cả bốn đợt. Thêm `--pilot 1` trước `search` để chạy riêng đợt 1.

```sh
uv run --env-file .env .venv/bin/python -m crawlers.youtube.crawl_youtube --smoke search
sqlite3 data/youtube/pilot_1/smoke.sqlite 'SELECT video_id, title, description FROM videos WHERE candidate=1 AND comment_count>0'
```

Đọc tiêu đề và mô tả rồi truyền ID các video đã duyệt cùng số pilot tương ứng.

```sh
uv run --env-file .env .venv/bin/python -m crawlers.youtube.crawl_youtube --smoke --pilot 1 comments -- Leh8zSiPhS8
sqlite3 data/youtube/pilot_1/smoke.sqlite 'SELECT video_id, count(*)-count(parent_comment_id) AS top_level, count(parent_comment_id) AS replies FROM comments GROUP BY video_id'
```

Chế độ thử dùng 2 truy vấn theo trọng tâm mỗi tuần, tối đa 25 kết quả mỗi truy vấn, 20 bình luận gốc mỗi video và 100 phản hồi mỗi bình luận gốc trước khi lọc ngày. Toàn bộ biểu thức Boolean v3 được áp dụng cho tiêu đề và mô tả đầy đủ. Các lần chạy cùng cơ sở dữ liệu cập nhật theo ID.

Bỏ `--smoke` ở cả hai lệnh để dùng `lez.sqlite` trong từng thư mục pilot, bổ sung 8 truy vấn chung, bỏ truy vấn trùng và đọc tiếp các trang API. Nếu bị ngắt, chạy lại từ trang đầu. Cần xóa hoặc làm mới dữ liệu YouTube trong vòng 30 ngày kể từ `crawled_at`.
