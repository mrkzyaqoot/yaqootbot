
from http.server import HTTPServer, BaseHTTPRequestHandler


class HealthCheckHandler(BaseHTTPRequestHandler):

  def do_GET(self):
    self.send_response(200)
    self.end_headers()
    self.wfile.write(b"OK")


def run_server():
    port = int(os.environ.get("PORT", 8080))
    server = HTTPServer(("0.0.0.0", port), HealthCheckHandler)
    server.serve_forever()


threading.Thread(target=run_server, daemon=True).start()



import os
import re
import sqlite3
import threading
import logging
from datetime import datetime

import gspread
from google.oauth2.service_account import Credentials
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application,
    CommandHandler,
    CallbackQueryHandler,
    MessageHandler,
    ContextTypes,
    filters,
)

# ========================
# إعدادات التسجيل (Logging)
# ========================
logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

# ========================
# المتغيرات الحساسة (من متغيرات البيئة)
# ========================
BOT_TOKEN = os.getenv("BOT_TOKEN", "")
INQUIRIES_CHAT_ID = os.getenv("INQUIRIES_CHAT_ID", "")  # مثال: -1001234567890
SHEET_ID = os.getenv("SHEET_ID", "")
GOOGLE_CREDS_FILE = os.getenv("GOOGLE_CREDS_FILE", "credentials.json")
DB_PATH = os.getenv("DB_PATH", "bot_state.db")

EDU_PLAN_URL = "https://mrkzyaqoot.github.io/educational-plan/"

# مراحل التسجيل
STEP_NONE = "NONE"
STEP_FULL_NAME = "FULL_NAME"
STEP_COUNTRY = "COUNTRY"
STEP_PLEDGE = "PLEDGE"
STEP_PHONE = "PHONE"
STEP_GUARDIAN_PHONE = "GUARDIAN_PHONE"
STEP_USERNAME = "USERNAME"
STEP_COMPLETED = "COMPLETED"

PLEDGE_TEMPLATE = (
    "أُقر أنا الطالب : [اكتب اسمك الرباعي هنا] "
    "الإلتزام بقواعد و توجيهات هيئة الإختبار و التصنيف و الإلتزام بمواعيدها المعلنة"
)

