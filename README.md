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

## Deploy on PythonAnywhere

1. **Upload:** on the Files tab, upload `coxvote.zip` to your home folder. Open a Bash console and run `unzip coxvote.zip`.
2. **Web app:** on the Web tab, choose Add a new web app, then Manual configuration, then Python 3.10 or newer.
3. **WSGI file:** open the WSGI configuration file link on the Web tab, delete what is there, and paste in `wsgi_example.py`. Change `USERNAME` and the PIN.
4. **Static files (optional):** add URL `/static/` with directory `/home/USERNAME/coxvote/static`.
5. **HTTPS:** tick Force HTTPS on the Web tab.
6. **Reload** the web app and open `https://USERNAME.pythonanywhere.com/admin`.

Flask is already installed on PythonAnywhere. The QR library (segno) is bundled in the `segno` folder, so there's nothing to pip install.

The QR code always points at the address the app is running on, so it works on any domain without changes.

## Data

Everything lives in `data/` (created on first run): `vote.db` (SQLite) and `photos/`.
To wipe it all, use Settings > Start over on `/admin`, or delete the `data` folder and reload.

## Run locally

```
pip install flask
ADMIN_PIN=1234 flask --app app run
```
