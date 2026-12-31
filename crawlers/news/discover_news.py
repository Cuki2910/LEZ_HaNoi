"""Newspaper discovery for LEZ Hanoi: search each outlet per pilot week, filter with
matches(), write a candidate CSV for human review before any comment is crawled.

    python -m crawlers.news.discover_news --pilot 3
    python -m crawlers.news.discover_news --pilot 3 --resume <discovery csv>

VnExpress lists every article of its sections by date, and also searches by date. Thanh Nien
pages back from the newest article. VietnamNet reads the monthly article sitemaps and fetches
those whose image date or URL points at the week.
Matches get a blank `keep` (you decide). Non-matches, articles outside the week and
articles without a comment widget get keep=0. A failed fetch is marked "error"; --resume
retries it and skips the finished rows.
"""

import argparse
import csv
import os
import random
import sys
import time
import urllib.error
from datetime import timedelta

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))

from crawlers.common.records import batch_id, now_hcm  # noqa: E402
from crawlers.common.pilot import PILOTS, data_dir, gate, in_pilot, queries, window  # noqa: E402
from crawlers.news.adapters import ADAPTERS  # noqa: E402
from crawlers.news.news_common import DEFAULTS, OUTLETS, NewsAPIError, fetch_text  # noqa: E402

BATCH_PREFIX = "discovery"
# VnExpress returns almost nothing for long phrases inside a date range, so search
# broad terms too and let matches() filter on the article text.
NEWS_QUERIES = ("xe máy", "xe xăng", "phát thải", "khí thải", "Vành đai 1", "vùng phát thải thấp")
MAX_PER_KEYWORD = 200

CSV_FIELDS = ["article_url", "publisher", "discovery_query", "title", "published_at",
              "gate_verdict", "gate_rule", "in_date_window", "has_comments_confirmed",
              "found_via", "comments_total", "keep"]

_KEEP_FOR_VERDICT = {"reject": "0", "uncertain": ""}
PODCAST_PREFIX = "Nghe podcasts"


def news_keywords(pilot):
    return tuple(dict.fromkeys(tuple(q for q in queries(pilot) if not q.startswith("#")) + NEWS_QUERIES))


def build_arg_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pilot", type=int, choices=PILOTS, help="default: all four")
    parser.add_argument("--keyword", action="append", default=[],
                        help="Repeatable; replaces the pilot queries.")
    parser.add_argument("--outlet", action="append", choices=sorted(OUTLETS), default=[])
    parser.add_argument("--max-per-keyword", type=int, default=MAX_PER_KEYWORD)
    parser.add_argument("--resume", help="discovery CSV to continue (needs --pilot)")
    return parser


def collect_candidates(outlet_key, outlet, keywords, max_per_keyword, start, until):
    """{url: (found_via, discovery_query)}: the date listing if the outlet has one, then search."""
    adapter = ADAPTERS[outlet_key]
    found = {}
    if hasattr(adapter, "list_candidates"):
        for url, section in adapter.list_candidates(start, until).items():
            found[url] = (f"list:{section}", "")
    # VietnamNet has no search: its sitemap list is the whole discovery.
    for keyword in keywords if hasattr(adapter, "discover_urls") else ():
        try:
            urls = adapter.discover_urls(outlet, keyword, max_per_keyword, since=start, until=until)
        except (urllib.error.URLError, OSError) as exc:
            print(f"  [SEARCH ERROR] {keyword!r} {exc!r}")
            continue
        print(f"  search {keyword!r}: {len(urls)} articles")
        for url in urls:
            via, query = found.get(url, ("search", ""))
            found[url] = (via, query or keyword)
    return found


def count_comments(adapter, outlet, ids):
    """Comments plus replies on the page, of any date; "" if they cannot be read."""
    try:
        comments = list(adapter.fetch_comments(outlet, ids, DEFAULTS["comment_page_size"],
                                               DEFAULTS["max_comments_per_article"]))
    except (NewsAPIError, urllib.error.URLError, OSError, KeyError, ValueError) as exc:
        print(f"  [COMMENT COUNT ERROR] {exc!r}")
        return ""
    return len(comments) + sum(c.get("reply_count") or 0 for c in comments)


