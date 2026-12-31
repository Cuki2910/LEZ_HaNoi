"""Pilot Facebook qua trình duyệt, duyệt từng bài công khai trước khi đọc bình luận."""
import argparse
import base64
import json
import os
import re
import sqlite3
import urllib.parse
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from playwright.sync_api import Error, sync_playwright

from crawlers.lez_hanoi.filter import core_zone, matches
from crawlers.lez_hanoi.pilots import DATA, FACEBOOK_QUERIES, RUN_ID, window
from crawlers.lez_hanoi.records import author_hash, ensure_columns

PROJECT = Path(__file__).resolve().parents[2]
ROOT = "https://www.facebook.com"
_TARGET_MARK_ATTR = "data-scraped-target"
_TARGET_RESOLVED_ATTR = "data-scraped-target-resolved"

_INIT_COMMENT_CAPTURE_JS = r"""
(args) => {
    const targetUrl = args.targetUrl;
    const expectedBody = (args.expectedBody || '').toLocaleLowerCase().replace(/\s+/g, ' ').trim();
    const markAttr = '%s';
    const resolvedAttr = '%s';
    const identity = raw => {
        const u = new URL(raw, location.origin);
        const path = u.pathname.replace(/\/+$/, '');
        for (const rx of [/\/posts\/([^/]+)$/, /\/permalink\/([^/]+)$/, /\/videos\/([^/]+)$/, /\/reel\/([^/]+)$/]) {
            const match = path.match(rx);
            if (match) return match[1];
        }
        return u.searchParams.get('story_fbid') || u.searchParams.get('fbid') || u.searchParams.get('v') || path;
    };
    const targetId = identity(targetUrl);
    const targetDialog = [...document.querySelectorAll('[role="dialog"]')]
        .filter(dialog => dialog.getClientRects().length && [...dialog.querySelectorAll('a[href]')]
            .some(link => {
                const href = link.getAttribute('href') || '';
                return href && !href.startsWith('#') && !/comment_id=|reply_comment_id=/.test(link.href) &&
                    new URL(link.href).hostname === location.hostname && identity(link.href) === targetId;
            }))
        .sort((left, right) => left.innerText.length - right.innerText.length)[0];
    const root = targetDialog || document;
    const commentContextIds = [...new Set([...root.querySelectorAll('a[href]')]
        .map(link => link.href || '')
        .filter(href => new URL(href).hostname === location.hostname)
        .filter(href => /comment_id=|reply_comment_id=/.test(href) && /\/posts\/|story_fbid=|\/permalink\//.test(href))
        .map(identity))];
    const targetPath = new URL(targetUrl, location.origin).pathname.replace(/\/+$/, '');
    const isPhotoTarget = targetPath === '/photo';
    const locationMatches = identity(location.href) === targetId;
    const mappedIdentity = commentContextIds.length === 1 ? commentContextIds[0] : '';
    const bodyText = (targetDialog ? targetDialog.innerText : document.body ? document.body.innerText : '')
        .toLocaleLowerCase().replace(/\s+/g, ' ').trim();
    const bodyProbe = expectedBody.slice(0, Math.min(expectedBody.length, 120));
    const bodyMatches = bodyProbe.length >= 20 && bodyText.includes(bodyProbe);
    const mappingValid = !!mappedIdentity && (isPhotoTarget || mappedIdentity === targetId ||
        (!!targetDialog && bodyMatches));
    const captureIdentity = mappingValid ? mappedIdentity : targetId;
    const explicitEmpty = /chưa có bình luận nào|no comments yet/i.test(bodyText);
    const isTopLevel = article => !article.parentElement || !article.parentElement.closest('div[role="article"]');
    const topLevel = [...root.querySelectorAll('div[role="article"]')].filter(isTopLevel);
    let matches = topLevel.filter(article => [...article.querySelectorAll('a[href]')].some(link => {
        const href = link.href || '';
        const rawHref = link.getAttribute('href') || '';
        return rawHref && !rawHref.startsWith('#') &&
            !/comment_id=|reply_comment_id=/.test(href) && identity(href) === targetId;
    }));
    // Permalink desktop thường render post body ngoài role=article; role=article chỉ
    // là comments. Flat mode chỉ hợp lệ khi URL hiện tại + metadata body khớp và
    // comment permalinks có đúng một context identity (post: phải bằng target).
    const flatMapped = locationMatches && mappingValid && (isPhotoTarget || bodyMatches);
    if (matches.length === 0 && flatMapped) {
        matches = topLevel.filter(article => {
            const text = (article.innerText || '').toLocaleLowerCase().replace(/\s+/g, ' ').trim();
            return bodyProbe.length >= 20 && text.includes(bodyProbe);
        });
    }

    document.querySelectorAll('div[' + markAttr + ']').forEach(el => el.removeAttribute(markAttr));
    window.__scrapedComments = {};
    window.__scrapedCommentStats = {};
    window.__commentScope = targetDialog || null;
    window.__targetUrl = targetUrl;
    window.__targetIdentity = captureIdentity;
    window.__flatTarget = matches.length === 0 && flatMapped;
    window.__explicitEmptyTarget = locationMatches && explicitEmpty && commentContextIds.length === 0;
    const resolved = matches.length === 1 || window.__flatTarget || window.__explicitEmptyTarget;
    document.documentElement.setAttribute(resolvedAttr, resolved ? '1' : '0');
    if (matches.length === 1) matches[0].setAttribute(markAttr, '1');
}
""" % (_TARGET_MARK_ATTR, _TARGET_RESOLVED_ATTR)