# ========================
# قاعدة البيانات المحلية (SQLite)
# ========================
def init_db() -> None:
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS registrations (
            user_id INTEGER PRIMARY KEY,
            step TEXT NOT NULL DEFAULT 'NONE',
            full_name TEXT,
            country TEXT,
            pledge_text TEXT,
            phone TEXT,
            guardian_phone TEXT,
            username TEXT,
            completed INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT
        )
        """
    )
    conn.commit()
    conn.close()


def get_user_record(user_id: int) -> dict:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()
    cur.execute("SELECT * FROM registrations WHERE user_id = ?", (user_id,))
    row = cur.fetchone()
    conn.close()
    if row:
        return dict(row)
    return {
        "user_id": user_id,
        "step": STEP_NONE,
        "full_name": None,
        "country": None,
        "pledge_text": None,
        "phone": None,
        "guardian_phone": None,
        "username": None,
        "completed": 0,
    }


def save_user_record(user_id: int, **kwargs) -> None:
    record = get_user_record(user_id)
    record.update(kwargs)
    record["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute(
        """
        INSERT INTO registrations (
            user_id, step, full_name, country, pledge_text,
            phone, guardian_phone, username, completed, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(user_id) DO UPDATE SET
            step=excluded.step,
            full_name=excluded.full_name,
            country=excluded.country,
            pledge_text=excluded.pledge_text,
            phone=excluded.phone,
            guardian_phone=excluded.guardian_phone,
            username=excluded.username,
            completed=excluded.completed,
            updated_at=excluded.updated_at
        """,
        (
            record["user_id"],
            record["step"],
            record["full_name"],
            record["country"],
            record["pledge_text"],
            record["phone"],
            record["guardian_phone"],
            record["username"],
            record["completed"],
            record["updated_at"],
        ),
    )
    conn.commit()
    conn.close()


# ========================
# دوال التوحيد والتحقق
# ========================
def normalize_arabic(text: str) -> str:
    if not text:
        return ""
    text = text.strip()
    text = re.sub(r"[\u064B-\u065F\u0670]", "", text)  # إزالة التشكيل
    text = re.sub(r"[إأآا]", "ا", text)  # توحيد الألف والهمزات
    text = re.sub(r"ى", "ي", text)
    text = re.sub(r"ة", "ه", text)
    text = re.sub(r"\s+", " ", text)  # توحيد المسافات
    return text


def is_valid_phone(phone: str) -> bool:
    cleaned = re.sub(r"[\s\-()]", "", phone.strip())
    return bool(re.fullmatch(r"\+\d{7,15}", cleaned))


def normalize_username(username: str) -> str:
    u = username.strip()
    if u.startswith("@"):
        u = u[1:]
    return u


def is_valid_username(username: str) -> bool:
    u = normalize_username(username)
    return bool(re.fullmatch(r"[A-Za-z0-9_]{5,32}", u))


# ========================
# الربط مع Google Sheets
# ========================
def append_to_google_sheet(record: dict) -> bool:
    if not SHEET_ID or not os.path.exists(GOOGLE_CREDS_FILE):
        logger.warning("إعدادات Google Sheets غير مكتملة؛ تم تخطي الترحيل.")
        return False
    try:
        scopes = ["https://www.googleapis.com/auth/spreadsheets"]
        creds = Credentials.from_service_account_file(GOOGLE_CREDS_FILE, scopes=scopes)
        client = gspread.authorize(creds)
        sheet = client.open_by_key(SHEET_ID).sheet1

        row = [
            datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            str(record["user_id"]),
            f"@{record['username']}" if record.get("username") else "",
            record.get("full_name", ""),
            record.get("country", ""),
            record.get("pledge_text", ""),
            record.get("phone", ""),
            record.get("guardian_phone") or "لا يوجد",
        ]
        sheet.append_row(row, value_input_option="USER_ENTERED")
        return True
    except Exception as e:
        logger.error("خطأ أثناء الترحيل إلى Google Sheets: %s", e)
        return False


# ========================
# لوحات الأزرار والرسائل المساعدة
# ========================
def main_menu_keyboard() -> InlineKeyboardMarkup:
    keyboard = [
        [InlineKeyboardButton("1️⃣ التعريف بالمركز", callback_data="menu_about")],
        [InlineKeyboardButton("2️⃣ المواعيد ونظام الدراسة", callback_data="menu_schedule")],
        [InlineKeyboardButton("3️⃣ قيمة الاشتراك الشهري والشهر الدراسي", callback_data="menu_fees")],
        [InlineKeyboardButton("4️⃣ التسجيل في هيئة الاختبار والتصنيف", callback_data="menu_register")],
    ]
    return InlineKeyboardMarkup(keyboard)


def back_to_menu_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [[InlineKeyboardButton("🔙 العودة للقائمة الرئيسية", callback_data="menu_main")]]
    )


async def send_step_prompt(chat_id: int, context: ContextTypes.DEFAULT_TYPE, record: dict) -> None:
    step = record["step"]

    if step == STEP_FULL_NAME:
        await context.bot.send_message(
            chat_id=chat_id,
            text="📝 *الخطوة 1 من 6:*\nيرجى إدخال *الاسم رباعي* (مطلوب):",
            parse_mode="Markdown",
        )
    elif step == STEP_COUNTRY:
        await context.bot.send_message(
            chat_id=chat_id,
            text="🌍 *الخطوة 2 من 6:*\nيرجى إدخال *الدولة* (مطلوب):",
            parse_mode="Markdown",
        )
    elif step == STEP_PLEDGE:
        await context.bot.send_message(
            chat_id=chat_id,
            text=(
                "✍️ *الخطوة 3 من 6 — تعهد الالتزام (مطلوب):*\n"
                "انسخ النص التالي، وأضف اسمك الرباعي في موضعه، ثم أرسله:\n\n"
                f"`{PLEDGE_TEMPLATE}`"
            ),
            parse_mode="Markdown",
        )
    elif step == STEP_PHONE:
        await context.bot.send_message(
            chat_id=chat_id,
            text=(
                "📱 *الخطوة 4 من 6:*\n"
                "يرجى إدخال *رقم تواصل ساري ومملوك للطالب* مع مفتاح الدولة (مثال: `+249xxxxxxxxx`) (مطلوب):"
            ),
            parse_mode="Markdown",
        )
    elif step == STEP_GUARDIAN_PHONE:
        kb = InlineKeyboardMarkup(
            [[InlineKeyboardButton("⏭ تخطي (لا يوجد)", callback_data="skip_guardian")]]
        )
        await context.bot.send_message(
            chat_id=chat_id,
            text=(
                "📞 *الخطوة 5 من 6:*\n"
                "يرجى إدخال *رقم ولي الأمر إن وجد* مع مفتاح الدولة (اختياري):"
            ),
            parse_mode="Markdown",
            reply_markup=kb,
        )
    elif step == STEP_USERNAME:
        kb = InlineKeyboardMarkup(
            [
                [InlineKeyboardButton("❓ ليس لدي اسم مستخدم", callback_data="no_username")],
            ]
        )
        await context.bot.send_message(
            chat_id=chat_id,
            text=(
                "👤 *الخطوة 6 من 6:*\n"
                "يرجى إدخال *اسم المستخدم على تيليجرام* (مطلوب، مثال: `@username`):"
            ),
            parse_mode="Markdown",
            reply_markup=kb,
        )


# ========================
# الأوامر ومعالجات الأزرار
# ========================
async def start_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    record = get_user_record(user.id)

    welcome = (
        "أهلاً بك في *مركز ياقوت للقرآن وعلومه* 🌟\n"
        "اختر من القائمة أدناه ما تريد معرفته:"
    )

    if record["step"] not in (STEP_NONE, STEP_COMPLETED) and not record["completed"]:
        await update.message.reply_text(
            "مرحباً بعودتك! لديك طلب تسجيل غير مكتمل في هيئة الاختبار والتصنيف، "
            "وسنستكمل الآن من حيث توقفت:"
        )
        await send_step_prompt(update.effective_chat.id, context, record)
        return

    await update.message.reply_text(
        welcome,
        parse_mode="Markdown",
        reply_markup=main_menu_keyboard(),
    )


async def callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    user = query.from_user
    data = query.data

    if data == "menu_main":
        await query.edit_message_text(
            "اختر من القائمة أدناه ما تريد معرفته:",
            reply_markup=main_menu_keyboard(),
        )

    elif data == "menu_about":
        text = (
            "🏛 *التعريف بمركز ياقوت للقرآن وعلومه*\n\n"
            "مركز رقمي سوداني متخصص في تأصيل طلاب العلم الشرعي، "
            "وحفظ القرآن الكريم وعلومه بمنهجية منظمة وميسّرة عبر الإنترنت."
        )
        await query.edit_message_text(
            text, parse_mode="Markdown", reply_markup=back_to_menu_keyboard()
        )

    elif data == "menu_schedule":
        text = (
            "🗓 *المواعيد ونظام الدراسة*\n\n"
            "• *الأيام:* 5 أيام أسبوعياً (من الأحد إلى الخميس).\n"
            "• *الوقت:* الساعة 8:00 مساءً بتوقيت السودان.\n"
            "• *النظام:* حلقات جماعية عبر تيليجرام للنساء.\n\n"
            "يمكنك الاطلاع على تفاصيل الخطة التعليمية عبر الزر أدناه:"
        )
        kb = InlineKeyboardMarkup(
            [
                [InlineKeyboardButton("📖 عرض الخطة التعليمية", url=EDU_PLAN_URL)],
                [InlineKeyboardButton("🔙 العودة للقائمة الرئيسية", callback_data="menu_main")],
            ]
        )
        await query.edit_message_text(text, parse_mode="Markdown", reply_markup=kb)

    elif data == "menu_fees":
        text = (
            "💰 *قيمة الاشتراك الشهري والشهر الدراسي*\n\n"
            "• *الاشتراك الشهري:* 50,000 جنيه سوداني (أو ما يعادلها بعملة أخرى).\n"
            "• *الشهر الدراسي:* 20 يوماً دراسياً فعلياً."
        )
        await query.edit_message_text(
            text, parse_mode="Markdown", reply_markup=back_to_menu_keyboard()
        )

    elif data == "menu_register":
        record = get_user_record(user.id)

        if record["completed"]:
            await query.edit_message_text(
                "✅ لقد أتممت التسجيل مسبقاً في *هيئة الاختبار والتصنيف*.\n"
                "لا يمكن التسجيل أكثر من مرة بنفس الحساب. "
                "إذا احتجت إلى تعديل بياناتك، يرجى التواصل مع الاستعلامات.",
                parse_mode="Markdown",
                reply_markup=back_to_menu_keyboard(),
            )
            return

        if record["step"] == STEP_NONE:
            save_user_record(user.id, step=STEP_FULL_NAME)
            record = get_user_record(user.id)
            await query.edit_message_text(
                "⚠️ *تنبيه مهم قبل البدء:*\n"
                "يُمنع التسجيل نيابة عن الطالب، ويجب أن يكون الطالب هو *المالك الأصلي لحساب تيليجرام*.\n\n"
                "سنبدأ الآن بخطوات التسجيل في *هيئة الاختبار والتصنيف*:",
                parse_mode="Markdown",
            )
        else:
            await query.edit_message_text(
                "🔄 لديك تسجيل غير مكتمل؛ سنكمل من حيث توقفت:",
            )

        await send_step_prompt(query.message.chat_id, context, record)

    elif data == "skip_guardian":
        record = get_user_record(user.id)
        if record["step"] == STEP_GUARDIAN_PHONE:
            save_user_record(user.id, guardian_phone="لا يوجد", step=STEP_USERNAME)
            record = get_user_record(user.id)
            await query.edit_message_text("تم تخطي رقم ولي الأمر.")
            await send_step_prompt(query.message.chat_id, context, record)

    elif data == "no_username":
        kb = InlineKeyboardMarkup(
            [
                [InlineKeyboardButton("⚙️ فتح إعدادات تيليجرام", url="tg://settings")],
                [InlineKeyboardButton("✅ أنشأت اسم مستخدم - متابعة", callback_data="resume_username")],
            ]
        )
        await query.edit_message_text(
            "📌 *كيفية إنشاء اسم مستخدم على تيليجرام:*\n\n"
            "1. افتح *الإعدادات (Settings)* في تطبيق تيليجرام.\n"
            "2. اضغط على *اسم المستخدم (Username)*.\n"
            "3. اكتب اسماً فريداً بحروف إنجليزية وأرقام (5 أحرف على الأقل) ثم احفظه.\n\n"
            "بعد الإنشاء، اضغط على زر *متابعة* لإكمال تسجيلك من نفس النقطة.",
            parse_mode="Markdown",
            reply_markup=kb,
        )

    elif data == "resume_username":
        record = get_user_record(user.id)
        await send_step_prompt(query.message.chat_id, context, record)


# ========================
# معالجة رسائل خطوات التسجيل
# ========================
async def text_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    text = (update.message.text or "").strip()
    record = get_user_record(user.id)
    step = record["step"]

    if record["completed"] or step == STEP_NONE:
        await update.message.reply_text(
            "استخدم القائمة أدناه للتنقل:",
            reply_markup=main_menu_keyboard(),
        )
        return

    if step == STEP_FULL_NAME:
        parts = text.split()
        if len(parts) < 4:
            await update.message.reply_text(
                "❗️ يرجى إدخال *الاسم رباعي* (أربع كلمات على الأقل)."
                , parse_mode="Markdown"
            )
            return
        save_user_record(user.id, full_name=text, step=STEP_COUNTRY)
        await send_step_prompt(update.effective_chat.id, context, get_user_record(user.id))

    elif step == STEP_COUNTRY:
        if len(text) < 2:
            await update.message.reply_text("❗️ يرجى إدخال اسم دولة صحيح.")
            return
        save_user_record(user.id, country=text, step=STEP_PLEDGE)
        await send_step_prompt(update.effective_chat.id, context, get_user_record(user.id))

    elif step == STEP_PLEDGE:
        norm_name = normalize_arabic(record["full_name"] or "")
        norm_pledge = normalize_arabic(text)
        if not text or (norm_name and norm_name not in norm_pledge):
            await update.message.reply_text(
                "❗️ يجب أن يتضمن نص التعهد *اسمك الرباعي* الذي أدخلته سابقاً:\n"
                f"`{record['full_name']}`\n"
                "يرجى إعادة إرسال التعهد بعد إضافة اسمك الرباعي.",
                parse_mode="Markdown",
            )
            return
        save_user_record(user.id, pledge_text=text, step=STEP_PHONE)
        await send_step_prompt(update.effective_chat.id, context, get_user_record(user.id))

    elif step == STEP_PHONE:
        if not is_valid_phone(text):
            await update.message.reply_text(
                "❗️ يرجى إدخال رقم تواصل صحيح يبدأ بمفتاح الدولة (مثال: `+249912345678`).",
                parse_mode="Markdown",
            )
            return
        save_user_record(user.id, phone=text, step=STEP_GUARDIAN_PHONE)
        await send_step_prompt(update.effective_chat.id, context, get_user_record(user.id))

    elif step == STEP_GUARDIAN_PHONE:
        if not is_valid_phone(text):
            await update.message.reply_text(
                "❗️ يرجى إدخال رقم صحيح مع مفتاح الدولة (مثال: `+249...`) أو الضغط على زر *تخطي*.",
                parse_mode="Markdown",
            )
            return
        save_user_record(user.id, guardian_phone=text, step=STEP_USERNAME)
        await send_step_prompt(update.effective_chat.id, context, get_user_record(user.id))

    elif step == STEP_USERNAME:
        if not is_valid_username(text):
            await update.message.reply_text(
                "❗️ يرجى إدخال اسم مستخدم صحيح (5 إلى 32 حرفاً إنجليزياً/أرقام/`_`)، "
                "أو اضغط على زر «ليس لدي اسم مستخدم» بالأعلى."
            )
            return

        clean_username = normalize_username(text)
        save_user_record(user.id, username=clean_username, step=STEP_COMPLETED, completed=1)
        final_record = get_user_record(user.id)

        # الترحيل إلى Google Sheets
        sheet_ok = append_to_google_sheet(final_record)

        # الإشعار الفوري لقروب الاستعلامات
        if INQUIRIES_CHAT_ID:
            notify_text = (
                "🆕 *تسجيل جديد في هيئة الاختبار والتصنيف*\n\n"
                f"👤 *الاسم الرباعي:* {final_record['full_name']}\n"
                f"🌍 *الدولة:* {final_record['country']}\n"
                f"🔗 *اسم المستخدم:* @{final_record['username']}\n"
                f"🆔 *معرّف الحساب:* `{final_record['user_id']}`\n"
                f"📱 *رقم التواصل:* {final_record['phone']}\n"
                f"📞 *رقم ولي الأمر:* {final_record['guardian_phone'] or 'لا يوجد'}\n"
                f"📊 *Google Sheets:* {'تم الترحيل بنجاح ✅' if sheet_ok else 'تعذر الترحيل ⚠️'}"
            )
            try:
                await context.bot.send_message(
                    chat_id=INQUIRIES_CHAT_ID,
                    text=notify_text,
                    parse_mode="Markdown",
                )
            except Exception as e:
                logger.error("خطأ أثناء إرسال الإشعار لقروب الاستعلامات: %s", e)

        await update.message.reply_text(
            "🎉 *تم اكتمال تسجيلك بنجاح في هيئة الاختبار والتصنيف!*\n"
            "تم إرسال بياناتك إلى قسم الاستعلامات وسيتم التواصل معك ومتابعتك قريباً.",
            parse_mode="Markdown",
            reply_markup=back_to_menu_keyboard(),
        )


# ========================
# نقطة التشغيل الرئيسية
# ========================
def main() -> None:
    if not BOT_TOKEN:
        raise ValueError("يرجى ضبط متغير البيئة BOT_TOKEN قبل تشغيل البوت.")

    init_db()
    app = Application.builder().token(BOT_TOKEN).build()

    app.add_handler(CommandHandler("start", start_handler))
    app.add_handler(CallbackQueryHandler(callback_handler))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, text_handler))

    logger.info("البوت يعمل الآن...")
    app.run_polling()


if __name__ == "__main__":
    main()
