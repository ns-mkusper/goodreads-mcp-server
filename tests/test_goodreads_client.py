from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from goodreads_client import (
    GoodreadsAuthError,
    load_session_cookies,
    GoodreadsRssClient,
    _extract_hidden_inputs,
    _extract_profile_id_from_text,
    _extract_signin_form_action,
    parse_html_shelf_page,
    _requires_browser_verification,
    _requires_password_reset,
    extract_user_id,
    parse_goodreads_csv,
    parse_rss_feed,
)


SAMPLE_RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <item>
      <guid>https://www.goodreads.com/review/show/7008187346?utm_medium=api&amp;utm_source=rss</guid>
      <pubDate>Sun, 01 Mar 2026 09:42:18 -0800</pubDate>
      <title>Clown Town (Slough House, #9)</title>
      <link>https://www.goodreads.com/review/show/7008187346?utm_medium=api&amp;utm_source=rss</link>
      <book_id>219517623</book_id>
      <book_large_image_url>https://example.test/clown-town.jpg</book_large_image_url>
      <book_description><![CDATA[<b>The ninth book in the series.</b>]]></book_description>
      <book id="219517623">
        <num_pages>336</num_pages>
      </book>
      <author_name>Mick Herron</author_name>
      <isbn>1399800469</isbn>
      <user_rating>4</user_rating>
      <user_read_at>Sun, 1 Mar 2026 00:00:00 +0000</user_read_at>
      <user_date_added>Sun, 01 Mar 2026 09:42:18 -0800</user_date_added>
      <user_date_created>Fri, 15 Nov 2024 17:27:25 -0800</user_date_created>
      <user_shelves>fiction, favorites</user_shelves>
      <user_review></user_review>
      <average_rating>4.29</average_rating>
      <book_published>2025</book_published>
    </item>
  </channel>
</rss>
"""


SAMPLE_CSV = """Book Id,Title,Author,My Rating,Average Rating,ISBN,ISBN13,Number of Pages,Year Published,Original Publication Year,Date Read,Date Added,Bookshelves,Exclusive Shelf,My Review
219517623,"Clown Town (Slough House, #9)",Mick Herron,4,4.29,1399800469,9781399800465,336,2025,2025,2026/03/01,2026/03/01,"fiction, favorites",read,"Tight, funny, and mean."
"""

SAMPLE_SIGNIN_PAGE = """
<html>
  <body>
    <form method="post">
      <input type="hidden" name="appActionToken" value="abc123" />
      <input type="hidden" name="openid.return_to" value="https://www.goodreads.com/ap-handler/signin" />
      <input type="email" name="email" value="" />
      <input type="password" name="password" value="" />
    </form>
  </body>
</html>
"""

SAMPLE_PASSWORD_RESET_PAGE = """
<html>
  <body>
    <h1>Password reset required</h1>
    <p>We'll send a One Time Password (OTP) to authenticate the password change.</p>
  </body>
</html>
"""

SAMPLE_BROWSER_VERIFICATION_PAGE = """
<html>
  <head><title>Authentication required</title></head>
  <body>
    <h1>Solve this puzzle to protect your account</h1>
    <p>Choose all the belts</p>
  </body>
</html>
"""


class GoodreadsClientTests(unittest.TestCase):
    def test_extract_user_id_from_profile_url(self) -> None:
        self.assertEqual(
            extract_user_id("https://www.goodreads.com/user/show/152185079-sadman"),
            "152185079",
        )

    def test_parse_rss_feed(self) -> None:
        records = parse_rss_feed(SAMPLE_RSS, "read")
        self.assertEqual(len(records), 1)
        record = records[0]
        self.assertEqual(record.book_id, "219517623")
        self.assertEqual(record.review_id, "7008187346")
        self.assertEqual(record.author_name, "Mick Herron")
        self.assertEqual(record.primary_shelf, "read")
        self.assertIn("fiction", record.shelves)
        self.assertEqual(record.user_rating, 4)
        self.assertEqual(record.num_pages, 336)
        self.assertEqual(record.published_year, 2025)
        self.assertEqual(record.description, "The ninth book in the series.")

    def test_parse_goodreads_csv(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            csv_path = Path(tmpdir) / "goodreads_export.csv"
            csv_path.write_text(SAMPLE_CSV, encoding="utf-8")
            records = parse_goodreads_csv(csv_path)
        self.assertEqual(len(records), 1)
        record = records[0]
        self.assertEqual(record.book_id, "219517623")
        self.assertEqual(record.primary_shelf, "read")
        self.assertIn("favorites", record.shelves)
        self.assertEqual(record.user_review, "Tight, funny, and mean.")

    def test_extract_hidden_inputs(self) -> None:
        fields = _extract_hidden_inputs(SAMPLE_SIGNIN_PAGE)
        self.assertEqual(fields["appActionToken"], "abc123")
        self.assertIn("openid.return_to", fields)

    def test_password_reset_detection(self) -> None:
        self.assertTrue(
            _requires_password_reset(
                "https://www.goodreads.com/ap/forgotpassword/reverification",
                SAMPLE_PASSWORD_RESET_PAGE,
            )
        )

    def test_browser_verification_detection(self) -> None:
        self.assertTrue(
            _requires_browser_verification(
                "https://www.goodreads.com/ap/cvf/request?arb=example",
                SAMPLE_BROWSER_VERIFICATION_PAGE,
            )
        )

    def test_extract_profile_id_from_html_text(self) -> None:
        html = '<a href="/review/list/152185079?shelf=read">My Books</a>'
        self.assertEqual(_extract_profile_id_from_text(html), "152185079")

    def test_public_profile_fetch_skips_authentication(self) -> None:
        client = GoodreadsRssClient(
            profile_url="https://www.goodreads.com/user/show/33494702-tadek",
            user="reader@example.com",
            password="secret",
        )
        with patch.object(client, "_ensure_authenticated", side_effect=AssertionError("auth not expected")):
            with patch.object(client, "_request", return_value=("https://www.goodreads.com/review/list_rss/33494702?page=1", SAMPLE_RSS)):
                records, pages = client.fetch_shelf_records("read", max_pages=1, per_page=100)
        self.assertEqual(pages, 1)
        self.assertEqual(len(records), 1)

    def test_private_profile_falls_back_to_authentication(self) -> None:
        client = GoodreadsRssClient(
            user_id="33494702",
            user="reader@example.com",
            password="secret",
        )
        responses = [
            ("https://www.goodreads.com/user/sign_in", "<html><title>Sign in</title><input name=\"email\" /><input name=\"password\" /></html>"),
            ("https://www.goodreads.com/review/list_rss/33494702?page=1", SAMPLE_RSS),
        ]

        def fake_request(*_args, **_kwargs):
            return responses.pop(0)

        with patch.object(client, "_ensure_authenticated") as ensure_authenticated:
            with patch.object(client, "_request", side_effect=fake_request):
                records, pages = client.fetch_shelf_records("read", max_pages=1, per_page=100)
        ensure_authenticated.assert_called_once()
        self.assertEqual(pages, 1)
        self.assertEqual(len(records), 1)

    def test_private_profile_without_working_auth_raises(self) -> None:
        client = GoodreadsRssClient(
            user_id="33494702",
            user="reader@example.com",
            password="secret",
        )
        with patch.object(
            client,
            "_request",
            return_value=("https://www.goodreads.com/user/sign_in", "<html><title>Sign in</title><input name=\"email\" /><input name=\"password\" /></html>"),
        ):
            with patch.object(client, "_ensure_authenticated"):
                with self.assertRaises(GoodreadsAuthError):
                    client.fetch_shelf_records("read", max_pages=1, per_page=100)


if __name__ == "__main__":
    unittest.main()


SAMPLE_HTML_PAGE = """
<table id="booksBody">
<tr id="review_9032793827" class="bookalike review">
  <td class="field cover"><label>cover</label><div class="value"><div class="js-tooltipTrigger tooltipTrigger" data-resource-type="Book" data-resource-id="32919876">
    <a href="/book/show/32919876"><img alt="The Nakano Thrift Shop" id="cover_review_9032793827" src="https://i.gr-assets.com/images/S/compressed.photo.goodreads.com/books/1500000000l/32919876._SY75_.jpg" /></a>
  </div></div></td>
  <td class="field title"><label>title</label><div class="value">    <a title="The Nakano Thrift Shop" href="/book/show/32919876">
      The Nakano Thrift Shop
</a></div></td>
  <td class="field author"><label>author</label><div class="value">      <a href="/author/show/20079.Hiromi_Kawakami">Kawakami, Hiromi</a>
        <span title="Goodreads Author!">*</span>
</div></td>
  <td class="field isbn13" style="display: none"><label>isbn13</label><div class="value">    9780143132165
</div></td>
  <td class="field num_pages" style="display: none"><label>num pages</label><div class="value"><nobr>
        224
        <span class="greyText">pp</span>
      </nobr></div></td>
  <td class="field avg_rating"><label>avg rating</label><div class="value">    3.36
</div></td>
  <td class="field date_pub" style="display: none"><label>date pub</label><div class="value">      Jan 01, 2005
</div></td>
<td class="field rating"><label>my rating</label><div class="value">
  <div class="stars" data-resource-id="32919876" data-user-id="33494702" data-rating="4.25"><a class="star on" title="did not like it" href="#">1 of 5 stars</a></div>
</div></td>
<td class="field shelves"><label>shelves</label><div class="value">
  <span id="shelfList33494702_32919876"><a class="shelfLink" title="View all books in Tadek&#39;s read shelf." href="https://www.goodreads.com/review/list/33494702?shelf=read">read</a>, <a class="shelfLink" href="https://www.goodreads.com/review/list/33494702?shelf=japan">japan</a></span><br /><a class="shelfChooserLink smallText" href="#">[edit]</a>
</div></td>
<td class="field review" style="display: none"><label>review</label><div class="value">
<span id="freeTextContainerreview9032793827">**spoiler alert** Works surprisingly well&hellip;</span>
  <span id="freeTextreview9032793827" style="display:none">**spoiler alert** Works surprisingly well for a low-key book.<br />Second line.</span>
  <a data-text-id="review9032793827" href="#">...more</a>
  <a class="smallText actionLinkLite editLink" href="/review/edit/32919876">[edit]</a>
</div></td>
<td class="field date_read"><label>date read</label><div class="value">
  <div class="date_row"><div class="editable_date">
    <span class="date_read_value">Nov 10, 2026</span>
    <a class="floatingBoxLink smallText" href="#">[edit]</a>
  </div></div>
</div></td>
<td class="field date_added"><label>date added</label><div class="value">
    <span title="October 17, 2026">
    Oct 17, 2026
  </span>
</div></td>
</tr>
<tr id="review_9145935660" class="bookalike review">
  <td class="field title"><label>title</label><div class="value"><a title="The Beach" href="/book/show/607639">The Beach</a></div></td>
  <td class="field author"><label>author</label><div class="value"><a href="/author/show/1.Alex_Garland">Garland, Alex</a></div></td>
  <td class="field rating"><label>my rating</label><div class="value"><div class="stars" data-rating="0.0"></div></div></td>
  <td class="field review" style="display: none"><label>review</label><div class="value"><a href="/review/edit/607639?report_event=true">Write a review</a></div></td>
  <td class="field date_read"><label>date read</label><div class="value"><span class="greyText">not set</span></div></td>
</tr>
</table>
"""

SAMPLE_SIGNIN_WITH_ACTION = """
<html><body>
<form name="signIn" method="post" action="https://www.goodreads.com/ap/signin/137-0000000-0000000">
  <input type="hidden" name="appActionToken" value="tok123" />
  <input type="email" name="email" value="" />
  <input type="password" name="password" value="" />
</form>
</body></html>
"""


class HtmlFallbackTests(unittest.TestCase):
    def test_extract_signin_form_action(self) -> None:
        action = _extract_signin_form_action(SAMPLE_SIGNIN_WITH_ACTION)
        self.assertEqual(action, "https://www.goodreads.com/ap/signin/137-0000000-0000000")

    def test_parse_html_shelf_page(self) -> None:
        records = parse_html_shelf_page(SAMPLE_HTML_PAGE, "read")
        self.assertEqual(len(records), 2)
        rec = records[0]
        self.assertEqual(rec.book_id, "32919876")
        self.assertEqual(rec.review_id, "9032793827")
        self.assertEqual(rec.title, "The Nakano Thrift Shop")
        self.assertEqual(rec.author_name, "Hiromi Kawakami")
        self.assertEqual(rec.source_kind, "html")
        self.assertEqual(rec.user_rating, 4.25)
        self.assertEqual(rec.num_pages, 224)
        self.assertEqual(rec.isbn, "9780143132165")
        self.assertAlmostEqual(rec.average_rating, 3.36)
        self.assertEqual(rec.published_year, 2005)
        self.assertEqual(rec.shelves, ["read", "japan"])
        self.assertEqual(rec.user_review, "Works surprisingly well for a low-key book. Second line.")
        self.assertEqual(rec.user_read_at, "2026-11-10T00:00:00+00:00")
        self.assertEqual(rec.user_date_added, "2026-10-17T00:00:00+00:00")
        self.assertEqual(
            rec.image_url,
            "https://i.gr-assets.com/images/S/compressed.photo.goodreads.com/books/1500000000l/32919876.jpg",
        )
        unrated = records[1]
        self.assertEqual(unrated.author_name, "Alex Garland")
        self.assertIsNone(unrated.user_rating)
        self.assertIsNone(unrated.user_review)
        self.assertIsNone(unrated.user_read_at)

    def test_rss_404_after_auth_falls_back_to_html(self) -> None:
        client = GoodreadsRssClient(
            user_id="33494702",
            user="reader@example.com",
            password="secret",
        )

        def fake_request(url, data=None, headers=None, user_agent=None, timeout_seconds=None):
            if "list_rss" in url:
                raise RuntimeError("Goodreads request failed: HTTP 404 Page not found")
            if "review/list/" in url:
                return (url, SAMPLE_HTML_PAGE)
            raise AssertionError(f"unexpected url {url}")

        with patch.object(client, "_ensure_authenticated") as ensure_authenticated:
            with patch.object(client, "_request", side_effect=fake_request):
                records, pages = client.fetch_shelf_records("read", max_pages=1, per_page=100)
        self.assertGreaterEqual(ensure_authenticated.call_count, 1)
        self.assertEqual(pages, 1)
        self.assertEqual(len(records), 2)
        self.assertEqual(records[0].source_kind, "html")

    def test_rss_404_without_credentials_falls_back_to_html_error(self) -> None:
        client = GoodreadsRssClient(user_id="33494702")

        def fake_request(url, data=None, headers=None, user_agent=None, timeout_seconds=None):
            raise RuntimeError("Goodreads request failed: HTTP 404 Page not found")

        with patch.object(client, "_request", side_effect=fake_request):
            with self.assertRaises(GoodreadsAuthError):
                client.fetch_shelf_records("read", max_pages=1, per_page=100)


class CookieSessionTests(unittest.TestCase):
    def test_load_cookie_header(self) -> None:
        jar = load_session_cookies("Cookie: at-main=Atza|abc==; sess-at-main=\"xyz=\"; ubid-main=1")
        values = {cookie.name: cookie.value for cookie in jar}
        self.assertEqual(values["at-main"], "Atza|abc==")
        self.assertEqual(values["sess-at-main"], '"xyz="')
        self.assertEqual(len(values), 3)

    def test_load_netscape_cookie_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "cookies.txt"
            path.write_text(
                "# Netscape HTTP Cookie File\n"
                ".goodreads.com\tTRUE\t/\tTRUE\t1824655680\tat-main\tAtza|abc\n"
                "#HttpOnly_www.goodreads.com\tFALSE\t/\tTRUE\t0\t_session_id2\tdef\n"
                ".amazon.com\tTRUE\t/\tTRUE\t0\tother\tignored\n",
                encoding="utf-8",
            )
            jar = load_session_cookies(cookie_file=path)
        self.assertEqual(sorted(cookie.name for cookie in jar), ["_session_id2", "at-main"])

    def test_missing_cookie_file_fails_sync_not_startup(self) -> None:
        client = GoodreadsRssClient(user_id="33494702", cookie_file="/nonexistent/cookies.txt")
        self.assertTrue(client.configured())
        with self.assertRaisesRegex(Exception, "does not exist"):
            client.fetch_shelf_records("read", max_pages=1, per_page=100)

    def test_empty_cookie_is_not_a_session(self) -> None:
        self.assertIsNone(load_session_cookies("  "))
        self.assertFalse(GoodreadsRssClient(cookie="").using_cookie)

    def test_cookie_session_uses_html_and_skips_rss_and_password_auth(self) -> None:
        client = GoodreadsRssClient(cookie="at-main=abc", page_delay_seconds=0)
        urls = []

        def fake_request(url, data=None, headers=None, user_agent=None, timeout_seconds=None):
            urls.append(url)
            if url.endswith("/review/list"):
                return ("https://www.goodreads.com/review/list/33494702", "")
            if "/review/list/33494702?" in url:
                return (url, SAMPLE_HTML_PAGE)
            raise AssertionError(f"unexpected url {url}")

        with patch.object(client, "_request", side_effect=fake_request):
            records, pages = client.fetch_shelf_records("read", max_pages=3, per_page=100)
        self.assertEqual(client.user_id, "33494702")
        self.assertEqual(pages, 1)
        self.assertEqual(len(records), 2)
        self.assertFalse(any("list_rss" in url for url in urls))

    def test_expired_cookie_raises_clear_error(self) -> None:
        client = GoodreadsRssClient(user_id="33494702", cookie="at-main=abc")
        with patch.object(
            client,
            "_request",
            return_value=("https://www.goodreads.com/user/sign_in?returnurl=x", "<title>Sign in</title>"),
        ):
            with self.assertRaisesRegex(GoodreadsAuthError, "expired"):
                client.fetch_shelf_records("read", max_pages=1, per_page=100)

    def test_html_page_retries_once_on_timeout(self) -> None:
        client = GoodreadsRssClient(user_id="33494702", cookie="at-main=abc", page_delay_seconds=0)
        responses = [
            RuntimeError("Goodreads request failed: The read operation timed out"),
            ("https://www.goodreads.com/review/list/33494702?page=1", SAMPLE_HTML_PAGE),
        ]

        def fake_request(*_args, **_kwargs):
            item = responses.pop(0)
            if isinstance(item, Exception):
                raise item
            return item

        with patch.object(client, "_request", side_effect=fake_request):
            with patch("goodreads_client.time.sleep"):
                records, _ = client.fetch_shelf_records("read", max_pages=1, per_page=100)
        self.assertEqual(len(records), 2)
