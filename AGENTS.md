# Phạm vi workspace

- Chỉ làm crawler LEZ Hà Nội cho YouTube, Facebook, TikTok, Threads và báo điện tử. Các bước khảo sát, phân tích và LLM nằm ngoài workspace này.
- Dùng `../electric_bus/` để tham khảo. Giữ dữ liệu, thông tin đăng nhập và cấu hình chủ đề của hai dự án độc lập.
- Dùng chung bộ lọc trong `crawlers/lez_hanoi/`. Khi thay đổi bộ lọc hoặc từ khóa, chạy `.venv/bin/python -m crawlers.lez_hanoi.filter`.
