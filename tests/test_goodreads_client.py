from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from goodreads_client import (
    GoodreadsAuthError,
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
  <tr id="review_9164362597" class="bookalike review">
    <td class="field title"><div class="value"><a title="Mouse" href="/book/show/52028874">Mouse</a></div></td>
    <td class="field author"><div class="value"><a href="/author/show/8816506.Sayaka_Murata">Murata, Sayaka</a></div></td>
    <td class="field isbn13"><div class="value">9784062769129</div></td>
    <td class="field num_pages"><div class="value"><nobr>189 <span class="greyText">pp</span></nobr></div></td>
    <td class="field avg_rating"><div class="value">3.95</div></td>
    <td class="field rating"><div class="value" data-rating="4">4</div></td>
    <td class="field date_read"><div class="value">Dec 01, 2026</div></td>
    <td class="field date_added"><div class="value">Nov 30, 2026</div></td>
    <td class="field shelves"><div class="value">fiction favorites</div></td>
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
        self.assertEqual(len(records), 1)
        rec = records[0]
        self.assertEqual(rec.book_id, "52028874")
        self.assertEqual(rec.review_id, "9164362597")
        self.assertEqual(rec.title, "Mouse")
        self.assertEqual(rec.author_name, "Murata, Sayaka")
        self.assertEqual(rec.source_kind, "html")
        self.assertEqual(rec.user_rating, 4)
        self.assertEqual(rec.num_pages, 189)
        self.assertAlmostEqual(rec.average_rating, 3.95)
        self.assertIn("fiction", rec.shelves)

    def test_rss_404_after_auth_falls_back_to_html(self) -> None:
        client = GoodreadsRssClient(
            user_id="33494702",
            user="reader@example.com",
            password="secret",
        )

        def fake_request(url, data=None, headers=None, user_agent=None):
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
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0].source_kind, "html")

    def test_rss_404_without_credentials_falls_back_to_html_error(self) -> None:
        client = GoodreadsRssClient(user_id="33494702")

        def fake_request(url, data=None, headers=None, user_agent=None):
            raise RuntimeError("Goodreads request failed: HTTP 404 Page not found")

        with patch.object(client, "_request", side_effect=fake_request):
            with self.assertRaises(GoodreadsAuthError):
                client.fetch_shelf_records("read", max_pages=1, per_page=100)
