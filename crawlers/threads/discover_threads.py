"""Threads discovery for LEZ Hanoi: search each pilot week with Threads' date filter,
filter with matches(), write a candidate CSV with a blank `keep` for matches.

    python -m crawlers.threads.discover_threads --pilot 3

Threads hides search results behind a login wall for logged-out browsers,
so this always runs against the persistent authenticated profile from
threads_session.py -- run that script's interactive_login() once first.

NOTE: Threads' search page is a client-rendered React app; the exact
in-page selectors used to read post cards below (POST_CARD_SELECTOR etc.)
are best-effort placeholders, not confirmed against live Threads markup.
Verify/adjust extract_candidates_from_page() against the real search page
before running this for real.
"""

import argparse
import csv
import os
import re
import sys
import time
import unicodedata
import urllib.parse
from datetime import datetime, timedelta

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))

from crawlers.common.records import batch_id, now_hcm  # noqa: E402
from crawlers.common.pilot import PILOTS, data_dir, gate, in_pilot, vn_time, window  # noqa: E402
# Temporary query list; switch back to common.pilot.queries to use pilots.py again.
from crawlers.lez_hanoi.pilots_tam import PILOT_QUERIES  # noqa: E402
from crawlers.threads.threads_session import (  # noqa: E402
    BlockedError,
    SessionExpiredError,
    check_block_or_wait,
    launch_context,
)
from crawlers.threads.text import clean_card_text  # noqa: E402

DISCOVERY_ROUNDS = 30
DELAY_BETWEEN_SOURCES = 20
STALE_ROUNDS = 5  # stop scrolling a query after this many rounds with no new posts
# Search URL host: the date filter was verified on threads.com; a threads.net redirect
# is not relied on to keep the after_date/before_date parameters.
SEARCH_ROOT = "https://www.threads.com"

_HASHTAG_PATTERN = re.compile(r"#(\w+)", re.UNICODE)


def extract_hashtags(text):
    return [f"#{tag}" for tag in _HASHTAG_PATTERN.findall(text or "")]


def _slugify(text):
    """A readable,
    deterministic CSV label derived from the query text."""
    text = text.replace("đ", "d").replace("Đ", "D")
    text = unicodedata.normalize("NFKD", text)
    text = text.encode("ascii", "ignore").decode("ascii")
    text = re.sub(r"[^a-zA-Z0-9]+", "_", text).strip("_").lower()
    return text


def _build_sources(keywords):
    seen_labels = {}
    sources = []
    for query in keywords:
        base_label = f"kw_{_slugify(query)}"
        seen_labels[base_label] = seen_labels.get(base_label, 0) + 1
        label = base_label if seen_labels[base_label] == 1 else f"{base_label}_{seen_labels[base_label]}"
        sources.append({"kind": "keyword_search", "label": label, "source_class": "keyword_search", "query": query})
    return sources


BATCH_PREFIX = "discovery"

CSV_FIELDS = [
    "post_id", "url", "discovery_query", "source_label", "search_window", "post_text",
    "hashtags", "posted_at", "reply_count", "gate_verdict", "gate_rule", "keep",
]


# --------------------------------------------------------------------------
# Date filter -- Threads' own search filter (?after_date=YYYY-MM-DD&before_date=YYYY-MM-DD)
# --------------------------------------------------------------------------


def window_url_params(window):
    """Threads URL params for an inclusive (first_day, last_day) window.

    Whether Threads treats after_date/before_date as inclusive is not documented, so
    both bounds are widened by one day; the overlap this can create between
    neighbouring windows is removed by post_id de-duplication.
    """
    first, last = window
    return {
        "after_date": (first - timedelta(days=1)).isoformat(),
        "before_date": (last + timedelta(days=1)).isoformat(),
    }


def window_label(window):
    return f"{window[0].isoformat()}..{window[1].isoformat()}" if window else ""


def search_url(query, window=None):
    params = {"q": query, "serp_type": "default"}
    if window:
        params.update(window_url_params(window))
    return f"{SEARCH_ROOT}/search?{urllib.parse.urlencode(params)}"


# --------------------------------------------------------------------------
# Pure functions -- offline-testable
# --------------------------------------------------------------------------


