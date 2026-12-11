# Goodreads MCP Server

Small MCP server for personal Goodreads reading history.

It keeps a local SQLite store of:

- books
- shelves
- ratings
- reviews
- read dates
- sync metadata

Goodreads removed the shelf RSS feed (`/review/list_rss` returns HTTP 404),
public shelf pages now redirect to sign-in, and the Amazon password sign-in
ends in a CAPTCHA puzzle for scripted clients. The live source is therefore
the signed-in HTML shelf list (`/review/list/<id>`), using a session cookie
exported from a browser that is logged in to Goodreads. That page carries
everything the feed did except book descriptions: ratings (now in quarter
stars), full review text, read/added dates, shelves, ISBN, pages, and cover.

A Goodreads CSV export can still be used as a bootstrap or repair input.

## Tools

- `get_sync_status`
- `sync_public_profile`
- `list_recent_books`
- `list_recent_liked_books`
- `list_books_by_shelf`
- `search_books`
- `summarize_reading_taste`

## Environment

Give the server a logged-in browser session, either as a file or as the
raw `Cookie` header value copied from the browser dev tools:

```bash
GOODREADS_COOKIE_FILE='/imports/goodreads_cookies.txt'   # Netscape cookies.txt
GOODREADS_COOKIE='at-main=...; sess-at-main=...; ubid-main=...; ...'
```

Pass every Goodreads cookie, not just a few: Goodreads mints its own
`_session_id2` from the long-lived Amazon tokens (`at-main` and friends,
valid for about a year), and no smaller subset was enough in testing. To
export them from Firefox:

```bash
scripts/export_firefox_cookies.py > goodreads_cookies.txt   # or --profile <dir>
```

The user id is discovered from the session. Set `GOODREADS_USER_ID` or
`GOODREADS_PROFILE_URL` to skip that lookup. When the session expires, the
sync status shows an error saying so; export fresh cookies and restart.

`GOODREADS_USER` / `GOODREADS_PASS` still drive the old Amazon sign-in, but
Goodreads now answers it with a CAPTCHA puzzle, so it rarely works.

Optional settings:

```bash
GOODREADS_SHELVES='read,currently-reading,to-read'
GOODREADS_AUTO_REFRESH_MINUTES='0'
GOODREADS_SYNC_PAGE_LIMIT='10'   # pages per shelf; 10 x 100 caps a shelf at 1000 books
GOODREADS_PER_PAGE='100'
GOODREADS_HTTP_TIMEOUT_SECONDS='20'
GOODREADS_USER_AGENT='openteams-goodreads-mcp/1.0'
GOODREADS_BOOTSTRAP_CSV_PATH='/imports/goodreads_export.csv'
GOODREADS_DATA_DIR='/data'
FASTMCP_HOST='0.0.0.0'
FASTMCP_PORT='8777'
FASTMCP_LOG_LEVEL='INFO'
```

`GOODREADS_AUTO_REFRESH_MINUTES=0` means every query triggers a refresh. Queries never wait
for it: once the store has books, refreshes run in the background (one at a time) and
queries answer from the cached data. Only an empty store syncs before answering.
If refresh fails after a successful sync, it keeps serving the last cached
snapshot and records the sync error in status.

## Run locally

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
python server.py
```

The MCP endpoint is:

```text
http://127.0.0.1:8777/mcp
```

## Docker

```bash
docker build -t goodreads-mcp-server .
docker run --rm -p 8777:8777 \
  -e GOODREADS_COOKIE_FILE=/imports/goodreads_cookies.txt \
  -v "$PWD/goodreads_cookies.txt:/imports/goodreads_cookies.txt:ro" \
  -v "$PWD/data:/data" \
  goodreads-mcp-server
```

## Tests

```bash
python3 -m unittest discover -s tests -t .
```
