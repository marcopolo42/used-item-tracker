#!/usr/bin/env python3
"""A single-user inventory and price log for second-hand listings."""
import argparse
import base64
import binascii
from contextlib import closing
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import hmac
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import sqlite3
from threading import BoundedSemaphore
from urllib.parse import parse_qs, quote, urlsplit
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent
SWISS_TIME = ZoneInfo("Europe/Zurich")
PLATFORMS = ("anibis", "ricardo")
CONDITIONS = ("New", "Like new", "Good", "Fair", "For parts")
MAX_PHOTO = 12 * 1024 * 1024
MAX_PHOTOS = 16
STATIC = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.css": ("app.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
}
SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    category TEXT NOT NULL,
    condition TEXT NOT NULL,
    description TEXT NOT NULL,
    location TEXT NOT NULL,
    delivery TEXT NOT NULL,
    notes TEXT NOT NULL,
    created_on TEXT NOT NULL,
    sold_on TEXT
);
CREATE TABLE IF NOT EXISTS listings (
    id INTEGER PRIMARY KEY,
    item_id INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE,
    platform TEXT NOT NULL CHECK(platform IN ('anibis', 'ricardo')),
    url TEXT NOT NULL,
    listed_on TEXT NOT NULL,
    UNIQUE(item_id, platform)
);
CREATE TABLE IF NOT EXISTS prices (
    id INTEGER PRIMARY KEY,
    listing_id INTEGER NOT NULL REFERENCES listings(id) ON DELETE CASCADE,
    price_cents INTEGER NOT NULL CHECK(price_cents >= 0),
    effective_on TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS prices_listing ON prices(listing_id, effective_on DESC, id DESC);
CREATE TABLE IF NOT EXISTS photos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE,
    filename TEXT NOT NULL,
    content_type TEXT NOT NULL,
    image BLOB NOT NULL
);
CREATE INDEX IF NOT EXISTS photos_item ON photos(item_id, id);
"""


def today():
    return datetime.now(SWISS_TIME).date().isoformat()


def connect(database):
    db = sqlite3.connect(database, timeout=5)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    return db


class RequestError(Exception):
    def __init__(self, message, status=HTTPStatus.BAD_REQUEST):
        super().__init__(message)
        self.status = status


def field(data, key, limit, required=False):
    value = data.get(key, "")
    if not isinstance(value, str):
        raise RequestError(f"{key.capitalize()} must be text.")
    value = value.strip()
    if required and not value:
        raise RequestError(f"{key.capitalize()} is required.")
    if len(value) > limit:
        raise RequestError(f"{key.capitalize()} can be at most {limit} characters.")
    return value


def valid_date(value, label):
    try:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            raise ValueError
        date.fromisoformat(value)
    except ValueError:
        raise RequestError(f"Enter a valid {label}.") from None
    if value > today():
        raise RequestError(f"The {label} must be today or earlier.")
    return value


def item_fields(data):
    condition = field(data, "condition", 30)
    if condition and condition not in CONDITIONS:
        raise RequestError("Select a condition from the list.")
    return (
        field(data, "title", 160, required=True),
        field(data, "category", 80),
        condition,
        field(data, "description", 10000),
        field(data, "location", 100),
        field(data, "delivery", 250),
        field(data, "notes", 5000),
    )


def price_cents(data):
    value = field(data, "price", 20, required=True)
    if not re.fullmatch(r"\d+(?:[.,]\d{1,2})?", value):
        raise RequestError("Enter a CHF amount with up to two decimal places.")
    try:
        cents = int(Decimal(value.replace(",", ".")) * 100)
    except InvalidOperation:
        raise RequestError("Enter a valid CHF amount.") from None
    if cents > 999999999:
        raise RequestError("The maximum price is CHF 9,999,999.99.")
    return cents


def listing_url(data):
    value = field(data, "url", 1000)
    if value:
        try:
            parsed = urlsplit(value)
            if parsed.scheme not in ("http", "https") or not parsed.hostname:
                raise ValueError
            if parsed.username is not None or any(char.isspace() for char in value):
                raise ValueError
            parsed.port
        except ValueError:
            raise RequestError("Enter a complete http or https listing URL.") from None
    return value


def require_item(db, item_id):
    item = db.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
    if item is None:
        raise RequestError("Item not found.", HTTPStatus.NOT_FOUND)
    return item


def read_items(db):
    items = {row["id"]: dict(row) for row in db.execute("""
        SELECT id, title, category, created_on, sold_on FROM items ORDER BY id DESC
    """)}
    for item in items.values():
        item["listings"] = {}
    for row in db.execute("""
        SELECT l.item_id, l.platform, l.listed_on,
            (SELECT p.price_cents FROM prices p WHERE p.listing_id = l.id
                ORDER BY p.effective_on DESC, p.id DESC LIMIT 1) AS price_cents
        FROM listings l
    """):
        items[row["item_id"]]["listings"][row["platform"]] = {
            "listed_on": row["listed_on"], "price_cents": row["price_cents"]
        }
    return {"today": today(), "items": list(items.values())}


def read_item(db, item_id):
    item = dict(require_item(db, item_id))
    item["photos"] = [dict(photo) for photo in db.execute(
        "SELECT id, filename, content_type FROM photos WHERE item_id = ? ORDER BY id", (item_id,)
    )]
    item["listings"] = {}
    for row in db.execute("SELECT * FROM listings WHERE item_id = ?", (item_id,)):
        listing = dict(row)
        listing["history"] = [dict(price) for price in db.execute("""
            SELECT id, price_cents, effective_on FROM prices WHERE listing_id = ?
            ORDER BY effective_on DESC, id DESC
        """, (listing["id"],))]
        item["listings"][listing["platform"]] = listing
    item["today"] = today()
    return item


def save_listing(db, item_id, platform, data):
    require_item(db, item_id)
    url = listing_url(data)
    amount = price_cents(data)
    listing = db.execute(
        "SELECT * FROM listings WHERE item_id = ? AND platform = ?", (item_id, platform)
    ).fetchone()
    if listing is None:
        if data.get("revision") is not None:
            raise RequestError("This listing changed. Reopen the editor and try again.", HTTPStatus.CONFLICT)
        listed_on = valid_date(field(data, "listed_on", 10), "date first listed")
        listing_id = db.execute("""
            INSERT INTO listings (item_id, platform, url, listed_on) VALUES (?, ?, ?, ?)
        """, (item_id, platform, url, listed_on)).lastrowid
        db.execute("""
            INSERT INTO prices (listing_id, price_cents, effective_on) VALUES (?, ?, ?)
        """, (listing_id, amount, listed_on))
        return

    last = db.execute("""
        SELECT id, price_cents, effective_on FROM prices WHERE listing_id = ?
        ORDER BY effective_on DESC, id DESC LIMIT 1
    """, (listing["id"],)).fetchone()
    revision = data.get("revision")
    if type(revision) is not int or revision != last["id"]:
        raise RequestError("This listing changed. Reopen the item and try again.", HTTPStatus.CONFLICT)
    db.execute("UPDATE listings SET url = ? WHERE id = ?", (url, listing["id"]))
    if last["price_cents"] == amount:
        return
    effective = valid_date(field(data, "effective_on", 10) or today(), "price change date")
    if effective < last["effective_on"]:
        raise RequestError("Choose a price change date on or after the last recorded price.")
    db.execute("""
        INSERT INTO prices (listing_id, price_cents, effective_on) VALUES (?, ?, ?)
    """, (listing["id"], amount, effective))


def image_type(image):
    if image.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if image.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if image.startswith(b"RIFF") and image[8:12] == b"WEBP":
        return "image/webp"
    if image.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if image[4:8] == b"ftyp":
        brands = image[8:128]
        if b"avif" in brands or b"avis" in brands:
            return "image/avif"
        if any(brand in brands for brand in (b"heic", b"heix", b"mif1", b"msf1")):
            return "image/heic"
    raise RequestError("Choose a JPEG, PNG, WebP, GIF, AVIF or HEIC photo.")


class TrackerServer(ThreadingHTTPServer):
    request_queue_size = 16
    daemon_threads = True

    def __init__(self, port, database, username, password):
        self.database = database
        self.auth_digest = sha256(f"{username}:{password}".encode()).digest()
        self.static = {path: ((ROOT / "static" / name).read_bytes(), kind)
                       for path, (name, kind) in STATIC.items()}
        self.slots = BoundedSemaphore(12)
        super().__init__(("127.0.0.1", port), Handler)

    def process_request(self, request, address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request, address)
        finally:
            self.slots.release()


class Handler(BaseHTTPRequestHandler):
    server_version = "UsedItemTracker"
    sys_version = ""

    def setup(self):
        self.request.settimeout(20)
        super().setup()

    def log_request(self, code="-", size="-"):
        if isinstance(code, int) and code >= 500:
            self.log_message("HTTP %s for %s", code, self.command)

    def respond(self, status, body=b"", kind="application/json; charset=utf-8", headers=()):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
            "connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'",
        )
        for name, value in headers:
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD" and body:
            self.wfile.write(body)

    def json(self, value, status=HTTPStatus.OK):
        self.respond(status, json.dumps(value, ensure_ascii=True).encode())

    def authenticated(self):
        scheme, _, token = self.headers.get("Authorization", "").partition(" ")
        try:
            decoded = base64.b64decode(token, validate=True) if scheme.lower() == "basic" else b""
        except (ValueError, binascii.Error):
            decoded = b""
        return hmac.compare_digest(sha256(decoded).digest(), self.server.auth_digest)

    def body(self, maximum):
        lengths = self.headers.get_all("Content-Length", [])
        if len(lengths) != 1 or not re.fullmatch(r"[0-9]{1,12}", lengths[0]):
            raise RequestError("Content length is required.", HTTPStatus.LENGTH_REQUIRED)
        length = int(lengths[0])
        if length > maximum:
            raise RequestError("The upload is too large.", HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
        data = self.rfile.read(length)
        if not length or len(data) != length:
            raise RequestError("The request body is incomplete.")
        return data

    def read_json(self):
        if self.headers.get_content_type() != "application/json":
            raise RequestError("Expected JSON.", HTTPStatus.UNSUPPORTED_MEDIA_TYPE)
        try:
            data = json.loads(self.body(64 * 1024))
        except (UnicodeError, ValueError, RecursionError):
            raise RequestError("The request contains invalid JSON.") from None
        if not isinstance(data, dict):
            raise RequestError("Expected a JSON object.")
        return data

    def serve_photo(self, photo_id, download):
        with closing(connect(self.server.database)) as db:
            row = db.execute(
                "SELECT filename, content_type, image FROM photos WHERE id = ?", (photo_id,)
            ).fetchone()
        if row is None:
            raise RequestError("Photo not found.", HTTPStatus.NOT_FOUND)
        disposition = "attachment" if download else "inline"
        self.respond(HTTPStatus.OK, row["image"], row["content_type"], (
            ("Content-Disposition", f"{disposition}; filename*=UTF-8''{quote(row['filename'], safe='')}"),
        ))

    def handle_request(self):
        if not self.authenticated():
            self.respond(HTTPStatus.UNAUTHORIZED, b"Sign in to Used Item Tracker.\n",
                         "text/plain; charset=utf-8",
                         (("WWW-Authenticate", 'Basic realm="Used Item Tracker", charset="UTF-8"'),))
            return

        method = self.command
        parsed = urlsplit(self.path)
        path = parsed.path
        if method in ("GET", "HEAD") and path in self.server.static:
            body, kind = self.server.static[path]
            self.respond(HTTPStatus.OK, body, kind)
            return

        if method in ("POST", "PUT", "DELETE") and self.headers.get("X-Tracker-Request") != "1":
            raise RequestError("This request must come from the tracker.", HTTPStatus.FORBIDDEN)

        photo = re.fullmatch(r"/api/photos/([1-9][0-9]{0,17})", path)
        if photo and method in ("GET", "HEAD"):
            self.serve_photo(int(photo[1]), "download" in parse_qs(parsed.query))
            return

        if path == "/api/items" and method == "GET":
            with closing(connect(self.server.database)) as db:
                db.execute("BEGIN")
                items = read_items(db)
            self.json(items)
            return

        item = re.fullmatch(r"/api/items/([1-9][0-9]{0,17})(?:/(sold|photos|anibis|ricardo))?", path)
        if item and method == "GET" and not item[2]:
            with closing(connect(self.server.database)) as db:
                db.execute("BEGIN")
                result = read_item(db, int(item[1]))
            self.json(result)
            return

        if method == "POST" and path == "/api/items":
            values = item_fields(self.read_json())
            with closing(connect(self.server.database)) as db, db:
                item_id = db.execute("""
                    INSERT INTO items (title, category, condition, description, location,
                                       delivery, notes, created_on) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """, (*values, today())).lastrowid
            self.json({"id": item_id}, HTTPStatus.CREATED)
            return

        self.mutate_item(method, item, photo, parsed.query)

    def mutate_item(self, method, item, photo, query):
        if photo and method == "DELETE":
            with closing(connect(self.server.database)) as db, db:
                result = db.execute("DELETE FROM photos WHERE id = ?", (int(photo[1]),))
                if not result.rowcount:
                    raise RequestError("Photo not found.", HTTPStatus.NOT_FOUND)
            self.json({})
            return
        if not item:
            raise RequestError("Page not found.", HTTPStatus.NOT_FOUND)

        item_id, section = int(item[1]), item[2]
        if method == "POST" and section == "photos":
            image = self.body(MAX_PHOTO)
            kind = image_type(image)
            filename = parse_qs(query).get("filename", ["photo"])[0].replace("\\", "/").split("/")[-1]
            filename = "".join(char for char in filename if char.isprintable())[-200:] or "photo"
            with closing(connect(self.server.database)) as db, db:
                db.execute("BEGIN IMMEDIATE")
                require_item(db, item_id)
                count = db.execute("SELECT COUNT(*) FROM photos WHERE item_id = ?", (item_id,)).fetchone()[0]
                if count >= MAX_PHOTOS:
                    raise RequestError(f"An item can have up to {MAX_PHOTOS} photos.")
                photo_id = db.execute("""
                    INSERT INTO photos (item_id, filename, content_type, image) VALUES (?, ?, ?, ?)
                """, (item_id, filename, kind, image)).lastrowid
            self.json({"id": photo_id}, HTTPStatus.CREATED)
            return

        if method == "DELETE" and section is None:
            with closing(connect(self.server.database)) as db, db:
                result = db.execute("DELETE FROM items WHERE id = ?", (item_id,))
                if not result.rowcount:
                    raise RequestError("Item not found.", HTTPStatus.NOT_FOUND)
            self.json({})
            return

        if method != "PUT":
            raise RequestError("Page not found.", HTTPStatus.NOT_FOUND)
        data = self.read_json()
        with closing(connect(self.server.database)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if section is None:
                require_item(db, item_id)
                db.execute("""
                    UPDATE items SET title = ?, category = ?, condition = ?, description = ?,
                        location = ?, delivery = ?, notes = ? WHERE id = ?
                """, (*item_fields(data), item_id))
            elif section == "sold":
                item_data = require_item(db, item_id)
                sold = data.get("sold")
                if type(sold) is not bool:
                    raise RequestError("Choose whether this item is sold.")
                sold_on = (item_data["sold_on"] or today()) if sold else None
                db.execute("UPDATE items SET sold_on = ? WHERE id = ?", (sold_on, item_id))
            elif section in PLATFORMS:
                save_listing(db, item_id, section, data)
            else:
                raise RequestError("Page not found.", HTTPStatus.NOT_FOUND)
        self.json({})

    def dispatch(self):
        try:
            self.handle_request()
        except RequestError as error:
            self.json({"error": str(error)}, error.status)
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            pass
        except sqlite3.Error as error:
            self.log_error("SQLite error: %s", error)
            self.json({"error": "The database could not complete this request. Try again."},
                      HTTPStatus.SERVICE_UNAVAILABLE)
        except ValueError:
            self.json({"error": "Invalid request."}, HTTPStatus.BAD_REQUEST)

    do_GET = do_HEAD = do_POST = do_PUT = do_DELETE = dispatch


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--data-dir", type=Path, default=ROOT / "data")
    parser.add_argument("--username", default="seller")
    parser.add_argument("--password-file", type=Path, required=True)
    args = parser.parse_args()

    try:
        password = args.password_file.read_text(encoding="utf-8").strip()
    except OSError as error:
        parser.error(f"cannot read password file: {error.strerror}")
    if len(password) < 16:
        parser.error("the password must be at least 16 characters")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", args.username):
        parser.error("use only letters, digits, periods, underscores and hyphens in the username")

    os.umask(0o077)
    args.data_dir.mkdir(parents=True, exist_ok=True)
    database = args.data_dir / "tracker.sqlite3"
    with closing(connect(database)) as db:
        db.execute("PRAGMA journal_mode = WAL")
        db.executescript(SCHEMA)
    with TrackerServer(args.port, database, args.username, password) as server:
        print(f"Used Item Tracker listening at http://127.0.0.1:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
