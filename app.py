"""Cox Goes Coastal: dress-up competition voting.

A small Flask app for PythonAnywhere. Everything is stored in data/vote.db
(SQLite) and data/photos/. Organisers run it from /admin with a PIN.

Pages
  /         guests vote here (this is what the QR code opens)
  /admin    admin controls (PIN)
  /screen   big-screen QR and live leaderboard (PIN)
  /poster   printable A4 QR poster

Treasure hunt: organisers write clues (text, a picture, or both) in /admin and release them
by hand or at a set time. Guests see released clues on the voting page and, if they allow
notifications, get a web push alert when one drops. Push needs `pip install pywebpush`;
without it the clues still appear on the page, just with no alerts.
"""
import base64
import io
import json
import os
import re
import sqlite3
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

from flask import Flask, Response, g, jsonify, request, send_from_directory

import segno  # vendored in ./segno (pure Python, BSD licence)

try:  # optional: only needed to send phone notifications
    from cryptography.hazmat.primitives import serialization
    from py_vapid import Vapid
    from pywebpush import WebPushException, webpush
    PUSH_LIB = True
except Exception:  # pragma: no cover - depends on the host
    PUSH_LIB = False

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.environ.get("VOTE_DATA_DIR", os.path.join(BASE, "data"))
PHOTOS = os.path.join(DATA, "photos")
DB_PATH = os.path.join(DATA, "vote.db")
VAPID_PEM = os.path.join(DATA, "vapid_private.pem")  # identifies this server to the push services
PAGES = os.path.join(BASE, "pages")

