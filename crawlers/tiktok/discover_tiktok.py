"""TikTok discovery for LEZ Hanoi: keyword search, keep only videos posted in the pilot
week, filter with matches(), write a candidate CSV with a blank `keep` for matches.

    python -m crawlers.tiktok.discover_tiktok --pilot 3

Queries come from lez_hanoi/pilots_tam.py for now. TikTok search has no date filter, so
pilots 1 and 2 run a second round with the year added.
Old weeks will likely return few videos. Separate from crawl_tiktok.py so a CAPTCHA
during discovery cannot destroy a comment crawl.

Each finished search is listed in <csv name>.progress. After a block, continue with:

    python -m crawlers.tiktok.discover_tiktok --pilot 3 --resume <that CSV>
"""

import argparse
import csv
import os
import re
import sys
import time
import unicodedata
import urllib.parse

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))

from crawlers.common.records import batch_id, now_hcm  # noqa: E402
from crawlers.common.pilot import PILOTS, data_dir, gate, in_pilot, vn_time, window  # noqa: E402
# Temporary query list; switch back to common.pilot.queries to use pilots.py again.
from crawlers.lez_hanoi.pilots_tam import PILOT_QUERIES, YEAR_ROUND_PILOTS  # noqa: E402
from crawlers.tiktok.crawl_tiktok import (  # noqa: E402
    ROOT,
    BlockedError,
    SessionExpiredError,
    canonical_video_url,
    check_block_or_wait,
    extract_hashtags,
    launch_context,
)

# Confirmed live against real TikTok traffic during discovery development.
SEARCH_ITEM_MARKER = "/api/search/item/full/"
HASHTAG_ITEM_MARKER = "/api/challenge/item_list/"

DISCOVERY_ROUNDS = 30
DELAY_BETWEEN_SOURCES = 20

def _slugify(text):
    """"ngập Nguyễn Trãi" -> "ngap_nguyen_trai" -- a readable, deterministic
    CSV label derived straight from the query text, rather than 100
    hand-typed labels (doesn't scale to this topic's keyword count).
    "đ"/"Đ" are replaced explicitly before NFKD-folding -- confirmed live
    they don't decompose to "d" + a combining mark under NFKD (unlike
    "á"/"ế"/etc.), so without this they silently vanish instead of folding
    (e.g. "đường" -> "uong", not "duong")."""
    text = text.replace("đ", "d").replace("Đ", "D")
    text = unicodedata.normalize("NFKD", text)
    text = text.encode("ascii", "ignore").decode("ascii")
    text = re.sub(r"[^a-zA-Z0-9]+", "_", text).strip("_").lower()
    return text


def _build_sources(keywords):
    return [{"kind": "keyword_search", "label": f"kw_{_slugify(q)}", "source_class": "keyword_search", "query": q}
            for q in keywords]


def pilot_queries(pilot):
    """The pilot's own queries; older pilots repeat them with the year added."""
    base = PILOT_QUERIES[pilot]
    if pilot not in YEAR_ROUND_PILOTS:
        return base
    year = window(pilot)[0].year
    # No year copy for hashtags or for queries that already name a year.
    return base + tuple(f"{q} {year}" for q in base if not (q.startswith("#") or re.search(r"20\d\d", q)))


STALE_ROUNDS = 5  # stop scrolling a query after this many rounds with no new video
BATCH_PREFIX = "discovery"

CSV_FIELDS = [
    "video_id", "url", "discovery_query", "source_label", "caption",
    "hashtags", "create_time", "comment_count", "gate_verdict", "gate_rule", "keep",
]


# --------------------------------------------------------------------------
# Pure functions -- endpoint-aware extraction, offline-testable
# (identical logic to discover_tiktok.py; duplicated per this branch's
# deliberate no-shared-code-between-topics convention)
# --------------------------------------------------------------------------


