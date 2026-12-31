"""VietnamNet discovery: sitemap selection, URL forms and article text. No network."""

import unittest
from datetime import timedelta
from unittest import mock

from crawlers.common.pilot import window
from crawlers.news import discover_news
from crawlers.news.adapters import vietnamnet
from crawlers.news.news_common import OUTLETS


def url(slug):
    return f"https://vietnamnet.vn/{slug}.html"


def entry(slug, image_day):
    image = f"<image:image><image:loc>https://static.vn/a/{image_day}/x.jpg</image:loc></image:image>"
    return f"<url><loc>{url(slug)}</loc>{image}</url>"


def sitemap_name(month, year, part):
    return f"https://vietnamnet.vn/sitemap-article-{month:02d}-{year}-{part:02d}.xml"


def between(pilot):
    start, end = window(pilot)
    return start, end - timedelta(seconds=1)


class SitemapTests(unittest.TestCase):
    def run_list(self, files, since, until):
        index = "".join(f"<loc>{name}</loc>" for name in files)
        asked = []

        def fake_fetch(address):
            asked.append(address)
            return index if address.endswith("/sitemap.xml") else files[address]

        with mock.patch.object(vietnamnet, "fetch_text", fake_fetch), mock.patch("builtins.print") as out:
            found = vietnamnet.list_candidates(since, until)
        return found, asked, " ".join(str(c.args[0]) for c in out.call_args_list)

    def test_selects_by_image_date_then_by_url_word(self):
        part1 = (entry("a-100", "2026/07/01") + entry("b-101", "2026/06/30") + entry("c-200", "2026/07/08")
                 + entry("vung-phat-thai-thap-150", "2026/05/01")    # old photo, ID in range
                 + entry("vung-phat-thai-thap-999", "2026/05/01")    # ID outside the range
                 + entry("gia-vang-151", "2026/05/01"))              # no topic word
        part2 = (entry("ban-tin-pre120", "2026/07/02") + entry("a-100", "2026/07/01")
                 + entry("d-180", "2026/07/10") + entry("e-160", "2026/7/5"))
        files = {sitemap_name(7, 2026, 1): part1, sitemap_name(7, 2026, 2): part2,
                 sitemap_name(6, 2026, 1): entry("old-50", "2026/07/02")}
        found, asked, _ = self.run_list(files, *between(3))
        self.assertEqual(found[url("vung-phat-thai-thap-150")], "url-word")
        self.assertEqual({u for u, via in found.items() if via == "sitemap"},
                         {url(s) for s in ("a-100", "b-101", "c-200", "ban-tin-pre120", "e-160", "old-50")})
        self.assertEqual(len(found), 7)
        # June 30 is inside the one-day margin, so June is read too.
        self.assertIn(sitemap_name(6, 2026, 1), asked)

    def test_reads_only_the_months_of_the_window(self):
        files = {sitemap_name(12, 2024, 1): entry("a-1", "2024/12/12"),
                 sitemap_name(11, 2024, 1): entry("b-2", "2024/12/12")}
        found, asked, _ = self.run_list(files, *between(1))
        self.assertEqual(list(found), [url("a-1")])
        self.assertNotIn(sitemap_name(11, 2024, 1), asked)

    def test_warns_when_there_is_nothing(self):
        found, _, printed = self.run_list({}, *between(3))
        self.assertEqual(found, {})
        self.assertIn("no sitemap files", printed)


class ArticleTests(unittest.TestCase):
    def test_both_url_endings_are_articles(self):
        pattern = OUTLETS["vietnamnet"]["article_url_pattern"]
        self.assertTrue(pattern.match(url("ha-noi-thi-diem-pre2531128")))
        self.assertTrue(pattern.match(url("di-xe-buyt-mien-phi-2531590")))
        self.assertFalse(pattern.match(url("chuyen-muc")))

    def test_lead_is_part_of_the_text(self):
        html = ('<h2 class="content-detail-sapo sm-sapo">Cấm xe xăng</h2>'
                '<div id="maincontent" class="x"><p>Nội dung</p></div><div id="comment">')
        body = vietnamnet.extract_meta(html)[1]
        self.assertTrue(body.startswith("Cấm xe xăng Nội dung"), body)

    def test_no_keyword_search(self):
        with mock.patch.object(vietnamnet, "list_candidates", return_value={url("a-1"): "sitemap"}):
            found = discover_news.collect_candidates(
                "vietnamnet", OUTLETS["vietnamnet"], ("xe máy",), 10, *between(3))
        self.assertEqual(found, {url("a-1"): ("list:sitemap", "")})


if __name__ == "__main__":
    unittest.main()
