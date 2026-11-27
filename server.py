import os, re, secrets, sqlite3, threading, time
import requests
from dotenv import load_dotenv
from flask import Flask, jsonify, request, session, send_from_directory
from werkzeug.security import generate_password_hash, check_password_hash

BASE = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(BASE, ".env"))


def env(name, default=""):
    return os.getenv(name, default).strip().strip("\"'")


def clean_token(t):
    t = t.strip().strip("\"'")
    if t.upper().startswith("BOT_TOKEN="):
        t = t.split("=", 1)[1].strip().strip("\"'")
    if t.lower().startswith("bot") and t[3:4].isdigit():
        t = t[3:]
    return t


BOT_TOKEN = clean_token(env("BOT_TOKEN"))
GEMINI_KEY = env("GEMINI_API_KEY")
GEMINI_MODEL = env("GEMINI_MODEL", "gemini-2.5-flash")
DB = os.path.join(BASE, "users.db")
TG = f"https://api.telegram.org/bot{BOT_TOKEN}"
TOKEN_OK = bool(BOT_TOKEN) and "bu_yerga" not in BOT_TOKEN

app = Flask(__name__)
app.secret_key = env("SECRET_KEY") or secrets.token_hex(16)
BOT_USER = ""
BOT_ERR = ""
print("BOT_TOKEN:", "topildi" if TOKEN_OK else "TOPILMADI", "| GEMINI_API_KEY:",
      "topildi" if GEMINI_KEY else "TOPILMADI", flush=True)


def db():
    c = sqlite3.connect(DB)
    c.row_factory = sqlite3.Row
    return c


with db() as c:
    c.execute("""CREATE TABLE IF NOT EXISTS users(
        id INTEGER PRIMARY KEY, fname TEXT, lname TEXT, username TEXT UNIQUE,
        phone TEXT, pw TEXT, verified INTEGER DEFAULT 0, tg_token TEXT,
        chat_id TEXT, code TEXT, code_exp REAL, attempts INTEGER DEFAULT 0)""")


def tg(method, **data):
    try:
        return requests.post(f"{TG}/{method}", json=data, timeout=35).json()
    except (requests.RequestException, ValueError) as e:
        return {"ok": False, "error": str(e).replace(BOT_TOKEN, "***")[:200]}


def handle_start(chat, token):
    with db() as c:
        u = c.execute("SELECT * FROM users WHERE tg_token=? AND verified=0", (token,)).fetchone()
        if not u:
            tg("sendMessage", chat_id=chat, text="Havola eskirgan. Saytdan qaytadan ro'yxatdan o'ting.")
            return
        code = f"{secrets.randbelow(10**6):06d}"
        c.execute("UPDATE users SET chat_id=?, code=?, code_exp=?, attempts=0 WHERE id=?",
                  (str(chat), code, time.time() + 600, u["id"]))
    tg("sendMessage", chat_id=chat,
       text=f"Salom, {u['fname']}! Tasdiqlash kodingiz: {code}\nKod 10 daqiqa amal qiladi. Uni saytga kiriting.")


POLL_THREAD = None


def get_me():
    """Bot nomini Telegramdan oladi. Xato bo'lsa, sababini BOT_ERR ga yozadi."""
    global BOT_USER, BOT_ERR
    try:
        res = requests.get(f"{TG}/getMe", timeout=10).json()
    except (requests.RequestException, ValueError) as e:
        res = {"ok": False, "error": str(e).replace(BOT_TOKEN, "***")[:200]}
    BOT_USER = (res.get("result") or {}).get("username", "")
    if BOT_USER:
        BOT_ERR = ""
    else:
        BOT_ERR = f"{res.get('error_code', '')} {res.get('description') or res.get('error', '')}".strip()
        print("Telegram getMe xatosi:", BOT_ERR, flush=True)
    return BOT_USER


def poll():
    while not get_me():
        time.sleep(5)
    print("Bot ishga tushdi: @" + BOT_USER, flush=True)
    offset = 0
    while True:
        r = tg("getUpdates", offset=offset, timeout=25)
        if not r.get("ok"):
            print("getUpdates xatosi:", r, flush=True)
            time.sleep(5)
            continue
        for u in r["result"]:
            offset = u["update_id"] + 1
            m = u.get("message") or {}
            text, chat = m.get("text", ""), (m.get("chat") or {}).get("id")
            if not chat or not text.startswith("/start"):
                continue
            parts = text.split()
            if len(parts) > 1:
                handle_start(chat, parts[1])
            else:
                tg("sendMessage", chat_id=chat,
                   text="Salom! Saytda ro'yxatdan o'tishni boshlang va u yerdagi tugmani bosing.")


def start_poller():
    global POLL_THREAD
    if TOKEN_OK and (POLL_THREAD is None or not POLL_THREAD.is_alive()):
        POLL_THREAD = threading.Thread(target=poll, daemon=True)
        POLL_THREAD.start()


start_poller()


def err(msg, code=400):
    return jsonify(ok=False, error=msg), code


def current():
    uid = session.get("uid")
    if not uid:
        return None
    with db() as c:
        return c.execute("SELECT * FROM users WHERE id=? AND verified=1", (uid,)).fetchone()


def public(u):
    return {"fname": u["fname"], "lname": u["lname"], "username": u["username"], "phone": u["phone"]}


@app.route("/")
def home():
    for folder in (os.path.join(BASE, "static"), BASE):
        if os.path.exists(os.path.join(folder, "index.html")):
            return send_from_directory(folder, "index.html")
    return "index.html topilmadi", 404