def _safe_int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _candidate_from_item(item, hashtags_from):
    """One /api/search/item/full/ or /api/challenge/item_list/ item -> a
    normalized candidate dict, or None if required fields are missing."""
    try:
        video_id = str(item["id"])
    except (KeyError, TypeError):
        return None
    author = item.get("author") or {}
    unique_id = author.get("uniqueId", "")
    if not unique_id:
        return None
    caption = item.get("desc", "") or ""

    if hashtags_from == "text_extra":
        hashtags = [f"#{h['hashtagName']}" for h in (item.get("textExtra") or []) if h.get("hashtagName")]
        if not hashtags:
            hashtags = extract_hashtags(caption)
    else:
        hashtags = extract_hashtags(caption)

    stats = item.get("stats") or {}
    return {
        "video_id": video_id,
        "url": canonical_video_url(f"{ROOT}/@{unique_id}/video/{video_id}"),
        "caption": caption,
        "hashtags": hashtags,
        "create_time": _safe_int(item.get("createTime")),
        "video_stats": {
            "play_count": _safe_int(stats.get("playCount")),
            "digg_count": _safe_int(stats.get("diggCount")),
            "comment_count": _safe_int(stats.get("commentCount")),
            "share_count": _safe_int(stats.get("shareCount")),
        },
    }


def parse_search_item_page(payload):
    """/api/search/item/full/ -> (candidates, has_more, cursor)."""
    if not isinstance(payload, dict):
        return [], False, None
    has_more = bool(payload.get("has_more"))
    cursor = payload.get("cursor")
    candidates = [
        c for item in (payload.get("item_list") or [])
        if (c := _candidate_from_item(item, hashtags_from="caption")) is not None
    ]
    return candidates, has_more, cursor


def parse_hashtag_item_page(payload):
    """/api/challenge/item_list/ -> (candidates, has_more, cursor). Unused
    while SOURCES is keyword-search-only, kept for when a flood hashtag
    list gets added later."""
    if not isinstance(payload, dict):
        return [], False, None
    has_more = bool(payload.get("hasMore"))
    cursor = payload.get("cursor")
    candidates = [
        c for item in (payload.get("itemList") or [])
        if (c := _candidate_from_item(item, hashtags_from="text_extra")) is not None
    ]
    return candidates, has_more, cursor


def dedup_candidates(existing, new_candidates):
    """Merge new_candidates into existing (keyed by video_id), return (merged, added_count)."""
    merged = dict(existing)
    added = 0
    for candidate in new_candidates:
        if candidate["video_id"] not in merged:
            merged[candidate["video_id"]] = candidate
            added += 1
    return merged, added


def in_date_window(create_time, since_epoch, until_epoch):
    if since_epoch is not None and create_time < since_epoch:
        return False
    if until_epoch is not None and create_time > until_epoch:
        return False
    return True


def keep_prefill(verdict):
    """CSV `keep` column prefill: accept -> "1", reject -> "0", uncertain -> "" (human decides)."""
    return {"accept": "1", "uncertain": ""}.get(verdict, "0")


# --------------------------------------------------------------------------
# Browser plumbing -- network interception for the two discovery surfaces
# --------------------------------------------------------------------------


class DiscoveryCollector:
    """Attached to page.on("response") before navigation, same rule as
    crawl_tiktok.py's CommentCollector -- the first page of results, loaded
    during navigation, must not be missed."""

    def __init__(self):
        self._search_pages = []
        self._hashtag_pages = []

    def reset(self):
        self._search_pages = []
        self._hashtag_pages = []

    def attach(self, page):
        page.on("response", self._on_response)

    def _on_response(self, response):
        url = response.url
        if SEARCH_ITEM_MARKER in url:
            try:
                self._search_pages.append(response.json())
            except Exception:
                pass
        elif HASHTAG_ITEM_MARKER in url:
            try:
                self._hashtag_pages.append(response.json())
            except Exception:
                pass

    def drain_search(self):
        pages, self._search_pages = self._search_pages, []
        return pages

    def drain_hashtag(self):
        pages, self._hashtag_pages = self._hashtag_pages, []
        return pages


