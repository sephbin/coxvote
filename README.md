# Cox Goes Coastal: dress-up vote

A small Flask app for the dress-up competition at the Cox end-of-year party.
Guests scan a QR code, see a photo of each entrant and tap their favourite.
The organisers run everything from `/admin` on their phones (anyone with the PIN can help).

## Pages

| Page | Who | What |
|---|---|---|
| `/` | Guests | Vote. This is what the QR code opens. One vote per category per phone, and they can change it. |
| `/admin` | Organisers and helpers | Add entrants with a photo, open and close voting, see live results, reveal winners. Needs the PIN. |
| `/screen` | TV or laptop | Big QR code and a live leaderboard. Needs the PIN. |
| `/poster` | Print | A4 poster with the QR code. |

## Treasure hunt

Organisers write clues in `/admin` under **Treasure hunt**. A clue is words, a picture, or both. Release them one at a time with **Send next clue** / **Send now**, give a clue its own time, or turn on **Send a clue automatically every N minutes** and the next unsent clue goes out each interval (clues with their own time are skipped, and it stops after the last one). Guests see released clues, with the time each was released, on the **Treasure hunt** tab of the voting page; a badge on the tab counts clues they haven't looked at yet. The voting page has three folder-style tabs: **Intro** (how to vote, and the alerts note), **Costume vote** and **Treasure hunt**. `/admin` has the same two tabs: **Costume voting** and **Treasure hunt**.

**Alerts.** Guests who tap **Turn on clue alerts** get a phone notification when a clue is released (web push, sent with `pywebpush`). The voting page keeps a note at the top of the hunt until alerts are on, and explains what to do if notifications were blocked or the browser can't do them. Without `pywebpush`, or without alerts, clues still appear on the page by themselves within about 15 seconds.

- **iPhone/iPad:** Apple only allows alerts for a page added to the Home Screen (Share, then Add to Home Screen). The page tells guests this. The Home Screen copy keeps its own storage, so it may not remember a vote cast earlier in Safari.
- **Alerts are sent from the server to Google, Mozilla and Apple's push services.** On a free PythonAnywhere account outbound requests are limited to an allow-list, so check that alerts actually arrive. `/admin` shows how many phones each clue reached and the last error.
- **Timed clues and the every-N-minutes timer** are released when someone's phone (admin or guest) checks in, which is every few seconds at a party. To make it independent of that, point a free uptime pinger at `https://USERNAME.pythonanywhere.com/api/tick` every minute.
- `data/vapid_private.pem` is this server's push identity, created on first run. Keep it with the rest of `data/`: deleting it signs everyone out of alerts.

## Deploy on PythonAnywhere

1. **Upload:** on the Files tab, upload `coxvote.zip` to your home folder. Open a Bash console and run `unzip coxvote.zip`.
2. **Web app:** on the Web tab, choose Add a new web app, then Manual configuration, then Python 3.10 or newer.
3. **WSGI file:** open the WSGI configuration file link on the Web tab, delete what is there, and paste in `wsgi_example.py`. Change `USERNAME` and the PIN.
4. **Static files (optional):** add URL `/static/` with directory `/home/USERNAME/coxvote/static`.
5. **HTTPS:** tick Force HTTPS on the Web tab.
6. **Reload** the web app and open `https://USERNAME.pythonanywhere.com/admin`.

Flask is already installed on PythonAnywhere. The QR library (segno) is bundled in the `segno` folder. For treasure hunt alerts, also run `pip install --user pywebpush` in a Bash console and reload (without it, everything else still works).

The QR code always points at the address the app is running on, so it works on any domain without changes.

## Data

Everything lives in `data/` (created on first run): `vote.db` (SQLite), `photos/` (entrants and clue pictures) and `vapid_private.pem`.
To wipe it all, use Settings > Start over on `/admin`, or delete the `data` folder and reload.

## Run locally

```
pip install -r requirements.txt
ADMIN_PIN=1234 flask --app app run
```
