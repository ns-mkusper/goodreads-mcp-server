from __future__ import annotations

import os
import tempfile
import threading
import time
import unittest
from unittest import mock

from goodreads_client import GoodreadsBookRecord


def _record(book_id: str) -> GoodreadsBookRecord:
    return GoodreadsBookRecord(
        book_id=book_id,
        title="Book " + book_id,
        author_name="Author",
        primary_shelf="read",
        shelves=["read"],
        source_kind="rss",
    )


class RefreshTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        env = {
            "GOODREADS_DATA_DIR": self.tmp.name,
            "GOODREADS_USER_ID": "1",
            "GOODREADS_AUTO_REFRESH_MINUTES": "0",
            "GOODREADS_SHELVES": "read",
        }
        with mock.patch.dict(os.environ, env):
            import server

            self.service = server.GoodreadsService()
        self.release = threading.Event()
        self.calls = 0

        def slow_fetch(shelf, max_pages, per_page):
            self.calls += 1
            self.release.wait(5)
            return [_record("2")], 1

        self.service.client.fetch_shelf_records = slow_fetch

    def tearDown(self) -> None:
        self.release.set()
        time.sleep(0.05)
        self.tmp.cleanup()

    def test_cached_reads_do_not_wait_for_sync(self) -> None:
        self.service.ensure_initialized()
        self.service.store.upsert_records([_record("1")])
        start = time.monotonic()
        first = self.service.maybe_refresh()
        second = self.service.maybe_refresh()
        self.assertLess(time.monotonic() - start, 1)
        self.assertIn("background", first["reason"])
        self.assertIn("already running", second["reason"])
        self.release.set()
        for _ in range(50):
            if not self.service._refresh_lock.locked():
                break
            time.sleep(0.02)
        self.assertEqual(self.calls, 1)
        self.assertEqual(len(self.service.store.list_recent_books(limit=10)), 2)

    def test_empty_store_syncs_inline(self) -> None:
        self.release.set()
        result = self.service.maybe_refresh()
        self.assertTrue(result["refreshed"])
        self.assertEqual(len(self.service.store.list_recent_books(limit=10)), 1)


if __name__ == "__main__":
    unittest.main()