def discover_source(page, collector, source, since_epoch, until_epoch, max_candidates,
                    rounds=DISCOVERY_ROUNDS, interactive=False, stale_rounds=0, info=None):
    """Navigate to one source's surface, paginate by scrolling, return a
    list of in-window candidate dicts capped at max_candidates.

    ``interactive``: when True (headful runs), a CAPTCHA pauses for a human
    to solve it, then the source's page is reloaded and discovery continues
    with the candidates collected so far, instead of aborting the whole run.
    """
    kind = source["kind"]
    query = source["query"]
    if kind == "keyword_search":
        url = f"{ROOT}/search/video?q={urllib.parse.quote(query)}"
        parse_page, drain = parse_search_item_page, collector.drain_search
    elif kind == "hashtag":
        url = f"{ROOT}/tag/{urllib.parse.quote(query)}"
        parse_page, drain = parse_hashtag_item_page, collector.drain_hashtag
    else:
        raise ValueError(f"Unsupported source kind: {kind!r}")

    def _load():
        collector.reset()
        page.goto(url, wait_until="domcontentloaded", timeout=90000)
        page.wait_for_timeout(4000)

    _load()
    if check_block_or_wait(page, interactive):
        _load()

    candidates = {}
    seen_ids, stale = set(), 0
    stopped = "round limit"
    for _round_index in range(rounds):
        page.mouse.wheel(0, 1200)
        page.wait_for_timeout(3000)
        if check_block_or_wait(page, interactive):
            _load()
            continue
        new_ids = set()
        for payload in drain():
            items, _has_more, _cursor = parse_page(payload)
            new_ids |= {c["video_id"] for c in items} - seen_ids
            in_window = [c for c in items if in_date_window(c["create_time"], since_epoch, until_epoch)]
            candidates, _added = dedup_candidates(candidates, in_window)
        seen_ids |= new_ids
        if len(candidates) >= max_candidates:
            stopped = "max per keyword"
            break
        stale = 0 if new_ids else stale + 1
        if stale_rounds and stale >= stale_rounds:
            stopped = "no new videos"
            break

    if info is not None:
        # found counts every video TikTok returned, before the date filter.
        info.update(found=len(seen_ids), in_window=len(candidates), stopped=stopped)
    return list(candidates.values())[:max_candidates]


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------


def _positive_int(value):
    ivalue = int(value)
    if ivalue < 0:
        raise argparse.ArgumentTypeError("must be >= 0")
    return ivalue


def build_arg_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pilot", type=int, choices=PILOTS, help="default: all four")
    parser.add_argument("--keyword", action="append", default=[], help="Repeatable; replaces the pilot queries.")
    parser.add_argument("--max-per-keyword", type=_positive_int, default=100)
    parser.add_argument("--rounds", type=_positive_int, default=DISCOVERY_ROUNDS)
    parser.add_argument("--stale-rounds", type=_positive_int, default=STALE_ROUNDS)
    parser.add_argument("--headless", action="store_true", help="default: visible browser window")
    parser.add_argument("--resume", metavar="CSV",
                        help="continue a stopped run (needs --pilot; use the same --keyword options)")
    parser.add_argument("--user-data-dir")
    return parser


