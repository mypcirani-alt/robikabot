# نسخه کامل و بدون حذف هیچ قابلیت — فقط اضافه شدن شماره کارت
# admin_chek.py

import os
import io
import json
import sqlite3
import requests
from flask import Flask, render_template_string, request, redirect, send_file
from dotenv import load_dotenv
from datetime import datetime, timezone

###############################
#   تنظیمات اولیه
###############################
load_dotenv()

DB_PATH = os.getenv("DB_PATH", "fftrade.db")
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
API_BASE = f"https://botapi.rubika.ir/v3/{BOT_TOKEN}/"
PAYMENTS_FILE = os.path.join(os.path.dirname(__file__), "payments.json")
HOST = "0.0.0.0"
PORT = int(os.getenv("ADMIN_PORT", "5000"))

# اتصال به دیتابیس
conn = sqlite3.connect(DB_PATH, check_same_thread=False)
cur = conn.cursor()

###############################
#   اطمینان از وجود ستون card_number
###############################

def ensure_card_column():
    cur.execute("PRAGMA table_info(listings)")
    cols = [col[1] for col in cur.fetchall()]

    # اگر neither card_number nor seller_card
    if "card_number" not in cols and "seller_card" not in cols:
        try:
            cur.execute("ALTER TABLE listings ADD COLUMN card_number TEXT")
            conn.commit()
            print("✔ ستون card_number ایجاد شد.")
        except Exception as e:
            print("خطا در ایجاد ستون card_number:", e)

    # اگر seller_card هست ولی card_number نیست
    elif "seller_card" in cols and "card_number" not in cols:
        try:
            cur.execute("ALTER TABLE listings ADD COLUMN card_number TEXT")
            cur.execute("UPDATE listings SET card_number = seller_card WHERE seller_card IS NOT NULL")
            conn.commit()
            print("🔁 seller_card → card_number منتقل شد.")
        except Exception as e:
            print("خطا در انتقال seller_card → card_number:", e)

ensure_card_column()

###############################
#   راه‌اندازی Flask
###############################
app = Flask(__name__)

###############################
#   ابزارهای کمکی
###############################

