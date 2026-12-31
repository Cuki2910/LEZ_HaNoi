"""Chạy các truy vấn của đợt hiện tại, lưu tiến độ để tiếp tục sau gián đoạn."""
import argparse
import json
import os
import re
import sqlite3
import time
from contextlib import closing
from datetime import datetime
from multiprocessing import Process
from urllib.parse import urlsplit

from . import crawl_facebook as fb
from crawlers.lez_hanoi.filter import low_priority
from crawlers.lez_hanoi.pilots import DATA as PHASE_DATA, FACEBOOK_QUERIES, RUN_ID, window

DATA = PHASE_DATA / "facebook"
PROGRESS = DATA / "progress.json"
CONTROL = DATA / "control"
FRAME = DATA / "preview.jpg"
PUBLIC = re.compile(r"^(Đã chia sẻ với Công khai|Công khai|Shared with Public|Public|Nhóm công khai)$", re.I)
BROWSER_MAX_AGE_SECONDS = 30 * 60
MAX_CONSECUTIVE_FAILURES = 3
HEALTHY_RUN_SECONDS = 15 * 60


def _should_recycle(started, page, max_age=BROWSER_MAX_AGE_SECONDS):
    return page.is_closed() or (time.monotonic() - started >= max_age)


def atomic(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(data)
    tmp.replace(path)


def update(**changes):
    state = json.loads(PROGRESS.read_text()) if PROGRESS.exists() else {}
    state.update(changes, at=time.time())
    atomic(PROGRESS, json.dumps(state, ensure_ascii=False).encode())


def incident(pilot, reason):
    with (DATA / "incidents.jsonl").open("a") as log:
        print(json.dumps(dict(at=time.time(), pilot=pilot, reason=reason), ensure_ascii=False), file=log)
    if FRAME.exists():
        folder = DATA / "screenshots"
        folder.mkdir(exist_ok=True)
        path = folder / f"{pilot}-{reason.split(':')[0][:30]}.jpg"
        if not path.exists():
            path.write_bytes(FRAME.read_bytes())


def command():
    return CONTROL.read_text().strip() if CONTROL.exists() else "run"


def checkpoint():
    while command() == "pause":
        update(status="Tạm dừng")
        time.sleep(1)
    if command() == "stop":
        raise SystemExit(2)
    update(status="Đang chạy")


def visit(page, url):
    checkpoint()
    FRAME.unlink(missing_ok=True)
    response = page.goto(url, wait_until="domcontentloaded", timeout=30000)
    page.wait_for_timeout(2300)
    if (re.search(r"/(login|checkpoint|two_step_verification|captcha)", urlsplit(page.url).path)
            or page.locator('input[type=password]:visible, iframe[src*="captcha"]').count()):
        raise SystemExit(3)
    if response and response.status >= 400:
        raise ValueError(f"HTTP {response.status}")


def discover(page, query, pilot, db, expanded=False, seconds=None):
    visit(page, fb.search_url(query, pilot))
    started = time.monotonic()
    stale = 0
    visited = set()
    while stale < 4:
        checkpoint()
        before = len(visited)
        links = page.locator('[role=main] a[aria-labelledby]')
        labels = links.evaluate_all("as=>as.map(a=>a.getAttribute('aria-labelledby'))")
        for i, label in enumerate(labels):
            if label in visited:
                continue
            a = links.nth(i)
            try:
                checkpoint()
                a.hover(timeout=1400)
                page.wait_for_timeout(250)
                url = fb.post_url(a.evaluate("a=>a.href"))
            except (fb.Error, ValueError):
                continue
            finally:
                visited.add(label)
            db.execute("INSERT OR IGNORE INTO queue(url,query) VALUES (?,?)", (url, query))
            db.commit()
        if not expanded and len(visited) >= 3:
            break
        if seconds and time.monotonic() - started >= seconds:
            return "partial"
        stale = stale + 1 if len(visited) == before else 0
        page.mouse.wheel(0, 1600)
        page.wait_for_timeout(1700)
    if not visited:
        raise ValueError("no_results")
    return "ok"


EXPAND = re.compile(
    r"^(?:Xem (?:thêm |tất cả )?(?:[\d.,]+ )?(?:phản hồi|câu trả lời|bình luận)(?: khác| trước đó| nữa)?"
    r"|View (?:all |more |previous )?(?:[\d.,]+ )?(?:more )?(?:repl(?:y|ies)|comments))$", re.I)


def expand_comments(page, pilot, db, url, body, published):
    seen = set()
    stale = 0
    scope = fb.post_scope(page)
    buttons = scope.get_by_role("button", name=EXPAND)
    while stale < 3:
        checkpoint()
        if fb.post_url(page.url) != url:
            raise ValueError("post_changed")
        update(step=f"Mở bình luận · đã đọc {len(seen)}")
        count = fb.capture(db, page, pilot, url, body, published, checkpoint, seen)
        stale = 0 if count else stale + 1
        if stale == 3:
            break
        for button in reversed(buttons.all()):
            checkpoint()
            try:
                if button.is_visible() and EXPAND.fullmatch(button.inner_text().strip()):
                    button.click(timeout=2000)
                    page.wait_for_timeout(650)
            except fb.Error:
                continue
        articles = scope.locator('[role=article]')
        if articles.count():
            articles.last.evaluate("a=>a.scrollIntoView({block:'start'})")
        page.wait_for_timeout(1400)
    if buttons.count():
        incident(pilot, "expansion_incomplete")
    return len(seen)


def collect(page, pilot, db, url, expanded=False, final=False):
    visit(page, url)
    scope = fb.post_scope(page)
    if not scope.locator("svg title").filter(has_text=PUBLIC).count() and not scope.get_by_role("img", name=PUBLIC).count():
        return "unverified"
    more = scope.locator('[data-ad-preview=message], [data-ad-comet-preview=message]').get_by_text("Xem thêm", exact=True)
    if more.count() == 1:
        more.click(timeout=2000)
        page.wait_for_timeout(500)
    try:
        body, published = fb.read_post(page, url)
    except ValueError as exc:
        if "Không khớp" in str(exc):
            return "off_topic"
        raise
    start, end = window(pilot)
    if not start <= datetime.fromisoformat(published) < end:
        return "outside"
    if not final and low_priority(body):
        return "deferred"
    message = scope.locator('[data-ad-preview=message]:visible, [data-ad-comet-preview=message]:visible')
    atomic(FRAME, message.screenshot(type="jpeg", quality=55, timeout=3500))
    links = scope.locator('a[href*="comment_id="]:visible')
    if not links.count() and not scope.get_by_text(re.compile("chưa có bình luận nào|no comments yet", re.I)).count():
        return "no_visible_comments"
    count = (expand_comments(page, pilot, db, url, body, published) if expanded else
             fb.capture(db, page, pilot, url, body, published, checkpoint))
    if not count and links.count():
        raise ValueError("timestamp_unresolved")
    return "sampled"


def run(expanded):
    with fb.sync_playwright() as pw:
        browser = fb.open_browser(pw, False, headless=True)
        started = time.monotonic()
        page = browser.pages[0] if browser.pages else browser.new_page()
        page.set_default_timeout(4500)
        filename = "expanded.sqlite" if expanded else "watch.sqlite"
        try:
            # Đọc luân phiên giữa các truy vấn. Bài ưu tiên thấp có trạng thái deferred và đọc sau cùng.
            for seconds in ([25, None] if expanded else [None]):
                jobs = []
                partial = False
                pilot = RUN_ID
                for query in FACEBOOK_QUERIES:
                    with closing(sqlite3.connect(DATA / filename)) as db:
                        db.executescript("""
                            CREATE TABLE IF NOT EXISTS queue(url TEXT PRIMARY KEY, query TEXT,
                                 state TEXT DEFAULT 'pending', tries INTEGER DEFAULT 0);
                            CREATE TABLE IF NOT EXISTS searches(query TEXT PRIMARY KEY, state TEXT);
                        """)
                        update(pilot=pilot, query=query, step="Tìm bài")
                        if not db.execute("SELECT 1 FROM searches WHERE query=? AND state='ok'", (query,)).fetchone():
                            for attempt in range(2):
                                try:
                                    result = discover(page, query, pilot, db, expanded, seconds)
                                    partial |= result == "partial"
                                    break
                                except (fb.Error, ValueError) as exc:
                                    if page.is_closed():
                                        raise
                                    result = "error"
                                    incident(pilot, type(exc).__name__)
                                    time.sleep(3)
                            db.execute("INSERT OR REPLACE INTO searches VALUES (?,?)", (query, result))
                            db.commit()
                        pending = db.execute("SELECT url,tries FROM queue WHERE query=? AND state='pending' ORDER BY rowid", (query,))
                        jobs.extend((rank, query, url, tries, False) for rank, (url, tries) in enumerate(pending))
                jobs.sort(key=lambda job: job[0])
                if not partial:
                    jobs.append(None)
                for job in jobs:
                    if job is None:
                        with closing(sqlite3.connect(DATA / filename)) as db:
                            jobs.extend((0, query, url, 0, True) for url, query in db.execute(
                                "SELECT url,query FROM queue WHERE state='deferred' ORDER BY rowid").fetchall())
                        continue
                    _, query, url, tries, final = job
                    if _should_recycle(started, page):
                        try:
                            browser.close()
                        except fb.Error:
                            pass
                        browser = fb.open_browser(pw, False, headless=True)
                        started = time.monotonic()
                        page = browser.pages[0] if browser.pages else browser.new_page()
                        page.set_default_timeout(4500)
                    with closing(sqlite3.connect(DATA / filename)) as db:
                        update(pilot=pilot, query=query, step="Kiểm tra bài và bình luận")
                        for attempt in range(tries, 2):
                            checkpoint()
                            db.execute("UPDATE queue SET tries=tries+1 WHERE url=?", (url,))
                            db.commit()
                            try:
                                result = collect(page, pilot, db, url, expanded, final)
                                break
                            except (fb.Error, ValueError) as exc:
                                if page.is_closed():
                                    raise
                                result = "error"
                                incident(pilot, str(exc) if isinstance(exc, ValueError) else type(exc).__name__)
                                time.sleep(3)
                        else:
                            result = "error"
                        db.execute("UPDATE queue SET state=? WHERE url=?", (result, url))
                        db.commit()
                        print(query, result, flush=True)
                        FRAME.unlink(missing_ok=True)
                if not partial:
                    break
        finally:
            try:
                browser.close()
            except fb.Error:
                pass


def supervise(expanded=False, hours=2):
    deadline = (time.time() + hours * 3600) if hours and hours > 0 else None
    DATA.mkdir(parents=True, exist_ok=True)
    CONTROL.unlink(missing_ok=True)
    FRAME.unlink(missing_ok=True)
    restarts = 0
    consecutive_failures = 0
    while True:
        update(status="Khởi động", step="Chromium", restart=restarts, expanded=expanded, deadline=deadline)
        started = time.monotonic()
        worker = Process(target=run, args=(expanded,))
        worker.start()
        while worker.is_alive():
            worker.join(1)
            if deadline is not None and time.time() >= deadline:
                atomic(CONTROL, b"stop")
            if command() == "stop" or time.time() - PROGRESS.stat().st_mtime > 80:
                worker.terminate()
                worker.join(5)
                break
        if command() == "stop" or worker.exitcode == 2:
            update(status="Đã dừng")
            break
        if worker.exitcode == 3:
            update(status="Cần đăng nhập bằng crawler thủ công")
            break
        if worker.exitcode == 0:
            update(status="Đã chạy xong", step="Kiểm tra báo cáo")
            break
        if time.monotonic() - started >= HEALTHY_RUN_SECONDS:
            consecutive_failures = 0
        else:
            consecutive_failures += 1
        if consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
            update(status="Cần kiểm tra lỗi")
            break
        restarts += 1
        incident(json.loads(PROGRESS.read_text()).get("pilot"), "worker_restart")
        time.sleep(5)
    FRAME.unlink(missing_ok=True)


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument("--expanded", action="store_true")
    parser.add_argument("--hours", type=int, default=2,
                        help="Số giờ chạy (0 = chạy liên tục tới khi xong hàng đợi)")
    args = parser.parse_args()
    if args.hours < 0:
        parser.error("--hours phải >= 0")
    supervise(args.expanded, args.hours)
