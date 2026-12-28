# LEZ Hà Nội · Crawler

Workspace này chỉ phục vụ việc tìm bài, kiểm tra chủ đề và thu thập bình luận công khai về vùng phát thải thấp Hà Nội. YouTube và Facebook dùng chung bốn tuần pilot trong `crawlers/lez_hanoi/pilots.py`, tính theo giờ Việt Nam.

## Thư mục

- `crawlers/lez_hanoi/` chứa bộ lọc Python và biểu thức Boolean v3 dùng chung.
- `crawlers/youtube/` dùng YouTube Data API v3. `crawlers/facebook/` dùng Chromium. TikTok, Threads và báo điện tử hiện chỉ có thư mục.
- `data/<nguồn>/` lưu dữ liệu và tiến độ riêng từng nguồn, ví dụ `data/news/` cho báo điện tử.
- `.env` và `.secrets/` dành cho khóa API và phiên đăng nhập. Git bỏ qua cả hai cùng với `data/`.

## Kiểm tra bộ lọc

Mở `LEZ_HaNoi.code-workspace` trong VS Code. Chạy từ thư mục gốc với Python 3.12. Bộ lọc chỉ cần thư viện chuẩn.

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

## Lịch pilot

| Pilot | Ngày bắt đầu | Ngày kết thúc | Trọng tâm tìm kiếm |
|---|---|---|---|
| 1 | 12/12/2024 | 18/12/2024 | Tên chính thức của LEZ |
| 2 | 12/07/2025 | 18/07/2025 | Cấm xe xăng, xe máy xăng |
| 3 | 01/07/2026 | 07/07/2026 | Bắt đầu thí điểm |
| 4 | 21/12/2026 | 27/12/2026 | Mở rộng LEZ và tài xế công nghệ |

Bài, bình luận gốc và phản hồi phải đăng trong cùng tuần, tính cả ngày đầu và ngày cuối.

## Facebook qua trình duyệt

Khi cài mới, chạy `uv pip install playwright==1.63.0` rồi `.venv/bin/python -m playwright install chromium`.

### Giám sát bốn tuần

Chạy hai lệnh trong hai terminal riêng và mở [bảng giám sát](http://127.0.0.1:8766/).

```sh
.venv/bin/python -m crawlers.facebook.monitor
uv run --env-file .env .venv/bin/python -m crawlers.facebook.watchdog
```

Mỗi tuần có hai truy vấn. Mỗi truy vấn thử tối đa ba lượt quét, dừng tìm khi đã có ít nhất ba URL mới. Chỉ đọc các bình luận đang hiển thị của bài có dấu hiệu công khai, đúng tuần, khớp bộ lọc v3 cả ở phần đầu. Cần duyệt chủ đề trước khi dùng mẫu cho nghiên cứu. Bảng giám sát hiện ảnh phần nội dung bài công khai khi xử lý, không hiển thị màn hình đăng nhập.

Từng tuần lưu trong `data/facebook/pilot_<số>/watch.sqlite`. Xem bảng `queue` để phân biệt bài đã đọc, ngoài phạm vi, chưa xác minh được và lỗi. Sau khi dừng, chạy lại lệnh watchdog để tiếp tục các mục đang chờ. Không mở đồng thời hai crawler dùng cùng hồ sơ Chromium.

Watchdog chạy ngầm, thử mỗi bài tối đa hai lần và khởi động lại tối đa hai lần khi tiến trình lỗi hoặc không cập nhật trong 80 giây. Khi cần xác thực, watchdog dừng. Dùng crawler thủ công để đăng nhập, đóng cửa sổ rồi chạy lại watchdog. Nhật ký `data/facebook/incidents.jsonl` giữ cả lỗi đã khắc phục. Chạy `.venv/bin/python -m crawlers.facebook.check_pilots` để kiểm tra ngày, ID và liên kết dữ liệu sau khi chạy.

### Thử mở rộng

```sh
uv run --env-file .env .venv/bin/python -m crawlers.facebook.watchdog --expanded --hours 2
.venv/bin/python -m crawlers.facebook.check_pilots --expanded
```

Mỗi tuần lưu riêng trong `expanded.sqlite`. Lượt đầu chia thời gian tìm kiếm cho 8 truy vấn rồi đọc bài luân phiên giữa các tuần. Truy vấn còn dở có trạng thái `partial`. Sau khi xử lý hàng đợi ban đầu, crawler tìm tiếp đến khi bốn lần cuộn không có thêm liên kết hoặc hết thời gian chạy.

Crawler mở các nút xem thêm bình luận và phản hồi, lưu theo từng lượt rồi dừng sau ba lượt không đọc thêm được ID có thời gian. Facebook có thể ẩn một phần thảo luận. Số phản hồi thiếu bình luận gốc được báo riêng. Lệnh kiểm tra chỉ xác minh dữ liệu đã lưu. Xem số URL chờ và lỗi trước khi đánh giá độ phủ.

### Duyệt thủ công từng bài

```sh
uv run --env-file .env .venv/bin/python -m crawlers.facebook.crawl_facebook --pilot 1
```

1. Chọn số pilot từ 1 đến 4. Đăng nhập trong cửa sổ Chromium nếu cần. Phiên được lưu riêng trong `.secrets/facebook_profile/`.
2. Mỗi tuần có hai truy vấn. Sao chép liên kết từ dấu thời gian của bài công khai vào terminal. Hỗ trợ liên kết bài viết trực tiếp, chưa hỗ trợ link chia sẻ rút gọn, ảnh hay Reel.
3. Mở rộng nội dung và nhấn Enter trong terminal. Sau khi bài qua bộ lọc và kiểm tra ngày, nhập `y` nếu đúng chủ đề.
4. Mở thêm bình luận và phản hồi trong trình duyệt, nhấn Enter trong terminal để lưu phần đang hiển thị. Có thể lặp lại. Nhập `n` để kết thúc bài, Enter tại ô URL để đổi truy vấn hoặc `q` để thoát.

Hai bảng `posts` và `comments` nằm trong `data/facebook/pilot_<số>/lez.sqlite`. Mỗi dòng có `pilot_id`. Crawler bỏ qua mốc thời gian không xác định và chống trùng theo ID. Facebook có thể ẩn hoặc xếp hạng bình luận, nên số dòng lưu được chỉ phản ánh phần đã mở và đọc được.

## Chạy thử YouTube

Mỗi pilot lưu trong `data/youtube/pilot_<số>/`. File `data/youtube/smoke.sqlite` cũ nằm ngoài bốn đợt này.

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
