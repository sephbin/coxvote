"""Cox Goes Coastal: dress-up competition voting.

A small Flask app for PythonAnywhere. Everything is stored in data/vote.db
(SQLite) and data/photos/. Organisers run it from /admin with a PIN.

Pages
  /         guests vote here (this is what the QR code opens)
  /admin    admin controls (PIN)
  /screen   big-screen QR and live leaderboard (PIN)
  /poster   printable A4 QR poster
"""
import base64
import io
import os
import re
import sqlite3
import time
import uuid

from flask import Flask, Response, g, jsonify, request, send_from_directory

import segno  # vendored in ./segno (pure Python, BSD licence)

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.environ.get("VOTE_DATA_DIR", os.path.join(BASE, "data"))
PHOTOS = os.path.join(DATA, "photos")
DB_PATH = os.path.join(DATA, "vote.db")
PAGES = os.path.join(BASE, "pages")

MAX_PHOTO_BYTES = 1_500_000
PHOTO_RE = r"[0-9a-f]{32}\.jpg"          # full-size photo
PHOTO_FILE_RE = r"[0-9a-f]{32}(\.t)?\.jpg"  # full-size or its small grid copy (.t.jpg)
MAX_NAME = 60
MAX_NOTE = 120
STATUSES = ("setup", "open", "closed")

os.makedirs(PHOTOS, exist_ok=True)

app = Flask(__name__, static_folder="static", static_url_path="/static")
app.config["MAX_CONTENT_LENGTH"] = 4 * 1024 * 1024