def _safe_int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def candidate_from_card(card):
    """One extracted search-result card dict -> a normalized candidate, or
    None if required fields are missing. ``card`` is whatever
    extract_candidates_from_page() hands back per result -- kept as a
    separate pure function so it's unit-testable without a browser."""
    post_id = card.get("post_id") or ""
    url = card.get("url") or ""
    if not post_id or not url:
        return None
    post_text = clean_card_text(card.get("post_text", "") or "", url)
    hashtags = card.get("hashtags") or extract_hashtags(post_text)
    return {
        "post_id": post_id,
        "url": url,
        "post_text": post_text,
        "hashtags": hashtags,
        "posted_at_epoch": _safe_int(card.get("posted_at_epoch")),
        "reply_count": _safe_int(card.get("reply_count")),
    }


def dedup_candidates(existing, new_candidates):
    merged = dict(existing)
    added = 0
    for candidate in new_candidates:
        if candidate["post_id"] not in merged:
            merged[candidate["post_id"]] = candidate
            added += 1
    return merged, added


def in_date_window(posted_at_epoch, since_epoch, until_epoch):
    if since_epoch is not None and posted_at_epoch < since_epoch:
        return False
    if until_epoch is not None and posted_at_epoch > until_epoch:
        return False
    return True


def keep_prefill(verdict):
    """accept -> "1", reject -> "0", uncertain -> "" (left blank for the human reviewer)."""
    return {"accept": "1", "uncertain": ""}.get(verdict, "0")


# --------------------------------------------------------------------------
# Browser plumbing -- DOM extraction (placeholder selectors, see module docstring)
# --------------------------------------------------------------------------

_EXTRACT_SEARCH_CARDS_JS = """
() => {
    // Placeholder: Threads search-result cards, not confirmed against live
    // markup. Adjust the selector/attribute reads once verified.
    const cards = [...document.querySelectorAll('div[data-pressable-container] a[href*="/post/"]')];
    const seen = new Set();
    const results = [];
    for (const link of cards) {
        const href = link.getAttribute('href') || '';
        const match = href.match(/\\/post\\/([A-Za-z0-9_-]+)/);
        if (!match || seen.has(match[1])) continue;
        seen.add(match[1]);
        const container = link.closest('div[data-pressable-container]') || link;
        const text = container.innerText || '';
        const timeEl = container.querySelector('time');
        results.push({
            post_id: match[1],
            url: href.startsWith('http') ? href : (location.origin + href),
            post_text: text.slice(0, 2000),
            posted_at_iso: timeEl ? timeEl.getAttribute('datetime') : null,
        });
    }
    return results;
}
"""


def _iso_to_epoch(iso_string):
    if not iso_string:
        return 0
    try:
        dt = datetime.fromisoformat(iso_string.replace("Z", "+00:00"))
        return int(dt.timestamp())
    except ValueError:
        return 0


def extract_candidates_from_page(page):
    """Read currently-rendered search-result cards off the page. Returns
    raw card dicts for candidate_from_card() to normalize."""
    raw_cards = page.evaluate(_EXTRACT_SEARCH_CARDS_JS)
    cards = []
    for raw in raw_cards:
        raw["posted_at_epoch"] = _iso_to_epoch(raw.get("posted_at_iso"))
        cards.append(raw)
    return cards


def discover_source(page, source, since_epoch, until_epoch, max_candidates, rounds=DISCOVERY_ROUNDS,
                    window=None, stale_rounds=STALE_ROUNDS, interactive=False, info=None):
    """Search one query (optionally inside a date window), scroll, return candidates.

    Scrolling stops at ``rounds``, at ``max_candidates``, or after ``stale_rounds``
    rounds in a row that add no new post (0 disables the stale stop).
    ``interactive`` (headful runs): a CAPTCHA pauses for a human to solve it, then the
    search page is reloaded and scrolling continues with the posts collected so far.
    """
    url = search_url(source["query"], window)

    def _load():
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
        raw_cards = extract_candidates_from_page(page)
        normalized = [c for card in raw_cards if (c := candidate_from_card(card)) is not None]
        new_ids = {c["post_id"] for c in normalized} - seen_ids
        seen_ids |= new_ids
        in_window = [c for c in normalized if in_date_window(c["posted_at_epoch"], since_epoch, until_epoch)]
        candidates, _added = dedup_candidates(candidates, in_window)
        if len(candidates) >= max_candidates:
            stopped = "max per keyword"
            break
        stale = 0 if new_ids else stale + 1
        if stale_rounds and stale >= stale_rounds:
            stopped = "no new posts"
            break

    if info is not None:
        # found counts every post Threads returned, before the date check.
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
    parser.add_argument("--user-data-dir")
    return parser