_CAPTURE_COMMENTS_JS = r"""
times => {
    if (document.documentElement.getAttribute('%s') !== '1') return;
    const comments = window.__scrapedComments || {};
    const target = document.querySelector('div[%s="1"]');
    const flatTarget = !!window.__flatTarget;
    const explicitEmptyTarget = !!window.__explicitEmptyTarget;
    if (explicitEmptyTarget) return;
    if (!target && !flatTarget) return;
    const blocks = (target || window.__commentScope || document).querySelectorAll('div[role="article"]');

    blocks.forEach(block => {
        if ((target && block === target) || block.querySelector('h1,h2')) return;
        const belongsToBlock = node => {
            const article = node.closest('div[role="article"]');
            return !article || article === block || !block.contains(article);
        };
        const text = [...block.querySelectorAll('div[dir="auto"]')]
            .filter(belongsToBlock)
            .map(node => node.textContent.trim())
            .filter(Boolean)
            .join(' ')
            .trim()
            .replace(/\s*(Xem thêm|See more)\s*$/i, '')
            .trim();
        if (!text) return;
        const identity = raw => {
            const u = new URL(raw, location.origin);
            const path = u.pathname.replace(/\/+$/, '');
            for (const rx of [/\/posts\/([^/]+)$/, /\/permalink\/([^/]+)$/, /\/videos\/([^/]+)$/, /\/reel\/([^/]+)$/]) {
                const match = path.match(rx);
                if (match) return match[1];
            }
            return u.searchParams.get('story_fbid') || u.searchParams.get('fbid') || u.searchParams.get('v') || path;
        };
        const permalinkLink = [...block.querySelectorAll('a[href]')]
            .filter(belongsToBlock)
            .find(a => new URL(a.href, location.origin).hostname === location.hostname &&
                /comment_id=|reply_comment_id=/.test(a.href || '') &&
                identity(a.href || '') === window.__targetIdentity);
        if (!permalinkLink) return;
        const permalinkUrl = new URL(permalinkLink.href, location.origin);
        const replyId = permalinkUrl.searchParams.get('reply_comment_id') || '';
        const topId = permalinkUrl.searchParams.get('comment_id') || '';
        const commentId = replyId || topId;
        const postedAtRaw = times[commentId];
        if (!postedAtRaw) return;
        const parentBlock = block.parentElement ? block.parentElement.closest('div[role="article"]') : null;
        const nestedReply = !!parentBlock && parentBlock !== target;
        let parentId = replyId ? topId : '';
        if (nestedReply && !parentId) {
            const parentLink = [...parentBlock.querySelectorAll('a[href]')]
                .map(a => a.href || '').find(href => /comment_id=/.test(href)) || '';
            parentId = parentLink ? new URL(parentLink, location.origin).searchParams.get('comment_id') || '' : '';
        }
        const authorLink = [...block.querySelectorAll('a[href]')]
            .filter(belongsToBlock)
            .find(a => {
                const rawHref = a.getAttribute('href') || '';
                if (!rawHref || rawHref.startsWith('#') || /comment_id=|reply_comment_id=/.test(a.href || '')) return false;
                try {
                    const u = new URL(a.href, location.origin);
                    return u.hostname === location.hostname && u.pathname && u.pathname !== '/' &&
                        !/^\/(hashtag|photo|watch|reel|videos|groups)\//.test(u.pathname);
                } catch { return false; }
            });
        const authorRaw = authorLink ? (() => {
            const u = new URL(authorLink.href, location.origin);
            return u.pathname === '/profile.php'
                ? `${u.pathname}?id=${u.searchParams.get('id') || ''}`
                : u.pathname.replace(/\/+$/, '');
        })() : '';
        if (commentId) comments[commentId] = {comment_text: text, posted_at: postedAtRaw,
            comment_id: commentId, parent_comment_id: parentId, author_raw: authorRaw,
            parent_unresolved: nestedReply && !parentId};
    });
    window.__scrapedComments = comments;
    return Object.values(comments);
}
""" % (_TARGET_RESOLVED_ATTR, _TARGET_MARK_ATTR)


