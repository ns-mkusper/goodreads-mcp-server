from __future__ import annotations

import logging
import os
import threading
from pathlib import Path
from typing import Any

from mcp.server.fastmcp import FastMCP

from goodreads_client import GoodreadsConfigError, GoodreadsRssClient, parse_goodreads_csv
from storage import GoodreadsStore


def _split_csv(value: str, default: list[str]) -> list[str]:
    items = [item.strip() for item in value.split(",") if item.strip()]
    return items or default


class GoodreadsService:
    def __init__(self) -> None:
        self.store = GoodreadsStore(Path(os.getenv("GOODREADS_DATA_DIR", "/data")) / "goodreads.db")
        self.client = GoodreadsRssClient(
            profile_url=os.getenv("GOODREADS_PROFILE_URL", "").strip() or None,
            user_id=os.getenv("GOODREADS_USER_ID", "").strip() or None,
            user=os.getenv("GOODREADS_USER", "").strip() or None,
            password=os.getenv("GOODREADS_PASS", "") or None,
            cookie=os.getenv("GOODREADS_COOKIE", "").strip() or None,
            cookie_file=os.getenv("GOODREADS_COOKIE_FILE", "").strip() or None,
            timeout_seconds=int(os.getenv("GOODREADS_HTTP_TIMEOUT_SECONDS", "20")),
            user_agent=os.getenv("GOODREADS_USER_AGENT", "openteams-goodreads-mcp/1.0"),
        )
        self.default_shelves = _split_csv(
            os.getenv("GOODREADS_SHELVES", "read,currently-reading,to-read"),
            ["read", "currently-reading", "to-read"],
        )
        self.auto_refresh_minutes = int(os.getenv("GOODREADS_AUTO_REFRESH_MINUTES", "360"))
        self.sync_page_limit = int(os.getenv("GOODREADS_SYNC_PAGE_LIMIT", "10"))
        self.per_page = int(os.getenv("GOODREADS_PER_PAGE", "100"))
        self.bootstrap_csv_path = os.getenv("GOODREADS_BOOTSTRAP_CSV_PATH", "").strip()
        self._lock = threading.Lock()
        self._refresh_lock = threading.Lock()
        self._initialized = False

    def ensure_initialized(self) -> None:
        if self._initialized:
            return
        with self._lock:
            if self._initialized:
                return
            self.store.initialize()
            if self.bootstrap_csv_path and not self.store.has_books():
                records = parse_goodreads_csv(self.bootstrap_csv_path)
                if records:
                    self.store.upsert_records(records)
                    self.store.set_sync_state(
                        "csv-bootstrap",
                        item_count=len(records),
                        pages_fetched=0,
                        source="csv",
                    )
            self._initialized = True

    def maybe_refresh(self) -> dict[str, Any] | None:
        """Keep the store fresh without making read tools wait on Goodreads.

        A full shelf sync is dozens of shelf pages (over a minute for a large
        library), longer than MCP clients wait for a tool call. With cached
        books the refresh runs in a background thread and the caller gets the
        cached data right away; only an empty store syncs inline.
        """
        self.ensure_initialized()
        if not self.client.configured():
            return None
        if self.auto_refresh_minutes > 0 and not self.store.needs_refresh(
            self.default_shelves,
            self.auto_refresh_minutes,
        ):
            return None
        if not self.store.has_books():
            return self.sync_public_profile(force=True)
        if self.refresh_in_background():
            return {"refreshed": False, "reason": "refresh started in background; using cached data"}
        return {"refreshed": False, "reason": "refresh already running; using cached data"}

    def refresh_in_background(self) -> bool:
        """Start one background sync; False if one is already running."""
        if not self._refresh_lock.acquire(blocking=False):
            return False

        def run() -> None:
            try:
                self.sync_public_profile(force=True)
            except Exception:
                logging.exception("background Goodreads refresh failed; keeping cached data")
            finally:
                self._refresh_lock.release()

        threading.Thread(target=run, name="goodreads-refresh", daemon=True).start()
        return True

    def sync_public_profile(
        self,
        *,
        force: bool = False,
        shelves: list[str] | None = None,
        max_pages_per_shelf: int | None = None,
    ) -> dict[str, Any]:
        self.ensure_initialized()
        if not self.client.configured():
            raise GoodreadsConfigError(
                "Set GOODREADS_COOKIE or GOODREADS_COOKIE_FILE (a logged-in browser session) before syncing."
            )

        shelves = shelves or self.default_shelves
        page_limit = max_pages_per_shelf or self.sync_page_limit
        if (
            not force
            and self.auto_refresh_minutes > 0
            and not self.store.needs_refresh(shelves, self.auto_refresh_minutes)
        ):
            return {
                "refreshed": False,
                "reason": "data is already fresh",
                "status": self.store.get_sync_status(),
            }

        results = []
        for shelf in shelves:
            try:
                records, pages_fetched = self.client.fetch_shelf_records(
                    shelf,
                    max_pages=page_limit,
                    per_page=self.per_page,
                )
            except Exception as exc:
                self.store.set_sync_state(
                    shelf,
                    item_count=0,
                    pages_fetched=0,
                    source="html" if self.client.using_cookie else "rss",
                    error=str(exc),
                )
                raise
            self.store.upsert_records(records)
            source_kind = records[0].source_kind if records else ("html" if self.client.using_cookie else "rss")
            self.store.set_sync_state(
                shelf,
                item_count=len(records),
                pages_fetched=pages_fetched,
                source=source_kind,
                error=None,
            )
            results.append(
                {
                    "shelf": shelf,
                    "items": len(records),
                    "pages_fetched": pages_fetched,
                    "source": source_kind,
                }
            )
        return {
            "refreshed": True,
            "user_id": self.client.user_id,
            "shelves": results,
            "status": self.store.get_sync_status(),
        }

    def get_sync_status(self) -> dict[str, Any]:
        self.ensure_initialized()
        status = self.store.get_sync_status()
        status["configured"] = self.client.configured()
        status["user_id"] = self.client.user_id
        status["profile_url"] = self.client.profile_url
        status["using_credentials"] = bool(self.client.user and self.client.password)
        status["using_cookie"] = self.client.using_cookie
        status["default_shelves"] = self.default_shelves
        status["auto_refresh_minutes"] = self.auto_refresh_minutes
        return status


