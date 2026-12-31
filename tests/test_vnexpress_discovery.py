"""VnExpress discovery: date listing, article text, CSV rows and resume. No network."""

import csv
import tempfile
import unittest
from unittest import mock

from crawlers.common.pilot import window
from crawlers.news import discover_news
from crawlers.news.adapters import vnexpress
from crawlers.news.news_common import OUTLETS


def link(number):
    return f"https://vnexpress.net/bai-{number}.html"


def listing(*numbers):
    return "".join(f'<a href="{link(n)}">x</a><a href={link(n)}>x</a>' for n in numbers)


def article(title, date="2026-07-02T08:00:00+07:00", lead="", body="", widget=True):
    component = ('<div data-component-input=\'{"article_id":1,"article_type":1,'
                 '"site_id":1,"category_id":1}\'></div>') if widget else ""
    return (f'<title>{title} - VnExpress</title>"datePublished": "{date}"'
            f'<p class="description">{lead}</p>'
            f'<article class="fck_detail" id="lightgallery">{body}</article>{component}')


class ListingTests(unittest.TestCase):
    def test_pages_until_nothing_new_and_drops_duplicates(self):
        pages = {("a", 1): listing(1000001, 1000002), ("a", 2): listing(1000002, 1000003),
                 ("a", 3): listing(1000003), ("b", 1): listing(1000001, 1000004)}
        asked = []

        def fake_fetch(url):
            key = ("a" if "/cateid/1/" in url else "b", int(url.rsplit("/", 1)[1]))
            asked.append(key)
            return pages.get(key, "")

        with mock.patch.object(vnexpress, "fetch_text", fake_fetch), \
             mock.patch.object(vnexpress, "SECTIONS", {"a": 1, "b": 2}), \
             mock.patch.object(vnexpress.time, "sleep"):
            found = vnexpress.list_candidates(*window(3))
        self.assertEqual(found, {link(1000001): "a", link(1000002): "a",
                                 link(1000003): "a", link(1000004): "b"})
        self.assertEqual(asked, [("a", 1), ("a", 2), ("a", 3), ("b", 1), ("b", 2)])

    def test_lead_and_photo_article_body_are_read(self):
        _, body, _, ids = vnexpress.extract_meta(article("T", lead="Đoạn mở đầu", body="<p>Nội dung</p>"))
        self.assertEqual(body, "Đoạn mở đầu Nội dung")
        self.assertIsNotNone(ids)


class DiscoverTests(unittest.TestCase):
    PAGES = {
        link(1000001): article("Hà Nội bắt đầu hạn chế phương tiện", lead="Cấm xe máy xăng ở Hoàn Kiếm"),
        link(1000002): article("Giá vàng hôm nay"),
        link(1000003): article("Hà Nội cấm xe máy xăng", date="2026-06-01T08:00:00+07:00"),
        link(1000004): article("Nghe podcasts | Hà Nội cấm xe máy xăng"),
        link(1000005): article("Hà Nội cấm xe máy xăng", widget=False),
    }

    def run_discover(self, folder, failing=(), resume=None):
        fetched = []

        def fake_fetch(url):
            fetched.append(url)
            if url in failing:
                raise OSError("down")
            return self.PAGES[url]

        listed = dict.fromkeys(list(self.PAGES)[:4], "thoi-su")
        with mock.patch.object(vnexpress, "list_candidates", return_value=listed), \
             mock.patch.object(vnexpress, "discover_urls", return_value=[link(1000001), link(1000005)]), \
             mock.patch.object(vnexpress, "fetch_comments", return_value=[{"reply_count": 2}]), \
             mock.patch.object(discover_news, "fetch_text", fake_fetch), \
             mock.patch.object(discover_news, "data_dir", return_value=folder), \
             mock.patch.object(discover_news.time, "sleep"), \
             mock.patch("builtins.print"):
            discover_news.discover(3, ("xe máy",), {"vnexpress": OUTLETS["vnexpress"]}, 10, resume=resume)
        return fetched

    def rows(self, path):
        with open(path, encoding="utf-8-sig", newline="") as handle:
            return list(csv.DictReader(handle))

    def test_verdicts_then_resume_retries_only_errors(self):
        with tempfile.TemporaryDirectory() as folder:
            self.run_discover(folder, failing=(link(1000002),))
            path = next(__import__("pathlib").Path(folder).glob("*.csv"))
            rows = {r["article_url"]: r for r in self.rows(path)}
            self.assertEqual([rows[u]["gate_rule"] for u in self.PAGES],
                             ["lez_v3:match", "fetch_failed", "outside_week",
                              "podcast_digest", "no_comment_widget"])
            first = rows[link(1000001)]
            self.assertEqual((first["found_via"], first["discovery_query"], first["comments_total"], first["keep"]),
                             ("list:thoi-su", "xe máy", "3", ""))
            self.assertEqual(rows[link(1000005)]["found_via"], "search")

            fetched = self.run_discover(folder, resume=str(path))
            self.assertEqual(fetched, [link(1000002)])
            again = self.rows(path)
            self.assertEqual(len(again), 5)
            self.assertEqual(len({r["article_url"] for r in again}), 5)
            self.assertNotIn("error", {r["gate_verdict"] for r in again})


if __name__ == "__main__":
    unittest.main()
