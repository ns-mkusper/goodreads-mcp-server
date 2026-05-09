from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from goodreads_client import GoodreadsBookRecord
from storage import GoodreadsStore


class GoodreadsStoreTests(unittest.TestCase):
    def test_upsert_and_query_books(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            store = GoodreadsStore(Path(tmpdir) / "goodreads.db")
            store.initialize()
            store.upsert_records(
                [
                    GoodreadsBookRecord(
                        book_id="1",
                        title="Piranesi",
                        author_name="Susanna Clarke",
                        primary_shelf="read",
                        shelves=["read", "fiction", "favorites"],
                        source_kind="rss",
                        user_rating=5,
                        user_review="Strange and atmospheric.",
                        user_read_at="2025-03-01T00:00:00+00:00",
                    ),
                    GoodreadsBookRecord(
                        book_id="2",
                        title="Some Business Book",
                        author_name="Some Author",
                        primary_shelf="to-read",
                        shelves=["to-read", "business"],
                        source_kind="rss",
                        user_rating=None,
                    ),
                ]
            )

            liked = store.list_recent_liked_books(limit=10, min_rating=4)
            self.assertEqual(len(liked), 1)
            self.assertEqual(liked[0]["title"], "Piranesi")

            fiction = store.list_books_by_shelf("fiction", limit=10)
            self.assertEqual(len(fiction), 1)
            self.assertEqual(fiction[0]["author"], "Susanna Clarke")

            search = store.search_books("atmospheric", limit=10)
            self.assertEqual(len(search), 1)
            self.assertEqual(search[0]["book_id"], "1")

            summary = store.summarize_taste()
            self.assertEqual(summary["total_books"], 2)
            self.assertEqual(summary["read_books"], 1)


if __name__ == "__main__":
    unittest.main()
