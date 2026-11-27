"""ربات مدیریت تکالیف - Telegram (نسخه اصلاح‌شده)"""
import os, sqlite3, logging, html, io, re, random, asyncio
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import arabic_reshaper
try:
    from bidi import get_display            # python-bidi >= 0.5
except ImportError:                          # python-bidi قدیمی
    from bidi.algorithm import get_display
from reportlab.lib.pagesizes import A4
from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Spacer, Paragraph
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib import colors
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from telegram import (Update, InlineKeyboardButton as Btn, InlineKeyboardMarkup as Markup,
                      ReplyKeyboardMarkup as RKM, ReplyKeyboardRemove)
from telegram.constants import ParseMode
from telegram.error import BadRequest
from telegram.ext import (Application, CommandHandler, MessageHandler, CallbackQueryHandler,
                          ContextTypes, filters)

logging.basicConfig(level=logging.INFO)
BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def _load_env():
    """متغیرها را از فایل .env کنار ربات می‌خواند (این فایل روی گیت‌هاب نمی‌رود)"""
    p = os.path.join(BASE_DIR, ".env")
    if not os.path.exists(p):
        return
    with open(p, encoding="utf-8-sig") as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_env()
TOKEN = os.environ.get("BOT_TOKEN", "")
TEACHERS = {int(x) for x in os.environ.get("TEACHER_IDS", "").replace(" ", "").split(",") if x.isdigit()}
DB_PATH = os.environ.get("DB_PATH") or os.path.join(BASE_DIR, "homework.db")   # همیشه کنار فایل ربات
TZ = ZoneInfo("Asia/Tehran")
HTML = ParseMode.HTML
STICKERS = []  # file_id استیکرها را اینجا بگذار؛ با فرستادن استیکر به ربات (از حساب معلم) file_id را می‌گیری

CLASS_NAMES = ["المنتری 2 پسران", "المنتری 1 دختران", "بیسیک 3 پسران", "بیسیک 3 دختران", "بیسیک 2 دختران", "بیسیک 2 پسران"]

MAX_TITLE, MAX_DESC, MAX_NAME, MAX_CLASS = 100, 1000, 60, 40
PAGE_STUDENTS, PAGE_ASGN = 30, 8


def pick(*o):
    return random.choice(o)


# ---------- دکمه‌های کیبورد ----------
BTN_MY = "📚 تکلیف‌های من"; BTN_SEND = "📤 ارسال تکلیف"
BTN_CLS = "📚 کلاس‌ها"; BTN_STU = "👥 دانش‌آموزان"; BTN_ASG = "📋 تکالیف"; BTN_REP = "📊 گزارش"
BTN_OK = "✅ تایید"; BTN_RETRY = "✏️ عوض کردن"
CLOSE = [Btn("✖️ بستن", callback_data="p:home")]


def kb_student(): return RKM([[BTN_MY, BTN_SEND]], resize_keyboard=True)
def kb_teacher(): return RKM([[BTN_CLS, BTN_STU], [BTN_ASG, BTN_REP]], resize_keyboard=True)
def kb_confirm(): return RKM([[BTN_OK, BTN_RETRY]], resize_keyboard=True)


def kb_classes():
    names = [c["name"] for c in db("SELECT * FROM classes ORDER BY id")]
    return RKM([names[i:i + 2] for i in range(0, len(names), 2)], resize_keyboard=True)


