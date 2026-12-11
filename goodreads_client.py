from __future__ import annotations

import csv
import html
import http.cookiejar
import re
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Iterable


GOODREADS_BASE_URL = "https://www.goodreads.com"
GOODREADS_SIGNIN_URL = (
    "https://www.goodreads.com/ap/signin"
    "?openid.pape.max_auth_age=0"
    "&openid.return_to=https%3A%2F%2Fwww.goodreads.com%2Fap-handler%2Fsignin"
    "&language=en_US"
    "&pageId=goodreads-social-site"
    "&openid.assoc_handle=amzn_goodreads_web_na"
    "&marketPlaceId=A1PQBFHBHS6YH1"
    "&enable_global_account_creation=1"
    "&openid.identity=http%3A%2F%2Fspecs.openid.net%2Fauth%2F2.0%2Fidentifier_select"
    "&metricIdentifier=amzn1.application.693804e4ed084b57b0eb96495af1f467"
    "&openid.claimed_id=http%3A%2F%2Fspecs.openid.net%2Fauth%2F2.0%2Fidentifier_select"
    "&openid.mode=checkid_setup"
    "&siteState=clientContext%3D258-8104128-4866629%2CsourceUrl%3Dhttps%253A%252F%252Fwww.goodreads.com%252F%2Csignature%3Dnull"
    "&openid.ns=http%3A%2F%2Fspecs.openid.net%2Fauth%2F2.0"
)
PROFILE_ID_RE = re.compile(r"/(?:user/show|review/list|review/list_rss)/(\d+)")
REVIEW_ID_RE = re.compile(r"/review/show/(\d+)")
HTML_TAG_RE = re.compile(r"<[^>]+>")
BOOK_ID_RE = re.compile(r"/book/show/(\d+)")
REVIEW_ROW_RE = re.compile(r'<tr[^>]*id="review_(\d+)"[^>]*>(.*?)</tr>', re.S)
CELL_RE = re.compile(r'<td[^>]*class="([^"]*)"[^>]*>(.*?)</td>', re.S)
FORM_ACTION_RES = (
    re.compile(r"<form[^>]*name=[\"\']signIn[\"\'][^>]*action=[\"\']([^\"\']+)[\"\']", re.I),
    re.compile(r"<form[^>]*action=[\"\']([^\"\']+)[\"\'][^>]*name=[\"\']signIn[\"\']", re.I),
)
BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


class GoodreadsConfigError(RuntimeError):
    """Raised when the Goodreads source configuration is incomplete."""


class GoodreadsAuthError(RuntimeError):
    """Raised when Goodreads account authentication or account state blocks access."""


@dataclass(slots=True)
class GoodreadsBookRecord:
    book_id: str
    title: str
    author_name: str
    primary_shelf: str
    shelves: list[str]
    source_kind: str
    review_id: str | None = None
    review_url: str | None = None
    book_url: str | None = None
    description: str | None = None
    image_url: str | None = None
    isbn: str | None = None
    num_pages: int | None = None
    average_rating: float | None = None
    published_year: int | None = None
    user_rating: int | None = None
    user_review: str | None = None
    user_read_at: str | None = None
    user_date_added: str | None = None
    user_date_created: str | None = None
    source_pub_date: str | None = None


def _parse_datetime(value: str | None) -> str | None:
    if not value:
        return None
    try:
        parsed = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        for fmt in ("%Y/%m/%d", "%Y-%m-%d", "%m/%d/%Y"):
            try:
                parsed = datetime.strptime(value, fmt).replace(tzinfo=timezone.utc)
                break
            except ValueError:
                continue
        else:
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).isoformat()


def _clean_text(value: str | None) -> str | None:
    if value is None:
        return None
    text = HTML_TAG_RE.sub(" ", value)
    text = re.sub(r"\s+", " ", text).strip()
    return text or None


def _clean_html_text(value: str | None) -> str | None:
    if value is None:
        return None
    text = html.unescape(HTML_TAG_RE.sub(" ", value))
    text = re.sub(r"\s+", " ", text).strip()
    return text or None