def load_payments():
    try:
        if os.path.exists(PAYMENTS_FILE):
            with open(PAYMENTS_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
    except:
        pass
    return {"payments": [], "approvals": []}

def save_payments(data):
    with open(PAYMENTS_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

def rubika_post(method, payload=None):
    url = API_BASE + method
    try:
        r = requests.post(url, json=payload or {}, timeout=15)
        return r.json()
    except:
        return {}

def get_file_url(file_id):
    if not file_id:
        return None
    resp = rubika_post("getFile", {"file_id": file_id})
    if not resp:
        return None
    return resp.get("download_url") or (resp.get("data") or {}).get("download_url")

# پردازش credential رمزگذاری‌شده

def parse_credentials(enc):
    enc = (enc or "").strip()
    separators = ["|", " | ", "¦", "｜", " |", "| "]

    for s in separators:
        enc = enc.replace(s, "|")

    parts = [p.strip() for p in enc.split("|")]

    email = ""
    pw = ""

    if len(parts) == 2:
        a, b = parts
        if "@" in a:
            email, pw = a, b
        else:
            email, pw = b, a
    elif len(parts) == 1:
        email = parts[0]
        pw = ""

    return email, pw

###############################
#   صفحه اصلی پنل
###############################

@app.route("/")
def index():
    cur.execute("SELECT id, seller_id, game, title, price, status, created_at FROM listings ORDER BY id DESC")
    listings = cur.fetchall()

    payments = load_payments()
    waiting = [p for p in payments["payments"] if p.get("status") in ("paid_wait_admin", "pending_file")]

    class P: pass
    waiting_objs = []
    for p in waiting:
        obj = P()
        for k, v in p.items(): setattr(obj, k, v)
        waiting_objs.append(obj)

    template = """
    <!doctype html>
    <meta charset='utf-8'>
    <h2>📌 آگهی‌ها</h2>
    <table border='1' cellpadding='6'>
    <tr><th>ID</th><th>فروشنده</th><th>بازی</th><th>عنوان</th><th>قیمت</th><th>وضعیت</th><th>عملیات</th></tr>
    {% for l in listings %}
      <tr>
        <td>{{l[0]}}</td>
        <td>{{l[1]}}</td>
        <td>{{l[2]}}</td>
        <td>{{l[3]}}</td>
        <td>{{l[4]}}</td>
        <td>{{l[5]}}</td>
        <td>
          <a href='/listing/{{l[0]}}'>بازدید</a>
          {% if l[5] in ['pending_admin','pending_approve'] %}
          | <a href='/approve_listing/{{l[0]}}'>تایید</a> | <a href='/reject_listing/{{l[0]}}'>رد</a>
          {% endif %}
        </td>
      </tr>
    {% endfor %}
    </table>

    <h2>🧾 فیش‌های منتظر تایید</h2>
    <table border='1' cellpadding='6'>
    <tr><th>Deal</th><th>Buyer</th><th>Amount</th><th>Status</th><th>عملیات</th></tr>
    {% for p in waiting %}
      <tr>
        <td>{{p.deal_id}}</td>
        <td>{{p.buyer_id}}</td>
        <td>{{p.amount}}</td>
        <td>{{p.status}}</td>
        <td>
          {% if p.receipt_file_id %}
            <a href='/file_proxy/{{p.receipt_file_id}}' target='_blank'>مشاهده فیش</a> |
          {% endif %}
          <a href='/approve_payment/{{p.deal_id}}'>تایید</a> |
          <a href='/reject_payment/{{p.deal_id}}'>رد</a>
        </td>
      </tr>
    {% endfor %}
    </table>
    """

    return render_template_string(template, listings=listings, waiting=waiting_objs)

###############################
#   نمایش یک آگهی کامل + شماره کارت
###############################

@app.route("/listing/<int:lid>")
def listing_view(lid):
    cur.execute("SELECT id, seller_id, game, title, price, enc_credentials, seller_card, status, created_at FROM listings WHERE id=?", (lid,))
    r = cur.fetchone()
    if not r:
        return "آگهی یافت نشد", 404

    email, pw = parse_credentials(r[5])

    cur.execute("SELECT file_id FROM images WHERE listing_id=? ORDER BY id ASC", (lid,))
    imgs = [f"/file_proxy/{row[0]}" for row in cur.fetchall()]

    template = """
    <!doctype html><meta charset='utf-8'>
    <h2>آگهی {{r[0]}}</h2>
    <p>فروشنده: {{r[1]}} | وضعیت: {{r[7]}}</p>
    <p>بازی: {{r[2]}}</p>
    <p>عنوان: {{r[3]}}</p>
    <p>قیمت: {{r[4]}}</p>

    <p>ایمیل: <b>{{email}}</b></p>
    <p>رمز: <b>{{pw}}</b></p>

    <p>شماره کارت فروشنده: <b>{{r[6]}}</b></p>

    <h3>عکس‌ها</h3>
    {% for url in imgs %}
        <img src='{{url}}' style='max-width:380px'><br>
    {% endfor %}

    <br>
    {% if r[7]=='pending_admin' %}
        <a href='/approve_listing/{{r[0]}}'>تایید آگهی</a> |
        <a href='/reject_listing/{{r[0]}}'>رد آگهی</a>
    {% endif %}

    <br><a href='/'>بازگشت</a>
    """

    return render_template_string(template, r=r, email=email, pw=pw, imgs=imgs)

###############################
#   فایل پروکسی
###############################

@app.route("/file_proxy/<file_id>")
def file_proxy(file_id):
    url = get_file_url(file_id)
    if not url:
        return "فایل یافت نشد", 404
    try:
        r = requests.get(url, stream=True, timeout=20)
        r.raise_for_status()
        data = r.content
        content_type = r.headers.get("Content-Type", "application/octet-stream")
        return send_file(io.BytesIO(data), mimetype=content_type, download_name=f"{file_id}.jpg")
    except:
        return "خطا در دریافت فایل.", 500

###############################
#   تایید و رد آگهی
###############################

@app.route("/approve_listing/<int:lid>")
def approve_listing(lid):
    cur.execute("UPDATE listings SET status='available' WHERE id=?", (lid,))
    conn.commit()
    return redirect("/")

@app.route("/reject_listing/<int:lid>")
def reject_listing(lid):
    cur.execute("UPDATE listings SET status='rejected' WHERE id=?", (lid,))
    conn.commit()
    return redirect("/")

###############################
#   تایید و رد پرداخت
###############################

@app.route("/approve_payment/<int:deal_id>")
def approve_payment(deal_id):
    payments = load_payments()
    found = None
    for p in payments["payments"]:
        if p.get("deal_id") == deal_id:
            found = p
            break

    if not found:
        return "فیش پیدا نشد", 404

    cur.execute("UPDATE deals SET status='completed', payment_verified=1, updated_at=? WHERE id=?",
                (datetime.now(timezone.utc).isoformat(), deal_id))
    conn.commit()

    lid = found.get("listing_id")
    if lid:
        cur.execute("UPDATE listings SET status='sold' WHERE id=?", (lid,))
        conn.commit()

    found["status"] = "approved"
    found["approved_at"] = datetime.now(timezone.utc).isoformat()
    payments["approvals"].append({
        "deal_id": deal_id,
        "admin": "local",
        "time": datetime.now(timezone.utc).isoformat()
    })
    save_payments(payments)

    buyer = found.get("buyer_id")

    if lid:
        cur.execute("SELECT enc_credentials FROM listings WHERE id=?", (lid,))
        row = cur.fetchone()
        enc = row[0] if row else ""
        email, pw = parse_credentials(enc)

        try:
            rubika_post("sendMessage", {
                "chat_id": buyer,
                "text": f"✅ فیش شما تأیید شد.\nاطلاعات ورود اکانت:\nایمیل: {email}\nرمز: {pw} \n"
                "لطفا فیلم یا عکس لاگین در اکانت با اطلاعات خرید را به ایدی زیر ارسال کنید:@Adminbotff"
            })
        except:
            pass

    return redirect("/")

@app.route("/reject_payment/<int:deal_id>")
def reject_payment(deal_id):
    payments = load_payments()
    found = None
    for p in payments["payments"]:
        if p.get("deal_id") == deal_id:
            found = p
            break

    if not found:
        return "فیش پیدا نشد", 404

    found["status"] = "rejected"
    found["rejected_at"] = datetime.now(timezone.utc).isoformat()
    save_payments(payments)

    cur.execute("UPDATE deals SET status='payment_rejected', updated_at=? WHERE id=?",
                (datetime.now(timezone.utc).isoformat(), deal_id))
    conn.commit()

    return redirect("/")

###############################
#   اجرای پنل
###############################

if __name__ == "__main__":
    print(f"Admin panel running on http://{HOST}:{PORT}")
    app.run(host=HOST, port=PORT, debug=False, threaded=True)