def discover(page, pilot, sources, args):
    start, end = window(pilot)
    days = (start.date(), (end - timedelta(days=1)).date())
    since, until = int(start.timestamp()), int(end.timestamp()) - 1
    out_path = os.path.join(data_dir("threads", pilot), f"{batch_id(BATCH_PREFIX, now_hcm())}.csv")
    stats = {"reject": 0, "uncertain": 0}
    seen_posts = set()

    with open(out_path, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_FIELDS)
        writer.writeheader()
        table = []
        for index, source in enumerate(sources):
            info = {}
            counts = {"duplicate": 0, "reject": 0, "uncertain": 0}
            if index:
                time.sleep(DELAY_BETWEEN_SOURCES)
            print(f"\n=== pilot {pilot} | {source['query']!r} ===")
            try:
                candidates = discover_source(page, source, since, until, args.max_per_keyword,
                                             rounds=args.rounds, window=days,
                                             stale_rounds=args.stale_rounds,
                                             interactive=not args.headless, info=info)
            except (BlockedError, SessionExpiredError):
                raise
            except Exception as exc:
                print(f"[SOURCE ERROR] {source['label']}: {exc!r}")
                continue
            for candidate in candidates:
                if not in_pilot(candidate["posted_at_epoch"], pilot):
                    continue
                if candidate["post_id"] in seen_posts:
                    counts["duplicate"] += 1
                    continue
                seen_posts.add(candidate["post_id"])
                verdict, rule = gate(body=candidate["post_text"], hashtags=candidate["hashtags"])
                stats[verdict] += 1
                counts[verdict] += 1
                writer.writerow({
                    "post_id": candidate["post_id"],
                    "url": candidate["url"],
                    "discovery_query": source["query"],
                    "source_label": source["label"],
                    "search_window": window_label(days),
                    "post_text": candidate["post_text"],
                    "hashtags": " ".join(candidate["hashtags"]),
                    "posted_at": vn_time(candidate["posted_at_epoch"]),
                    "reply_count": candidate["reply_count"],
                    "gate_verdict": verdict,
                    "gate_rule": rule,
                    "keep": keep_prefill(verdict),
                })
            f.flush()
            row = dict(query=source["query"], found=info.get("found", 0),
                       outside=info.get("found", 0) - info.get("in_window", 0), **counts)
            table.append(row)
            print(f"  found {row['found']} | outside week {row['outside']} | duplicate {row['duplicate']} | "
                  f"rejected {row['reject']} | uncertain {row['uncertain']} | stopped: {info.get('stopped', '?')}")

    columns = ("found", "outside", "duplicate", "reject", "uncertain")
    print(f"\n=== Pilot {pilot}: per query ===")
    print("".join(f"{c:>10}" for c in columns) + "  query")
    for row in table:
        print("".join(f"{row[c]:>10}" for c in columns) + f"  {row['query']}")
    print("".join(f"{sum(r[c] for r in table):>10}" for c in columns) + "  TOTAL")
    print(f"\nPilot {pilot}: to review {stats['uncertain']}, rejected {stats['reject']}")
    print(f"Output: {out_path}")
    print(f"Next: python -m crawlers.threads.extract_uncertain_threads --pilot {pilot} --discovery {out_path}")


def main(argv=None):
    args = build_arg_parser().parse_args(argv)
    with launch_context(headless=args.headless, user_data_dir=args.user_data_dir) as (page, _context):
        for pilot in [args.pilot] if args.pilot else PILOTS:
            try:
                discover(page, pilot, _build_sources(args.keyword or PILOT_QUERIES[pilot]), args)
            except (BlockedError, SessionExpiredError) as exc:
                raise SystemExit(f"[STOP] {type(exc).__name__}: {exc}")


if __name__ == "__main__":
    main()