# ---------- ابزارهای متن ----------
def e(x): return html.escape(str(x or ""))
def fa(x): return str(x).translate(str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹"))
def now_str(): return datetime.now(TZ).strftime("%Y-%m-%d %H:%M")
def is_teacher(uid): return uid in TEACHERS
MONTHS = ["فروردین", "اردیبهشت", "خرداد", "تیر", "مرداد", "شهریور", "مهر", "آبان", "آذر", "دی", "بهمن", "اسفند"]


def clip(lines, limit=3800):
    """لیست خط‌ها را طوری می‌چیند که از سقف طول پیام تلگرام رد نشود (بدون بریدن وسط HTML)"""
    out, size = [], 0
    for i, l in enumerate(lines):
        if size + len(l) + 1 > limit:
            out.append(f"… و {fa(len(lines) - i)} مورد دیگر")
            break
        out.append(l); size += len(l) + 1
    return "\n".join(out)


def pager(kb, page, total, per, prefix):
    nav = []
    if page > 0: nav.append(Btn("⬅️ قبلی", callback_data=f"{prefix}:{page - 1}"))
    if (page + 1) * per < total: nav.append(Btn("بعدی ➡️", callback_data=f"{prefix}:{page + 1}"))
    if nav: kb.append(nav)


# ---------- تاریخ شمسی ----------
def g2j(gy, gm, gd):
    g_d_m = [0, 31, 59, 90, 120, 151, 181, 212, 243, 273, 304, 334]
    gy2 = gy + 1 if gm > 2 else gy
    days = 355666 + 365 * gy + (gy2 + 3) // 4 - (gy2 + 99) // 100 + (gy2 + 399) // 400 + gd + g_d_m[gm - 1]
    jy = -1595 + 33 * (days // 12053); days %= 12053
    jy += 4 * (days // 1461); days %= 1461
    if days > 365:
        jy += (days - 1) // 365; days = (days - 1) % 365
    jm, jd = (1 + days // 31, 1 + days % 31) if days < 186 else (7 + (days - 186) // 30, 1 + (days - 186) % 30)
    return jy, jm, jd


def j2g(jy, jm, jd):
    jy += 1595
    days = -355668 + (365 * jy) + ((jy // 33) * 8) + (((jy % 33) + 3) // 4) + jd + ((jm - 1) * 31 if jm < 7 else ((jm - 7) * 30) + 186)
    gy = 400 * (days // 146097); days %= 146097
    if days > 36524:
        days -= 1; gy += 100 * (days // 36524); days %= 36524
        if days >= 365: days += 1
    gy += 4 * (days // 1461); days %= 1461
    if days > 365:
        gy += (days - 1) // 365; days = (days - 1) % 365
    gd = days + 1
    sal = [0, 31, 29 if (gy % 4 == 0 and gy % 100 != 0) or gy % 400 == 0 else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31]
    gm = 0
    while gm < 13 and gd > sal[gm]:
        gd -= sal[gm]; gm += 1
    return gy, gm, gd


def jnow():
    n = datetime.now(TZ); return g2j(n.year, n.month, n.day)
def jleap(y): return g2j(*j2g(y, 12, 30)) == (y, 12, 30)
def jdays(y, m): return 31 if m <= 6 else 30 if m <= 11 else (30 if jleap(y) else 29)


def j2s(y, m, d, h, i):
    gy, gm, gd = j2g(y, m, d); return f"{gy:04d}-{gm:02d}-{gd:02d} {h:02d}:{i:02d}"


def shamsi(s, with_time=True):
    if not s: return ""
    try:
        dt = datetime.strptime(s[:16], "%Y-%m-%d %H:%M")
    except ValueError:
        try:
            dt = datetime.strptime(s[:10], "%Y-%m-%d"); with_time = False
        except ValueError:
            return str(s)[:10]
    jy, jm, jd = g2j(dt.year, dt.month, dt.day)
    out = f"{jy}/{jm:02d}/{jd:02d}"
    if with_time: out += f" - {dt:%H:%M}"
    return out.translate(str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹"))


# ---------- دیتابیس ----------
def db(q, a=(), one=False, write=False, rc=False):
    con = sqlite3.connect(DB_PATH, timeout=10)
    try:
        con.row_factory = sqlite3.Row
        cur = con.execute(q, a)
        if write:
            con.commit()
            return cur.rowcount if rc else cur.lastrowid
        return cur.fetchone() if one else cur.fetchall()
    finally:
        con.close()


def init_db():
    db("CREATE TABLE IF NOT EXISTS classes(id INTEGER PRIMARY KEY,name TEXT)", write=True)
    db("CREATE TABLE IF NOT EXISTS students(user_id INTEGER PRIMARY KEY,name TEXT,class_id INTEGER,username TEXT)", write=True)
    db("CREATE TABLE IF NOT EXISTS assignments(id INTEGER PRIMARY KEY AUTOINCREMENT,class_id INTEGER,title TEXT,description TEXT,start_time TEXT,end_time TEXT,created_by INTEGER,created_at TEXT)", write=True)
    db("CREATE TABLE IF NOT EXISTS sessions(id INTEGER PRIMARY KEY AUTOINCREMENT,assignment_id INTEGER,user_id INTEGER,created_at TEXT,sent_at TEXT,status TEXT DEFAULT 'open')", write=True)
    db("CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY AUTOINCREMENT,session_id INTEGER,file_id TEXT,kind TEXT)", write=True)
    # مهاجرت: تکلیفی که دانش‌آموز «الان» رویش کار می‌کند
    if "current_session" not in [r["name"] for r in db("PRAGMA table_info(students)")]:
        db("ALTER TABLE students ADD COLUMN current_session INTEGER", write=True)
    db("CREATE INDEX IF NOT EXISTS ix_files_session ON files(session_id)", write=True)
    db("CREATE INDEX IF NOT EXISTS ix_sessions_asg ON sessions(assignment_id,status)", write=True)
    db("CREATE INDEX IF NOT EXISTS ix_sessions_user ON sessions(user_id,status)", write=True)
    # کلاس‌ها فقط در صورت نبودن ساخته می‌شوند (نام‌های تغییر‌یافته از پنل بازنویسی نمی‌شوند)
    for i, name in enumerate(CLASS_NAMES, 1):
        if db("SELECT 1 FROM classes WHERE id=?", (i,), one=True):
            db("UPDATE classes SET name=? WHERE id=? AND name=?", (name, i, f"سطح {i}"), write=True)
        else:
            db("INSERT INTO classes(id,name)VALUES(?,?)", (i, name), write=True)


def in_time_window(asgn):
    if not asgn: return False
    now = datetime.now(TZ)
    try:
        start = datetime.strptime(asgn["start_time"], "%Y-%m-%d %H:%M").replace(tzinfo=TZ)
        end = datetime.strptime(asgn["end_time"], "%Y-%m-%d %H:%M").replace(tzinfo=TZ)
        return start <= now <= end
    except (ValueError, TypeError, KeyError):
        return False


def current_session(uid):
    """جلسه بازی که دانش‌آموز آخر از همه انتخاب کرده (همراه زمان تکلیف)"""
    return db("SELECT se.*,a.title,a.start_time,a.end_time FROM students st "
              "JOIN sessions se ON se.id=st.current_session AND se.user_id=st.user_id "
              "JOIN assignments a ON a.id=se.assignment_id "
              "WHERE st.user_id=? AND se.status='open'", (uid,), one=True)


def set_current(uid, sid):
    db("UPDATE students SET current_session=? WHERE user_id=?", (sid, uid), write=True)


# ---------- ارسال رسانه ----------
SENDERS = {"photo": "send_photo", "document": "send_document", "video": "send_video",
           "voice": "send_voice", "audio": "send_audio", "video_note": "send_video_note"}


async def send_media(bot, chat_id, kind, fid, caption=None):
    fn = getattr(bot, SENDERS.get(kind, "send_document"))
    if kind == "video_note":
        await fn(chat_id, fid)
    else:
        await fn(chat_id, fid, caption=caption)


def extract_media(m):
    if m.photo: return m.photo[-1].file_id, "photo"
    if m.video: return m.video.file_id, "video"
    if m.voice: return m.voice.file_id, "voice"
    if m.audio: return m.audio.file_id, "audio"
    if m.video_note: return m.video_note.file_id, "video_note"
    if m.document: return m.document.file_id, "document"
    return None, None


async def sticker(bot, chat_id):
    if STICKERS:
        try: await bot.send_sticker(chat_id, random.choice(STICKERS))
        except Exception as ex: logging.warning(f"sticker failed: {ex}")


# ---------- صفحه‌های لیستی پنل معلم ----------
def v_classes(page=0):
    rows = db("SELECT * FROM classes ORDER BY id")
    kb = [[Btn(r["name"], callback_data=f"cl:{r['id']}")] for r in rows]; kb.append(CLOSE)
    return "📚 کلاس‌ها:", kb


def v_students(page=0):
    total = db("SELECT COUNT(*) c FROM students", one=True)["c"]
    rows = db("SELECT s.user_id,s.name,c.name cname FROM students s LEFT JOIN classes c ON c.id=s.class_id "
              "ORDER BY s.name LIMIT ? OFFSET ?", (PAGE_STUDENTS, page * PAGE_STUDENTS))
    kb = [[Btn(f"{r['name'][:30]} • {r['cname'] or '—'}", callback_data=f"st:{r['user_id']}")] for r in rows]
    pager(kb, page, total, PAGE_STUDENTS, "p:students"); kb.append(CLOSE)
    return f"👥 دانش‌آموزان ({fa(total)}):", kb


def v_asgn(page=0):
    total = db("SELECT COUNT(*) c FROM assignments", one=True)["c"]
    rows = db("SELECT a.id,a.title,c.name cname FROM assignments a LEFT JOIN classes c ON c.id=a.class_id "
              "ORDER BY a.id DESC LIMIT ? OFFSET ?", (PAGE_ASGN, page * PAGE_ASGN))
    kb = [[Btn(f"{r['title'][:20]} - {(r['cname'] or '—')[:18]}", callback_data=f"as:{r['id']}")] for r in rows]
    pager(kb, page, total, PAGE_ASGN, "p:asgn")
    kb.append([Btn("➕ تکلیف جدید", callback_data="as_new")]); kb.append(CLOSE)
    return "📋 تکالیف:", kb


def v_report(page=0):
    classes = db("SELECT * FROM classes ORDER BY id")
    kb = [[Btn(c["name"], callback_data=f"rep:{c['id']}")] for c in classes]; kb.append(CLOSE)
    return "گزارش کدام کلاس؟", kb


TEACHER_VIEWS = {BTN_CLS: v_classes, BTN_STU: v_students, BTN_ASG: v_asgn, BTN_REP: v_report}


# ---------- پیام‌های ارسال ----------
def send_ok(): return pick("🚀 تکلیف شما برای معلم ارسال شد. خسته نباشید 🌸", "✅ ارسال با موفقیت انجام شد. سپاس از شما 🌟", "تکلیف شما تحویل داده شد 📬 موفق باشید ✨")
def send_warn(): return "✅ تکلیف شما ثبت شد؛ اما ارسال فوری به معلم انجام نشد. معلم می‌تواند آن را از پنل ببیند 🌿"


def send_err(res):
    if res == "empty": return pick("هنوز فایلی ارسال نکرده‌اید 🙏 لطفاً ابتدا عکس یا فایل بفرستید", "فایلی دریافت نشده است 🌿 ابتدا تکلیف را ارسال کنید")
    if res == "closed": return "⏰ مهلت این تکلیف تمام شده است و دیگر امکان ارسال نیست 🙏"
    return pick("تکلیفی انتخاب نشده یا قبلاً ارسال شده است 🌿 از «📚 تکلیف‌های من» تکلیف را انتخاب کنید",
                "ابتدا از «📚 تکلیف‌های من» تکلیف مورد نظر را انتخاب کنید 🌸")


# ---------- دستورها ----------
async def start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id; ctx.user_data.clear()
    if is_teacher(uid):
        await update.message.reply_text(pick("سلام معلم گرامی، وقت بخیر 🌷\nبرای مدیریت تکالیف از دکمه‌های پایین استفاده کنید 👇", "سلام و خسته نباشید 🌿\nپنل مدیریت آماده است 👇", "درود، خوش آمدید 👋\nبرای مدیریت تکالیف از دکمه‌های پایین استفاده کنید"), reply_markup=kb_teacher())
        return
    st = db("SELECT * FROM students WHERE user_id=?", (uid,), one=True)
    if st:
        await update.message.reply_text(pick("سلام، خوش برگشتید 🌸", "سلام و وقت بخیر 👋 خوشحالیم که دوباره اینجایید", "درود 🌟 خوش آمدید"), reply_markup=kb_student())
        await show_student_menu(ctx, update.effective_chat.id, uid)
    else:
        ctx.user_data["reg"] = {}; ctx.user_data["step"] = "name"
        await update.message.reply_text(pick("سلام، خوش آمدید 🌸\nلطفاً نام و نام خانوادگی‌تان را بنویسید:", "سلام و وقت بخیر 👋\nبرای شروع، نام و نام خانوادگی‌تان را بفرستید:", "درود، به ربات تکالیف خوش آمدید 🌟\nلطفاً نام و نام خانوادگی‌تان را وارد کنید:"), reply_markup=ReplyKeyboardRemove())


async def on_text(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    uid, chat_id, text = update.effective_user.id, update.effective_chat.id, update.message.text.strip()
    step = ctx.user_data.get("step")
    teacher = is_teacher(uid)
    if step == "name" and not teacher:
        if not (2 <= len(text) <= MAX_NAME):
            await update.message.reply_text("لطفاً نام و نام خانوادگی را (بین ۲ تا ۶۰ حرف) بنویسید 🌸"); return
        ctx.user_data.setdefault("reg", {})["name"] = text; ctx.user_data["step"] = "class"
        await update.message.reply_text(pick("ممنون 🌸 حالا لطفاً کلاس خود را انتخاب کنید 👇", "خیلی خوب ✨ کلاس خودتان را از دکمه‌های پایین انتخاب کنید", "نام شما ثبت شد 🌟 لطفاً کلاستان را مشخص کنید 👇"), reply_markup=kb_classes())
    elif step == "class" and not teacher:
        c = db("SELECT * FROM classes WHERE name=?", (text,), one=True)
        if not c:
            await update.message.reply_text(pick("لطفاً یکی از کلاس‌های کیبورد را انتخاب کنید 🌸", "برای ادامه، کلاس خود را از دکمه‌های پایین انتخاب کنید 👇"), reply_markup=kb_classes()); return
        if "name" not in ctx.user_data.get("reg", {}):
            ctx.user_data["step"] = "name"
            await update.message.reply_text("لطفاً ابتدا نام و نام خانوادگی‌تان را بنویسید:", reply_markup=ReplyKeyboardRemove()); return
        ctx.user_data["reg"]["class_id"] = c["id"]; ctx.user_data["step"] = "confirm"
        await update.message.reply_text(f"👤 {e(ctx.user_data['reg']['name'])}\n🎓 کلاس: {e(c['name'])}\n\nاطلاعات بالا درست است؟ 🌸", reply_markup=kb_confirm(), parse_mode=HTML)
    elif step == "confirm" and not teacher:
        if text == BTN_OK and ctx.user_data.get("reg", {}).get("class_id"):
            r = ctx.user_data.pop("reg")
            old = db("SELECT 1 FROM students WHERE user_id=?", (uid,), one=True)
            if old:
                db("UPDATE students SET name=?,class_id=?,username=? WHERE user_id=?", (r["name"], r["class_id"], update.effective_user.username, uid), write=True)
            else:
                db("INSERT INTO students(user_id,name,class_id,username)VALUES(?,?,?,?)", (uid, r["name"], r["class_id"], update.effective_user.username), write=True)
            ctx.user_data.pop("step", None)
            await update.message.reply_text(pick("✅ ثبت‌نام شما با موفقیت انجام شد 🌟 خوش آمدید!", "تبریک 🎉 ثبت‌نام شما کامل شد. خوش آمدید 🌸", "ثبت‌نام انجام شد ✨ از همراهی شما خوشحالیم 💙"), reply_markup=kb_student())
            await sticker(ctx.bot, chat_id); await show_student_menu(ctx, chat_id, uid)
        elif text == BTN_RETRY:
            ctx.user_data["step"] = "class"
            await update.message.reply_text(pick("بسیار خوب، دوباره کلاس خود را انتخاب کنید 🔄", "اشکالی ندارد 🌿 لطفاً یک بار دیگر کلاس خود را انتخاب کنید:"), reply_markup=kb_classes())
        else:
            await update.message.reply_text("لطفاً یکی از دکمه‌های پایین را بزنید 🌸", reply_markup=kb_confirm())
    elif teacher and text in TEACHER_VIEWS:
        for k in ("step", "edit_field", "edit_aid", "new_asgn", "dt"): ctx.user_data.pop(k, None)
        t, kb = TEACHER_VIEWS[text]()
        await update.message.reply_text(t, reply_markup=Markup(kb), parse_mode=HTML)
    elif teacher and step in ("as_title", "as_desc"):
        na = ctx.user_data.setdefault("new_asgn", {})
        if "class_id" not in na:
            ctx.user_data.pop("step", None)
            await update.message.reply_text("مرحله گم شد. دوباره از «📋 تکالیف» شروع کنید."); return
        if step == "as_title":
            if len(text) > MAX_TITLE:
                await update.message.reply_text(f"عنوان حداکثر {fa(MAX_TITLE)} حرف باشد. دوباره بنویسید:"); return
            na["title"] = text; ctx.user_data["step"] = "as_desc"
            await update.message.reply_text(pick("📝 لطفاً توضیحات تکلیف را بنویسید (در صورت نداشتن، علامت - را بفرستید):", "✏️ توضیحات تکلیف چیست؟ (اگر ندارد، - بفرستید)"))
        else:
            if len(text) > MAX_DESC:
                await update.message.reply_text(f"توضیحات حداکثر {fa(MAX_DESC)} حرف باشد. کوتاه‌تر بنویسید:"); return
            na["description"] = "" if text == "-" else text; ctx.user_data["step"] = "as_dur"
            kb = [[Btn(f"{fa(n)} روز", callback_data=f"as_dur:{n}") for n in range(1, 6)], [Btn("⚙️ غیره (تنظیم دستی)", callback_data="as_dur:0")]]
            await update.message.reply_text(pick("⏳ مهلت تحویل چقدر باشد؟\n(تکلیف از همین الان شروع می‌شود)", "⏰ چند روز برای تحویل در نظر بگیریم؟\n(تکلیف از همین الان فعال می‌شود)"), reply_markup=Markup(kb))
    elif teacher and ctx.user_data.get("edit_field"):
        fld, tid = ctx.user_data["edit_field"], ctx.user_data.get("edit_aid")
        if fld == "class_name":
            if not (1 <= len(text) <= MAX_CLASS):
                await update.message.reply_text(f"نام کلاس باید بین ۱ تا {fa(MAX_CLASS)} حرف باشد. دوباره بنویس:"); return
            if db("SELECT 1 FROM classes WHERE name=? AND id!=?", (text, tid), one=True):
                await update.message.reply_text("کلاسی با این نام وجود دارد. نام دیگری بنویس:"); return
            db("UPDATE classes SET name=? WHERE id=?", (text, tid), write=True)
        elif fld == "title":
            if not (1 <= len(text) <= MAX_TITLE):
                await update.message.reply_text(f"عنوان باید بین ۱ تا {fa(MAX_TITLE)} حرف باشد. دوباره بنویس:"); return
            db("UPDATE assignments SET title=? WHERE id=?", (text, tid), write=True)
        elif fld == "description":
            if len(text) > MAX_DESC:
                await update.message.reply_text(f"توضیحات حداکثر {fa(MAX_DESC)} حرف باشد. کوتاه‌تر بنویس:"); return
            db("UPDATE assignments SET description=? WHERE id=?", ("" if text == "-" else text, tid), write=True)
        for k in ("edit_field", "edit_aid", "step"): ctx.user_data.pop(k, None)
        await update.message.reply_text(pick("✅ با موفقیت ذخیره شد.", "انجام شد 🌿 تغییرات ذخیره شد.", "✨ ذخیره شد."))
    elif text == BTN_MY:
        if not db("SELECT 1 FROM students WHERE user_id=?", (uid,), one=True):
            await update.message.reply_text(pick("لطفاً ابتدا ثبت‌نام کنید 🌸 برای شروع /start را بزنید", "برای استفاده از ربات، ابتدا /start را بزنید 🙏")); return
        await show_student_menu(ctx, chat_id, uid)
    elif text == BTN_SEND:
        if not db("SELECT 1 FROM students WHERE user_id=?", (uid,), one=True):
            await update.message.reply_text(pick("لطفاً ابتدا ثبت‌نام کنید 🌸 برای شروع /start را بزنید", "برای استفاده از ربات، ابتدا /start را بزنید 🙏")); return
        res = await do_send(ctx.bot, uid)
        if res in ("ok", "nodelivery"):
            await update.message.reply_text(send_ok() if res == "ok" else send_warn())
            await sticker(ctx.bot, chat_id)
        else:
            await update.message.reply_text(send_err(res))
    else:
        await update.message.reply_text(pick("برای شروع، لطفاً /start را بزنید 🌸", "متوجه نشدم 🙏 لطفاً با /start شروع کنید", "برای شروع دوباره /start را ارسال کنید 👋"))


async def show_student_menu(ctx, chat_id, uid):
    st = db("SELECT * FROM students WHERE user_id=?", (uid,), one=True)
    if not st: return
    asgns = db("SELECT * FROM assignments WHERE class_id=? ORDER BY id DESC LIMIT 5", (st["class_id"],))
    kb = []
    for a in asgns:
        status = "🔓" if in_time_window(a) else "🔒"
        kb.append([Btn(f"{status} {a['title'][:40]}", callback_data=f"a:{a['id']}")])
    if kb:
        await ctx.bot.send_message(chat_id, pick("📚 تکلیف‌های شما:\n(🔓 باز | 🔒 بسته)", "📖 این هم تکلیف‌های اخیر شما 🌸\n🔓 باز | 🔒 بسته", "✨ لطفاً تکلیف مورد نظر را انتخاب کنید:\n🔓 باز | 🔒 بسته"), reply_markup=Markup(kb))
    else:
        await ctx.bot.send_message(chat_id, pick("فعلاً تکلیفی برای شما ثبت نشده است 🌿", "در حال حاضر تکلیف جدیدی ندارید 🌸 خسته نباشید!"))


async def deliver(bot, tid, sess, files):
    """یک جلسه را برای یک معلم می‌فرستد؛ اگر پیام اصلی برسد True برمی‌گرداند"""
    msg = f"{pick('📥 تکلیف جدیدی دریافت شد', '🔔 یک دانش‌آموز تکلیف خود را ارسال کرد', '📬 تکلیف جدید دریافت شد')}\n👤 {e(sess['name'])}\n📚 تکلیف: {e(sess['title'])}\n🕒 {shamsi(sess['sent_at'])}\n"
    if sess["username"]: msg += f"🆔 @{e(sess['username'])}\n"
    msg += f"🎓 کلاس: {e(sess['cname'])}\n📎 {fa(len(files))} فایل"
    try:
        await bot.send_message(tid, msg, parse_mode=HTML)
    except Exception as ex:
        logging.warning(f"send to teacher {tid} failed: {ex}"); return False
    for f in files:
        try:
            await send_media(bot, tid, f["kind"], f["file_id"], caption=(sess["name"] or "")[:200])
        except Exception as ex:
            logging.warning(f"send file to teacher {tid} failed: {ex}")
    return True


async def do_send(bot, uid):
    sess = current_session(uid)
    if not sess: return "none"
    if not in_time_window(sess): return "closed"
    sid = sess["id"]
    files = db("SELECT * FROM files WHERE session_id=?", (sid,))
    if not files: return "empty"
    n = db("UPDATE sessions SET status='sent',sent_at=? WHERE id=? AND status='open'", (now_str(), sid), write=True, rc=True)
    if n == 0: return "none"   # دکمه دوبار زده شد
    set_current(uid, None)
    info = db("SELECT se.sent_at,a.title,st.name,st.username,c.name cname FROM sessions se "
              "JOIN assignments a ON a.id=se.assignment_id JOIN students st ON st.user_id=se.user_id "
              "LEFT JOIN classes c ON c.id=st.class_id WHERE se.id=?", (sid,), one=True)
    delivered = 0
    for tid in TEACHERS:
        if await deliver(bot, tid, info, files): delivered += 1
    return "ok" if delivered else "nodelivery"


# ---------- callback ها ----------
async def safe_answer(q, text=None):
    try:
        await q.answer(text, show_alert=bool(text))
    except BadRequest as ex:
        logging.warning(f"answer failed: {ex}")


async def show(q, text, kb=None):
    text = str(text)
    if len(text) > 4096:
        text = re.sub(r"&[#\w]*$", "", text[:4000])
    markup = Markup(kb) if kb else None
    try:
        await q.edit_message_text(text, reply_markup=markup, parse_mode=HTML)
    except BadRequest as ex:
        if "not modified" in str(ex).lower(): return
        logging.warning(f"edit failed: {ex}")
        try: await q.message.reply_text(text, reply_markup=markup, parse_mode=HTML)
        except Exception as ex2: logging.warning(f"fallback reply failed: {ex2}")


async def student_pick(q, uid, aid):
    """انتخاب تکلیف توسط دانش‌آموز. اگر هشدار لازم باشد متنش برگردانده می‌شود"""
    st = db("SELECT * FROM students WHERE user_id=?", (uid,), one=True)
    if not st:
        await q.message.reply_text(pick("لطفاً ابتدا ثبت‌نام کنید 🌸 برای شروع /start را بزنید", "برای استفاده از ربات، ابتدا /start را بزنید 🙏")); return None
    asgn = db("SELECT * FROM assignments WHERE id=?", (aid,), one=True)
    if not asgn or asgn["class_id"] != st["class_id"]:
        return "این تکلیف دیگر در دسترس نیست 🙏"
    if not in_time_window(asgn):
        return pick("⏰ بازه زمانی این تکلیف به پایان رسیده یا هنوز شروع نشده است", "🙏 در حال حاضر امکان ارسال برای این تکلیف وجود ندارد؛ بازه آن بسته است ⏳")
    sess = db("SELECT * FROM sessions WHERE assignment_id=? AND user_id=? AND status='open'", (aid, uid), one=True)
    sid = sess["id"] if sess else db("INSERT INTO sessions(assignment_id,user_id,created_at)VALUES(?,?,?)", (aid, uid, now_str()), write=True)
    set_current(uid, sid)
    n = db("SELECT COUNT(*) c FROM files WHERE session_id=?", (sid,), one=True)["c"]
    await show(q, f"📚 {e(asgn['title'])}\n{e(asgn['description'])}\n\n{pick('لطفاً عکس یا فایل تکلیف را ارسال کنید 📸', 'تکلیف خود را به صورت عکس، فایل یا ویس بفرستید 📎', 'منتظر دریافت تکلیف شما هستیم 🌸')}\n📦 تعداد فایل‌های دریافتی: {fa(n)}\n\nپس از ارسال همه فایل‌ها، دکمه «📤 ارسال تکلیف» را از کیبورد پایین بزنید 👇")
    return None


NOT_FOUND = "پیدا نشد (احتمالاً حذف شده است)."


def _page(d):
    parts = d.split(":")
    return int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0


async def on_cb(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    d, uid = q.data or "", q.from_user.id
    if q.message is None:
        await safe_answer(q); return
    chat_id = q.message.chat_id

    # فقط یک‌بار به هر callback پاسخ داده می‌شود (تلگرام پاسخ دوم را رد می‌کند)
    if d.startswith("a:"):
        alert = None
        try:
            alert = await student_pick(q, uid, int(d.split(":")[1]))
        finally:
            await safe_answer(q, alert)
        return
    await safe_answer(q)

    if not is_teacher(uid): return
    if d == "p:home":
        try: await q.message.delete()
        except Exception: pass
    elif d == "p:classes":
        t, kb = v_classes(); await show(q, t, kb)
    elif d.startswith("cl:"):
        cid = int(d.split(":")[1]); c = db("SELECT * FROM classes WHERE id=?", (cid,), one=True)
        if not c: await show(q, NOT_FOUND, [[Btn("⬅️ بازگشت", callback_data="p:classes")]]); return
        n = db("SELECT COUNT(*) c FROM students WHERE class_id=?", (cid,), one=True)["c"]
        kb = [[Btn("✏️ نام را عوض کن", callback_data=f"cl_edit:{cid}")], [Btn("⬅️ بازگشت", callback_data="p:classes")]]
        await show(q, f"🎓 {e(c['name'])}\n👥 دانش‌آموزان: {fa(n)}", kb)
    elif d.startswith("cl_edit:"):
        cid = int(d.split(":")[1])
        if not db("SELECT 1 FROM classes WHERE id=?", (cid,), one=True): await show(q, NOT_FOUND); return
        ctx.user_data["edit_field"] = "class_name"; ctx.user_data["edit_aid"] = cid; ctx.user_data["step"] = "edit"
        await show(q, "نام جدید کلاس را بنویس:")
    elif d.startswith("p:students"):
        t, kb = v_students(_page(d)); await show(q, t, kb)
    elif d.startswith("st:"):
        uid2 = int(d.split(":")[1]); st = db("SELECT * FROM students WHERE user_id=?", (uid2,), one=True)
        if not st: await show(q, NOT_FOUND, [[Btn("⬅️ دانش‌آموزان", callback_data="p:students")]]); return
        c = db("SELECT * FROM classes WHERE id=?", (st["class_id"],), one=True)
        n = db("SELECT COUNT(*) c FROM sessions WHERE user_id=? AND status='sent'", (uid2,), one=True)["c"]
        un = f"@{e(st['username'])}" if st["username"] else "ندارد"
        kb = [[Btn("📂 تکالیف", callback_data=f"st_asgn:{uid2}"), Btn("🗑 حذف", callback_data=f"st_del:{uid2}")], [Btn("⬅️ بازگشت", callback_data="p:students")]]
        await show(q, f"👤 {e(st['name'])}\n🎓 کلاس: {e(c['name'] if c else '—')}\n🆔 {un}\n📦 تکالیف ارسالی: {fa(n)}", kb)
    elif d.startswith("st_asgn:"):
        uid2 = int(d.split(":")[1])
        rows = db("SELECT se.id,se.sent_at,a.title FROM sessions se JOIN assignments a ON a.id=se.assignment_id WHERE se.user_id=? AND se.status='sent' ORDER BY se.id DESC LIMIT 50", (uid2,))
        kb = [[Btn(f"{shamsi(r['sent_at'])} - {r['title'][:20]}", callback_data=f"st_files:{r['id']}")] for r in rows]
        kb.append([Btn("⬅️ بازگشت", callback_data=f"st:{uid2}")])
        await show(q, "📂 تکالیف ارسالی:" if rows else "هنوز تکلیفی ارسال نکرده است.", kb)
    elif d.startswith("st_files:"):
        await send_session(ctx.bot, chat_id, int(d.split(":")[1]))
    elif d.startswith("st_del_ok:"):
        uid2 = int(d.split(":")[1])
        db("DELETE FROM files WHERE session_id IN (SELECT id FROM sessions WHERE user_id=?)", (uid2,), write=True)
        db("DELETE FROM sessions WHERE user_id=?", (uid2,), write=True)
        db("DELETE FROM students WHERE user_id=?", (uid2,), write=True)
        await show(q, "🗑 حذف شد.", [[Btn("⬅️ دانش‌آموزان", callback_data="p:students")]])
    elif d.startswith("st_del:"):
        uid2 = int(d.split(":")[1])
        await show(q, "مطمئنی؟", [[Btn("✅ بله", callback_data=f"st_del_ok:{uid2}"), Btn("خیر", callback_data=f"st:{uid2}")]])
    elif d.startswith("p:asgn"):
        t, kb = v_asgn(_page(d)); await show(q, t, kb)
    elif d == "as_new":
        ctx.user_data["new_asgn"] = {}; classes = db("SELECT * FROM classes ORDER BY id")
        kb = [[Btn(c["name"], callback_data=f"as_cls:{c['id']}")] for c in classes]
        await show(q, "کدام کلاس؟", kb)
    elif d.startswith("as_cls:"):
        cid = int(d.split(":")[1])
        if not db("SELECT 1 FROM classes WHERE id=?", (cid,), one=True): await show(q, NOT_FOUND); return
        ctx.user_data.setdefault("new_asgn", {})["class_id"] = cid; ctx.user_data["step"] = "as_title"
        await show(q, "نام تکالیف (مثلاً: تکالیف جلسه ۵):")
    elif d.startswith("as_dur:"):
        na = ctx.user_data.get("new_asgn")
        if not na or "title" not in na or "description" not in na or "class_id" not in na:
            await show(q, "مرحله گم شد. دوباره از «📋 تکالیف» شروع کن."); return
        n = int(d.split(":")[1])
        if n == 0:
            ctx.user_data["dt"] = {"mode": "new", "which": "start"}; await dt_ask(q, ctx)
        else:
            now = datetime.now(TZ); na["start_time"] = now_str(); na["end_time"] = (now + timedelta(days=n)).strftime("%Y-%m-%d %H:%M")
            await save_new(q, ctx, uid)
    elif d == "dt_cancel":
        for k in ("dt", "new_asgn", "step"): ctx.user_data.pop(k, None)
        await show(q, "لغو شد.", [[Btn("✖️ بستن", callback_data="p:home")]])
    elif d.startswith("dt_"):
        if ctx.user_data.get("dt"): await dt_step(q, ctx, d)
        else: await show(q, "مرحله گم شد. دوباره از «📋 تکالیف» شروع کن.")
    elif d.startswith("as:"):
        aid = int(d.split(":")[1]); asgn = db("SELECT * FROM assignments WHERE id=?", (aid,), one=True)
        if not asgn: await show(q, NOT_FOUND, [[Btn("⬅️ تکالیف", callback_data="p:asgn")]]); return
        n_sent = db("SELECT COUNT(DISTINCT user_id) c FROM sessions WHERE assignment_id=? AND status='sent'", (aid,), one=True)["c"]
        n_total = db("SELECT COUNT(*) c FROM students WHERE class_id=?", (asgn["class_id"],), one=True)["c"]
        c = db("SELECT name FROM classes WHERE id=?", (asgn["class_id"],), one=True)
        kb = [[Btn("📊 وضعیت", callback_data=f"as_status:{aid}"), Btn("✏️ عوض کن", callback_data=f"as_edit:{aid}")], [Btn("📥 گزارش PDF", callback_data=f"as_pdf:{aid}"), Btn("🗑 حذف", callback_data=f"as_del:{aid}")], [Btn("⬅️ بازگشت", callback_data="p:asgn")]]
        await show(q, f"📚 {e(asgn['title'])}\n🎓 {e(c['name'] if c else '—')}\n{e(asgn['description'] or '—')}\n🕒 {shamsi(asgn['start_time'])} تا {shamsi(asgn['end_time'])}\n✅ {fa(n_sent)}/{fa(n_total)} نفر", kb)
    elif d.startswith("as_status:"):
        aid = int(d.split(":")[1]); asgn = db("SELECT * FROM assignments WHERE id=?", (aid,), one=True)
        if not asgn: await show(q, NOT_FOUND, [[Btn("⬅️ تکالیف", callback_data="p:asgn")]]); return
        sent = db("SELECT DISTINCT st.name FROM sessions se JOIN students st ON st.user_id=se.user_id WHERE se.assignment_id=? AND se.status='sent' ORDER BY st.name", (aid,))
        not_sent = db("SELECT st.name FROM students st WHERE st.class_id=? AND st.user_id NOT IN (SELECT user_id FROM sessions WHERE assignment_id=? AND status='sent') ORDER BY st.name", (asgn["class_id"], aid))
        lines = [f"✅ تحویل داده ({fa(len(sent))}):"] + [f"• {e(r['name'])}" for r in sent] + ["", f"❌ تحویل نداده ({fa(len(not_sent))}):"] + [f"• {e(r['name'])}" for r in not_sent]
        await show(q, clip(lines), [[Btn("⬅️ بازگشت", callback_data=f"as:{aid}")]])
    elif d.startswith("as_edit_f:"):
        _, aid, fld = d.split(":"); aid = int(aid)
        if fld not in ("title", "description", "start_time", "end_time"): return
        if not db("SELECT 1 FROM assignments WHERE id=?", (aid,), one=True): await show(q, NOT_FOUND); return
        if fld in ("start_time", "end_time"):
            ctx.user_data["dt"] = {"mode": "edit", "which": "start" if fld == "start_time" else "end", "aid": aid}; await dt_ask(q, ctx); return
        ctx.user_data["edit_field"] = fld; ctx.user_data["edit_aid"] = aid; ctx.user_data["step"] = "edit"
        await show(q, {"title": "عنوان جدید:", "description": "توضیحات جدید (برای پاک کردن، - بفرست):"}[fld])
    elif d.startswith("as_edit:"):
        aid = int(d.split(":")[1])
        kb = [[Btn("عنوان", callback_data=f"as_edit_f:{aid}:title")], [Btn("توضیحات", callback_data=f"as_edit_f:{aid}:description")], [Btn("زمان شروع", callback_data=f"as_edit_f:{aid}:start_time")], [Btn("زمان پایان", callback_data=f"as_edit_f:{aid}:end_time")], [Btn("⬅️ بازگشت", callback_data=f"as:{aid}")]]
        await show(q, "کدام را عوض کنیم؟", kb)
    elif d.startswith("as_pdf:"):
        aid = int(d.split(":")[1]); asgn = db("SELECT * FROM assignments WHERE id=?", (aid,), one=True)
        if not asgn: await show(q, NOT_FOUND, [[Btn("⬅️ تکالیف", callback_data="p:asgn")]]); return
        rows = db("SELECT st.name,st.username,MAX(se.sent_at) sent_at FROM sessions se JOIN students st ON st.user_id=se.user_id WHERE se.assignment_id=? AND se.status='sent' GROUP BY st.user_id ORDER BY st.name", (aid,))
        try:
            buffer = generate_pdf(asgn, rows)
        except Exception as ex:
            logging.exception("pdf failed")
            await q.message.reply_text(f"❌ خطا در ساخت PDF: {ex}"); return
        safe = re.sub(r'[\\/:*?"<>|]', '', asgn["title"] or "").strip()[:20] or "report"
        await ctx.bot.send_document(chat_id, buffer, filename=f"{safe}.pdf")
    elif d.startswith("as_del_ok:"):
        aid = int(d.split(":")[1])
        db("DELETE FROM files WHERE session_id IN (SELECT id FROM sessions WHERE assignment_id=?)", (aid,), write=True)
        db("DELETE FROM sessions WHERE assignment_id=?", (aid,), write=True)
        db("DELETE FROM assignments WHERE id=?", (aid,), write=True)
        await show(q, "🗑 حذف شد.", [[Btn("⬅️ تکالیف", callback_data="p:asgn")]])
    elif d.startswith("as_del:"):
        aid = int(d.split(":")[1])
        await show(q, "حذف شود؟", [[Btn("✅ بله", callback_data=f"as_del_ok:{aid}"), Btn("خیر", callback_data=f"as:{aid}")]])
    elif d == "p:report":
        t, kb = v_report(); await show(q, t, kb)
    elif d.startswith("rep:"):
        cid = int(d.split(":")[1]); c = db("SELECT * FROM classes WHERE id=?", (cid,), one=True)
        if not c: await show(q, NOT_FOUND, [[Btn("⬅️ بازگشت", callback_data="p:report")]]); return
        total = db("SELECT COUNT(*) c FROM students WHERE class_id=?", (cid,), one=True)["c"]
        rows = db("SELECT a.title,(SELECT COUNT(DISTINCT user_id) FROM sessions WHERE assignment_id=a.id AND status='sent') n FROM assignments a WHERE a.class_id=? ORDER BY a.id DESC", (cid,))
        lines = [f"🎓 {e(c['name'])}"] + [f"📚 {e(r['title'])}: {fa(r['n'])}/{fa(total)}" for r in rows]
        await show(q, clip(lines) if rows else f"🎓 {e(c['name'])}\nتکلیفی نیست.", [[Btn("⬅️ بازگشت", callback_data="p:report")]])


# ---------- انتخاب زمان دستی (تقویم شمسی) ----------
async def dt_ask(q, ctx, err=""):
    dt = ctx.user_data["dt"]; w = "شروع" if dt["which"] == "start" else "پایان"
    got = [fa(dt["y"]) if "y" in dt else None, MONTHS[dt["m"] - 1] if "m" in dt else None, fa(dt["d"]) if "d" in dt else None, fa(f"{dt['h']:02d}") if "h" in dt else None]
    chosen = " / ".join(x for x in got if x)
    if "y" not in dt:
        jy = jnow()[0]; ask = "سال؟"; kb = [[Btn(fa(jy), callback_data=f"dt_y:{jy}"), Btn(fa(jy + 1), callback_data=f"dt_y:{jy + 1}")]]
    elif "m" not in dt:
        ask = "ماه؟"; btns = [Btn(MONTHS[i], callback_data=f"dt_m:{i + 1}") for i in range(12)]; kb = [btns[i:i + 3] for i in range(0, 12, 3)]
    elif "d" not in dt:
        n = jdays(dt["y"], dt["m"]); ask = "روز؟"; btns = [Btn(fa(x), callback_data=f"dt_d:{x}") for x in range(1, n + 1)]; kb = [btns[i:i + 7] for i in range(0, n, 7)]
    elif "h" not in dt:
        ask = "ساعت؟"; btns = [Btn(fa(f"{x:02d}"), callback_data=f"dt_h:{x}") for x in range(24)]; kb = [btns[i:i + 6] for i in range(0, 24, 6)]
    else:
        ask = "دقیقه؟"; btns = [Btn(fa(f"{x:02d}"), callback_data=f"dt_i:{x}") for x in range(0, 60, 5)]; kb = [btns[i:i + 4] for i in range(0, 12, 4)]
    kb.append([Btn("❌ لغو", callback_data="dt_cancel")])
    head = (f"{err}\n\n" if err else "") + f"🕒 زمان {w}\n" + (f"{chosen}\n" if chosen else "") + f"\n{ask}"
    await show(q, head, kb)


async def dt_step(q, ctx, d):
    dt = ctx.user_data["dt"]; k, v = d.split(":")
    key = {"dt_y": "y", "dt_m": "m", "dt_d": "d", "dt_h": "h", "dt_i": "i"}.get(k)
    nxt = next((x for x in "ymdhi" if x not in dt), None)
    if key is None or key != nxt: return
    dt[key] = int(v)
    if "i" not in dt:
        await dt_ask(q, ctx); return
    s_ = j2s(dt["y"], dt["m"], dt["d"], dt["h"], dt["i"]); which = dt["which"]
    if dt["mode"] == "new":
        na = ctx.user_data.get("new_asgn")
        if not na or "title" not in na:
            ctx.user_data.pop("dt", None); await show(q, "مرحله گم شد. دوباره از «📋 تکالیف» شروع کن."); return
        if which == "start":
            na["start_time"] = s_; ctx.user_data["dt"] = {"mode": "new", "which": "end"}; await dt_ask(q, ctx); return
        if s_ <= na["start_time"]:
            ctx.user_data["dt"] = {"mode": "new", "which": "end"}; await dt_ask(q, ctx, "❌ زمان پایان باید بعد از زمان شروع باشد. دوباره انتخاب کن."); return
        if s_ <= now_str():
            ctx.user_data["dt"] = {"mode": "new", "which": "end"}; await dt_ask(q, ctx, "❌ زمان پایان باید در آینده باشد. دوباره انتخاب کن."); return
        na["end_time"] = s_; await save_new(q, ctx, q.from_user.id)
    else:
        aid = dt["aid"]; a = db("SELECT * FROM assignments WHERE id=?", (aid,), one=True)
        if not a:
            ctx.user_data.pop("dt", None); await show(q, NOT_FOUND); return
        other = a["end_time"] if which == "start" else a["start_time"]
        if other and ((which == "start" and s_ >= other) or (which == "end" and s_ <= other)):
            ctx.user_data["dt"] = {"mode": "edit", "which": which, "aid": aid}
            await dt_ask(q, ctx, "❌ زمان شروع باید قبل از پایان باشد. دوباره انتخاب کن."); return
        db(f"UPDATE assignments SET {'start_time' if which == 'start' else 'end_time'}=? WHERE id=?", (s_, aid), write=True)
        for k2 in ("dt", "step"): ctx.user_data.pop(k2, None)
        await show(q, "✅ ذخیره شد.", [[Btn("⬅️ بازگشت", callback_data=f"as:{aid}")]])


async def save_new(q, ctx, uid):
    na = ctx.user_data.pop("new_asgn"); ctx.user_data.pop("step", None); ctx.user_data.pop("dt", None)
    aid = db("INSERT INTO assignments(class_id,title,description,start_time,end_time,created_by,created_at)VALUES(?,?,?,?,?,?,?)", (na["class_id"], na["title"], na["description"], na["start_time"], na["end_time"], uid, now_str()), write=True)
    ok, total = await notify_students(ctx.bot, aid, na)
    await show(q, f"✅ تکالیف «{e(na['title'])}» ثبت شد.\n🕒 {shamsi(na['start_time'])} تا {shamsi(na['end_time'])}\n🔔 اطلاع‌رسانی به {fa(ok)} از {fa(total)} دانش‌آموز", [[Btn("📚 مشاهده", callback_data=f"as:{aid}")], [Btn("✖️ بستن", callback_data="p:home")]])


async def notify_students(bot, aid, na):
    students = db("SELECT user_id FROM students WHERE class_id=?", (na["class_id"],))
    msg = f"{pick('🔔 تکلیف جدید ثبت شد 📢', '📣 تکلیف تازه‌ای برای شما ثبت شد', '✨ تکلیف جدید در دسترس است')}\n📚 {e(na['title'])}\n"
    if na.get("description"): msg += f"📝 {e(na['description'])}\n"
    msg += f"🕒 {shamsi(na['start_time'])} تا {shamsi(na['end_time'])}\n\n" + pick("موفق باشید 🌸", "برایتان آرزوی موفقیت داریم 🌟", "با آرزوی موفقیت ✨")
    kb = Markup([[Btn("📤 ارسال تکلیف", callback_data=f"a:{aid}")]])
    ok = 0
    for s in students:
        try:
            await bot.send_message(s["user_id"], msg, reply_markup=kb, parse_mode=HTML); ok += 1
        except Exception as ex:
            logging.warning(f"notify failed for {s['user_id']}: {ex}")
        await asyncio.sleep(0.05)   # رعایت محدودیت نرخ ارسال تلگرام
    return ok, len(students)


async def send_session(bot, chat_id, sid):
    sess = db("SELECT se.*,a.title,st.name FROM sessions se JOIN assignments a ON a.id=se.assignment_id JOIN students st ON st.user_id=se.user_id WHERE se.id=?", (sid,), one=True)
    if not sess:
        await bot.send_message(chat_id, NOT_FOUND); return
    files = db("SELECT * FROM files WHERE session_id=?", (sid,))
    await bot.send_message(chat_id, f"📂 {e(sess['name'])} - {e(sess['title'])}\n🕒 {shamsi(sess['sent_at'])}", parse_mode=HTML)
    for f in files:
        try:
            await send_media(bot, chat_id, f["kind"], f["file_id"])
        except Exception as ex:
            logging.warning(f"send_session file failed: {ex}")
            await bot.send_message(chat_id, "⚠️ ارسال یکی از فایل‌ها ممکن نشد.")


# ---------------- PDF (فارسی) ----------------
FONT_NAME = "Fa"
FONT_CANDIDATES = ("Vazir-Regular.ttf", "Vazir.ttf", "Vazirmatn-Regular.ttf", "Sahel.ttf", "Samim.ttf")
WIN_FONTS = ("C:/Windows/Fonts/tahoma.ttf", "C:/Windows/Fonts/arial.ttf", "C:/Windows/Fonts/segoeui.ttf")
HAS_FA_DIGITS = False


def _register_font():
    global HAS_FA_DIGITS
    paths = [os.path.join(BASE_DIR, n) for n in FONT_CANDIDATES] + list(WIN_FONTS)
    for p in paths:
        if not os.path.exists(p): continue
        try:
            pdfmetrics.registerFont(TTFont(FONT_NAME, p))
            cmap = pdfmetrics.getFont(FONT_NAME).face.charToGlyph
        except Exception:
            continue
        need = (0xFE8D, 0xFED1, 0xFBFE, 0xFEDB, 0xFB57, 0xFB93)   # ا ف ی ک پ گ (فرم نمایشی)
        if all(c in cmap for c in need):
            HAS_FA_DIGITS = 0x06F1 in cmap
            logging.info(f"PDF font: {p} (ارقام فارسی: {HAS_FA_DIGITS})")
            return True
    return False


HAS_FONT = _register_font()


def fp(x):
    """متن فارسی را برای PDF آماده می‌کند (اتصال حروف + راست‌به‌چپ)"""
    s = str(x or "")
    if not HAS_FA_DIGITS:
        s = s.translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹", "0123456789"))
    return get_display(arabic_reshaper.reshape(s))


def fit(text, width, size=10):
    """متن را در عرض ستون جا می‌دهد؛ اگر بلند بود کوتاه می‌کند"""
    t = str(text or ""); lim = width - 12
    if pdfmetrics.stringWidth(fp(t), FONT_NAME, size) <= lim: return fp(t)
    while t and pdfmetrics.stringWidth(fp(t + ".."), FONT_NAME, size) > lim: t = t[:-1]
    return fp(t + "..")


def generate_pdf(asgn, rows):
    if not HAS_FONT: raise RuntimeError("فونت فارسی پیدا نشد؛ Vazir-Regular.ttf را کنار فایل ربات بگذار.")
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=A4, rightMargin=30, leftMargin=30, topMargin=30, bottomMargin=30)
    title_st = ParagraphStyle("T", fontName=FONT_NAME, fontSize=16, leading=24, alignment=1)
    rtl_st = ParagraphStyle("R", fontName=FONT_NAME, fontSize=11, leading=18, alignment=2)
    story = [Paragraph(html.escape(fp(f"گزارش تکالیف: {asgn['title']}")), title_st),
             Paragraph(html.escape(fp(f"بازه زمانی: {shamsi(asgn['start_time'])} تا {shamsi(asgn['end_time'])}")), rtl_st),
             Spacer(1, 20)]
    widths = [140, 120, 180, 60]          # از چپ: زمان ارسال | یوزرنیم | نام | ردیف
    header = ["ردیف", "نام", "یوزرنیم", "زمان ارسال"]
    data = [[fit(h, w) for h, w in zip(header[::-1], widths)]]
    for i, r in enumerate(rows, 1):
        un = f"@{r['username']}" if r["username"] else "—"
        cells = [fa(i), r["name"], un, shamsi(r["sent_at"])][::-1]
        data.append([fit(c, w) for c, w in zip(cells, widths)])
    tbl = Table(data, colWidths=widths, repeatRows=1)
    tbl.setStyle(TableStyle([
        ('FONTNAME', (0, 0), (-1, -1), FONT_NAME), ('FONTSIZE', (0, 0), (-1, -1), 10),
        ('BACKGROUND', (0, 0), (-1, 0), colors.grey), ('TEXTCOLOR', (0, 0), (-1, 0), colors.whitesmoke),
        ('ALIGN', (0, 0), (-1, -1), 'CENTER'), ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 8), ('TOPPADDING', (0, 0), (-1, -1), 8),
        ('GRID', (0, 0), (-1, -1), 0.7, colors.black)]))
    story.append(tbl); doc.build(story); buffer.seek(0); return buffer


# ---------------- دریافت فایل دانش‌آموز ----------------
async def receive_file(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    if is_teacher(uid): return
    st = db("SELECT * FROM students WHERE user_id=?", (uid,), one=True)
    if not st:
        await update.message.reply_text(pick("لطفاً ابتدا ثبت‌نام کنید 🌸 برای شروع /start را بزنید", "برای استفاده از ربات، ابتدا /start را بزنید 🙏")); return
    sess = current_session(uid)
    if not sess:
        await update.message.reply_text(pick("لطفاً ابتدا یک تکلیف را از «📚 تکلیف‌های من» انتخاب کنید", "ابتدا از «📚 تکلیف‌های من» تکلیف مورد نظر را انتخاب کنید 🌸 سپس فایل را بفرستید")); return
    if not in_time_window(sess):
        await update.message.reply_text(send_err("closed")); return
    fid, kind = extract_media(update.message)
    if not fid: return
    db("INSERT INTO files(session_id,file_id,kind)VALUES(?,?,?)", (sess["id"], fid, kind), write=True)
    n = db("SELECT COUNT(*) c FROM files WHERE session_id=?", (sess["id"],), one=True)["c"]
    t = sess["title"]
    await update.message.reply_text(pick(f"✅ {fa(n)} فایل برای «{t}» ذخیره شد.", f"دریافت شد 📥 «{t}» - تعداد فایل‌های شما: {fa(n)} 🌿", f"سپاس ✨ برای «{t}» تا اینجا {fa(n)} فایل دریافت شده است. در صورت نیاز ادامه دهید 📎"))


async def sticker_id(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if is_teacher(update.effective_user.id):
        await update.message.reply_text(f"file_id استیکر:\n<code>{update.message.sticker.file_id}</code>", parse_mode=HTML)


async def done(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(pick("برای ارسال، دکمه «📤 ارسال تکلیف» را از کیبورد پایین بزنید 🌸", "کافی است دکمه «📤 ارسال تکلیف» را بزنید 👇"))


async def panel(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not is_teacher(update.effective_user.id): return
    await update.message.reply_text("🛠 پنل معلم 🌿\nاز دکمه‌های پایین استفاده کنید 👇", reply_markup=kb_teacher())


async def cancel(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id; ctx.user_data.clear()
    if is_teacher(uid): kb = kb_teacher()
    elif db("SELECT 1 FROM students WHERE user_id=?", (uid,), one=True): kb = kb_student()
    else: kb = ReplyKeyboardRemove()
    await update.message.reply_text(pick("بسیار خوب، لغو شد 🌿", "عملیات لغو شد 🙏"), reply_markup=kb)


async def on_error(update, ctx: ContextTypes.DEFAULT_TYPE):
    logging.error("Unhandled exception", exc_info=ctx.error)
    try:
        if isinstance(update, Update) and update.effective_chat:
            await ctx.bot.send_message(update.effective_chat.id, "⚠️ خطایی رخ داد. لطفاً دوباره تلاش کنید 🙏")
    except Exception:
        pass


def main():
    if not TOKEN: raise SystemExit("BOT_TOKEN تنظیم نشده؛ فایل .env را بساز (نمونه: .env.example).")
    init_db()
    if not TEACHERS: print("⚠️ TEACHER_IDS در فایل .env تنظیم نشده؛ پنل معلم کار نخواهد کرد.")
    if not HAS_FONT: print("⚠️ فونت فارسی پیدا نشد؛ ساخت PDF کار نخواهد کرد.")
    app = Application.builder().token(TOKEN).build()
    PRIV, MSG = filters.ChatType.PRIVATE, filters.UpdateType.MESSAGE      # فقط پیام‌های جدید در چت خصوصی
    MEDIA = filters.PHOTO | filters.Document.ALL | filters.VIDEO | filters.VOICE | filters.AUDIO | filters.VIDEO_NOTE
    app.add_handler(CommandHandler("start", start, filters=PRIV))
    app.add_handler(CommandHandler("panel", panel, filters=PRIV))
    app.add_handler(CommandHandler("cancel", cancel, filters=PRIV))
    app.add_handler(CommandHandler("done", done, filters=PRIV))
    app.add_handler(CallbackQueryHandler(on_cb))
    app.add_handler(MessageHandler(PRIV & MSG & filters.Sticker.ALL, sticker_id))
    app.add_handler(MessageHandler(PRIV & MSG & MEDIA, receive_file))
    app.add_handler(MessageHandler(PRIV & MSG & filters.TEXT & ~filters.COMMAND, on_text))
    app.add_error_handler(on_error)
    app.run_polling()


if __name__ == "__main__":
    main()
