from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable

from goodreads_client import GoodreadsBookRecord


EXCLUSIVE_SHELVES = {"read", "currently-reading", "to-read"}


class GoodreadsStore:
    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.db_path)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    def initialize(self) -> None:
        with closing(self._connect()) as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS books (
                  book_id TEXT PRIMARY KEY,
                  title TEXT NOT NULL,
                  author_name TEXT NOT NULL DEFAULT '',
                  isbn TEXT,
                  num_pages INTEGER,
                  average_rating REAL,
                  published_year INTEGER,
                  description TEXT,
                  image_url TEXT,
                  book_url TEXT,
                  first_seen_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                  last_seen_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );

                CREATE TABLE IF NOT EXISTS personal_books (
                  book_id TEXT PRIMARY KEY REFERENCES books(book_id) ON DELETE CASCADE,
                  review_id TEXT,
                  review_url TEXT,
                  primary_shelf TEXT NOT NULL,
                  user_rating INTEGER,
                  user_review TEXT,
                  user_read_at TEXT,
                  user_date_added TEXT,
                  user_date_created TEXT,
                  source_pub_date TEXT,
                  source_kind TEXT NOT NULL,
                  first_synced_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                  last_synced_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );

                CREATE TABLE IF NOT EXISTS personal_book_shelves (
                  book_id TEXT NOT NULL REFERENCES books(book_id) ON DELETE CASCADE,
                  shelf TEXT NOT NULL,
                  PRIMARY KEY (book_id, shelf)
                );

                CREATE TABLE IF NOT EXISTS sync_state (
                  shelf TEXT PRIMARY KEY,
                  last_synced_at TEXT,
                  item_count INTEGER NOT NULL DEFAULT 0,
                  pages_fetched INTEGER NOT NULL DEFAULT 0,
                  source TEXT NOT NULL,
                  error TEXT
                );

                CREATE INDEX IF NOT EXISTS idx_books_author_name ON books(author_name);
                CREATE INDEX IF NOT EXISTS idx_personal_books_primary_shelf ON personal_books(primary_shelf);
                CREATE INDEX IF NOT EXISTS idx_personal_books_read_at ON personal_books(user_read_at DESC);
                CREATE INDEX IF NOT EXISTS idx_personal_books_rating ON personal_books(user_rating DESC);
                CREATE INDEX IF NOT EXISTS idx_personal_book_shelves_shelf ON personal_book_shelves(shelf);
                """
            )
            connection.commit()

    def has_books(self) -> bool:
        with closing(self._connect()) as connection:
            row = connection.execute("SELECT EXISTS(SELECT 1 FROM personal_books)").fetchone()
        return bool(row[0])

    def count_books(self) -> int:
        with closing(self._connect()) as connection:
            row = connection.execute("SELECT COUNT(*) AS count FROM personal_books").fetchone()
        return int(row["count"])

    def tracked_shelves(self) -> list[str]:
        with closing(self._connect()) as connection:
            rows = connection.execute(
                "SELECT DISTINCT shelf FROM personal_book_shelves ORDER BY shelf"
            ).fetchall()
        return [row["shelf"] for row in rows]

    def upsert_records(self, records: Iterable[GoodreadsBookRecord]) -> int:
        records = list(records)
        if not records:
            return 0

        with closing(self._connect()) as connection, connection:
            for record in records:
                existing_primary = connection.execute(
                    "SELECT primary_shelf FROM personal_books WHERE book_id = ?",
                    (record.book_id,),
                ).fetchone()
                existing_shelves = {
                    row["shelf"]
                    for row in connection.execute(
                        "SELECT shelf FROM personal_book_shelves WHERE book_id = ?",
                        (record.book_id,),
                    )
                }
                resolved_primary = self._resolve_primary_shelf(
                    existing_primary["primary_shelf"] if existing_primary else None,
                    record.primary_shelf,
                )
                merged_shelves = sorted(existing_shelves | set(record.shelves) | {resolved_primary})

                connection.execute(
                    """
                    INSERT INTO books (
                      book_id, title, author_name, isbn, num_pages, average_rating,
                      published_year, description, image_url, book_url, last_seen_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
                    ON CONFLICT(book_id) DO UPDATE SET
                      title = excluded.title,
                      author_name = COALESCE(NULLIF(excluded.author_name, ''), books.author_name),
                      isbn = COALESCE(excluded.isbn, books.isbn),
                      num_pages = COALESCE(excluded.num_pages, books.num_pages),
                      average_rating = COALESCE(excluded.average_rating, books.average_rating),
                      published_year = COALESCE(excluded.published_year, books.published_year),
                      description = COALESCE(excluded.description, books.description),
                      image_url = COALESCE(excluded.image_url, books.image_url),
                      book_url = COALESCE(excluded.book_url, books.book_url),
                      last_seen_at = CURRENT_TIMESTAMP,
                      updated_at = CURRENT_TIMESTAMP
                    """,
                    (
                        record.book_id,
                        record.title,
                        record.author_name,
                        record.isbn,
                        record.num_pages,
                        record.average_rating,
                        record.published_year,
                        record.description,
                        record.image_url,
                        record.book_url,
                    ),
                )
                connection.execute(
                    """
                    INSERT INTO personal_books (
                      book_id, review_id, review_url, primary_shelf, user_rating, user_review,
                      user_read_at, user_date_added, user_date_created, source_pub_date,
                      source_kind, first_synced_at, last_synced_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
                    ON CONFLICT(book_id) DO UPDATE SET
                      review_id = COALESCE(excluded.review_id, personal_books.review_id),
                      review_url = COALESCE(excluded.review_url, personal_books.review_url),
                      primary_shelf = excluded.primary_shelf,
                      user_rating = COALESCE(excluded.user_rating, personal_books.user_rating),
                      user_review = CASE
                        WHEN excluded.user_review IS NOT NULL AND TRIM(excluded.user_review) <> '' THEN excluded.user_review
                        ELSE personal_books.user_review
                      END,
                      user_read_at = COALESCE(excluded.user_read_at, personal_books.user_read_at),
                      user_date_added = COALESCE(excluded.user_date_added, personal_books.user_date_added),
                      user_date_created = COALESCE(excluded.user_date_created, personal_books.user_date_created),
                      source_pub_date = COALESCE(excluded.source_pub_date, personal_books.source_pub_date),
                      source_kind = excluded.source_kind,
                      last_synced_at = CURRENT_TIMESTAMP,
                      updated_at = CURRENT_TIMESTAMP
                    """,
                    (
                        record.book_id,
                        record.review_id,
                        record.review_url,
                        resolved_primary,
                        record.user_rating,
                        record.user_review,
                        record.user_read_at,
                        record.user_date_added,
                        record.user_date_created,
                        record.source_pub_date,
                        record.source_kind,
                    ),
                )
                connection.execute(
                    "DELETE FROM personal_book_shelves WHERE book_id = ?",
                    (record.book_id,),
                )
                connection.executemany(
                    "INSERT OR IGNORE INTO personal_book_shelves (book_id, shelf) VALUES (?, ?)",
                    [(record.book_id, shelf) for shelf in merged_shelves],
                )

        return len(records)

    def set_sync_state(
        self,
        shelf: str,
        *,
        item_count: int,
        pages_fetched: int,
        source: str,
        error: str | None = None,
    ) -> None:
        with closing(self._connect()) as connection, connection:
            connection.execute(
                """
                INSERT INTO sync_state (shelf, last_synced_at, item_count, pages_fetched, source, error)
                VALUES (?, CURRENT_TIMESTAMP, ?, ?, ?, ?)
                ON CONFLICT(shelf) DO UPDATE SET
                  last_synced_at = CURRENT_TIMESTAMP,
                  item_count = excluded.item_count,
                  pages_fetched = excluded.pages_fetched,
                  source = excluded.source,
                  error = excluded.error
                """,
                (shelf, item_count, pages_fetched, source, error),
            )

    def needs_refresh(self, shelves: Iterable[str], max_age_minutes: int) -> bool:
        shelves = list(shelves)
        if not shelves:
            return False
        threshold = datetime.now(timezone.utc) - timedelta(minutes=max_age_minutes)
        with closing(self._connect()) as connection:
            rows = {
                row["shelf"]: row
                for row in connection.execute(
                    "SELECT shelf, last_synced_at FROM sync_state WHERE shelf IN (%s)"
                    % ",".join("?" for _ in shelves),
                    shelves,
                ).fetchall()
            }
        for shelf in shelves:
            row = rows.get(shelf)
            if not row or not row["last_synced_at"]:
                return True
            try:
                last_synced = datetime.fromisoformat(
                    row["last_synced_at"].replace("Z", "+00:00")
                )
            except ValueError:
                return True
            if last_synced.tzinfo is None:
                last_synced = last_synced.replace(tzinfo=timezone.utc)
            if last_synced < threshold:
                return True
        return False

    def get_sync_status(self) -> dict:
        with closing(self._connect()) as connection:
            sync_rows = connection.execute(
                "SELECT shelf, last_synced_at, item_count, pages_fetched, source, error FROM sync_state ORDER BY shelf"
            ).fetchall()
        return {
            "total_books": self.count_books(),
            "tracked_shelves": self.tracked_shelves(),
            "shelves": [
                {
                    "shelf": row["shelf"],
                    "last_synced_at": row["last_synced_at"],
                    "item_count": row["item_count"],
                    "pages_fetched": row["pages_fetched"],
                    "source": row["source"],
                    "error": row["error"],
                }
                for row in sync_rows
            ],
        }

    def list_recent_books(self, limit: int = 10, shelf: str | None = None) -> list[dict]:
        clauses = []
        params: list[object] = []
        if shelf:
            clauses.append(
                "EXISTS (SELECT 1 FROM personal_book_shelves s WHERE s.book_id = pb.book_id AND s.shelf = ?)"
            )
            params.append(shelf)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        query = f"""
            SELECT
              b.book_id, b.title, b.author_name, pb.primary_shelf, pb.user_rating, pb.user_review,
              pb.user_read_at, pb.user_date_added, pb.review_url,
              COALESCE(pb.user_read_at, pb.user_date_added, pb.last_synced_at) AS sort_date
            FROM personal_books pb
            JOIN books b ON b.book_id = pb.book_id
            {where}
            ORDER BY sort_date DESC
            LIMIT ?
        """
        return self._fetch_book_rows(query, params)

    def list_recent_liked_books(self, limit: int = 10, min_rating: int = 4) -> list[dict]:
        return self._fetch_book_rows(
            """
            SELECT
              b.book_id, b.title, b.author_name, pb.primary_shelf, pb.user_rating, pb.user_review,
              pb.user_read_at, pb.user_date_added, pb.review_url,
              COALESCE(pb.user_read_at, pb.user_date_added, pb.last_synced_at) AS sort_date
            FROM personal_books pb
            JOIN books b ON b.book_id = pb.book_id
            WHERE pb.user_rating >= ? AND pb.primary_shelf = 'read'
            ORDER BY sort_date DESC
            LIMIT ?
            """,
            [min_rating, limit],
        )

    def list_books_by_shelf(self, shelf: str, limit: int = 25) -> list[dict]:
        return self._fetch_book_rows(
            """
            SELECT
              b.book_id, b.title, b.author_name, pb.primary_shelf, pb.user_rating, pb.user_review,
              pb.user_read_at, pb.user_date_added, pb.review_url,
              COALESCE(pb.user_read_at, pb.user_date_added, pb.last_synced_at) AS sort_date
            FROM personal_books pb
            JOIN books b ON b.book_id = pb.book_id
            WHERE EXISTS (
              SELECT 1 FROM personal_book_shelves s
              WHERE s.book_id = pb.book_id AND s.shelf = ?
            )
            ORDER BY sort_date DESC
            LIMIT ?
            """,
            [shelf, limit],
        )

    def search_books(self, query: str, limit: int = 10) -> list[dict]:
        pattern = f"%{query.lower()}%"
        return self._fetch_book_rows(
            """
            SELECT
              b.book_id, b.title, b.author_name, pb.primary_shelf, pb.user_rating, pb.user_review,
              pb.user_read_at, pb.user_date_added, pb.review_url,
              COALESCE(pb.user_read_at, pb.user_date_added, pb.last_synced_at) AS sort_date
            FROM personal_books pb
            JOIN books b ON b.book_id = pb.book_id
            WHERE lower(b.title) LIKE ?
               OR lower(b.author_name) LIKE ?
               OR lower(COALESCE(pb.user_review, '')) LIKE ?
               OR EXISTS (
                 SELECT 1 FROM personal_book_shelves s
                 WHERE s.book_id = pb.book_id AND lower(s.shelf) LIKE ?
               )
            ORDER BY
              CASE
                WHEN lower(b.title) = ? THEN 0
                WHEN lower(b.title) LIKE ? THEN 1
                ELSE 2
              END,
              sort_date DESC
            LIMIT ?
            """,
            [pattern, pattern, pattern, pattern, query.lower(), f"{query.lower()}%", limit],
        )

    def summarize_taste(self, recent_limit: int = 25) -> dict:
        with closing(self._connect()) as connection:
            top_authors = connection.execute(
                """
                SELECT b.author_name, COUNT(*) AS count
                FROM personal_books pb
                JOIN books b ON b.book_id = pb.book_id
                WHERE pb.user_rating >= 4 AND TRIM(b.author_name) <> ''
                GROUP BY b.author_name
                ORDER BY count DESC, b.author_name ASC
                LIMIT 10
                """
            ).fetchall()
            top_shelves = connection.execute(
                """
                SELECT shelf, COUNT(*) AS count
                FROM personal_book_shelves
                GROUP BY shelf
                ORDER BY count DESC, shelf ASC
                LIMIT 10
                """
            ).fetchall()
            counts = connection.execute(
                """
                SELECT
                  COUNT(*) AS total_books,
                  SUM(CASE WHEN primary_shelf = 'read' THEN 1 ELSE 0 END) AS read_books,
                  AVG(NULLIF(user_rating, 0)) AS average_rating
                FROM personal_books
                """
            ).fetchone()

        return {
            "total_books": counts["total_books"],
            "read_books": counts["read_books"],
            "average_rating": round(counts["average_rating"], 2) if counts["average_rating"] is not None else None,
            "top_authors": [
                {"author": row["author_name"], "count": row["count"]}
                for row in top_authors
            ],
            "top_shelves": [
                {"shelf": row["shelf"], "count": row["count"]}
                for row in top_shelves
            ],
            "recent_likes": self.list_recent_liked_books(limit=min(recent_limit, 10)),
            "recent_books": self.list_recent_books(limit=min(recent_limit, 10)),
        }

    def _fetch_book_rows(self, query: str, params: list[object]) -> list[dict]:
        with closing(self._connect()) as connection:
            rows = connection.execute(query, params).fetchall()
            shelf_rows = connection.execute(
                """
                SELECT book_id, shelf
                FROM personal_book_shelves
                WHERE book_id IN (%s)
                ORDER BY shelf
                """
                % ",".join("?" for _ in rows),
                [row["book_id"] for row in rows],
            ).fetchall() if rows else []
        shelf_map: dict[str, list[str]] = {}
        for row in shelf_rows:
            shelf_map.setdefault(row["book_id"], []).append(row["shelf"])

        rendered = []
        for row in rows:
            rendered.append(
                {
                    "book_id": row["book_id"],
                    "title": row["title"],
                    "author": row["author_name"],
                    "primary_shelf": row["primary_shelf"],
                    "shelves": shelf_map.get(row["book_id"], []),
                    "rating": row["user_rating"],
                    "review": row["user_review"],
                    "read_at": row["user_read_at"],
                    "date_added": row["user_date_added"],
                    "review_url": row["review_url"],
                }
            )
        return rendered

    @staticmethod
    def _resolve_primary_shelf(existing: str | None, incoming: str) -> str:
        if incoming in EXCLUSIVE_SHELVES:
            return incoming
        if existing in EXCLUSIVE_SHELVES:
            return existing
        return incoming or existing or "read"