service = GoodreadsService()
mcp = FastMCP(
    "goodreads-reading-profile",
    stateless_http=True,
    json_response=True,
    host=os.getenv("FASTMCP_HOST", "0.0.0.0"),
    port=int(os.getenv("FASTMCP_PORT", "8777")),
    log_level=os.getenv("FASTMCP_LOG_LEVEL", "INFO"),
)


@mcp.tool()
def get_sync_status() -> dict[str, Any]:
    """Return Goodreads sync status, tracked shelves, and current local coverage."""

    return service.get_sync_status()


@mcp.tool()
def sync_public_profile(
    force: bool = False,
    shelves: list[str] | None = None,
    max_pages_per_shelf: int | None = None,
) -> dict[str, Any]:
    """Fetch Goodreads shelves (signed-in HTML list, or legacy RSS) into the local store."""

    return service.sync_public_profile(
        force=force,
        shelves=shelves,
        max_pages_per_shelf=max_pages_per_shelf,
    )


@mcp.tool()
def list_recent_books(limit: int = 10, shelf: str | None = None) -> dict[str, Any]:
    """List recent books from the local store, optionally filtered by shelf."""

    service.maybe_refresh()
    books = service.store.list_recent_books(limit=limit, shelf=shelf)
    return {"count": len(books), "books": books}


@mcp.tool()
def list_recent_liked_books(limit: int = 10, min_rating: int = 4) -> dict[str, Any]:
    """List the most recent read books with ratings at or above the requested threshold."""

    service.maybe_refresh()
    books = service.store.list_recent_liked_books(limit=limit, min_rating=min_rating)
    return {"count": len(books), "books": books}


@mcp.tool()
def list_books_by_shelf(shelf: str, limit: int = 25) -> dict[str, Any]:
    """List books that belong to a Goodreads shelf or custom tag in the local store."""

    service.maybe_refresh()
    books = service.store.list_books_by_shelf(shelf=shelf, limit=limit)
    return {"shelf": shelf, "count": len(books), "books": books}


@mcp.tool()
def search_books(query: str, limit: int = 10) -> dict[str, Any]:
    """Search titles, authors, reviews, and shelf tags in the local normalized store."""

    service.maybe_refresh()
    books = service.store.search_books(query=query, limit=limit)
    return {"query": query, "count": len(books), "books": books}


@mcp.tool()
def summarize_reading_taste(recent_limit: int = 25) -> dict[str, Any]:
    """Summarize reading taste from ratings, shelves, and recent likes stored locally."""

    service.maybe_refresh()
    return service.store.summarize_taste(recent_limit=recent_limit)


if __name__ == "__main__":
    mcp.run(transport="streamable-http")