def canonical_post_url(url):
    parsed = urllib.parse.urlparse(urllib.parse.urljoin(ROOT, url))
    query = urllib.parse.parse_qs(parsed.query)
    path = re.sub(r"/+$", "", parsed.path) or "/"
    keep_query = {}
    if path in ("/permalink.php", "/story.php"):
        for key in ("story_fbid", "id"):
            if query.get(key):
                keep_query[key] = query[key][0]
    elif path == "/photo" and query.get("fbid"):
        keep_query["fbid"] = query["fbid"][0]
    elif path == "/watch" and query.get("v"):
        keep_query["v"] = query["v"][0]
    clean_query = urllib.parse.urlencode(keep_query)
    return urllib.parse.urlunparse(("https", "www.facebook.com", path, "", clean_query, ""))


def canonical_post_identity(url):
    parsed = urllib.parse.urlparse(canonical_post_url(url))
    query = urllib.parse.parse_qs(parsed.query)
    path = re.sub(r"/+$", "", parsed.path)
    for pattern in (r"/posts/([^/]+)$", r"/permalink/([^/]+)$", r"/videos/([^/]+)$", r"/reel/([^/]+)$"):
        match = re.search(pattern, path)
        if match:
            return match.group(1)
    for key in ("story_fbid", "fbid", "v"):
        if query.get(key):
            return query[key][0]
    return path

