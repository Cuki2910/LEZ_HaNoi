"""VietnamNet adapter. Mechanism confirmed live via a spike 2026-08-09.

Two structural differences from VnExpress/Thanh Nien that shaped this file:

1. **Discovery reads the monthly article sitemaps** (checked 2026-12-31).
   ``sitemap.xml`` names ``sitemap-article-MM-YYYY-NN.xml`` files, about 1000
   URLs each, in no time order and with no publish date. The date in each
   entry's image path matched the publish date within one day for 99 of 100
   July 2026 articles, so it selects the articles to fetch; the article page
   gives the real date. search (``/tim-kiem?``) is disallowed by robots.txt.

2. **Comments are a clean JSON REST API, and replies reuse the SAME
   endpoint.** `GET https://comment.vietnamnet.vn/api/Comment/Gets
   ?ObjectId=<id>&WebsiteId=000003&PageIndex=<n>&PageSize=<n>` -- no HTML
   scraping needed, unlike Thanh Nien. Adding `&ParentId=<parent commentId>`
   to the same call returns that comment's replies (confirmed live: a
   reply item comes back with parentId/answerId both set to the parent's
   commentId) -- no separate reply endpoint, unlike VnExpress's
   getreplay.htm.
"""

import html as html_lib
import re
from datetime import date, datetime, timedelta, timezone

from crawlers.news.news_common import NewsAPIError, fetch_json, fetch_text

_HCM_TZ = timezone(timedelta(hours=7))

# -- Sitemap discovery ----------------------------------------------------
_SITEMAP_INDEX = "https://vietnamnet.vn/sitemap.xml"
_SITEMAP_FILE_PATTERN = re.compile(r"https://vietnamnet\.vn/sitemap-article-(\d\d)-(\d{4})-\d+\.xml")
_ENTRY_PATTERN = re.compile(r"<url>.*?</url>", re.DOTALL)
_LOC_PATTERN = re.compile(r"<loc>\s*(.*?)\s*</loc>")
# Some URLs end in -pre<id>.html.
_ARTICLE_ID_PATTERN = re.compile(r"-(?:pre)?(\d+)\.html$")
_IMAGE_DATE_PATTERN = re.compile(r"<image:loc>[^<]*?/(20\d\d)/(\d\d?)/(\d\d?)/")
# Catches an article that reuses an older photo. Only chooses what to download;
# crawlers/lez_hanoi/filter.py still decides what is a candidate.
_URL_WORD_PATTERN = re.compile(
    r"phat-thai|khi-thai|xe-xang|xe-may-xang|vanh-dai-1(?!\d)|-lez-|xe-om|shipper|"
    r"xe-cong-nghe|cam-xe|hoan-kiem|pho-co|chi-thi-20|doi-xe")

_TAG_PATTERN = re.compile(r"<[^>]+>")

# -- Article page parsing -------------------------------------------------
_TITLE_TAG_PATTERN = re.compile(r"<title>([^<]*)</title>")
_OBJECTID_PATTERN = re.compile(r'data-objectid="(\d+)"')
_WEBSITEID_PATTERN = re.compile(r'data-websiteid="(\d+)"')
# JSON-LD NewsArticle field -- confirmed live 2026-08-09. Comes through as
# "<date>.000 +07:00" (millis, and a space before the offset) rather than
# the clean "+07:00"-suffixed ISO 8601 VnExpress/Thanh Nien give -- see
# _normalize_published_at.
_DATE_PUBLISHED_PATTERN = re.compile(r'"datePublished"\s*:\s*"([^"]*)"')
_MILLIS_SPACE_PATTERN = re.compile(r"\.\d{3}\s+(?=[+-]\d{2}:\d{2}$)")
# Article body sits between these two markers -- id="comment" is the
# comment-widget div confirmed live right after the body, giving a clean
# boundary without needing to count nested divs (same reasoning as Thanh
# Nien's body_start/body_end markers).
_BODY_START_PATTERN = re.compile(r'id="maincontent"[^>]*>')
_BODY_END_PATTERN = re.compile(r'id="comment"')
# The lead paragraph sits above the body.
_LEAD_PATTERN = re.compile(r'<(\w+)[^>]*class="content-detail-sapo[^"]*"[^>]*>(.*?)</\1>', re.DOTALL)