def _extract_signin_form_action(html_text: str) -> str | None:
    for pattern in FORM_ACTION_RES:
        match = pattern.search(html_text)
        if match:
            return html.unescape(match.group(1)).strip() or None
    return None


def parse_html_shelf_page(html_text: str, primary_shelf: str) -> list[GoodreadsBookRecord]:
    """Parse one authenticated ``/review/list`` HTML table page.

    Goodreads removed the public ``list_rss`` endpoint (HTTP 404 even when
    authenticated), so the HTML list is the fallback source. The table rows
    carry title/author/rating/dates; review bodies and descriptions are not
    present, so this intentionally leaves those unset (storage merge keeps
    any previously synced review text).
    """
    records: list[GoodreadsBookRecord] = []
    for review_id, row_html in REVIEW_ROW_RE.findall(html_text):
        cells: dict[str, str] = {}
        for class_attr, inner in CELL_RE.findall(row_html):
            key = class_attr.split()[-1] if class_attr.split() else ""
            if key and key not in cells:
                cells[key] = inner
        book_id_match = BOOK_ID_RE.search(row_html)
        if not book_id_match:
            continue
        book_id = book_id_match.group(1)
        title = _clean_html_text(cells.get("title"))
        if not title:
            continue
        rating: int | None = None
        rating_match = re.search(
            r"(?:data-(?:rating|value)|value)=[\"\']?\s*(5|4|3|2|1)\b", row_html
        )
        if rating_match:
            rating = int(rating_match.group(1))
        else:
            rating_text = _clean_html_text(cells.get("rating") or cells.get("ratings"))
            if rating_text:
                m = re.search(r"^\s*(5|4|3|2|1)(?:\.0)?\s*$", rating_text)
                if m:
                    rating = int(m.group(1))
        shelves_text = _clean_html_text(cells.get("shelves"))
        img_match = re.search(r'<img[^>]+src="([^"]+)"', row_html)
        records.append(
            GoodreadsBookRecord(
                book_id=book_id,
                title=title,
                author_name=_clean_html_text(cells.get("author")) or "",
                primary_shelf=primary_shelf,
                shelves=_split_shelves(primary_shelf, shelves_text.replace(" ", ",") if shelves_text else None),
                source_kind="html",
                review_id=review_id,
                review_url=f"{GOODREADS_BASE_URL}/review/show/{review_id}",
                book_url=f"{GOODREADS_BASE_URL}/book/show/{book_id}",
                image_url=html.unescape(img_match.group(1)) if img_match else None,
                isbn=_clean_html_text(cells.get("isbn13")) or _clean_html_text(cells.get("isbn")),
                num_pages=_as_int(re.sub(r"[^0-9]", "", _clean_html_text(cells.get("num_pages")) or "") or None),
                average_rating=_as_float(_clean_html_text(cells.get("avg_rating"))),
                user_rating=rating,
                user_read_at=_parse_datetime(_clean_html_text(cells.get("date_read"))),
                user_date_added=_parse_datetime(_clean_html_text(cells.get("date_added"))),
                user_date_created=_parse_datetime(_clean_html_text(cells.get("date_created"))),
            )
        )
    return records


def _as_int(value: str | None) -> int | None:
    if not value:
        return None
    try:
        return int(value)
    except ValueError:
        return None


def _as_float(value: str | None) -> float | None:
    if not value:
        return None
    try:
        return float(value)
    except ValueError:
        return None


def _split_shelves(primary_shelf: str, shelf_text: str | None) -> list[str]:
    shelves = [primary_shelf]
    if shelf_text:
        for shelf in shelf_text.split(","):
            normalized = shelf.strip()
            if normalized and normalized not in shelves:
                shelves.append(normalized)
    return shelves


def extract_user_id(profile_url: str | None = None, user_id: str | None = None) -> str:
    if user_id and user_id.strip():
        return user_id.strip()
    if not profile_url:
        raise GoodreadsConfigError("Set GOODREADS_PROFILE_URL or GOODREADS_USER_ID.")
    match = PROFILE_ID_RE.search(profile_url)
    if not match:
        raise GoodreadsConfigError(
            "Could not extract a Goodreads user id from GOODREADS_PROFILE_URL."
        )
    return match.group(1)