def inspect_article(url, outlet_key, outlet, pilot):
    """The CSV fields that need the article page."""
    adapter = ADAPTERS[outlet_key]
    try:
        html = fetch_text(url)
    except (urllib.error.URLError, OSError) as exc:
        print(f"  [FETCH ERROR] {url} {exc!r}")
        return {"gate_verdict": "error", "gate_rule": "fetch_failed", "keep": ""}

    title, body, published_at, ids = adapter.extract_meta(html)
    window_ok = in_pilot(published_at, pilot)
    verdict, rule = gate(title=title, body=body)
    # Not crawlable or not an article, so it must not wait for review.
    if not window_ok:
        verdict, rule = "reject", "outside_week"
    elif ids is None:
        verdict, rule = "reject", "no_comment_widget"
    elif title.startswith(PODCAST_PREFIX):
        verdict, rule = "reject", "podcast_digest"
    return {
        "title": title,
        "published_at": published_at,
        "has_comments_confirmed": "yes" if ids is not None else "no_widget",
        "in_date_window": "yes" if window_ok else "no",
        "gate_verdict": verdict,
        "gate_rule": rule,
        "comments_total": count_comments(adapter, outlet, ids) if verdict == "uncertain" else "",
        "keep": _KEEP_FOR_VERDICT[verdict],
    }


def load_finished(csv_path):
    """Rows of an earlier run that need no retry, keyed by URL."""
    with open(csv_path, encoding="utf-8-sig", newline="") as handle:
        return {row["article_url"]: row for row in csv.DictReader(handle)
                if row.get("gate_verdict") in _KEEP_FOR_VERDICT}


def discover(pilot, keywords, outlets, max_per_keyword, resume=None):
    start, end = window(pilot)
    csv_path = resume or os.path.join(data_dir("news", pilot), f"{batch_id(BATCH_PREFIX, now_hcm())}.csv")
    finished = load_finished(resume) if resume else {}
    stats = {"reject": 0, "uncertain": 0, "error": 0}

    # Write to a temporary file first, so an interrupt cannot lose the finished rows.
    with open(csv_path + ".tmp", "w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=CSV_FIELDS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(finished.values())
    os.replace(csv_path + ".tmp", csv_path)
    seen = set(finished)

    with open(csv_path, "a", encoding="utf-8", newline="") as csv_file:
        writer = csv.DictWriter(csv_file, fieldnames=CSV_FIELDS)
        for outlet_key, outlet in outlets.items():
            print(f"\n=== pilot {pilot} | {outlet['publisher_name']} ===")
            found = collect_candidates(outlet_key, outlet, keywords, max_per_keyword,
                                       start, end - timedelta(seconds=1))
            todo = [url for url in found if url not in seen]
            print(f"  {len(found)} unique, {len(todo)} to fetch")
            for number, url in enumerate(todo, 1):
                seen.add(url)
                via, query = found[url]
                row = dict.fromkeys(CSV_FIELDS, "")
                row.update(article_url=url, publisher=outlet["publisher_name"],
                           discovery_query=query, found_via=via)
                row.update(inspect_article(url, outlet_key, outlet, pilot))
                stats[row["gate_verdict"]] += 1
                print(f"  [{number}/{len(todo)}] {row['gate_verdict']:10s} {row['title'][:70]!r}")
                writer.writerow(row)
                csv_file.flush()
                time.sleep(random.uniform(DEFAULTS["delay_min"], DEFAULTS["delay_max"]))

    print(f"\n=== Pilot {pilot} summary ===")
    print(f"kept from the earlier run: {len(finished)}")
    print(f"to review / rejected / errors: {stats['uncertain']} / {stats['reject']} / {stats['error']}")
    print(f"Discovery CSV: {csv_path}")
    if stats["error"]:
        print(f"Retry errors: python -m crawlers.news.discover_news --pilot {pilot} --resume {csv_path}")
    print(f"Next: python -m crawlers.news.extract_uncertain_news --pilot {pilot} --discovery {csv_path}")


def main(argv=None):
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    if args.resume and not args.pilot:
        parser.error("--resume needs --pilot")
    # Titles are Vietnamese; a redirected Windows console cannot encode them.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    outlets = {k: OUTLETS[k] for k in args.outlet} if args.outlet else OUTLETS
    for pilot in [args.pilot] if args.pilot else PILOTS:
        discover(pilot, args.keyword or news_keywords(pilot), outlets, args.max_per_keyword,
                 resume=args.resume)


if __name__ == "__main__":
    main()