def _parse_absolute_post_time(raw):
    """Chỉ chuẩn hóa timestamp tuyệt đối chắc chắn; giữ nguyên relative time ở raw."""
    value = (raw or "").strip()
    if not value:
        return ""
    patterns = (
        (r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?", None),
        (r"\d{1,2}/\d{1,2}/\d{4}\s+\d{1,2}:\d{2}", "%d/%m/%Y %H:%M"),
        (r"\d{1,2}\s+tháng\s+\d{1,2},?\s+\d{4}\s+lúc\s+\d{1,2}:\d{2}", "%d tháng %m, %Y lúc %H:%M"),
        (r"[A-Za-z]+\s+\d{1,2},\s*\d{4}\s+at\s+\d{1,2}:\d{2}\s*(?:AM|PM)", "%B %d, %Y at %I:%M %p"),
    )
    for pattern, fmt in patterns:
        match = re.search(pattern, value, re.IGNORECASE)
        if not match:
            continue
        candidate = match.group(0).replace("Z", "+00:00")
        if fmt == "%d tháng %m, %Y lúc %H:%M":
            candidate = re.sub(r"(tháng\s+\d{1,2}),?", r"\1,", candidate, count=1)
        try:
            parsed = datetime.strptime(candidate, fmt) if fmt else datetime.fromisoformat(candidate)
            # Chuẩn hóa về +07:00: ISO-Z là UTC thật, tooltip không offset là giờ VN.
            tz = ZoneInfo("Asia/Ho_Chi_Minh")
            parsed = parsed.replace(tzinfo=tz) if parsed.tzinfo is None else parsed.astimezone(tz)
            return parsed.isoformat()
        except ValueError:
            continue
    return ""


def search_url(query, pilot):
    start, end = window(pilot)
    args = {}
    for prefix, day in (("start", start), ("end", end - timedelta(days=1))):
        args[f"{prefix}_year"] = str(day.year)
        args[f"{prefix}_month"] = f"{day.year}-{day.month}"
        args[f"{prefix}_day"] = f"{day.year}-{day.month}-{day.day}"
    filters = {"rp_creation_time:0": json.dumps({"name": "creation_time", "args": json.dumps(args)})}
    params = {"q": query, "filters": base64.b64encode(json.dumps(filters).encode()).decode()}
    return ROOT + "/search/posts/?" + urllib.parse.urlencode(params)


def post_url(raw):
    parsed = urllib.parse.urlsplit(raw)
    if parsed.scheme != "https" or parsed.netloc not in {
        "www.facebook.com", "facebook.com", "m.facebook.com", "web.facebook.com"
    } or "\\" in raw:
        raise ValueError("Cần URL HTTPS của Facebook")
    group_post = urllib.parse.parse_qs(parsed.query).get("multi_permalinks", [""])[0]
    if re.fullmatch(r"/groups/[\w.-]+/?", parsed.path) and group_post.isdecimal():
        return ROOT + parsed.path.rstrip("/") + "/posts/" + group_post
    if not (re.fullmatch(r"/[\w.\-]+(?:/[\w.\-]+)?/(?:posts|permalink)/[\w-]+/?", parsed.path)
            or (parsed.path in ("/story.php", "/permalink.php")
                and "story_fbid" in urllib.parse.parse_qs(parsed.query))):
        raise ValueError("Mở bài bằng dấu thời gian và dùng liên kết cố định của bài")
    return canonical_post_url(raw)


class PostUnavailable(ValueError):
    pass


def read_post(page, url):
    if post_url(page.url) != url:
        raise ValueError("Trang đã chuyển hướng, kiểm tra lại liên kết")
    try:
        page.locator('[data-ad-preview=message]:visible, [data-ad-comet-preview=message]:visible').first.wait_for(timeout=6000)
    except Error as exc:
        raise PostUnavailable("Không thấy nội dung bài") from exc
    scope = post_scope(page)
    message = scope.locator('[data-ad-preview="message"]:visible, [data-ad-comet-preview="message"]:visible')
    if message.count() != 1:
        raise PostUnavailable("Không xác định duy nhất nội dung bài, hãy mở riêng bài viết")
    body = message.inner_text().strip()
    if not (matches(body=body) or core_zone(body[:600])):
        raise ValueError("Không khớp bộ lọc LEZ v3")
    for link in scope.locator('a[aria-labelledby], a[href*="/posts/"], a[href*="/permalink/"], a[href*="story_fbid="]').all():
        if not link.is_visible() or "comment_id=" in (link.get_attribute("href") or ""):
            continue
        timestamp = read_time(link)
        href = link.evaluate("a => a.href")
        if timestamp and canonical_post_identity(href) == canonical_post_identity(url):
            return body, timestamp
    raise ValueError("Không xác định được ngày đăng của bài")


def post_scope(page):
    dialog = page.locator('[role=dialog]:visible').filter(
        has=page.locator('[data-ad-preview=message], [data-ad-comet-preview=message]'))
    return dialog.last if dialog.count() else page


def read_time(link):
    # Facebook's static aria-describedby can use Pacific time before hover.
    tooltip = link.page.locator('[role=tooltip]:visible')
    if tooltip.count():
        link.page.mouse.move(0, 0)
        tooltip.last.wait_for(state="hidden", timeout=1500)
    link.hover(timeout=2500)
    try:
        tooltip.last.wait_for(timeout=1100)
        stamp = _parse_absolute_post_time(tooltip.last.inner_text(timeout=500))
        if stamp:
            return stamp
    except Error:
        pass
    get_label = """a => [a.title, a.getAttribute('data-tooltip-content'),
        a.getAttribute('data-tooltip-text')].filter(Boolean).join(' ')"""
    return _parse_absolute_post_time(link.evaluate(get_label))


def comment_id(raw):
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(raw).query)
    return (query.get("reply_comment_id") or query.get("comment_id") or [""])[0]