def parse_rss_feed(xml_text: str, primary_shelf: str) -> list[GoodreadsBookRecord]:
    root = ET.fromstring(xml_text)
    channel = root.find("channel")
    if channel is None:
        return []

    records: list[GoodreadsBookRecord] = []
    for item in channel.findall("item"):
        link = (item.findtext("link") or "").strip()
        review_id_match = REVIEW_ID_RE.search(link)
        review_id = review_id_match.group(1) if review_id_match else None
        book_id = (item.findtext("book_id") or "").strip()
        title = (item.findtext("title") or "").strip()
        if not book_id or not title:
            continue
        records.append(
            GoodreadsBookRecord(
                book_id=book_id,
                title=title,
                author_name=(item.findtext("author_name") or "").strip(),
                primary_shelf=primary_shelf,
                shelves=_split_shelves(primary_shelf, item.findtext("user_shelves")),
                source_kind="rss",
                review_id=review_id,
                review_url=link or None,
                book_url=f"{GOODREADS_BASE_URL}/book/show/{book_id}",
                description=_clean_text(item.findtext("book_description")),
                image_url=(item.findtext("book_large_image_url") or item.findtext("book_medium_image_url") or item.findtext("book_image_url") or "").strip() or None,
                isbn=(item.findtext("isbn") or "").strip() or None,
                num_pages=_as_int(item.findtext("./book/num_pages")),
                average_rating=_as_float(item.findtext("average_rating")),
                published_year=_as_int(item.findtext("book_published")),
                user_rating=_as_int(item.findtext("user_rating")),
                user_review=_clean_text(item.findtext("user_review")),
                user_read_at=_parse_datetime(item.findtext("user_read_at")),
                user_date_added=_parse_datetime(item.findtext("user_date_added")),
                user_date_created=_parse_datetime(item.findtext("user_date_created")),
                source_pub_date=_parse_datetime(item.findtext("pubDate")),
            )
        )
    return records


def parse_goodreads_csv(csv_path: str | Path) -> list[GoodreadsBookRecord]:
    path = Path(csv_path)
    if not path.exists():
        return []

    records: list[GoodreadsBookRecord] = []
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        for row in reader:
            book_id = (row.get("Book Id") or "").strip()
            title = (row.get("Title") or "").strip()
            if not book_id or not title:
                continue

            bookshelves = [part.strip() for part in (row.get("Bookshelves") or "").split(",") if part.strip()]
            exclusive_shelf = (row.get("Exclusive Shelf") or "").strip()
            primary_shelf = (
                exclusive_shelf
                or ("read" if (row.get("Date Read") or "").strip() else "")
                or ("currently-reading" if "currently-reading" in bookshelves else "")
                or ("to-read" if "to-read" in bookshelves else "")
                or (bookshelves[0] if bookshelves else "read")
            )
            shelves = _split_shelves(primary_shelf, row.get("Bookshelves"))

            records.append(
                GoodreadsBookRecord(
                    book_id=book_id,
                    title=title,
                    author_name=(row.get("Author") or "").strip(),
                    primary_shelf=primary_shelf,
                    shelves=shelves,
                    source_kind="csv",
                    review_id=None,
                    review_url=None,
                    book_url=f"{GOODREADS_BASE_URL}/book/show/{book_id}",
                    description=None,
                    image_url=None,
                    isbn=(row.get("ISBN13") or row.get("ISBN") or "").strip() or None,
                    num_pages=_as_int((row.get("Number of Pages") or "").strip()),
                    average_rating=_as_float((row.get("Average Rating") or "").strip()),
                    published_year=_as_int((row.get("Original Publication Year") or row.get("Year Published") or "").strip()),
                    user_rating=_as_int((row.get("My Rating") or "").strip()),
                    user_review=_clean_text(row.get("My Review")),
                    user_read_at=_parse_datetime((row.get("Date Read") or "").strip()),
                    user_date_added=_parse_datetime((row.get("Date Added") or "").strip()),
                    user_date_created=_parse_datetime((row.get("Date Added") or "").strip()),
                    source_pub_date=_parse_datetime((row.get("Date Added") or "").strip()),
                )
            )
    return records


