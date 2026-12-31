# LEZ Hà Nội · Crawler

Workspace này chỉ phục vụ việc tìm bài, kiểm tra chủ đề và thu thập bình luận công khai về vùng phát thải thấp Hà Nội. Code hiện chỉ chạy một đợt, từ 01/07/2026 đến hết 10/07/2026 giờ Việt Nam, cấu hình trong `crawlers/lez_hanoi/pilots.py`. Bốn pilot cũ xem trong lịch sử Git.

## Thư mục

- `crawlers/lez_hanoi/` chứa bộ lọc Python và biểu thức Boolean v3 dùng chung.
- `crawlers/youtube/` dùng YouTube Data API v3. `crawlers/facebook/` dùng Chromium. TikTok, Threads và báo điện tử hiện chỉ có thư mục.
- `data/dot_2026-07-01_10_v2/` lưu toàn bộ dữ liệu, tiến độ và nhật ký của đợt này. `data/facebook/` và `data/youtube/` là dữ liệu pilot cũ, code hiện tại không đọc hay ghi vào đó.
- `.env` và `.secrets/` dành cho khóa API và phiên đăng nhập. Git bỏ qua cả hai cùng với `data/`.

## Kiểm tra bộ lọc

Mở `LEZ_HaNoi.code-workspace` trong VS Code. Chạy từ thư mục gốc với Python 3.12. Bộ lọc chỉ cần thư viện chuẩn.

```sh
.venv/bin/python -m crawlers.lez_hanoi.filter
```

Kết quả mong đợi là `23 tests OK`. Khi cần tạo lại môi trường, chạy `python3.12 -m venv .venv`.

## Chọn bài trước khi lấy bình luận

```python
from crawlers.lez_hanoi.filter import matches

candidate = matches(title="Hà Nội thí điểm vùng phát thải thấp")
```

Chỉ truyền nội dung gốc qua `title`, `body`, `caption`, `description` và `hashtags`. Hàm trả về `True` chỉ xác định ứng viên. Bản v2 bổ sung bài về hạn chế phương tiện vùng lõi Hoàn Kiếm. YouTube tự quét bình luận của nhóm `priority`, giữ ứng viên còn lại để duyệt riêng. Không dùng bộ lọc này để loại từng bình luận.

## Phạm vi và lọc cuối

Bài, bình luận gốc và phản hồi đều phải đăng từ 01/07/2026 đến hết 10/07/2026.

1. Crawl hết ứng viên, giữ nguyên bản thô trong SQLite.
2. Phân loại từng bài, ghi `data/dot_2026-07-01_10_v2/labels.csv` với các cột `source,item_id,decision,label,reason,evidence`. `decision` là `keep` hoặc `drop`.
3. Xuất CSV. Bình luận đi theo bài, không lọc riêng từng bình luận.

```sh
.venv/bin/python -m crawlers.lez_hanoi.export_csv
.venv/bin/python -m crawlers.lez_hanoi.export_csv --clean
```

Lệnh đầu ghi `raw/`, lệnh sau ghi `clean/` và báo lỗi nếu còn bài chưa có nhãn.

## Facebook qua trình duyệt

Khi cài mới, chạy `uv pip install playwright==1.63.0` rồi `.venv/bin/python -m playwright install chromium`.

### Chạy và giám sát

Chạy hai lệnh trong hai terminal riêng và mở [bảng giám sát](http://127.0.0.1:8766/).

```sh
.venv/bin/python -m crawlers.facebook.monitor
uv run --env-file .env .venv/bin/python -m crawlers.facebook.watchdog --expanded --hours 0
```

Dữ liệu lưu trong `data/dot_2026-07-01_10_v2/facebook/expanded.sqlite`. Bài chỉ khớp nhờ hashtag hoặc là bản tin tổng hợp có trạng thái `deferred` và được đọc sau cùng. Chạy lại lệnh để tiếp tục các mục đang chờ. Không mở đồng thời hai crawler dùng cùng hồ sơ Chromium.

Watchdog chạy ngầm, thử mỗi bài tối đa hai lần và dừng khi cần xác thực. Khi đó dùng crawler thủ công để đăng nhập, đóng cửa sổ rồi chạy lại. Sau khi xong, chạy `.venv/bin/python -m crawlers.facebook.check_pilots --expanded` để kiểm tra dữ liệu.

### Duyệt thủ công từng bài

```sh
uv run --env-file .env .venv/bin/python -m crawlers.facebook.crawl_facebook
```

1. Đăng nhập trong cửa sổ Chromium nếu cần. Phiên được lưu riêng trong `.secrets/facebook_profile/`.
2. Sao chép liên kết từ dấu thời gian của bài công khai vào terminal. Hỗ trợ liên kết bài viết trực tiếp, chưa hỗ trợ link chia sẻ rút gọn, ảnh hay Reel.
3. Mở rộng nội dung và nhấn Enter trong terminal. Sau khi bài qua bộ lọc và kiểm tra ngày, nhập `y` nếu đúng chủ đề.
4. Mở thêm bình luận và phản hồi trong trình duyệt, nhấn Enter trong terminal để lưu phần đang hiển thị. Có thể lặp lại. Nhập `n` để kết thúc bài, Enter tại ô URL để đổi truy vấn hoặc `q` để thoát.

Hai bảng `posts` và `comments` nằm trong `data/dot_2026-07-01_10_v2/facebook/lez.sqlite`. Mỗi dòng có `pilot_id`. Crawler bỏ qua mốc thời gian không xác định và chống trùng theo ID. Facebook có thể ẩn hoặc xếp hạng bình luận, nên số dòng lưu được chỉ phản ánh phần đã mở và đọc được.

## YouTube

GitHub Actions `youtube.yml` tìm video và lấy bình luận, lưu snapshot mã hóa `youtube-dot_2026-07-01_10_v2`. Chạy tay trên máy:

```sh
uv run --env-file .env .venv/bin/python -m crawlers.youtube.crawl_youtube search
uv run --env-file .env .venv/bin/python -m crawlers.youtube.crawl_youtube comments -- <video_id>
```

Dữ liệu lưu trong `data/dot_2026-07-01_10_v2/youtube/lez.sqlite`. Thêm `--smoke` ngay sau `crawl_youtube` để chạy mẫu nhỏ trong `smoke.sqlite`. Cần xóa hoặc làm mới dữ liệu YouTube trong vòng 30 ngày kể từ `crawled_at`.