def _image_date(entry):
    match = _IMAGE_DATE_PATTERN.search(entry)
    if not match:
        return None
    try:
        return date(*map(int, match.groups()))
    except ValueError:
        return None


def _month_entries(first, last):
    """{url: (article_id, image_date)} from every sitemap file of the months first..last."""
    months = {((first + timedelta(days=n)).month, (first + timedelta(days=n)).year)
              for n in range((last - first).days + 1)}
    files = [m.group(0) for m in _SITEMAP_FILE_PATTERN.finditer(fetch_text(_SITEMAP_INDEX))
             if (int(m.group(1)), int(m.group(2))) in months]
    files = list(dict.fromkeys(files))
    if not files:
        print(f"  [WARNING] no sitemap files for {sorted(months)}")
    entries = {}
    for name in files:
        try:
            xml_text = fetch_text(name)
        except OSError as exc:  # URLError is an OSError
            print(f"  [LIST ERROR] {name}: {exc!r}")
            continue
        for block in _ENTRY_PATTERN.findall(xml_text):
            loc = _LOC_PATTERN.search(block)
            number = loc and _ARTICLE_ID_PATTERN.search(loc.group(1))
            if number:
                entries[loc.group(1)] = (int(number.group(1)), _image_date(block))
    return entries


def list_candidates(since, until):
    """{article_url: "sitemap" or "url-word"}: the articles worth fetching for [since, until].

    "sitemap": the image date is within one day of the window. "url-word": it is not,
    but the URL names the topic and the ID lies in the window's ID range."""
    first, last = since.date() - timedelta(days=1), until.date() + timedelta(days=1)
    try:
        entries = _month_entries(first, last)
    except OSError as exc:
        print(f"  [LIST ERROR] {_SITEMAP_INDEX}: {exc!r}")
        return {}

    found = {url: "sitemap" for url, (_, day) in entries.items() if day and first <= day <= last}
    by_date = len(found)
    if found:
        ids = sorted(entries[url][0] for url in found)
        # 5th to 95th percentile, so a few stray IDs do not stretch the range.
        low, high = ids[len(ids) * 5 // 100], ids[(len(ids) - 1) * 95 // 100]
        for url, (number, _) in entries.items():
            if url not in found and low <= number <= high and _URL_WORD_PATTERN.search(url):
                found[url] = "url-word"
    else:
        print("  [WARNING] no sitemap entry has an image date in the window")
    print(f"  sitemap: {len(entries)} articles in the month, {by_date} by image date, "
          f"{len(found) - by_date} by URL word")
    return found


def _normalize_published_at(raw):
    """"2026-07-30T15:11:00.000 +07:00" -> "2026-07-30T15:11:00+07:00",
    matching the clean ISO 8601 shape VnExpress/Thanh Nien already give
    (millis and the space before the offset are dropped)."""
    if not raw:
        return ""
    without_millis_space = _MILLIS_SPACE_PATTERN.sub("", raw)
    return without_millis_space.replace(".000", "")


def extract_meta(html):
    """(title, body_text, published_at, ids_or_None). ids is None if the
    page has no data-objectid/data-websiteid pair (no comment widget) --
    not an error."""
    title_match = _TITLE_TAG_PATTERN.search(html or "")
    title = html_lib.unescape(title_match.group(1)).strip() if title_match else ""

    body_text = ""
    start_match = _BODY_START_PATTERN.search(html or "")
    if start_match:
        end_match = _BODY_END_PATTERN.search(html, start_match.end())
        raw_body = html[start_match.end():end_match.start()] if end_match else html[start_match.end():]
        body_text = re.sub(r"\s+", " ", _TAG_PATTERN.sub(" ", raw_body)).strip()

    lead_match = _LEAD_PATTERN.search(html or "")
    if lead_match:
        lead = re.sub(r"\s+", " ", _TAG_PATTERN.sub(" ", lead_match.group(2))).strip()
        if lead not in body_text:
            body_text = f"{lead} {body_text}".strip()

    date_match = _DATE_PUBLISHED_PATTERN.search(html or "")
    published_at = _normalize_published_at(date_match.group(1)) if date_match else ""

    objectid_match = _OBJECTID_PATTERN.search(html or "")
    websiteid_match = _WEBSITEID_PATTERN.search(html or "")
    if not objectid_match or not websiteid_match:
        return title, body_text, published_at, None
    return title, body_text, published_at, {
        "object_id": objectid_match.group(1), "website_id": websiteid_match.group(1),
    }


def _clean_text(raw):
    text = _TAG_PATTERN.sub(" ", raw or "")
    text = re.sub(r"\s+", " ", text).strip()
    return html_lib.unescape(text)


def _parse_time(date_str):
    """"YYYY-MM-DDTHH:MM:SS" (confirmed live, no tz suffix -- site-local
    Asia/Ho_Chi_Minh, same assumption as Thanh Nien's time-ago field) ->
    unix epoch seconds. Returns None if unparseable."""
    try:
        dt = datetime.strptime(date_str, "%Y-%m-%dT%H:%M:%S").replace(tzinfo=_HCM_TZ)
    except (TypeError, ValueError):
        return None
    return int(dt.timestamp())


def normalize_comment(item):
    """Raw Comment/Gets item -> normalized dict (adapters/__init__.py).
    Pure and offline-testable -- no network."""
    return {
        "native_comment_id": item.get("commentId"),
        "content": _clean_text(item.get("commentContent", "")),
        "create_time": _parse_time(item.get("createdDate")),
        "likes_count": item.get("totalLike", 0),
        "author_name": html_lib.unescape(item.get("userName") or "").strip(),
        "is_pinned": bool(item.get("isPin", False)),
        "reply_count": item.get("totalAnswer", 0),
    }


def _fetch_comment_page(outlet, ids, page_index, page_size, parent_id=None):
    params = {
        "ObjectId": ids["object_id"], "WebsiteId": ids["website_id"],
        "PageIndex": page_index, "PageSize": page_size,
    }
    if parent_id is not None:
        params["ParentId"] = parent_id
    payload = fetch_json(outlet["comment_api"], params)
    if not payload.get("status", False):
        raise NewsAPIError(f"Comment/Gets error: {payload.get('messages')}")
    return payload.get("data", {})


def fetch_comments(outlet, ids, page_size, max_comments):
    """Yields normalized top-level comment dicts. The API has no explicit
    sort param confirmed live (returned newest-first in the spike) --
    unlike VnExpress/Thanh Nien this isn't like-count-sorted, so
    select_top_n-style ranking downstream matters more here.

    Paginates purely on "did this page come back empty", not any total
    field in the response -- confirmed live 2026-08-09 that `totalComment`
    counts top-level comments AND replies combined (a 20-top-level-comment
    article with one reply on one thread reported totalComment=21, then a
    second PageIndex for top-level comments came back empty), so using it
    as a top-level-pagination stop condition would either overrun or
    silently understate real content depending on the mix. `totalRow` in
    the response also isn't reliable as a total (it echoed the actual rows
    returned by ONE page, not a grand total)."""
    page = 0
    yielded = 0
    while yielded < max_comments:
        data = _fetch_comment_page(outlet, ids, page, page_size)
        comments = data.get("comments", [])
        if not comments:
            return
        for item in comments:
            if yielded >= max_comments:
                return
            yield normalize_comment(item)
            yielded += 1
        page += 1


def fetch_replies(outlet, ids, parent_comment_id, reply_total, page_size, max_replies):
    """Yields normalized reply dicts via the SAME Comment/Gets endpoint,
    filtered by ParentId -- confirmed live 2026-08-09, no separate
    reply-listing endpoint exists for this outlet (see module docstring).
    ``reply_total`` (the parent's own totalAnswer) is accepted for
    interface parity with the VnExpress/Thanh Nien adapters but unused --
    pagination stops on the first empty page instead, for the same reason
    fetch_comments() does (see its docstring)."""
    page = 0
    yielded = 0
    while yielded < max_replies:
        data = _fetch_comment_page(outlet, ids, page, page_size, parent_id=parent_comment_id)
        items = data.get("comments", [])
        if not items:
            return
        for item in items:
            if yielded >= max_replies:
                return
            yield normalize_comment(item)
            yielded += 1
        page += 1