class _HiddenInputParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.fields: dict[str, str] = {}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() != "input":
            return
        attr_map = {key: (value or "") for key, value in attrs}
        if attr_map.get("type", "").lower() != "hidden":
            return
        name = attr_map.get("name", "").strip()
        if not name:
            return
        self.fields[name] = attr_map.get("value", "")


def _extract_hidden_inputs(html_text: str) -> dict[str, str]:
    parser = _HiddenInputParser()
    parser.feed(html_text)
    return parser.fields


def _extract_profile_id_from_text(text: str) -> str | None:
    match = PROFILE_ID_RE.search(text)
    if not match:
        return None
    return match.group(1)


def _looks_like_html(payload: str) -> bool:
    prefix = payload.lstrip()[:32].lower()
    return prefix.startswith("<!doctype html") or prefix.startswith("<html")


def _looks_like_sign_in_page(payload: str) -> bool:
    lowered = payload.lower()
    return (
        "goodreads sign in" in lowered
        or "<title>sign in" in lowered
        or ('name="email"' in lowered and 'name="password"' in lowered)
    )


def _requires_password_reset(final_url: str, payload: str) -> bool:
    lowered_url = final_url.lower()
    lowered_payload = payload.lower()
    return (
        "/forgotpassword/reverification" in lowered_url
        or "password reset required" in lowered_payload
        or "one time password (otp)" in lowered_payload
    )


def _requires_browser_verification(final_url: str, payload: str) -> bool:
    lowered_url = final_url.lower()
    lowered_payload = payload.lower()
    return (
        "/ap/cvf/request" in lowered_url
        or "authentication required" in lowered_payload
        or "solve this puzzle to protect your account" in lowered_payload
        or "choose all the belts" in lowered_payload
    )


