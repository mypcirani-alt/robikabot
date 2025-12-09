#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
main_webhook.py
نسخه تبدیل‌شده به Webhook کامل
(بخش ۱)
"""

import os
import time
import json
import sqlite3
import requests
from datetime import datetime, timezone
from dotenv import load_dotenv

# اضافه‌شدن فلَسک برای وب‌هوک
from flask import Flask, request

# ---------- CONFIG ----------
load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
if not BOT_TOKEN:
    raise SystemExit("خطا: BOT_TOKEN را در فایل .env قرار بده.")

ADMIN_IDS = [s.strip() for s in (os.getenv("ADMIN_IDS", "") or "").split(",") if s.strip()]
ADMIN_ACCOUNT = os.getenv("ADMIN_ACCOUNT", "").strip()
DB_PATH = os.getenv("DB_PATH", "fftrade.db")

POLL_LIMIT = int(os.getenv("POLL_LIMIT", "30"))
COMMISSION = int(os.getenv("COMMISSION", "45000"))
API_BASE = f"https://botapi.rubika.ir/v3/{BOT_TOKEN}/"

PAYMENTS_FILE = os.path.join(os.path.dirname(__file__), "payments.json")
ENCRYPTION_KEY = os.getenv("ENCRYPTION_KEY", "").strip()

# هشدار رمزنگاری
try:
    from cryptography.fernet import Fernet
    HAS_CRYPTO = True
except Exception:
    HAS_CRYPTO = False

FERNET = None
if ENCRYPTION_KEY and HAS_CRYPTO:
    try:
        FERNET = Fernet(
            ENCRYPTION_KEY.encode()
            if isinstance(ENCRYPTION_KEY, str)
            else ENCRYPTION_KEY
        )
    except Exception as e:
        print("خطا در مقدار ENCRYPTION_KEY:", e)
        FERNET = None
elif ENCRYPTION_KEY and not HAS_CRYPTO:
    print("هشدار: ENCRYPTION_KEY تنظیم شده اما cryptography نصب نیست.")

# ---------- HELPERS ----------
def now_iso():
    return datetime.now(timezone.utc).isoformat()

def load_payments():
    try:
        if os.path.exists(PAYMENTS_FILE):
            return json.load(open(PAYMENTS_FILE, "r", encoding="utf-8"))
    except:
        pass
    return {"payments": [], "approvals": []}

def save_payments(data):
    try:
        with open(PAYMENTS_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except:
        pass

def encrypt_text(t: str):
    if not t:
        return t
    if FERNET:
        return FERNET.encrypt(t.encode()).decode()
    return t

def decrypt_text(t: str):
    if not t:
        return t
    if FERNET:
        try:
            return FERNET.decrypt(t.encode()).decode()
        except:
            return t
    return t

# ---------- Rubika HTTP ----------
def rubika_post(method, payload=None):
    url = API_BASE + method
    try:
        r = requests.post(url, json=payload or {}, timeout=20)
        return r.json()
    except:
        return {}

def send_message(chat_id, text):
    return rubika_post("sendMessage", {"chat_id": chat_id, "text": text})

def get_file_download_url(file_id):
    if not file_id:
        return None
    resp = rubika_post("getFile", {"file_id": file_id}) or {}
    data = resp.get("data") or resp
    if isinstance(data, dict):
        return data.get("download_url") or data.get("downloadUrl")
    return None

# ---------- Database ----------
def init_db(path):
    con = sqlite3.connect(path, check_same_thread=False)
    cur = con.cursor()
    cur.execute("""
    CREATE TABLE IF NOT EXISTS sessions (
        chat_id TEXT PRIMARY KEY,
        flow TEXT,
        state TEXT,
        data TEXT,
        updated_at TEXT
    )""")
    cur.execute("""
    CREATE TABLE IF NOT EXISTS listings (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        seller_id TEXT,
        game TEXT,
        title TEXT,
        price INTEGER,
        enc_credentials TEXT,
        seller_card TEXT,
        status TEXT,
        created_at TEXT
    )""")
    cur.execute("""
    CREATE TABLE IF NOT EXISTS images (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        listing_id INTEGER,
        file_id TEXT,
        created_at TEXT
    )""")
    cur.execute("""
    CREATE TABLE IF NOT EXISTS deals (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        listing_id INTEGER,
        seller_id TEXT,
        buyer_id TEXT,
        status TEXT,
        payment_code TEXT,
        payment_verified INTEGER DEFAULT 0,
        created_at TEXT,
        updated_at TEXT
    )""")
    con.commit()
    return con

conn = init_db(DB_PATH)
cur = conn.cursor()
# ---------- Session Helpers ----------
def start_session(chat_id, flow="sell_flow"):
    cur.execute(
        "REPLACE INTO sessions (chat_id, flow, state, data, updated_at) VALUES (?, ?, ?, ?, ?)",
        (chat_id, flow, "awaiting_game", json.dumps({}), now_iso())
    )
    conn.commit()

def get_session(chat_id):
    cur.execute("SELECT flow, state, data FROM sessions WHERE chat_id=?", (chat_id,))
    r = cur.fetchone()
    if not r:
        return None
    flow, state, data = r
    try:
        data = json.loads(data or "{}")
    except:
        data = {}
    return {"flow": flow, "state": state, "data": data}

def update_session(chat_id, state=None, field=None, value=None):
    cur.execute("SELECT data FROM sessions WHERE chat_id=?", (chat_id,))
    r = cur.fetchone()
    data = {}
    if r:
        try:
            data = json.loads(r[0] or "{}")
        except:
            data = {}

    if field:
        data[field] = value

    if state is None:
        cur.execute(
            "UPDATE sessions SET data=?, updated_at=? WHERE chat_id=?",
            (json.dumps(data), now_iso(), chat_id)
        )
    else:
        cur.execute(
            "UPDATE sessions SET state=?, data=?, updated_at=? WHERE chat_id=?",
            (state, json.dumps(data), now_iso(), chat_id)
        )
    conn.commit()

def end_session(chat_id):
    cur.execute("DELETE FROM sessions WHERE chat_id=?", (chat_id,))
    conn.commit()

# ---------- Admin Helpers ----------
def notify_admins(text):
    for a in ADMIN_IDS:
        try:
            send_message(a, text)
        except:
            pass

# ---------- NORMALIZE UPDATE (Webhook Version) ----------
def normalize_update(u):
    out = {
        "chat_id": None,
        "sender_id": None,
        "text": None,
        "file": None,
        "msg_id": None,
        "time": None
    }

    # NewMessage format
    if u.get("type") == "NewMessage":
        nm = u.get("new_message", {})

        out["chat_id"] = u.get("chat_id")
        out["sender_id"] = nm.get("sender_id")
        out["text"] = nm.get("text")

        try:
            out["msg_id"] = int(nm.get("message_id"))
        except:
            out["msg_id"] = None

        out["time"] = nm.get("time")

        if isinstance(nm.get("file"), dict):
            out["file"] = nm["file"]

        return out

    # StartedBot (وقتی کاربر ربات را استارت می‌کند)
    if u.get("type") == "StartedBot":
        out["chat_id"] = u.get("chat_id")
        out["text"] = "/start"
        out["msg_id"] = None
        return out

    return out
# ---------- Business Logic : TEXT HANDLER ----------
def handle_text(chat_id, sender_id, text):
    text = (text or "").strip()
    if not text:
        return

    # ---- جریان ثبت آگهی ----
    s = get_session(chat_id)
    if s:
        state = s["state"]
        data = s["data"]

        # انتخاب بازی
        if state == "awaiting_game":
            mapping = {
                "فری فایر": "Free Fire",
                "پابجی": "PUBG",
                "کالاف دیوتی": "Call of Duty",
                "کلش اف کلنز": "Clash of Clans"
            }
            g = text.lower()
            if g in mapping:
                game = mapping[g]
                update_session(chat_id, state="awaiting_title", field="game", value=game)
                send_message(chat_id, f"🎮 بازی انتخاب شد: {game}\nحالــا عنوان آگهی را وارد کن:")
            else:
                send_message(chat_id, "یکی از اینها را وارد کن:\nفری فایر\nپابجی\nکالاف دیوتی\nکلش اف کلنز")
            return

        # عنوان آگهی
        if state == "awaiting_title":
            update_session(chat_id, state="awaiting_price", field="title", value=text)
            send_message(chat_id, "✔️ عنوان ثبت شد. قیمت را وارد کن (فقط عدد):")
            return

        # قیمت
        if state == "awaiting_price":
            try:
                price = int(text.replace(",", "").replace(" ", ""))
            except:
                send_message(chat_id, "❌ قیمت نامعتبر است. فقط عدد بده.")
                return

            update_session(chat_id, state="awaiting_email", field="price", value=price)
            send_message(chat_id, "📧 ایمیل ورود را وارد کن:")
            return

        # ایمیل
        if state == "awaiting_email":
            update_session(chat_id, state="awaiting_password", field="email", value=text)
            send_message(chat_id, "🔑 رمز ورود را وارد کن:")
            return

        # رمز
        if state == "awaiting_password":
            data = get_session(chat_id)["data"]
            email = data.get("email")
            password = text
            full = f"{email}|{password}"
            enc = encrypt_text(full)

            update_session(chat_id, state="awaiting_card", field="password", value=enc)
            send_message(chat_id, "💳 شماره کارت خود را وارد کن:")
            return

        # شماره کارت
        if state == "awaiting_card":
            update_session(chat_id, state="awaiting_images", field="seller_card", value=text)
            send_message(chat_id, "📸 حالا حداقل ۲ عکس از اکانت ارسال کن:")
            return

        # عکس‌ها
        if state == "awaiting_images":
            send_message(chat_id, "در انتظار عکس‌ها هستم…")
            return

    # ------------------------------------------------------------------
    # ------------------ دستورات عمومی خارج از سشن ----------------------
    # ------------------------------------------------------------------

    lower = text.lower()

    # /start
    if lower in ("/start", "/شروع"):
        send_message(
            chat_id,
            "سلام 👋 به Free Trade Bot خوش اومدی.\n\n"
            "دستورات:\n"
            "🔹 /آگهی — ثبت آگهی\n"
            "🔹 /خرید — دیدن آگهی‌ها\n"
            "🔹 /مشاهده_<id> — دیدن جزئیات آگهی\n"
            "🔹 /قوانین — قوانین و اعتماد\n"
        )
        return

    # شروع آگهی
    if lower.startswith("/آگهی") or lower.startswith("/فروش"):
        start_session(chat_id)
        send_message(chat_id, "🎯 ثبت آگهی شروع شد.\nابتدا بازی را وارد کن:")
        return

    # قوانین
    if lower.startswith("/قوانین"):
        send_message(
            chat_id,
            "📜 قوانین و اعتماد:\n"
            "1) اطلاعات باید صحیح باشد.\n"
            "2) عکس فیش باید ارسال شود.\n"
            "3) ادمین پرداخت را تایید می‌کند.\n"
        )
        return

    # لیست خرید
    if lower.startswith("/خرید") and "_" not in text:
        cur.execute(
            "SELECT id, game, title, price FROM listings WHERE status='available' ORDER BY id DESC"
        )
        rows = cur.fetchall()
        if not rows:
            send_message(chat_id, "فعلاً آگهی‌ای موجود نیست.")
            return

        msg = "🛒 آگهی‌های موجود:\n\n"
        for r in rows:
            lid, game, title, price = r
            total = price + COMMISSION
            msg += f"ID:{lid} | {game} | {title} | {total:,} تومان\n"

        msg += "\nبرای خرید:\n/خرید_<id>"
        send_message(chat_id, msg)
        return

    # خرید آگهی مشخص — /خرید_12
    if lower.startswith("/خرید_"):
        try:
            lid = int(text.split("_")[1])
        except:
            send_message(chat_id, "فرمت درست: /خرید_12")
            return

        cur.execute("SELECT id, price, seller_id, status FROM listings WHERE id=?", (lid,))
        r = cur.fetchone()
        if not r or r[3] != "available":
            send_message(chat_id, "❌ آگهی موجود نیست.")
            return

        price = r[1]
        total = price + COMMISSION

        # ایجاد معامله
        cur.execute(
            "INSERT INTO deals (listing_id, seller_id, buyer_id, status, payment_code, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (lid, r[2], chat_id, "pending_payment", "", now_iso())
        )
        conn.commit()

        deal_id = cur.lastrowid
        payment_code = f"RF-{int(time.time())}-{deal_id}"

        cur.execute("UPDATE deals SET payment_code=? WHERE id=?", (payment_code, deal_id))
        conn.commit()

        payments = load_payments()
        payments["payments"].append({
            "deal_id": deal_id,
            "listing_id": lid,
            "buyer_id": chat_id,
            "amount": total,
            "commission": COMMISSION,
            "payment_code": payment_code,
            "receipt_file_id": None,
            "status": "pending_file",
            "created_at": now_iso(),
        })
        save_payments(payments)

        send_message(
            chat_id,
            f"💰 مبلغ {total:,} تومان را واریز کنید.\n"
            f"شماره کارت: 6104337723126338\n"
            f"کد پرداخت: {payment_code}\n"
            f"سپس عکس فیش را ارسال کنید."
        )

        notify_admins(f"🛒 خرید جدید: deal={deal_id}, listing={lid}")
        return

    # مشاهده آگهی — /مشاهده_10
    if lower.startswith("/مشاهده_"):
        try:
            lid = int(text.split("_")[1])
        except:
            send_message(chat_id, "فرمت درست: /مشاهده_12")
            return

        cur.execute(
            "SELECT id, game, title, price, status FROM listings WHERE id=?",
            (lid,)
        )
        r = cur.fetchone()

        if not r:
            send_message(chat_id, "آگهی پیدا نشد.")
            return

        msg = (
            f"آگهی ID:{r[0]}\n"
            f"🎮 بازی: {r[1]}\n"
            f"📌 عنوان: {r[2]}\n"
            f"💵 قیمت: {r[3]:,} تومان\n"
            f"وضعیت: {r[4]}"
        )
        send_message(chat_id, msg)

        # عکس‌ها
        cur.execute("SELECT file_id FROM images WHERE listing_id=?", (lid,))
        imgs = cur.fetchall()

        for im in imgs:
            fid = im[0]
            url = get_file_download_url(fid)
            if url:
                send_message(chat_id, f"📸 عکس:\n{url}")
            else:
                send_message(chat_id, f"file_id: {fid}")
        return

    # تأیید معامله (فقط ادمین)
    if lower.startswith("/تایید_"):
        if sender_id not in ADMIN_IDS:
            send_message(chat_id, "❌ شما ادمین نیستید.")
            return

        try:
            deal_id = int(text.split("_")[1])
        except:
            send_message(chat_id, "فرمت درست: /تایید_12")
            return

        cur.execute(
            "UPDATE deals SET status='completed', payment_verified=1, updated_at=? WHERE id=?",
            (now_iso(), deal_id)
        )
        conn.commit()

        cur.execute("SELECT listing_id, buyer_id, seller_id FROM deals WHERE id=?", (deal_id,))
        row = cur.fetchone()
        if row:
            lid, buyer, seller = row

            # رمزگذاری‌شده → رمزگشایی
            cur.execute("SELECT enc_credentials FROM listings WHERE id=?", (lid,))
            enc = cur.fetchone()[0]
            cred = decrypt_text(enc)

            send_message(buyer, f"🎉 پرداخت شما تایید شد.\nاطلاعات ورود:\n{cred}")
            send_message(seller, f"💰 اکانت شما فروش رفت! (ID={lid})")

            cur.execute("UPDATE listings SET status='sold' WHERE id=?", (lid,))
            conn.commit()

        send_message(chat_id, f"✔️ معامله {deal_id} تایید شد.")
        return

    # پیام‌های بی‌ربط
    send_message(chat_id, "❌ دستور نامعتبر.\nاز /start استفاده کن.")
    

# ---------- FILE HANDLER (عکس آگهی + عکس فیش) ----------
def handle_file(chat_id, sender_id, file):
    file_id = None

    if isinstance(file, dict):
        file_id = file.get("file_id") or file.get("fileId") or file.get("id")

    if not file_id:
        send_message(chat_id, "❌ فایل نامعتبر.")
        return

    # عکس آگهی
    s = get_session(chat_id)
    if s and s["state"] == "awaiting_images":
        data = s["data"]

        listing_id = data.get("tmp_listing_id")
        if not listing_id:
            # ایجاد آگهی
            cur.execute(
                "INSERT INTO listings (seller_id, game, title, price, enc_credentials, seller_card, status, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    chat_id,
                    data.get("game"),
                    data.get("title"),
                    data.get("price"),
                    data.get("password"),
                    data.get("seller_card"),
                    "pending_approve",
                    now_iso()
                )
            )
            conn.commit()
            listing_id = cur.lastrowid
            update_session(chat_id, field="tmp_listing_id", value=listing_id)

        cur.execute(
            "INSERT INTO images (listing_id, file_id, created_at) VALUES (?, ?, ?)",
            (listing_id, file_id, now_iso())
        )
        conn.commit()

        # شمارش عکس‌ها
        cur.execute("SELECT COUNT(*) FROM images WHERE listing_id=?", (listing_id,))
        count = cur.fetchone()[0]

        if count >= 2:
            send_message(chat_id, f"✔️ عکس‌ها دریافت شد! آگهی شما برای تایید ارسال شد. (ID={listing_id})")
            notify_admins(f"📢 آگهی جدید: listing={listing_id}, seller={chat_id}")
            end_session(chat_id)
        else:
            send_message(chat_id, f"📸 عکس {count}/2 دریافت شد، عکس بعدی را بفرست.")
        return

    # عکس فیش پرداخت
    cur.execute(
        "SELECT id FROM deals WHERE buyer_id=? AND status IN ('pending_payment','pending_file','paid_wait_admin') ORDER BY id DESC LIMIT 1",
        (chat_id,)
    )
    r = cur.fetchone()

    if r:
        deal_id = r[0]
        payments = load_payments()

        # پیدا کردن رکورد پرداخت
        p = None
        for i in payments["payments"]:
            if i["deal_id"] == deal_id:
                p = i
                break

        if p:
            p["receipt_file_id"] = file_id
            p["status"] = "paid_wait_admin"
        save_payments(payments)

        cur.execute(
            "UPDATE deals SET status='paid_wait_admin', payment_verified=0, updated_at=? WHERE id=?",
            (now_iso(), deal_id)
        )
        conn.commit()

        send_message(chat_id, "✔️ فیش دریافت شد. در انتظار تایید ادمین.")
        notify_admins(f"📌 فیش جدید برای deal {deal_id} ثبت شد.")
        return

    send_message(chat_id, "❌ این فایل در جریان فعلی استفاده نمی‌شود.")
# ============================================================
# ======================   WEBHOOK   ==========================
# ============================================================

if __name__ == "__main__":
    app = Flask(__name__)

    @app.post("/webhook")
    def webhook():
        # دریافت آپدیت از روبیکا
        update = request.json
        
        # نرمال‌سازی آپدیت
        norm = normalize_update(update)

        chat_id   = norm["chat_id"]
        sender_id = norm["sender_id"]
        text      = norm["text"]
        file      = norm["file"]

        if not chat_id:
            return {"ok": False}

        # مدیریت فایل
        if file:
            handle_file(chat_id, sender_id, file)

        # مدیریت متن
        elif text:
            handle_text(chat_id, sender_id, text)

        return {"ok": True}

    print("🚀 Webhook server is running on port 8080 ...")
    app.run(host="0.0.0.0", port=8080)