@app.get("/api/status")
def status():
    return jsonify(bot_token_set=TOKEN_OK, bot_username=BOT_USER, bot_error=BOT_ERR,
                   poller_alive=bool(POLL_THREAD and POLL_THREAD.is_alive()),
                   token_length=len(BOT_TOKEN), token_has_colon=":" in BOT_TOKEN,
                   gemini_key_set=bool(GEMINI_KEY))


@app.post("/api/register")
def register():
    d = request.get_json(silent=True) or {}
    f = {k: str(d.get(k, "")).strip() for k in ("fname", "lname", "username", "phone", "password")}
    if not all(f.values()):
        return err("Barcha maydonlarni to'ldiring.")
    f["username"] = f["username"].lower()
    f["phone"] = f["phone"].replace(" ", "")
    if not re.fullmatch(r"[a-z0-9_]{3,20}", f["username"]):
        return err("Username 3-20 ta belgi: lotin harflari, raqam yoki _ bo'lsin.")
    if not re.fullmatch(r"\+?\d{9,15}", f["phone"]):
        return err("Telefon raqamini to'g'ri kiriting (masalan, +998901234567).")
    if len(f["password"]) < 6:
        return err("Parol kamida 6 belgidan iborat bo'lsin.")
    if not TOKEN_OK:
        return err("BOT_TOKEN topilmadi. Render, Environment bo'limiga BOT_TOKEN qo'shing.", 500)
    if not BOT_USER:
        get_me()
        start_poller()
    if not BOT_USER:
        return err(f"Telegram botga ulanib bo'lmadi: {BOT_ERR or 'javob yoq'}", 500)
    with db() as c:
        old = c.execute("SELECT verified FROM users WHERE username=?", (f["username"],)).fetchone()
        if old and old["verified"]:
            return err("Bu username band.", 409)
        c.execute("DELETE FROM users WHERE username=? AND verified=0", (f["username"],))
        tok = secrets.token_urlsafe(8)
        c.execute("INSERT INTO users(fname,lname,username,phone,pw,tg_token) VALUES(?,?,?,?,?,?)",
                  (f["fname"][:50], f["lname"][:50], f["username"], f["phone"],
                   generate_password_hash(f["password"]), tok))
    return jsonify(ok=True, username=f["username"], link=f"https://t.me/{BOT_USER}?start={tok}")


@app.post("/api/verify")
def verify():
    d = request.get_json(silent=True) or {}
    username, code = str(d.get("username", "")).lower(), str(d.get("code", "")).strip()
    with db() as c:
        u = c.execute("SELECT * FROM users WHERE username=? AND verified=0", (username,)).fetchone()
        if not u or not u["code"]:
            return err("Avval Telegram botda tugmani bosib, kod oling.")
        if u["attempts"] >= 5 or time.time() > u["code_exp"]:
            return err("Kod eskirgan. Qaytadan ro'yxatdan o'ting.")
        if code != u["code"]:
            c.execute("UPDATE users SET attempts=attempts+1 WHERE id=?", (u["id"],))
            return err("Kod noto'g'ri.")
        c.execute("UPDATE users SET verified=1, code=NULL WHERE id=?", (u["id"],))
    session["uid"] = u["id"]
    return jsonify(ok=True, user=public(u))


@app.post("/api/login")
def login():
    d = request.get_json(silent=True) or {}
    with db() as c:
        u = c.execute("SELECT * FROM users WHERE username=? AND verified=1",
                      (str(d.get("username", "")).strip().lower(),)).fetchone()
    if not u or not check_password_hash(u["pw"], str(d.get("password", ""))):
        return err("Username yoki parol noto'g'ri.", 401)
    session["uid"] = u["id"]
    return jsonify(ok=True, user=public(u))


@app.get("/api/me")
def me():
    u = current()
    return jsonify(ok=True, user=public(u)) if u else err("Kirmagansiz.", 401)


@app.post("/api/logout")
def logout():
    session.clear()
    return jsonify(ok=True)


@app.post("/api/chat")
def chat():
    u = current()
    if not u:
        return err("Avval tizimga kiring.", 401)
    if not GEMINI_KEY or "bu_yerga" in GEMINI_KEY:
        return err("GEMINI_API_KEY topilmadi. Render, Environment bo'limiga qo'shing.", 500)
    msgs = (request.get_json(silent=True) or {}).get("messages", [])[-12:]
    contents = [{"role": "user" if m.get("role") == "user" else "model",
                 "parts": [{"text": str(m.get("text", ""))[:2000]}]} for m in msgs]
    while contents and contents[0]["role"] != "user":
        contents.pop(0)
    if not contents:
        return err("Savol yozing.")
    system = (f"Sen ish qidiruvchilarga yordam beradigan AI yordamchisan. Foydalanuvchi: {u['fname']} {u['lname']}. "
              "O'zbek tilida, qisqa va aniq javob ber. Mavzular: ish topish, rezyume, suhbatga tayyorlanish, kasb tanlash. "
              "Aniq vakansiya yoki maosh haqida bilmasang, o'ylab topma.")
    try:
        r = requests.post(
            f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent",
            headers={"x-goog-api-key": GEMINI_KEY},
            json={"systemInstruction": {"parts": [{"text": system}]}, "contents": contents}, timeout=40)
        text = r.json()["candidates"][0]["content"]["parts"][0]["text"]
        return jsonify(ok=True, text=text)
    except (requests.RequestException, KeyError, IndexError, ValueError):
        return err("AI javob bera olmadi. Gemini kalitini va model nomini tekshiring.", 502)


if __name__ == "__main__":
    app.run(port=5000, debug=False)