class GoodreadsRssClient:
    def __init__(
        self,
        *,
        profile_url: str | None = None,
        user_id: str | None = None,
        user: str | None = None,
        password: str | None = None,
        timeout_seconds: int = 20,
        user_agent: str = "openteams-goodreads-mcp/1.0",
    ) -> None:
        self.profile_url = profile_url
        self.user_id = extract_user_id(profile_url, user_id) if (profile_url or user_id) else None
        self.user = user.strip() if user else None
        self.password = password or None
        self.timeout_seconds = timeout_seconds
        self.user_agent = user_agent
        self._cookie_jar: http.cookiejar.CookieJar | None = None
        self._opener: urllib.request.OpenerDirector | None = None
        self._authenticated = False

    def configured(self) -> bool:
        return bool(self.user_id or self.profile_url or (self.user and self.password))

    def _ensure_opener(self) -> urllib.request.OpenerDirector:
        if self._opener is None:
            self._cookie_jar = http.cookiejar.CookieJar()
            self._opener = urllib.request.build_opener(
                urllib.request.HTTPCookieProcessor(self._cookie_jar)
            )
        return self._opener

    def _request(
        self,
        url: str,
        *,
        data: bytes | None = None,
        headers: dict[str, str] | None = None,
        user_agent: str | None = None,
    ) -> tuple[str, str]:
        request_headers = {
            "User-Agent": user_agent or self.user_agent,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        }
        if headers:
            request_headers.update(headers)
        if data is not None:
            request_headers.setdefault("Content-Type", "application/x-www-form-urlencoded")
        request = urllib.request.Request(url, data=data, headers=request_headers)
        opener = self._ensure_opener() if (self.user and self.password) else urllib.request.build_opener()
        try:
            with opener.open(request, timeout=self.timeout_seconds) as response:
                return response.geturl(), response.read().decode("utf-8", "ignore")
        except urllib.error.HTTPError as exc:
            details = exc.read().decode("utf-8", "ignore")
            raise RuntimeError(
                f"Goodreads request failed: HTTP {exc.code} {details[:200]}"
            ) from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"Goodreads request failed: {exc.reason}") from exc

    def _ensure_authenticated(self) -> None:
        if self._authenticated or not (self.user and self.password):
            return

        _, signin_page = self._request(
            GOODREADS_SIGNIN_URL, user_agent=BROWSER_USER_AGENT
        )
        # The Amazon sign-in form POSTs to a per-session action URL
        # (/ap/signin/<session-id>); posting back to the long signin URL
        # now 404s. Fall back to the long URL only if no action is found.
        form_action = _extract_signin_form_action(signin_page) or GOODREADS_SIGNIN_URL
        form_fields = _extract_hidden_inputs(signin_page)
        form_fields["email"] = self.user
        form_fields["password"] = self.password
        form_fields["rememberMe"] = "true"
        form_fields["metadata1"] = "true"
        payload = urllib.parse.urlencode(form_fields).encode()

        final_url, response_body = self._request(
            form_action,
            data=payload,
            headers={
                "Origin": GOODREADS_BASE_URL,
                "Referer": GOODREADS_SIGNIN_URL,
            },
            user_agent=BROWSER_USER_AGENT,
        )
        if _requires_password_reset(final_url, response_body):
            raise GoodreadsAuthError(
                "Goodreads requires a password reset / OTP verification before this account can be used."
            )
        if _requires_browser_verification(final_url, response_body):
            raise GoodreadsAuthError(
                "Goodreads presented an interactive browser verification puzzle. Use a public Goodreads profile URL/user id, or complete the sign-in manually in a browser-backed flow."
            )
        if "/user/sign_in" in final_url or _looks_like_sign_in_page(response_body):
            raise GoodreadsAuthError("Goodreads authentication failed with the supplied credentials.")
        self._authenticated = True

    def _resolve_user_id(self) -> str:
        if self.user_id:
            return self.user_id
        if self.profile_url:
            self.user_id = extract_user_id(self.profile_url, None)
            return self.user_id
        if not (self.user and self.password):
            raise GoodreadsConfigError(
                "Set GOODREADS_PROFILE_URL or GOODREADS_USER_ID, or GOODREADS_USER and GOODREADS_PASS."
            )

        self._ensure_authenticated()
        for candidate_url in (
            f"{GOODREADS_BASE_URL}/review/list",
            f"{GOODREADS_BASE_URL}/mybooks",
            GOODREADS_BASE_URL,
        ):
            final_url, body = self._request(candidate_url)
            resolved_user_id = _extract_profile_id_from_text(final_url) or _extract_profile_id_from_text(body)
            if resolved_user_id:
                self.user_id = resolved_user_id
                return self.user_id

        raise GoodreadsAuthError(
            "Authenticated Goodreads session did not reveal a user id. Set GOODREADS_USER_ID or GOODREADS_PROFILE_URL explicitly."
        )

    def _rss_url(self, shelf: str, page: int, per_page: int) -> str:
        user_id = self._resolve_user_id()
        query = urllib.parse.urlencode(
            {
                "page": page,
                "per_page": per_page,
                "shelf": shelf,
                "sort": "date",
                "order": "d",
            }
        )
        return f"{GOODREADS_BASE_URL}/review/list_rss/{user_id}?{query}"

    def _fetch_rss_payload(self, shelf: str, page: int, per_page: int) -> tuple[str, str]:
        """Fetch one RSS page, authenticating once if needed.

        Goodreads removed the public RSS endpoint: unauthenticated (and
        even authenticated) requests now 404 instead of redirecting to
        sign-in, so a 404 must trigger the same auth fallback the redirect
        path always had, not abort the sync.
        """
        headers = {"Accept": "application/rss+xml, application/xml;q=0.9, text/xml;q=0.8"}
        try:
            final_url, payload = self._request(self._rss_url(shelf, page, per_page), headers=headers)
        except RuntimeError as exc:
            if "HTTP 404" not in str(exc):
                raise
            if not (self.user and self.password):
                raise GoodreadsAuthError(
                    f"Goodreads RSS for shelf {shelf!r} returned 404 and no "
                    "credentials are configured for the HTML fallback; the "
                    "list_rss endpoint appears removed."
                ) from exc
            if not self._authenticated:
                self._ensure_authenticated()
                try:
                    final_url, payload = self._request(
                        self._rss_url(shelf, page, per_page), headers=headers
                    )
                except RuntimeError:
                    raise GoodreadsAuthError(
                        f"Goodreads RSS for shelf {shelf!r} returned 404 even after "
                        "authentication; the list_rss endpoint appears removed, "
                        "falling back to the HTML shelf list."
                    ) from exc
            else:
                raise GoodreadsAuthError(
                    f"Goodreads RSS for shelf {shelf!r} returned 404 after "
                    "authentication; the list_rss endpoint appears removed, "
                    "falling back to the HTML shelf list."
                ) from exc
        if "/user/sign_in" in final_url or _looks_like_sign_in_page(payload):
            if self.user and self.password and not self._authenticated:
                self._ensure_authenticated()
                final_url, payload = self._request(self._rss_url(shelf, page, per_page), headers=headers)
            if "/user/sign_in" in final_url or _looks_like_sign_in_page(payload):
                raise GoodreadsAuthError(
                    f"Goodreads redirected shelf {shelf!r} to sign-in instead of returning RSS."
                )
        return final_url, payload

    def _html_list_url(self, shelf: str, page: int, per_page: int) -> str:
        user_id = self._resolve_user_id()
        query = urllib.parse.urlencode(
            {"page": page, "per_page": per_page, "shelf": shelf, "sort": "date", "order": "d"}
        )
        return f"{GOODREADS_BASE_URL}/review/list/{user_id}?{query}"

    def _fetch_html_shelf_records(
        self, shelf: str, *, max_pages: int, per_page: int
    ) -> tuple[list[GoodreadsBookRecord], int]:
        """Fallback source when list_rss 404s: scrape the HTML shelf table."""
        if not (self.user and self.password):
            raise GoodreadsAuthError(
                f"Goodreads RSS for shelf {shelf!r} is unavailable and no "
                "credentials are configured for the HTML fallback."
            )
        self._ensure_authenticated()
        records: list[GoodreadsBookRecord] = []
        pages_fetched = 0
        for page in range(1, max_pages + 1):
            final_url, payload = self._request(
                self._html_list_url(shelf, page, per_page),
                headers={"Accept": "text/html,application/xhtml+xml"},
            )
            if "/user/sign_in" in final_url or _looks_like_sign_in_page(payload):
                raise GoodreadsAuthError(
                    f"Goodreads redirected HTML shelf {shelf!r} to sign-in; "
                    "the authenticated session is not valid."
                )
            page_records = parse_html_shelf_page(payload, shelf)
            pages_fetched += 1
            if not page_records:
                break
            records.extend(page_records)
            if len(page_records) < per_page:
                break
        return records, pages_fetched

    def fetch_shelf_records(
        self, shelf: str, *, max_pages: int = 10, per_page: int = 100
    ) -> tuple[list[GoodreadsBookRecord], int]:
        if not self.configured():
            raise GoodreadsConfigError(
                "Set GOODREADS_PROFILE_URL or GOODREADS_USER_ID, or GOODREADS_USER and GOODREADS_PASS before syncing."
            )

        self._resolve_user_id()

        try:
            return self._fetch_rss_records(shelf, max_pages=max_pages, per_page=per_page)
        except GoodreadsAuthError:
            # list_rss removed (404) or session required: use the HTML list.
            return self._fetch_html_shelf_records(
                shelf, max_pages=max_pages, per_page=per_page
            )

    def _fetch_rss_records(
        self, shelf: str, *, max_pages: int, per_page: int
    ) -> tuple[list[GoodreadsBookRecord], int]:
        records: list[GoodreadsBookRecord] = []
        pages_fetched = 0
        for page in range(1, max_pages + 1):
            final_url, payload = self._fetch_rss_payload(shelf, page, per_page)
            if _looks_like_html(payload):
                raise GoodreadsAuthError(
                    f"Goodreads returned HTML for shelf {shelf!r} instead of RSS. The profile may be private or the session may be invalid."
                )
            try:
                page_records = parse_rss_feed(payload, shelf)
            except ET.ParseError as exc:
                raise RuntimeError(
                    f"Goodreads RSS response for shelf {shelf!r} was not valid XML."
                ) from exc
            pages_fetched += 1
            if not page_records:
                break
            records.extend(page_records)
            if len(page_records) < per_page:
                break

        return records, pages_fetched
