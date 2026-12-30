"""Newspaper discovery for LEZ Hanoi: search each outlet per pilot week, filter with
matches(), write a candidate CSV for human review before any comment is crawled.

    python -m crawlers.news.discover_news --pilot 3

VnExpress searches by date. Thanh Nien pages back from the newest article. VietnamNet
only has RSS feeds of recent articles, so it cannot reach past weeks.
Matches get a blank `keep` (you decide). Non-matches, articles outside the week and
articles without a comment widget get keep=0.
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
from crawlers.news.news_common import DEFAULTS, OUTLETS, fetch_text  # noqa: E402

BATCH_PREFIX = "discovery"
# VnExpress returns almost nothing for long phrases inside a date range, so search
# broad terms too and let matches() filter on the article text.
NEWS_QUERIES = ("xe máy", "xe xăng", "phát thải", "khí thải", "Vành đai 1", "vùng phát thải thấp")
MAX_PER_KEYWORD = 200

CSV_FIELDS = ["article_url", "publisher", "discovery_query", "title", "published_at",
              "gate_verdict", "gate_rule", "in_date_window", "has_comments_confirmed", "keep"]

_KEEP_FOR_VERDICT = {"reject": "0", "uncertain": ""}


def news_keywords(pilot):
    return tuple(dict.fromkeys(tuple(q for q in queries(pilot) if not q.startswith("#")) + NEWS_QUERIES))


def build_arg_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pilot", type=int, choices=PILOTS, help="default: all four")
    parser.add_argument("--keyword", action="append", default=[],
                        help="Repeatable; replaces the pilot queries.")
    parser.add_argument("--outlet", action="append", choices=sorted(OUTLETS), default=[])
    parser.add_argument("--max-per-keyword", type=int, default=MAX_PER_KEYWORD)
    return parser


def discover(pilot, keywords, outlets, max_per_keyword):
    start, end = window(pilot)
    csv_path = os.path.join(data_dir("news", pilot), f"{batch_id(BATCH_PREFIX, now_hcm())}.csv")
    seen_this_run = set()
    stats = {"discovered": 0, "reject": 0, "uncertain": 0, "no_widget": 0,
             "outside_window": 0, "errored": 0}

    with open(csv_path, "w", encoding="utf-8-sig", newline="") as csv_file:
        writer = csv.DictWriter(csv_file, fieldnames=CSV_FIELDS)
        writer.writeheader()

        for outlet_key, outlet in outlets.items():
            adapter = ADAPTERS[outlet_key]
            for keyword in keywords:
                print(f"\n=== pilot {pilot} | {outlet['publisher_name']}: {keyword!r} ===")
                try:
                    urls = adapter.discover_urls(outlet, keyword, max_per_keyword,
                                                 since=start, until=end - timedelta(seconds=1))
                except (urllib.error.URLError, OSError) as exc:
                    print(f"  [SEARCH ERROR] {exc!r}")
                    continue

                for url in urls:
                    if url in seen_this_run:
                        continue
                    seen_this_run.add(url)
                    stats["discovered"] += 1

                    row = {"article_url": url, "publisher": outlet["publisher_name"],
                           "discovery_query": keyword, "title": "", "published_at": "",
                           "gate_verdict": "", "gate_rule": "", "in_date_window": "",
                           "has_comments_confirmed": "", "keep": "0"}
                    try:
                        html = fetch_text(url)
                    except (urllib.error.URLError, OSError) as exc:
                        print(f"  [FETCH ERROR] {url} {exc!r}")
                        stats["errored"] += 1
                        writer.writerow(row)
                        continue

                    title, body, published_at, ids = adapter.extract_meta(html)
                    row["title"] = title
                    row["published_at"] = published_at
                    row["has_comments_confirmed"] = "yes" if ids is not None else "no_widget"
                    if ids is None:
                        stats["no_widget"] += 1

                    window_ok = in_pilot(published_at, pilot)
                    row["in_date_window"] = "yes" if window_ok else "no"
                    if not window_ok:
                        stats["outside_window"] += 1

                    verdict, rule = gate(title=title, body=body)
                    if ids is None or not window_ok:
                        # Not crawlable, so it must not wait for review.
                        verdict, rule = "reject", "outside_week" if not window_ok else "no_comment_widget"
                    row["gate_verdict"], row["gate_rule"] = verdict, rule
                    row["keep"] = _KEEP_FOR_VERDICT[verdict]
                    stats[verdict] += 1
                    print(f"  {verdict:10s} {title[:70]!r}")

                    writer.writerow(row)
                    csv_file.flush()
                    time.sleep(random.uniform(DEFAULTS["delay_min"], DEFAULTS["delay_max"]))

    print(f"\n=== Pilot {pilot} summary ===")
    print(f"discovered: {stats['discovered']}")
    print(f"to review / rejected: {stats['uncertain']} / {stats['reject']}")
    print(f"outside_window: {stats['outside_window']}  no_widget: {stats['no_widget']}  errored: {stats['errored']}")
    print(f"Discovery CSV: {csv_path}")
    print(f"Next: python -m crawlers.news.extract_uncertain_news --pilot {pilot} --discovery {csv_path}")


def main(argv=None):
    args = build_arg_parser().parse_args(argv)
    outlets = {k: OUTLETS[k] for k in args.outlet} if args.outlet else OUTLETS
    for pilot in [args.pilot] if args.pilot else PILOTS:
        discover(pilot, args.keyword or news_keywords(pilot), outlets, args.max_per_keyword)


if __name__ == "__main__":
    main()
