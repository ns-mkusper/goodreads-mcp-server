from __future__ import annotations

import csv
import re
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Iterable


GOODREADS_BASE_URL = "https://www.goodreads.com"
PROFILE_ID_RE = re.compile(r"/(?:user/show|review/list|review/list_rss)/(\d+)")
REVIEW_ID_RE = re.compile(r"/review/show/(\d+)")
HTML_TAG_RE = re.compile(r"<[^>]+>")


class GoodreadsConfigError(RuntimeError):
    """Raised when the Goodreads source configuration is incomplete."""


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


class GoodreadsRssClient:
    def __init__(
        self,
        *,
        profile_url: str | None = None,
        user_id: str | None = None,
        timeout_seconds: int = 20,
        user_agent: str = "openteams-goodreads-mcp/1.0",
    ) -> None:
        self.profile_url = profile_url
        self.user_id = extract_user_id(profile_url, user_id) if (profile_url or user_id) else None
        self.timeout_seconds = timeout_seconds
        self.user_agent = user_agent

    def configured(self) -> bool:
        return bool(self.user_id)

    def _rss_url(self, shelf: str, page: int, per_page: int) -> str:
        if not self.user_id:
            raise GoodreadsConfigError("Goodreads user identity is not configured.")
        query = urllib.parse.urlencode(
            {
                "page": page,
                "per_page": per_page,
                "shelf": shelf,
                "sort": "date",
                "order": "d",
            }
        )
        return f"{GOODREADS_BASE_URL}/review/list_rss/{self.user_id}?{query}"

    def fetch_shelf_records(
        self, shelf: str, *, max_pages: int = 10, per_page: int = 100
    ) -> tuple[list[GoodreadsBookRecord], int]:
        if not self.user_id:
            raise GoodreadsConfigError("Set GOODREADS_PROFILE_URL or GOODREADS_USER_ID before syncing.")

        records: list[GoodreadsBookRecord] = []
        pages_fetched = 0
        for page in range(1, max_pages + 1):
            request = urllib.request.Request(
                self._rss_url(shelf, page, per_page),
                headers={"User-Agent": self.user_agent, "Accept": "application/rss+xml, application/xml;q=0.9"},
            )
            try:
                with urllib.request.urlopen(request, timeout=self.timeout_seconds) as response:
                    payload = response.read().decode("utf-8")
            except urllib.error.HTTPError as exc:
                details = exc.read().decode("utf-8", "ignore")
                raise RuntimeError(
                    f"Goodreads RSS request failed for shelf {shelf!r}: HTTP {exc.code} {details[:200]}"
                ) from exc
            except urllib.error.URLError as exc:
                raise RuntimeError(
                    f"Goodreads RSS request failed for shelf {shelf!r}: {exc.reason}"
                ) from exc

            page_records = parse_rss_feed(payload, shelf)
            pages_fetched += 1
            if not page_records:
                break
            records.extend(page_records)
            if len(page_records) < per_page:
                break

        return records, pages_fetched