def discover(page, collector, pilot, sources, args):
    start, end = window(pilot)
    since, until = int(start.timestamp()), int(end.timestamp()) - 1
    out_path = args.resume or os.path.join(data_dir("tiktok", pilot), f"{batch_id(BATCH_PREFIX, now_hcm())}.csv")
    progress_path = os.path.splitext(out_path)[0] + ".progress"
    stats = {"reject": 0, "uncertain": 0}
    seen_videos, done = set(), set()
    if args.resume:
        with open(out_path, encoding="utf-8-sig", newline="") as existing:
            for row in csv.DictReader(existing):
                seen_videos.add(row["video_id"])
                stats[row["gate_verdict"]] += 1
        if os.path.exists(progress_path):
            with open(progress_path, encoding="utf-8") as handle:
                done = {line.strip() for line in handle if line.strip()}
        print(f"[RESUME] {out_path}: {len(seen_videos)} videos written, {len(done)} searches done.")

    mode = "a" if args.resume else "w"
    print(f"If this run stops, continue with: --pilot {pilot} --resume {out_path}")
    with open(out_path, mode, newline="", encoding="utf-8-sig") as f, \
         open(progress_path, mode, encoding="utf-8") as progress:
        writer = csv.DictWriter(f, fieldnames=CSV_FIELDS)
        if not args.resume:
            writer.writeheader()
        searched = 0
        table = []
        for source in sources:
            if source["label"] in done:
                continue
            if searched:
                time.sleep(DELAY_BETWEEN_SOURCES)
            searched += 1
            info = {}
            counts = {"duplicate": 0, "reject": 0, "uncertain": 0}
            print(f"\n=== pilot {pilot} | {source['query']!r} ===")
            try:
                candidates = discover_source(page, collector, source, since, until, args.max_per_keyword,
                                             rounds=args.rounds, interactive=not args.headless,
                                             stale_rounds=args.stale_rounds, info=info)
            except (BlockedError, SessionExpiredError):
                raise
            except Exception as exc:
                print(f"[SOURCE ERROR] {source['label']}: {exc!r}")
                continue
            for candidate in candidates:
                if not in_pilot(candidate["create_time"], pilot):
                    continue
                if candidate["video_id"] in seen_videos:
                    counts["duplicate"] += 1
                    continue
                seen_videos.add(candidate["video_id"])
                verdict, rule = gate(caption=candidate["caption"], hashtags=candidate["hashtags"])
                stats[verdict] += 1
                counts[verdict] += 1
                writer.writerow({
                    "video_id": candidate["video_id"],
                    "url": candidate["url"],
                    "discovery_query": source["query"],
                    "source_label": source["label"],
                    "caption": candidate["caption"],
                    "hashtags": " ".join(candidate["hashtags"]),
                    "create_time": vn_time(candidate["create_time"]),
                    "comment_count": candidate["video_stats"]["comment_count"],
                    "gate_verdict": verdict,
                    "gate_rule": rule,
                    "keep": keep_prefill(verdict),
                })
            f.flush()
            progress.write(source["label"] + "\n")
            progress.flush()
            row = dict(query=source["query"], found=info.get("found", 0),
                       outside=info.get("found", 0) - info.get("in_window", 0), **counts)
            table.append(row)
            print(f"  found {row['found']} | outside week {row['outside']} | duplicate {row['duplicate']} | "
                  f"rejected {row['reject']} | uncertain {row['uncertain']} | stopped: {info.get('stopped', '?')}")

    columns = ("found", "outside", "duplicate", "reject", "uncertain")
    print(f"\n=== Pilot {pilot}: per query (this run) ===")
    print("".join(f"{c:>10}" for c in columns) + "  query")
    for row in table:
        print("".join(f"{row[c]:>10}" for c in columns) + f"  {row['query']}")
    print("".join(f"{sum(r[c] for r in table):>10}" for c in columns) + "  TOTAL")
    print(f"\nPilot {pilot}: to review {stats['uncertain']}, rejected {stats['reject']}")
    print(f"Output: {out_path}")
    print(f"Next: python -m crawlers.tiktok.extract_uncertain_tiktok --pilot {pilot} --discovery {out_path}")


def main(argv=None):
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    if args.resume and not (args.pilot and os.path.isfile(args.resume)):
        parser.error("--resume needs --pilot and an existing discovery CSV")
    with launch_context(headless=args.headless, user_data_dir=args.user_data_dir) as (page, _unused):
        collector = DiscoveryCollector()
        collector.attach(page)
        for pilot in [args.pilot] if args.pilot else PILOTS:
            try:
                discover(page, collector, pilot, _build_sources(args.keyword or pilot_queries(pilot)), args)
            except (BlockedError, SessionExpiredError) as exc:
                raise SystemExit(f"[STOP] {type(exc).__name__}: {exc}\n"
                                 f"Resume pilot {pilot} with the --resume command printed above.")


if __name__ == "__main__":
    main()
