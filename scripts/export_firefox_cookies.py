#!/usr/bin/env python3
"""Export Goodreads cookies from a logged-in Firefox profile.

Writes a Netscape cookies.txt suitable for GOODREADS_COOKIE_FILE. The
Amazon session tokens (at-main, sess-at-main, ...) last about a year, so
this only needs re-running when Goodreads signs the browser out.

    scripts/export_firefox_cookies.py > goodreads_cookies.txt
    scripts/export_firefox_cookies.py --profile ~/.mozilla/firefox/abcd.default
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path

FIREFOX_ROOTS = (
    Path.home() / ".mozilla/firefox",
    Path.home() / "snap/firefox/common/.mozilla/firefox",
    Path.home() / "Library/Application Support/Firefox/Profiles",
)


def _profiles() -> list[Path]:
    found = [
        db.parent
        for root in FIREFOX_ROOTS
        if root.is_dir()
        for db in root.glob("*/cookies.sqlite")
    ]
    return sorted(found, key=lambda p: (p / "cookies.sqlite").stat().st_mtime, reverse=True)


def _rows(profile: Path) -> list[tuple]:
    # immutable=1 reads the database even while Firefox holds its lock.
    uri = f"file:{profile / 'cookies.sqlite'}?immutable=1"
    with sqlite3.connect(uri, uri=True) as db:
        return db.execute(
            "SELECT host, path, isSecure, expiry, name, value FROM moz_cookies "
            "WHERE host LIKE '%goodreads.com'"
        ).fetchall()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--profile", type=Path, help="Firefox profile directory")
    args = parser.parse_args()

    candidates = [args.profile] if args.profile else _profiles()
    for profile in candidates:
        rows = _rows(profile)
        if any(name == "at-main" for *_, name, _ in rows):
            break
    else:
        print("No Firefox profile with a Goodreads sign-in (at-main cookie) found.", file=sys.stderr)
        return 1

    print(f"Using {profile}", file=sys.stderr)
    print("# Netscape HTTP Cookie File")
    for host, path, secure, expiry, name, value in rows:
        expiry_seconds = expiry // 1000 if expiry > 10**11 else expiry
        print("\t".join([
            host,
            "TRUE" if host.startswith(".") else "FALSE",
            path,
            "TRUE" if secure else "FALSE",
            str(expiry_seconds),
            name,
            value,
        ]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