# ---------------------------------------------------------------- database

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS categories (
  id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, sort INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS entrants (
  id INTEGER PRIMARY KEY AUTOINCREMENT, num INTEGER NOT NULL, name TEXT NOT NULL,
  note TEXT NOT NULL DEFAULT '', photo TEXT, created INTEGER NOT NULL, category INTEGER);
CREATE TABLE IF NOT EXISTS votes (
  voter TEXT NOT NULL, category INTEGER NOT NULL, entrant INTEGER NOT NULL, at INTEGER NOT NULL,
  PRIMARY KEY (voter, category));
"""


def db():
    if "db" not in g:
        con = sqlite3.connect(DB_PATH, timeout=15)
        con.row_factory = sqlite3.Row
        g.db = con
    return g.db


@app.teardown_appcontext
def _close(_exc):
    con = g.pop("db", None)
    if con is not None:
        con.close()


def init_db():
    con = sqlite3.connect(DB_PATH, timeout=15)
    con.executescript(SCHEMA)
    have = dict(con.execute("SELECT key, value FROM meta").fetchall())
    if "seeded" not in have:
        if con.execute("SELECT COUNT(*) FROM categories").fetchone()[0] == 0:
            con.execute("INSERT INTO categories (name, sort) VALUES (?, 1)", ("Best dressed",))
        con.execute("INSERT OR REPLACE INTO meta VALUES ('seeded', '1')")
    # Older databases: entrants had no category. Put them in the first category.
    cols = [r[1] for r in con.execute("PRAGMA table_info(entrants)")]
    if "category" not in cols:
        con.execute("ALTER TABLE entrants ADD COLUMN category INTEGER")
    first = con.execute("SELECT id FROM categories ORDER BY sort, id LIMIT 1").fetchone()
    if first:
        con.execute("UPDATE entrants SET category = ? WHERE category IS NULL "
                    "OR category NOT IN (SELECT id FROM categories)", (first[0],))
        con.execute("DELETE FROM votes WHERE entrant NOT IN "
                    "(SELECT id FROM entrants WHERE entrants.category = votes.category)")
    for k, v in (("status", "setup"), ("reveal", "0"), ("title", "Cox Goes Coastal")):
        if k not in have:
            con.execute("INSERT INTO meta VALUES (?, ?)", (k, v))
    con.commit()
    con.close()


init_db()


def meta(key):
    r = db().execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return r["value"] if r else None


def set_meta(key, value):
    db().execute(
        "INSERT INTO meta (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, str(value)))


def categories():
    return [dict(r) for r in db().execute("SELECT id, name FROM categories ORDER BY sort, id")]


def entrants():
    # "num" is the entrant's number within their category (1, 2, 3...), in the order they were added.
    out, seen = [], {}
    for r in db().execute("SELECT id, num, name, note, photo, category FROM entrants ORDER BY num, id"):
        seen[r["category"]] = seen.get(r["category"], 0) + 1
        out.append({
            "id": r["id"], "num": seen[r["category"]], "name": r["name"], "note": r["note"], "category": r["category"],
            "photo": ("/photo/" + r["photo"]) if r["photo"] else None,
            "thumb": ("/photo/" + thumb_name(r["photo"])) if r["photo"] else None,
        })
    return out


def results():
    counts = {}
    for r in db().execute("SELECT category, entrant, COUNT(*) AS n FROM votes GROUP BY category, entrant"):
        counts.setdefault(r["category"], {})[r["entrant"]] = r["n"]
    ents = entrants()
    out = []
    for c in categories():
        rows = sorted(({"id": e["id"], "n": counts.get(c["id"], {}).get(e["id"], 0)}
                       for e in ents if e["category"] == c["id"]),
                      key=lambda x: -x["n"])
        top = rows[0]["n"] if rows else 0
        out.append({
            "category": c["id"],
            "total": sum(x["n"] for x in rows),
            "rows": rows,
            "winners": [x["id"] for x in rows if x["n"] == top] if top > 0 else [],
        })
    return out


# ---------------------------------------------------------------- helpers

def clean(value, limit):
    s = re.sub(r"[\x00-\x1f\x7f]", " ", str(value if value is not None else "")).strip()
    return s[:limit]


def bad(msg, status=400):
    resp = jsonify({"error": msg})
    resp.status_code = status
    return resp


def ok(**extra):
    return jsonify({"ok": True, **extra})


@app.after_request
def _headers(resp):
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("Referrer-Policy", "no-referrer")
    if request.path.startswith("/api/"):
        resp.headers["Cache-Control"] = "no-store"
    return resp


def _jpeg(b64):
    try:
        raw = base64.b64decode(b64, validate=True)
    except Exception:
        raise ValueError("That photo couldn't be read.")
    if len(raw) > MAX_PHOTO_BYTES:
        raise ValueError("That photo is too large.")
    if not raw.startswith(b"\xff\xd8"):
        raise ValueError("Photos must be JPEG.")
    return raw


def save_photo(b64, thumb_b64=None):
    """Save the full-size photo and, if sent, a small copy for the voting grid."""
    raw = _jpeg(b64)
    small = _jpeg(thumb_b64) if thumb_b64 else None
    name = uuid.uuid4().hex + ".jpg"
    with open(os.path.join(PHOTOS, name), "wb") as f:
        f.write(raw)
    if small:
        with open(os.path.join(PHOTOS, name[:-4] + ".t.jpg"), "wb") as f:
            f.write(small)
    return name


def thumb_name(name):
    """The grid copy if there is one; photos added before thumbnails existed use the full photo."""
    t = name[:-4] + ".t.jpg"
    return t if os.path.exists(os.path.join(PHOTOS, t)) else name


def remove_photo(name):
    if name and re.fullmatch(PHOTO_RE, name):
        for n in (name, name[:-4] + ".t.jpg"):
            try:
                os.remove(os.path.join(PHOTOS, n))
            except OSError:
                pass


def category_id(value):
    try:
        cid = int(value)
    except (TypeError, ValueError):
        return None
    return cid if db().execute("SELECT 1 FROM categories WHERE id = ?", (cid,)).fetchone() else None


def page(name):
    resp = send_from_directory(PAGES, name, mimetype="text/html")
    resp.headers["Cache-Control"] = "no-cache"
    return resp


# ---------------------------------------------------------------- pages

@app.get("/")
def vote_page():
    return page("vote.html")


@app.get("/admin")
def admin_page():
    return page("admin.html")


@app.get("/screen")
def screen_page():
    return page("screen.html")


@app.get("/poster")
def poster_page():
    return page("poster.html")


@app.get("/qr.svg")
def qr_svg():
    target = request.host_url  # e.g. https://andrew.pythonanywhere.com/
    qr = segno.make(target, error="m")
    buf = io.BytesIO()
    qr.save(buf, kind="svg", scale=10, border=2, dark="#0b3a53", light="#ffffff", xmldecl=False,
            svgns=True, omitsize=True)
    return Response(buf.getvalue(), mimetype="image/svg+xml",
                    headers={"Cache-Control": "public, max-age=3600"})


@app.get("/photo/<name>")
def photo(name):
    if not re.fullmatch(PHOTO_FILE_RE, name):
        return bad("Not found", 404)
    resp = send_from_directory(PHOTOS, name, mimetype="image/jpeg", max_age=31536000)
    resp.headers["Cache-Control"] = "public, max-age=31536000, immutable"
    return resp


# ---------------------------------------------------------------- guest API

@app.get("/api/state")
def state():
    voter = clean(request.headers.get("X-Voter"), 64)
    mine = {}
    if voter:
        for r in db().execute("SELECT category, entrant FROM votes WHERE voter = ?", (voter,)):
            mine[str(r["category"])] = r["entrant"]
    reveal = meta("reveal") == "1"
    return jsonify({
        "title": meta("title"),
        "status": meta("status"),
        "reveal": reveal,
        "categories": categories(),
        "entrants": entrants(),
        "mine": mine,
        "results": results() if reveal else None,
    })


@app.post("/api/vote")
def vote():
    if meta("status") != "open":
        return bad("Voting isn't open right now.", 409)
    voter = clean(request.headers.get("X-Voter"), 64)
    if not re.fullmatch(r"[A-Za-z0-9-]{16,64}", voter):
        return bad("Missing voter id.")
    body = request.get_json(silent=True) or {}
    try:
        cat, ent = int(body.get("category")), int(body.get("entrant"))
    except (TypeError, ValueError):
        return bad("Pick an entrant.")
    con = db()
    if not con.execute("SELECT 1 FROM categories WHERE id = ?", (cat,)).fetchone():
        return bad("Unknown category.")
    if not con.execute("SELECT 1 FROM entrants WHERE id = ? AND category = ?", (ent, cat)).fetchone():
        return bad("That entrant isn't in this category.")
    con.execute(
        "INSERT INTO votes (voter, category, entrant, at) VALUES (?, ?, ?, ?) "
        "ON CONFLICT(voter, category) DO UPDATE SET entrant = excluded.entrant, at = excluded.at",
        (voter, cat, ent, int(time.time() * 1000)))
    con.commit()
    return ok()


# ---------------------------------------------------------------- admin API

@app.before_request
def _admin_gate():
    if not request.path.startswith("/api/admin/"):
        return None
    pin = os.environ.get("ADMIN_PIN", "")
    if not pin:
        return bad("The admin PIN hasn't been set on the server yet.", 503)
    if request.headers.get("X-Admin-Pin", "") != pin:
        return bad("Wrong PIN.", 401)
    return None


@app.get("/api/admin/state")
def admin_state():
    return jsonify({
        "title": meta("title"),
        "status": meta("status"),
        "reveal": meta("reveal") == "1",
        "categories": categories(),
        "entrants": entrants(),
        "results": results(),
        "voters": db().execute("SELECT COUNT(DISTINCT voter) FROM votes").fetchone()[0],
    })


@app.post("/api/admin/status")
def admin_status():
    s = (request.get_json(silent=True) or {}).get("status")
    if s not in STATUSES:
        return bad("Unknown status.")
    set_meta("status", s)
    db().commit()
    return ok()


@app.post("/api/admin/reveal")
def admin_reveal():
    set_meta("reveal", "1" if (request.get_json(silent=True) or {}).get("reveal") else "0")
    db().commit()
    return ok()


@app.post("/api/admin/title")
def admin_title():
    t = clean((request.get_json(silent=True) or {}).get("title"), 60)
    if not t:
        return bad("Give the competition a name.")
    set_meta("title", t)
    db().commit()
    return ok()


@app.post("/api/admin/entrant")
def admin_add_entrant():
    body = request.get_json(silent=True) or {}
    name = clean(body.get("name"), MAX_NAME)
    if not name:
        return bad("Add a name for the entrant.")
    note = clean(body.get("note"), MAX_NOTE)
    cat = category_id(body.get("category"))
    if cat is None:
        return bad("Pick a category for the entrant.")
    photo_name = None
    if body.get("photo"):
        try:
            photo_name = save_photo(body["photo"], body.get("thumb"))
        except ValueError as e:
            return bad(str(e))
    con = db()
    num = (con.execute("SELECT MAX(num) FROM entrants").fetchone()[0] or 0) + 1
    con.execute("INSERT INTO entrants (num, name, note, photo, created, category) VALUES (?, ?, ?, ?, ?, ?)",
                (num, name, note, photo_name, int(time.time()), cat))
    con.commit()
    in_cat = con.execute("SELECT COUNT(*) FROM entrants WHERE category = ?", (cat,)).fetchone()[0]
    return ok(num=in_cat)


@app.post("/api/admin/entrant/<int:eid>")
def admin_edit_entrant(eid):
    body = request.get_json(silent=True) or {}
    con = db()
    row = con.execute("SELECT photo, category FROM entrants WHERE id = ?", (eid,)).fetchone()
    if not row:
        return bad("Unknown entrant.", 404)
    if body.get("delete"):
        con.execute("DELETE FROM votes WHERE entrant = ?", (eid,))
        con.execute("DELETE FROM entrants WHERE id = ?", (eid,))
        con.commit()
        remove_photo(row["photo"])
        return ok()
    if "name" in body:
        name = clean(body.get("name"), MAX_NAME)
        if not name:
            return bad("Add a name for the entrant.")
        con.execute("UPDATE entrants SET name = ? WHERE id = ?", (name, eid))
    if "category" in body:
        cat = category_id(body.get("category"))
        if cat is None:
            return bad("Unknown category.")
        if cat != row["category"]:
            # Votes for this entrant were cast in the old category, so they no longer count.
            con.execute("DELETE FROM votes WHERE entrant = ?", (eid,))
            con.execute("UPDATE entrants SET category = ? WHERE id = ?", (cat, eid))
    if "note" in body:
        con.execute("UPDATE entrants SET note = ? WHERE id = ?", (clean(body.get("note"), MAX_NOTE), eid))
    if body.get("photo"):
        try:
            new = save_photo(body["photo"], body.get("thumb"))
        except ValueError as e:
            return bad(str(e))
        con.execute("UPDATE entrants SET photo = ? WHERE id = ?", (new, eid))
        remove_photo(row["photo"])
    con.commit()
    return ok()


@app.post("/api/admin/category")
def admin_add_category():
    name = clean((request.get_json(silent=True) or {}).get("name"), 40)
    if not name:
        return bad("Give the category a name.")
    con = db()
    sort = (con.execute("SELECT MAX(sort) FROM categories").fetchone()[0] or 0) + 1
    con.execute("INSERT INTO categories (name, sort) VALUES (?, ?)", (name, sort))
    con.commit()
    return ok()


@app.post("/api/admin/category/<int:cid>")
def admin_edit_category(cid):
    body = request.get_json(silent=True) or {}
    con = db()
    if not con.execute("SELECT 1 FROM categories WHERE id = ?", (cid,)).fetchone():
        return bad("Unknown category.", 404)
    if body.get("delete"):
        if con.execute("SELECT COUNT(*) FROM categories").fetchone()[0] <= 1:
            return bad("Keep at least one category.")
        if con.execute("SELECT 1 FROM entrants WHERE category = ?", (cid,)).fetchone():
            return bad("Move or remove this category's entrants first.")
        con.execute("DELETE FROM votes WHERE category = ?", (cid,))
        con.execute("DELETE FROM categories WHERE id = ?", (cid,))
        con.commit()
        return ok()
    name = clean(body.get("name"), 40)
    if not name:
        return bad("Give the category a name.")
    con.execute("UPDATE categories SET name = ? WHERE id = ?", (name, cid))
    con.commit()
    return ok()


@app.post("/api/admin/reset-votes")
def admin_reset_votes():
    db().execute("DELETE FROM votes")
    db().commit()
    return ok()


@app.post("/api/admin/reset-all")
def admin_reset_all():
    con = db()
    photos = [r["photo"] for r in con.execute("SELECT photo FROM entrants")]
    con.execute("DELETE FROM votes")
    con.execute("DELETE FROM entrants")
    set_meta("status", "setup")
    set_meta("reveal", "0")
    con.commit()
    for p in photos:
        remove_photo(p)
    return ok()


@app.errorhandler(413)
def _too_big(_e):
    return bad("That photo is too large.", 413)


if __name__ == "__main__":
    app.run(debug=True, port=5000)