MAX_PHOTO_BYTES = 1_500_000
PHOTO_RE = r"[0-9a-f]{32}\.jpg"          # full-size photo
PHOTO_FILE_RE = r"[0-9a-f]{32}(\.t)?\.jpg"  # full-size or its small grid copy (.t.jpg)
MAX_NAME = 60
MAX_NOTE = 120
MAX_CLUE = 500
MAX_SUBS = 5000
STATUSES = ("setup", "open", "closed")
# Browsers hand us a push address on one of these services. We only ever send to these hosts,
# because anyone can post an address to /api/push/subscribe.
PUSH_HOSTS = ("fcm.googleapis.com", "android.googleapis.com", ".push.services.mozilla.com",
              ".push.apple.com", ".notify.windows.com")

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
CREATE TABLE IF NOT EXISTS clues (
  id INTEGER PRIMARY KEY AUTOINCREMENT, sort INTEGER NOT NULL DEFAULT 0, text TEXT NOT NULL DEFAULT '',
  photo TEXT, send_at INTEGER, sent_at INTEGER, ok_n INTEGER NOT NULL DEFAULT 0,
  fail_n INTEGER NOT NULL DEFAULT 0, created INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS subs (
  endpoint TEXT PRIMARY KEY, p256dh TEXT NOT NULL, auth TEXT NOT NULL, created INTEGER NOT NULL);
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


_ASSET = re.compile(r'(["\'])(/static/[A-Za-z0-9._-]+\.(?:css|js|png|webp))\1')


def versioned(html):
    """Add ?v=<file's last change> to the page's /static links. Static files are served with no cache
    rules, so phones keep an old stylesheet for hours; a new URL makes them fetch it straight away."""
    def tag(m):
        try:
            v = int(os.path.getmtime(os.path.join(BASE, m.group(2).lstrip("/"))))
        except OSError:
            return m.group(0)
        return f"{m.group(1)}{m.group(2)}?v={v}{m.group(1)}"
    return _ASSET.sub(tag, html)


def page(name):
    with open(os.path.join(PAGES, name), encoding="utf-8") as f:
        html = versioned(f.read())
    resp = Response(html, mimetype="text/html")
    resp.headers["Cache-Control"] = "no-cache"
    return resp


# ---------------------------------------------------------------- treasure hunt

def now_ms():
    return int(time.time() * 1000)


def clean_text(value, limit):
    """Like clean(), but keeps line breaks so a clue can be a short poem."""
    s = str(value if value is not None else "").replace("\r\n", "\n").replace("\r", "\n")
    s = re.sub(r"[\x00-\x09\x0b-\x1f\x7f]", " ", s).strip()
    s = re.sub(r"\n{3,}", "\n\n", s)
    return s[:limit]


_vapid_public = None


def vapid_public_key():
    """The server's public push key as the browser wants it (URL-safe base64), or None if
    pywebpush isn't installed. The private key is created once and kept in data/."""
    global _vapid_public
    if not PUSH_LIB:
        return None
    if _vapid_public is None:
        if not os.path.exists(VAPID_PEM):
            v = Vapid()
            v.generate_keys()
            try:  # exclusive create, so two workers starting together can't overwrite each other's key
                fd = os.open(VAPID_PEM, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "wb") as f:
                    f.write(v.private_pem())
            except FileExistsError:
                pass
        for attempt in range(5):  # the other worker may still be writing the file
            try:
                v = Vapid.from_file(VAPID_PEM)
                break
            except Exception:
                if attempt == 4:
                    raise
                time.sleep(0.2)
        raw = v.public_key.public_bytes(serialization.Encoding.X962,
                                        serialization.PublicFormat.UncompressedPoint)
        _vapid_public = base64.urlsafe_b64encode(raw).rstrip(b"=").decode()
    return _vapid_public


def push_host_ok(endpoint):
    m = re.fullmatch(r"https://([a-z0-9.-]+)(?::443)?/\S*", endpoint)
    if not m:
        return False
    host = m.group(1)
    return any(host == h or (h.startswith(".") and host.endswith(h)) for h in PUSH_HOSTS)


def clue_rows():
    """Every clue in the organisers' order."""
    return db().execute("SELECT * FROM clues ORDER BY sort, id").fetchall()


def clue_json(r, n=None):
    return {
        "id": r["id"], "n": n, "text": r["text"],
        "photo": ("/photo/" + r["photo"]) if r["photo"] else None,
        "thumb": ("/photo/" + thumb_name(r["photo"])) if r["photo"] else None,
        "sent_at": r["sent_at"], "send_at": r["send_at"], "ok": r["ok_n"], "failed": r["fail_n"],
    }


def hunt_public():
    """What guests may see: only clues already released, newest first. Unreleased clues never leave the server."""
    rows = clue_rows()
    released = sorted((r for r in rows if r["sent_at"]), key=lambda r: (r["sent_at"], r["id"]))
    out = [clue_json(r, i + 1) for i, r in enumerate(released)]
    for c in out:  # guests don't need the delivery numbers or schedule
        for k in ("send_at", "ok", "failed"):
            c.pop(k)
    return {"total": len(rows), "clues": out[::-1]}


def push_error(msg=None):
    con = sqlite3.connect(DB_PATH, timeout=15)
    try:
        if msg is None:
            r = con.execute("SELECT value FROM meta WHERE key = 'push_error'").fetchone()
            return r[0] if r else ""
        con.execute("INSERT INTO meta (key, value) VALUES ('push_error', ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (msg[:200],))
        con.commit()
    finally:
        con.close()


def _push_all(clue_id, payload, subject):
    """Runs in the background so releasing a clue doesn't wait on hundreds of phones."""
    con = sqlite3.connect(DB_PATH, timeout=15)
    try:
        subs = con.execute("SELECT endpoint, p256dh, auth FROM subs").fetchall()

        def one(s):
            try:
                webpush({"endpoint": s[0], "keys": {"p256dh": s[1], "auth": s[2]}}, data=payload,
                        vapid_private_key=VAPID_PEM, vapid_claims={"sub": subject},
                        ttl=3600, timeout=10, headers={"Urgency": "high"})
                return s[0], "ok", ""
            except WebPushException as e:
                code = getattr(e.response, "status_code", None)
                return s[0], ("gone" if code in (404, 410) else "fail"), f"{code or ''} {e}"
            except Exception as e:  # network problem, blocked host, bad key
                return s[0], "fail", f"{type(e).__name__}: {e}"

        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(one, subs))
        ok = sum(1 for r in results if r[1] == "ok")
        fail = sum(1 for r in results if r[1] == "fail")  # phones that unsubscribed ("gone") are just tidied away
        con.executemany("DELETE FROM subs WHERE endpoint = ?", [(r[0],) for r in results if r[1] == "gone"])
        con.execute("UPDATE clues SET ok_n = ?, fail_n = ? WHERE id = ?", (ok, fail, clue_id))
        con.commit()
        errs = [r[2] for r in results if r[1] == "fail"]
        push_error(errs[0] if errs else "")
    except Exception as e:  # never let a background failure surface anywhere but the admin page
        push_error(f"{type(e).__name__}: {e}")
    finally:
        con.close()


def announce(row, n):
    """Send the phone alert for a clue that has just been released."""
    key = None
    try:
        key = vapid_public_key()
    except Exception as e:
        push_error(f"Push key problem: {e}")
    if not key:
        return
    text = row["text"].strip()
    body = (text[:137] + "...") if len(text) > 140 else text
    payload = json.dumps({
        "title": f"Treasure hunt: clue {n}",
        "body": body or "A picture clue. Tap to see it.",
        "image": ("/photo/" + row["photo"]) if row["photo"] else None,
        "tag": f"clue-{row['id']}", "url": "/#hunt",
    })
    subject = os.environ.get("VAPID_SUBJECT") or ("https://" + request.host)
    threading.Thread(target=_push_all, args=(row["id"], payload, subject), daemon=True).start()


def release(cid):
    """Make a clue visible to guests and alert their phones. Safe to call twice: only the
    call that actually flips it from unsent to sent sends the alert."""
    con = db()
    cur = con.execute("UPDATE clues SET sent_at = ?, send_at = NULL, ok_n = 0, fail_n = 0 "
                      "WHERE id = ? AND sent_at IS NULL", (now_ms(), cid))
    con.commit()
    if cur.rowcount != 1:
        return False
    row = con.execute("SELECT * FROM clues WHERE id = ?", (cid,)).fetchone()
    n = con.execute("SELECT COUNT(*) FROM clues WHERE sent_at IS NOT NULL AND "
                    "(sent_at < ? OR (sent_at = ? AND id <= ?))",
                    (row["sent_at"], row["sent_at"], cid)).fetchone()[0]
    announce(row, n)
    return True


def auto_settings():
    """(minutes between clues, epoch ms of the next one). Minutes is 0 when the timer is off."""
    try:
        return int(meta("auto_every") or 0), int(meta("auto_next") or 0)
    except ValueError:
        return 0, 0


def release_auto():
    """The 'a clue every N minutes' timer: hand out the next unsent clue (in the organisers' order)
    each time the interval has passed. Clues with their own set time are left to that time."""
    every, nxt = auto_settings()
    now = now_ms()
    if every <= 0 or now < nxt:
        return
    con = db()
    row = con.execute("SELECT id FROM clues WHERE sent_at IS NULL AND send_at IS NULL "
                      "ORDER BY sort, id LIMIT 1").fetchone()
    if not row:
        set_meta("auto_every", 0)  # nothing left to hand out: the timer has done its job
        con.commit()
        return
    step = every * 60_000
    later = nxt + step if nxt + step > now else now + step  # keep the rhythm, but never fire a backlog in one go
    # Claim this tick: of several requests that arrive together, only one wins and sends the clue.
    cur = con.execute("UPDATE meta SET value = ? WHERE key = 'auto_next' AND value = ?", (str(later), str(nxt)))
    con.commit()
    if cur.rowcount != 1:
        return
    release(row["id"])
    if not con.execute("SELECT 1 FROM clues WHERE sent_at IS NULL AND send_at IS NULL").fetchone():
        set_meta("auto_every", 0)
        con.commit()


def release_due():
    """Release any clue whose scheduled time has come, and run the every-N-minutes timer. There is no
    background timer on the host, so this runs whenever a phone or the admin page checks in, and from /api/tick."""
    release_auto()
    for r in db().execute("SELECT id FROM clues WHERE sent_at IS NULL AND send_at IS NOT NULL "
                          "AND send_at <= ? ORDER BY send_at, sort, id", (now_ms(),)).fetchall():
        release(r["id"])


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


@app.get("/sw.js")
def service_worker():
    resp = send_from_directory(os.path.join(BASE, "static"), "sw.js", mimetype="text/javascript")
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@app.get("/manifest.webmanifest")
def manifest():
    resp = send_from_directory(os.path.join(BASE, "static"), "manifest.webmanifest",
                               mimetype="application/manifest+json")
    resp.headers["Cache-Control"] = "no-cache"
    return resp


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
    release_due()
    try:
        key = vapid_public_key()
    except Exception:
        key = None
    return jsonify({
        "title": meta("title"),
        "status": meta("status"),
        "reveal": reveal,
        "categories": categories(),
        "entrants": entrants(),
        "mine": mine,
        "results": results() if reveal else None,
        "hunt": hunt_public(),
        "pushKey": key,
    })


@app.post("/api/push/subscribe")
def push_subscribe():
    sub = (request.get_json(silent=True) or {}).get("subscription") or {}
    keys = sub.get("keys") or {}
    endpoint, p256dh, auth = (str(sub.get("endpoint") or ""), str(keys.get("p256dh") or ""),
                              str(keys.get("auth") or ""))
    b64 = r"[A-Za-z0-9_-]{10,200}={0,2}"
    if (len(endpoint) > 700 or not push_host_ok(endpoint)
            or not re.fullmatch(b64, p256dh) or not re.fullmatch(b64, auth)):
        return bad("That notification setup isn't one we can use.")
    con = db()
    known = con.execute("SELECT 1 FROM subs WHERE endpoint = ?", (endpoint,)).fetchone()
    if not known and con.execute("SELECT COUNT(*) FROM subs").fetchone()[0] >= MAX_SUBS:
        return bad("Too many phones are signed up for alerts.", 429)
    con.execute("INSERT INTO subs (endpoint, p256dh, auth, created) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(endpoint) DO UPDATE SET p256dh = excluded.p256dh, auth = excluded.auth",
                (endpoint, p256dh, auth, now_ms()))
    con.commit()
    return ok()


@app.post("/api/push/unsubscribe")
def push_unsubscribe():
    endpoint = str((request.get_json(silent=True) or {}).get("endpoint") or "")
    db().execute("DELETE FROM subs WHERE endpoint = ?", (endpoint,))
    db().commit()
    return ok()


@app.get("/api/tick")
def tick():
    """Releases any clue that is due. Anyone may call it (it only does what the clock says), so a
    free uptime pinger can hit it every minute to keep scheduled clues on time."""
    release_due()
    return ok()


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
    release_due()
    rows = clue_rows()
    order = {r["id"]: i + 1 for i, r in enumerate(
        sorted((r for r in rows if r["sent_at"]), key=lambda r: (r["sent_at"], r["id"])))}
    every, nxt = auto_settings()
    return jsonify({
        "auto": {"every": every, "next": nxt if every else None},
        "clues": [clue_json(r, order.get(r["id"])) for r in rows],
        "push": {"lib": PUSH_LIB, "subs": db().execute("SELECT COUNT(*) FROM subs").fetchone()[0],
                 "error": push_error()},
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


def parse_send_at(value):
    """Epoch milliseconds, or None for 'I'll send it by hand'. Raises ValueError with a message for the organiser."""
    if value in (None, ""):
        return None
    try:
        t = int(value)
    except (TypeError, ValueError):
        raise ValueError("That time didn't make sense.")
    if t < now_ms() - 60_000:
        raise ValueError("That time has already passed. Use Send now instead.")
    return t


@app.post("/api/admin/clue")
def admin_add_clue():
    body = request.get_json(silent=True) or {}
    text = clean_text(body.get("text"), MAX_CLUE)
    if not text and not body.get("photo"):
        return bad("A clue needs some words, a picture, or both.")
    try:
        send_at = parse_send_at(body.get("send_at"))
        photo_name = save_photo(body["photo"], body.get("thumb")) if body.get("photo") else None
    except ValueError as e:
        return bad(str(e))
    con = db()
    sort = (con.execute("SELECT MAX(sort) FROM clues").fetchone()[0] or 0) + 1
    cur = con.execute("INSERT INTO clues (sort, text, photo, send_at, created) VALUES (?, ?, ?, ?, ?)",
                      (sort, text, photo_name, send_at, now_ms()))
    con.commit()
    return ok(id=cur.lastrowid)


@app.post("/api/admin/clue/<int:cid>")
def admin_edit_clue(cid):
    body = request.get_json(silent=True) or {}
    con = db()
    row = con.execute("SELECT * FROM clues WHERE id = ?", (cid,)).fetchone()
    if not row:
        return bad("Unknown clue.", 404)
    if body.get("delete"):
        con.execute("DELETE FROM clues WHERE id = ?", (cid,))
        con.commit()
        remove_photo(row["photo"])
        return ok()
    if body.get("send"):
        return ok(sent=release(cid))
    if body.get("hide"):  # take a released clue back off guests' phones (handy for a rehearsal)
        con.execute("UPDATE clues SET sent_at = NULL, ok_n = 0, fail_n = 0 WHERE id = ?", (cid,))
        con.commit()
        return ok()
    if body.get("move") in ("up", "down"):
        # Only clues still waiting can be reordered, and they swap with the nearest waiting clue (released
        # clues are shown in their own list, so stepping over them would look like nothing happened).
        if not row["sent_at"]:
            rows = clue_rows()
            waiting = [r["id"] for r in rows if not r["sent_at"]]
            i = waiting.index(cid)
            j = i - 1 if body["move"] == "up" else i + 1
            if 0 <= j < len(waiting):
                order = [r["id"] for r in rows]  # swap their places, then renumber, so equal sorts can't tangle
                x, y = order.index(waiting[i]), order.index(waiting[j])
                order[x], order[y] = order[y], order[x]
                for k, rid in enumerate(order):
                    con.execute("UPDATE clues SET sort = ? WHERE id = ?", (k + 1, rid))
                con.commit()
        return ok()

    text = clean_text(body["text"], MAX_CLUE) if "text" in body else row["text"]
    photo, new_photo = row["photo"], None
    try:
        if body.get("photo"):
            new_photo = save_photo(body["photo"], body.get("thumb"))
            photo = new_photo
        elif body.get("remove_photo"):
            photo = None
        send_at = row["send_at"]
        if "send_at" in body and not row["sent_at"]:
            send_at = parse_send_at(body.get("send_at"))
    except ValueError as e:
        return bad(str(e))
    if not text and not photo:
        remove_photo(new_photo)
        return bad("A clue needs some words, a picture, or both.")
    con.execute("UPDATE clues SET text = ?, photo = ?, send_at = ? WHERE id = ?", (text, photo, send_at, cid))
    con.commit()
    if photo != row["photo"]:
        remove_photo(row["photo"])
    return ok()


@app.post("/api/admin/hunt/next")
def admin_next_clue():
    r = db().execute("SELECT id FROM clues WHERE sent_at IS NULL ORDER BY sort, id LIMIT 1").fetchone()
    if not r:
        return bad("Every clue has already been sent.", 409)
    release(r["id"])
    return ok()


@app.post("/api/admin/hunt/auto")
def admin_auto_clues():
    """Start (every = minutes) or stop (every = 0) sending a clue every N minutes. The first one goes out N minutes from now."""
    try:
        every = int((request.get_json(silent=True) or {}).get("every"))
    except (TypeError, ValueError):
        return bad("Pick how many minutes between clues.")
    if every < 0 or every > 240:
        return bad("Choose between 1 and 240 minutes.")
    if every and not db().execute("SELECT 1 FROM clues WHERE sent_at IS NULL AND send_at IS NULL").fetchone():
        return bad("There are no unsent clues left to send automatically.", 409)
    set_meta("auto_every", every)
    set_meta("auto_next", now_ms() + every * 60_000 if every else 0)
    db().commit()
    return ok()


@app.post("/api/admin/hunt/reset")
def admin_reset_hunt():
    """Hide every clue again so the hunt can be run once more. Clues and phone sign-ups are kept."""
    db().execute("UPDATE clues SET sent_at = NULL, ok_n = 0, fail_n = 0")
    db().commit()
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