def quality_view(db):
    db.execute("""CREATE VIEW IF NOT EXISTS checked_comments AS
        SELECT c.* FROM comments c JOIN posts p ON p.post_id=c.post_id AND p.pilot_id=c.pilot_id
        WHERE c.posted_at >= p.post_published_at AND (c.parent_comment_id IS NULL OR EXISTS (
            SELECT 1 FROM comments parent WHERE parent.comment_id=c.parent_comment_id
            AND parent.post_id=c.post_id AND parent.parent_comment_id IS NULL
            AND parent.posted_at BETWEEN p.post_published_at AND c.posted_at))""")


def capture(db, page, pilot, url, body, published, checkpoint=None, seen=None):
    start, end = window(pilot)
    if not start <= datetime.fromisoformat(published) < end or post_url(page.url) != url:
        raise ValueError("Sai bài hoặc ngoài khoảng ngày")
    page.evaluate(_INIT_COMMENT_CAPTURE_JS, {"targetUrl": url, "expectedBody": body})
    if page.locator("html").get_attribute(_TARGET_RESOLVED_ATTR) != "1":
        raise ValueError("Không xác định được vùng bình luận của bài")
    times = {}
    for link in post_scope(page).locator('a[href*="comment_id="]:visible').all():
        if checkpoint:
            checkpoint()
        try:
            href = link.evaluate("a => a.href")
            if canonical_post_identity(href) != canonical_post_identity(url) and not link.get_attribute("aria-describedby"):
                continue
            # Facebook rewrites tracking parameters on hover. Compare stable IDs.
            key = comment_id(href)
            if seen is not None and key in seen:
                continue
            stamp = read_time(link)
            if stamp and key and comment_id(link.evaluate("a => a.href")) == key:
                times[key] = stamp
        except Error:
            continue
    items = page.evaluate(_CAPTURE_COMMENTS_JS, times) or []
    if post_url(page.url) != url:
        raise ValueError("Trang đã chuyển hướng trong khi lấy bình luận")
    with db:
        db.execute("""CREATE TABLE IF NOT EXISTS posts (
            pilot_id INTEGER, post_id TEXT PRIMARY KEY, source_url TEXT, post_context TEXT,
            post_published_at TEXT, crawled_at TEXT)""")
        db.execute("INSERT OR IGNORE INTO posts VALUES (?,?,?,?,?,?)",
                   (pilot, canonical_post_identity(url), url, body, published,
                    datetime.now(start.tzinfo).isoformat()))
        db.execute("""CREATE TABLE IF NOT EXISTS comments (
            pilot_id INTEGER, post_id TEXT, source_url TEXT, post_context TEXT,
            post_published_at TEXT, comment_id TEXT PRIMARY KEY, parent_comment_id TEXT,
            comment_text TEXT, posted_at TEXT, crawled_at TEXT)""")
        ensure_columns(
            db,
            "comments",
            (
                ("author_key", "TEXT"),
                ("comment_type", "TEXT"),
                ("thread_id", "TEXT"),
                ("reply_depth", "INTEGER"),
                ("parent_unresolved", "INTEGER"),
            ),
        )
        quality_view(db)
        before = db.total_changes
        for item in items:
            if len(item.get("comment_text", "")) > 8000:
                continue
            stamp = item["posted_at"]
            if not start <= datetime.fromisoformat(stamp) < end:
                continue
            parent_id = item["parent_comment_id"] or None
            comment_type = "reply" if parent_id else "top_level"
            thread_id = parent_id or item["comment_id"]
            reply_depth = 1 if parent_id else 0
            db.execute(
                """INSERT OR IGNORE INTO comments (
                    pilot_id, post_id, source_url, post_context, post_published_at,
                    comment_id, parent_comment_id, comment_text, posted_at, crawled_at,
                    author_key, comment_type, thread_id, reply_depth, parent_unresolved
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (pilot, canonical_post_identity(url), url, body, published, item["comment_id"],
                 parent_id, item["comment_text"], stamp, datetime.now(start.tzinfo).isoformat(),
                 author_hash(item.get("author_raw", ""), "FB_HANDLE_SALT"),
                 comment_type, thread_id, reply_depth, int(bool(item.get("parent_unresolved")))),
            )
    if seen is not None:
        seen.update(item["comment_id"] for item in items)
    else:
        print(f"Đã đọc {len(items)} bình luận có mốc thời gian, lưu mới {db.total_changes - before}.")
    return len(items)


def open_browser(pw, env_cookies, *, headless=False):
    settings = dict(timezone_id="Asia/Ho_Chi_Minh", locale="vi-VN")
    if not env_cookies:
        return pw.chromium.launch_persistent_context(
            PROJECT / ".secrets/facebook_profile", headless=headless, **settings)
    user = os.getenv("FB_COOKIE_C_USER", "").strip()
    xs = os.getenv("FB_COOKIE_XS", "").strip()
    if not user.isdecimal() or not xs:
        raise SystemExit("Kiểm tra FB_COOKIE_C_USER và FB_COOKIE_XS trong .env")
    context = pw.chromium.launch(headless=headless).new_context(**settings)
    context.add_cookies([
        dict(name=name, value=value, domain=".facebook.com", path="/", secure=True, httpOnly=True)
        for name, value in (("c_user", user), ("xs", xs))
    ])
    return context


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-cookies", action="store_true", help="Dùng phiên .env trong cửa sổ tạm")
    args = parser.parse_args()
    pilot = RUN_ID
    folder = DATA / "facebook"
    folder.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as pw, closing(sqlite3.connect(folder / "lez.sqlite")) as db:
        browser = open_browser(pw, args.env_cookies)
        search = browser.pages[0] if browser.pages else browser.new_page()
        search.goto(ROOT, wait_until="domcontentloaded")
        if search.locator('input[type="password"]').count() or "/login" in search.url:
            if args.env_cookies:
                raise SystemExit("Facebook yêu cầu đăng nhập lại. Chạy lại không có --env-cookies.")
            print("Đăng nhập Facebook trong Chromium để tiếp tục.")
            search.wait_for_selector('[role="navigation"]', timeout=0)
        page = browser.new_page()
        page.set_default_timeout(5000)
        for query in FACEBOOK_QUERIES:
            search.bring_to_front()
            search.goto(search_url(query, pilot), wait_until="domcontentloaded")
            print(f"Tìm {query}. Đăng nhập nếu cần. Chỉ chọn bài công khai.")
            while raw := input("URL bài (Enter chuyển từ khóa, q thoát): ").strip():
                if raw == "q":
                    return
                try:
                    url = post_url(raw)
                    page.bring_to_front()
                    page.goto(url, wait_until="domcontentloaded", timeout=30000)
                    input("Mở rộng nội dung bài, chờ tải xong rồi nhấn Enter. ")
                    body, published = read_post(page, url)
                    start, end = window(pilot)
                    if not start <= datetime.fromisoformat(published) < end:
                        print("Ngoài khoảng ngày", published)
                        continue
                    print(published, body[:300])
                    if input("Bài công khai, đúng chủ đề LEZ Vành đai 1 Hà Nội? [y/N] ").lower() != "y":
                        continue
                    while input("Mở thêm bình luận và phản hồi, Enter để thu, n để kết thúc bài: ").strip() == "":
                        capture(db, page, pilot, url, body, published)
                except (Error, ValueError) as exc:
                    print("Bỏ qua:", exc)
                finally:
                    search.bring_to_front()


if __name__ == "__main__":
    main()
