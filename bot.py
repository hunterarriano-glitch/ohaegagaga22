# -*- coding: utf-8 -*-
# ─────────────────────────── Бот «Логово Хантера» ───────────────────────────
# Раздача файлов (Приколюха и т.д.), админ-панель, статистика скачиваний.
# Файлы хранятся прямо в Telegram: кидаешь файл боту — он запоминает и раздаёт.
# Запуск:  pip install -r requirements.txt   затем   python bot.py
# Настройки — ниже (BOT_TOKEN и OWNER_ID), или через переменные окружения.

import os, time, json, threading, sqlite3, telebot
from telebot import types

# ── НАСТРОЙКИ ──────────────────────────────────────────────────────────────
# Вставь токен от @BotFather и свой Telegram ID (узнать: напиши @userinfobot)
BOT_TOKEN = os.environ.get("BOT_TOKEN", "ВСТАВЬ_ТОКЕН_СЮДА")
OWNER_ID  = int(os.environ.get("OWNER_ID", "0") or "0")   # напр. 123456789
# ───────────────────────────────────────────────────────────────────────────

bot = telebot.TeleBot(BOT_TOKEN, parse_mode="HTML")
DB = os.environ.get("DB_PATH") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "bot.db")
states = {}   # uid -> (действие, данные) — для пошагового ввода у админа


# ── база данных ────────────────────────────────────────────────────────────
def db():
    c = sqlite3.connect(DB)
    c.execute("PRAGMA journal_mode=WAL")
    return c

def init_db():
    c = db()
    c.executescript("""
        CREATE TABLE IF NOT EXISTS users(
            id INTEGER PRIMARY KEY, username TEXT, name TEXT, joined INTEGER);
        CREATE TABLE IF NOT EXISTS files(
            id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, file_id TEXT,
            ftype TEXT, downloads INTEGER DEFAULT 0, added INTEGER);
        CREATE TABLE IF NOT EXISTS admins(id INTEGER PRIMARY KEY);
        CREATE TABLE IF NOT EXISTS settings(k TEXT PRIMARY KEY, v TEXT);
        CREATE TABLE IF NOT EXISTS dllog(uid INTEGER, fid INTEGER, ts INTEGER);
    """)
    for col in ("description TEXT DEFAULT ''", "preview TEXT DEFAULT ''", "desc_ent TEXT DEFAULT ''"):
        try: c.execute("ALTER TABLE files ADD COLUMN " + col)
        except Exception: pass
    if OWNER_ID:
        c.execute("INSERT OR IGNORE INTO admins(id) VALUES(?)", (OWNER_ID,))
    c.commit(); c.close()

def get(k, default=""):
    c = db(); r = c.execute("SELECT v FROM settings WHERE k=?", (k,)).fetchone(); c.close()
    return r[0] if r else default

def put(k, v):
    c = db()
    c.execute("INSERT INTO settings(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=?", (k, v, v))
    c.commit(); c.close()

def ser_ents(entities):
    out = []
    for e in (entities or []):
        d = {"type": e.type, "offset": e.offset, "length": e.length}
        if getattr(e, "custom_emoji_id", None): d["custom_emoji_id"] = e.custom_emoji_id
        if getattr(e, "url", None): d["url"] = e.url
        if getattr(e, "language", None): d["language"] = e.language
        out.append(d)
    return json.dumps(out)

def deser_ents(raw):
    ents = []
    if raw:
        try:
            for d in json.loads(raw):
                ents.append(types.MessageEntity(type=d["type"], offset=d["offset"], length=d["length"],
                            url=d.get("url"), language=d.get("language"), custom_emoji_id=d.get("custom_emoji_id")))
        except Exception:
            ents = []
    return ents

def u16(x):   # длина строки в UTF-16 (как Telegram считает offset)
    return sum(2 if ord(ch) > 0xFFFF else 1 for ch in x)

def compose(parts):
    # parts: список (текст, entities|None, bold:bool). Склеивает и пересчитывает offset'ы.
    text = ""; ents = []; off = 0
    for seg, segents, bold in parts:
        if bold and seg:
            ents.append(types.MessageEntity(type="bold", offset=off, length=u16(seg)))
        for e in (segents or []):
            ents.append(types.MessageEntity(type=e.type, offset=e.offset + off, length=e.length,
                        url=getattr(e, "url", None), language=getattr(e, "language", None),
                        custom_emoji_id=getattr(e, "custom_emoji_id", None)))
        text += seg; off += u16(seg)
    return text, ents

def put_rich(key, text, entities):
    put(key, text)
    put(key + "_ent", ser_ents(entities))

def get_rich(key, default=""):
    return get(key, default), deser_ents(get(key + "_ent", ""))

def is_admin(uid):
    if uid == OWNER_ID:
        return True
    c = db(); r = c.execute("SELECT 1 FROM admins WHERE id=?", (uid,)).fetchone(); c.close()
    return bool(r)


# ── клавиатуры ─────────────────────────────────────────────────────────────
def channel():
    return get("channel", os.environ.get("CHANNEL", "@logovo_hunter"))

def is_subscribed(uid):
    if is_admin(uid):
        return True
    ch = channel()
    if not ch:
        return True
    try:
        st = bot.get_chat_member(ch, uid).status
        return st in ("member", "administrator", "creator")
    except Exception:
        # бот не админ канала / не может проверить — не блокируем, чтобы не закрыть всех
        return True

def kb_sub():
    ch = channel()
    link = "https://t.me/" + ch.lstrip("@")
    k = types.InlineKeyboardMarkup()
    k.add(types.InlineKeyboardButton("📢 Подписаться на канал", url=link))
    k.add(types.InlineKeyboardButton("✅ Я подписался", callback_data="checksub"))
    return k

SUB_TEXT = "🔒 Чтобы пользоваться ботом, подпишись на канал {ch}\n\nПодпишись и нажми «✅ Я подписался»."

def gate_msg(chat_id, uid):
    if is_subscribed(uid):
        return True
    bot.send_message(chat_id, SUB_TEXT.format(ch=channel()), reply_markup=kb_sub())
    return False

def gate_cb(c):
    if is_subscribed(c.from_user.id):
        return True
    edit(c, SUB_TEXT.format(ch=channel()), kb_sub())
    bot.answer_callback_query(c.id, "Нужна подписка на канал")
    return False

def kb_main(uid):
    e_dl = get("emoji_dl", "📁"); e_top = get("emoji_top", "🏆"); e_info = get("emoji_info", "ℹ️")
    l_dl = get("label_dl", "Все файлы"); l_top = get("label_top", "Топ скачиваний"); l_info = get("label_info", "Информация")
    k = types.InlineKeyboardMarkup()
    k.add(types.InlineKeyboardButton(f"{e_dl} {l_dl}".strip(), callback_data="files"))
    k.add(types.InlineKeyboardButton(f"{e_top} {l_top}".strip(), callback_data="top"))
    k.add(types.InlineKeyboardButton(f"{e_info} {l_info}".strip(), callback_data="info"))
    if is_admin(uid):
        k.add(types.InlineKeyboardButton("🛠 Админ-панель", callback_data="admin"))
    return k

def kb_back(to="home"):
    k = types.InlineKeyboardMarkup()
    k.add(types.InlineKeyboardButton("⬅️ Назад", callback_data=to))
    return k

def kb_cancel(to="admin"):
    k = types.InlineKeyboardMarkup()
    k.add(types.InlineKeyboardButton("⬅️ Отмена", callback_data="cancel:" + to))
    return k

def kb_admin():
    k = types.InlineKeyboardMarkup(row_width=2)
    k.add(types.InlineKeyboardButton("📊 Статистика", callback_data="a_stats"),
          types.InlineKeyboardButton("👥 Пользователи", callback_data="a_users"))
    k.add(types.InlineKeyboardButton("➕ Добавить файл", callback_data="a_add"),
          types.InlineKeyboardButton("🗑 Файлы", callback_data="a_files"))
    k.add(types.InlineKeyboardButton("🖼 Обложка", callback_data="a_cover"),
          types.InlineKeyboardButton("✏️ Тексты", callback_data="a_texts"))
    k.add(types.InlineKeyboardButton("🔘 Кнопки", callback_data="a_buttons"),
          types.InlineKeyboardButton("📝 Подпись файлов", callback_data="a_dlcap"))
    k.add(types.InlineKeyboardButton("📢 Канал", callback_data="a_channel"),
          types.InlineKeyboardButton("👑 Выдать админку", callback_data="a_admins"))
    k.add(types.InlineKeyboardButton("⬅️ В меню", callback_data="home"))
    return k


# ── вывод главного меню ────────────────────────────────────────────────────
def send_main(chat_id, uid):
    welcome, ents = get_rich("welcome", "Добро пожаловать в бота Логова Хантера")
    cover = get("cover", "")
    if cover:
        bot.send_photo(chat_id, cover, caption=welcome, caption_entities=ents or None,
                       parse_mode=None, reply_markup=kb_main(uid))
    else:
        bot.send_message(chat_id, welcome, entities=ents or None,
                         parse_mode=None, reply_markup=kb_main(uid))

def edit(c, text, markup=None):
    # аккуратно меняем сообщение, учитывая что оно могло быть с картинкой
    try:
        if c.message.content_type == "photo":
            bot.edit_message_caption(text, c.message.chat.id, c.message.message_id, reply_markup=markup)
        else:
            bot.edit_message_text(text, c.message.chat.id, c.message.message_id, reply_markup=markup)
    except Exception:
        bot.send_message(c.message.chat.id, text, reply_markup=markup)


# ── /start ─────────────────────────────────────────────────────────────────
@bot.message_handler(commands=["start"])
def on_start(m):
    u = m.from_user
    c = db()
    c.execute("INSERT OR IGNORE INTO users(id,username,name,joined) VALUES(?,?,?,?)",
              (u.id, u.username or "", u.first_name or "", int(time.time())))
    c.execute("UPDATE users SET username=?, name=? WHERE id=?",
              (u.username or "", u.first_name or "", u.id))
    c.commit(); c.close()
    states.pop(u.id, None)
    if not gate_msg(m.chat.id, u.id):
        return
    send_main(m.chat.id, u.id)

@bot.message_handler(commands=["id"])
def on_id(m):
    bot.reply_to(m, f"Твой ID: <code>{m.from_user.id}</code>")

@bot.message_handler(commands=["addadmin"])
def on_addadmin(m):
    if m.from_user.id != OWNER_ID:
        return
    parts = m.text.split()
    if len(parts) < 2 or not parts[1].lstrip("-").isdigit():
        bot.reply_to(m, "Напиши так: <code>/addadmin 123456789</code>")
        return
    c = db(); c.execute("INSERT OR IGNORE INTO admins(id) VALUES(?)", (int(parts[1]),)); c.commit(); c.close()
    bot.reply_to(m, f"✅ Выдал админку: <code>{parts[1]}</code>")

@bot.message_handler(commands=["deladmin"])
def on_deladmin(m):
    if m.from_user.id != OWNER_ID:
        return
    parts = m.text.split()
    if len(parts) < 2:
        return
    c = db(); c.execute("DELETE FROM admins WHERE id=?", (int(parts[1]),)); c.commit(); c.close()
    bot.reply_to(m, f"Убрал админку: <code>{parts[1]}</code>")


# ── обычные кнопки ─────────────────────────────────────────────────────────
@bot.callback_query_handler(func=lambda c: c.data == "home")
def cb_home(c):
    try: bot.delete_message(c.message.chat.id, c.message.message_id)
    except Exception: pass
    send_main(c.message.chat.id, c.from_user.id)
    bot.answer_callback_query(c.id)

@bot.callback_query_handler(func=lambda c: c.data == "checksub")
def cb_checksub(c):
    if is_subscribed(c.from_user.id):
        try: bot.delete_message(c.message.chat.id, c.message.message_id)
        except Exception: pass
        send_main(c.message.chat.id, c.from_user.id)
        bot.answer_callback_query(c.id, "Спасибо! 🤍")
    else:
        bot.answer_callback_query(c.id, "Ты ещё не подписан на канал 🙈", show_alert=True)

@bot.callback_query_handler(func=lambda c: c.data.startswith("cancel:"))
def cb_cancel(c):
    states.pop(c.from_user.id, None)
    to = c.data.split(":", 1)[1]
    chat = c.message.chat.id; uid = c.from_user.id
    try: bot.delete_message(chat, c.message.message_id)
    except Exception: pass
    if to.startswith("af:") and is_admin(uid):
        render_afcard(chat, int(to.split(":")[1]))
    elif to == "a_files" and is_admin(uid):
        render_afiles(chat)
    elif to in ("admin", "a_buttons") and is_admin(uid):
        bot.send_message(chat, "🛠 <b>Админ-панель</b>", reply_markup=kb_admin())
    else:
        send_main(chat, uid)
    bot.answer_callback_query(c.id, "Отменено")

@bot.callback_query_handler(func=lambda c: c.data == "info")
def cb_info(c):
    if not gate_cb(c): return
    txt, ents = get_rich("info", "Здесь пока нет описания. Админ может его изменить.")
    try: bot.delete_message(c.message.chat.id, c.message.message_id)
    except Exception: pass
    bot.send_message(c.message.chat.id, txt, entities=ents or None, parse_mode=None, reply_markup=kb_back())
    bot.answer_callback_query(c.id)

@bot.callback_query_handler(func=lambda c: c.data == "top")
def cb_top(c):
    if not gate_cb(c): return
    rows = db().execute("SELECT name,downloads FROM files WHERE downloads>0 ORDER BY downloads DESC LIMIT 10").fetchall()
    if not rows:
        edit(c, "🏆 <b>Топ скачиваний</b>\n\nПока никто ничего не скачал.", kb_back()); bot.answer_callback_query(c.id); return
    medals = {1: "🥇", 2: "🥈", 3: "🥉"}
    txt = "🏆 <b>Топ скачиваний</b>\n\n"
    for i, (name, d) in enumerate(rows, 1):
        mark = medals.get(i, f"<b>{i}.</b>")
        txt += f"{mark} {name} — <b>{d}</b>\n"
    edit(c, txt, kb_back())
    bot.answer_callback_query(c.id)

def send_card(chat_id, preview, text, entities, markup):
    # у подписи под фото лимит 1024; если длиннее — шлём фото отдельно, текст отдельным сообщением (лимит 4096)
    if preview and u16(text) > 1024:
        try: bot.send_photo(chat_id, preview)
        except Exception: pass
        bot.send_message(chat_id, text[:4096], entities=entities or None, parse_mode=None, reply_markup=markup)
    elif preview:
        bot.send_photo(chat_id, preview, caption=text, caption_entities=entities or None, parse_mode=None, reply_markup=markup)
    else:
        bot.send_message(chat_id, text, entities=entities or None, parse_mode=None, reply_markup=markup)

def render_files(chat_id):
    rows = db().execute("SELECT id,name FROM files ORDER BY id").fetchall()
    k = types.InlineKeyboardMarkup()
    for fid, name in rows:
        k.add(types.InlineKeyboardButton(f"📄 {name}", callback_data=f"f:{fid}"))
    k.add(types.InlineKeyboardButton("⬅️ Назад", callback_data="home"))
    bot.send_message(chat_id, "📁 <b>Все файлы</b>\n\nВыбери файл:" if rows else "Пока нет файлов 🙁", reply_markup=k)

def render_file_card(chat_id, fid):
    r = db().execute("SELECT name,description,desc_ent,preview,downloads FROM files WHERE id=?", (fid,)).fetchone()
    if not r:
        bot.send_message(chat_id, "Файл удалён."); return
    name, desc, desc_ent, preview, dl = r
    parts = [(name, None, True)]
    if desc:
        parts.append(("\n\n", None, False))
        parts.append((desc, deser_ents(desc_ent), False))
    parts.append((f"\n\n📥 Скачиваний: {dl}", None, False))
    cap, ents = compose(parts)
    k = types.InlineKeyboardMarkup()
    k.add(types.InlineKeyboardButton("⬇️ Скачать", callback_data=f"dl:{fid}"))
    k.add(types.InlineKeyboardButton("⬅️ Назад", callback_data="files"))
    send_card(chat_id, preview, cap, ents, k)

@bot.callback_query_handler(func=lambda c: c.data == "files")
def cb_files(c):
    if not gate_cb(c): return
    try: bot.delete_message(c.message.chat.id, c.message.message_id)
    except Exception: pass
    render_files(c.message.chat.id)
    bot.answer_callback_query(c.id)

@bot.callback_query_handler(func=lambda c: c.data.startswith("f:"))
def cb_file_open(c):
    if not gate_cb(c): return
    try: bot.delete_message(c.message.chat.id, c.message.message_id)
    except Exception: pass
    render_file_card(c.message.chat.id, int(c.data[2:]))
    bot.answer_callback_query(c.id)

def send_file(chat_id, ftype, file_id, name):
    captext, cents = get_rich("dlcap", "Скачано через бота Логова Хантера 🤍")
    cap, ents = compose([(name, None, True), ("\n\n", None, False), (captext, cents, False)])
    senders = {"photo": bot.send_photo, "video": bot.send_video, "audio": bot.send_audio,
               "animation": bot.send_animation}
    fn = senders.get(ftype, bot.send_document)
    try:
        fn(chat_id, file_id, caption=cap, caption_entities=ents or None, parse_mode=None)
    except Exception:
        fn(chat_id, file_id)   # если подпись слишком длинная — шлём файл без неё

@bot.callback_query_handler(func=lambda c: c.data.startswith("dl:"))
def cb_dl(c):
    if not gate_cb(c): return
    fid = int(c.data[3:])
    r = db().execute("SELECT name,file_id,ftype FROM files WHERE id=?", (fid,)).fetchone()
    if not r:
        bot.answer_callback_query(c.id, "Файл удалён"); return
    name, file_id, ftype = r
    try:
        send_file(c.message.chat.id, ftype, file_id, name)
    except Exception as e:
        bot.answer_callback_query(c.id, "Ошибка при отправке"); return
    conn = db()
    first = conn.execute("SELECT 1 FROM dllog WHERE uid=? AND fid=? LIMIT 1", (c.from_user.id, fid)).fetchone()
    if not first:   # считаем только 1 раз на пользователя
        conn.execute("UPDATE files SET downloads=downloads+1 WHERE id=?", (fid,))
    conn.execute("INSERT INTO dllog(uid,fid,ts) VALUES(?,?,?)", (c.from_user.id, fid, int(time.time())))
    conn.commit(); conn.close()
    bot.answer_callback_query(c.id, "Отправил ✅")


# ── админ-панель ───────────────────────────────────────────────────────────
@bot.callback_query_handler(func=lambda c: c.data == "admin")
def cb_admin(c):
    if not is_admin(c.from_user.id):
        bot.answer_callback_query(c.id, "Только для админов"); return
    edit(c, "🛠 <b>Админ-панель</b>", kb_admin())
    bot.answer_callback_query(c.id)

@bot.callback_query_handler(func=lambda c: c.data == "a_stats")
def cb_stats(c):
    if not is_admin(c.from_user.id): return
    conn = db()
    users = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    total_dl = conn.execute("SELECT COALESCE(SUM(downloads),0) FROM files").fetchone()[0]
    rows = conn.execute("SELECT name,downloads FROM files ORDER BY downloads DESC").fetchall()
    conn.close()
    txt = f"📊 <b>Статистика</b>\n\n👥 Пользователей: <b>{users}</b>\n📥 Всего скачиваний: <b>{total_dl}</b>\n\n"
    if rows:
        txt += "<b>По файлам</b> (уникальных скачиваний):\n"
        conn2 = db()
        for i, (name, d) in enumerate(rows, 1):
            crown = " 👑" if i == 1 and d > 0 else ""
            fidr = conn2.execute("SELECT id FROM files WHERE name=? LIMIT 1", (name,)).fetchone()
            last = ""
            if fidr:
                lr = conn2.execute("SELECT d.uid,u.name,u.username,d.ts FROM dllog d LEFT JOIN users u ON u.id=d.uid WHERE d.fid=? ORDER BY d.ts DESC LIMIT 1", (fidr[0],)).fetchone()
                if lr:
                    who = ("@" + lr[2]) if lr[2] else (lr[1] or f"id {lr[0]}")
                    when = time.strftime("%d.%m %H:%M", time.localtime(lr[3]))
                    last = f"\n    └ последний: {who} ({when})"
            txt += f"{i}. {name} — <b>{d}</b>{crown}{last}\n"
        conn2.close()
    else:
        txt += "Файлов пока нет."
    edit(c, txt, kb_back("admin"))
    bot.answer_callback_query(c.id)

@bot.callback_query_handler(func=lambda c: c.data == "a_users")
def cb_users(c):
    if not is_admin(c.from_user.id): return
    conn = db()
    total = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    rows = conn.execute("SELECT id,username,name FROM users ORDER BY joined DESC LIMIT 60").fetchall()
    conn.close()
    txt = f"👥 <b>Пользователи: {total}</b>\n\n"
    for uid, un, nm in rows:
        tag = f"@{un}" if un else "(без ника)"
        txt += f"• {nm or '—'} {tag} — <code>{uid}</code>\n"
    if total > 60:
        txt += f"\n…показаны последние 60 из {total}."
    edit(c, txt, kb_back("admin"))
    bot.answer_callback_query(c.id)

@bot.callback_query_handler(func=lambda c: c.data == "a_add")
def cb_add(c):
    if not is_admin(c.from_user.id): return
    states[c.from_user.id] = ("upload", None)
    edit(c, "📎 Пришли мне файл (документ, фото, видео — любой), и я добавлю его в бота.\n\nОтмена — /start", kb_back("admin"))
    bot.answer_callback_query(c.id)

def render_afiles(chat_id):
    rows = db().execute("SELECT id,name,downloads FROM files ORDER BY id").fetchall()
    k = types.InlineKeyboardMarkup()
    for fid, name, d in rows:
        k.add(types.InlineKeyboardButton(f"📄 {name} ({d})", callback_data=f"af:{fid}"))
    k.add(types.InlineKeyboardButton("➕ Добавить файл", callback_data="a_add"))
    k.add(types.InlineKeyboardButton("⬅️ Назад", callback_data="admin"))
    bot.send_message(chat_id, "🗂 <b>Файлы</b> — выбери, чтобы управлять:" if rows else "Файлов пока нет. Добавь ➕", reply_markup=k)

def render_afcard(chat_id, fid):
    r = db().execute("SELECT name,description,desc_ent,preview,downloads,ftype FROM files WHERE id=?", (fid,)).fetchone()
    if not r:
        bot.send_message(chat_id, "Файл удалён."); return
    name, desc, desc_ent, preview, dl, ftype = r
    parts = [("🗂 ", None, False), (name, None, True), ("\n\n📝 Описание:\n", None, False)]
    if desc:
        parts.append((desc, deser_ents(desc_ent), False))
    else:
        parts.append(("—", None, False))
    parts.append((f"\n\n🖼 Превью: {'есть ✅' if preview else 'нет'}\n📥 Скачиваний: {dl}\n📎 Тип: {ftype}", None, False))
    cap, ents = compose(parts)
    k = types.InlineKeyboardMarkup(row_width=2)
    k.add(types.InlineKeyboardButton("✏️ Название", callback_data=f"afname:{fid}"),
          types.InlineKeyboardButton("📝 Описание", callback_data=f"afdesc:{fid}"))
    k.add(types.InlineKeyboardButton("🖼 Превью", callback_data=f"afprev:{fid}"),
          types.InlineKeyboardButton("📎 Заменить файл", callback_data=f"affile:{fid}"))
    k.add(types.InlineKeyboardButton("⬇️ Скачать", callback_data=f"dl:{fid}"),
          types.InlineKeyboardButton("🗑 Удалить", callback_data=f"afdel:{fid}"))
    k.add(types.InlineKeyboardButton("⬅️ Назад", callback_data="a_files"))
    send_card(chat_id, preview, cap, ents, k)

@bot.callback_query_handler(func=lambda c: c.data == "a_files")
def cb_afiles(c):
    if not is_admin(c.from_user.id): return
    try: bot.delete_message(c.message.chat.id, c.message.message_id)
    except Exception: pass
    render_afiles(c.message.chat.id)
    bot.answer_callback_query(c.id)

@bot.callback_query_handler(func=lambda c: c.data.startswith("af:"))
def cb_afopen(c):
    if not is_admin(c.from_user.id): return
    try: bot.delete_message(c.message.chat.id, c.message.message_id)
    except Exception: pass
    render_afcard(c.message.chat.id, int(c.data[3:]))
    bot.answer_callback_query(c.id)

@bot.callback_query_handler(func=lambda c: c.data.startswith("afname:"))
def cb_afname(c):
    if not is_admin(c.from_user.id): return
    fid = int(c.data.split(":")[1]); states[c.from_user.id] = ("fname", fid)
    edit(c, "Пришли новое <b>название</b> файла.\n\nОтмена — /start", kb_cancel(f"af:{fid}"))
    bot.answer_callback_query(c.id)

@bot.callback_query_handler(func=lambda c: c.data.startswith("afdesc:"))
def cb_afdesc(c):
    if not is_admin(c.from_user.id): return
    fid = int(c.data.split(":")[1]); states[c.from_user.id] = ("fdesc", fid)
    edit(c, "Пришли <b>описание</b> файла — можно с форматированием Telegram (жирный, цитата, спойлер, ссылки, премиум-эмодзи).\nОтправь «-» чтобы убрать описание.\n\nОтмена — /start", kb_cancel(f"af:{fid}"))
    bot.answer_callback_query(c.id)

@bot.callback_query_handler(func=lambda c: c.data.startswith("afprev:"))
def cb_afprev(c):
    if not is_admin(c.from_user.id): return
    fid = int(c.data.split(":")[1]); states[c.from_user.id] = ("fprev", fid)
    edit(c, "Пришли <b>картинку-превью</b> для файла (любой размер).\nОтправь «-» чтобы убрать превью.\n\nОтмена — /start", kb_cancel(f"af:{fid}"))
    bot.answer_callback_query(c.id)

@bot.callback_query_handler(func=lambda c: c.data.startswith("affile:"))
def cb_affile(c):
    if not is_admin(c.from_user.id): return
    fid = int(c.data.split(":")[1]); states[c.from_user.id] = ("ffile", fid)
    edit(c, "Пришли <b>новый файл</b> — он заменит текущий (название/описание/превью останутся).\n\nОтмена — /start", kb_cancel(f"af:{fid}"))
    bot.answer_callback_query(c.id)

@bot.callback_query_handler(func=lambda c: c.data.startswith("afdel:"))
def cb_afdel(c):
    if not is_admin(c.from_user.id): return
    fid = int(c.data.split(":")[1])
    conn = db(); conn.execute("DELETE FROM files WHERE id=?", (fid,)); conn.commit(); conn.close()
    bot.answer_callback_query(c.id, "Файл удалён 🗑")
    try: bot.delete_message(c.message.chat.id, c.message.message_id)
    except Exception: pass
    render_afiles(c.message.chat.id)

@bot.callback_query_handler(func=lambda c: c.data == "a_cover")
def cb_cover(c):
    if not is_admin(c.from_user.id): return
    states[c.from_user.id] = ("cover", None)
    edit(c, "🖼 Пришли картинку — она станет оформлением главного меню (любой размер).\n\nОтмена — /start", kb_back("admin"))
    bot.answer_callback_query(c.id)

@bot.callback_query_handler(func=lambda c: c.data == "a_texts")
def cb_texts(c):
    if not is_admin(c.from_user.id): return
    k = types.InlineKeyboardMarkup()
    k.add(types.InlineKeyboardButton("✏️ Приветствие", callback_data="t_welcome"))
    k.add(types.InlineKeyboardButton("✏️ Информация", callback_data="t_info"))
    k.add(types.InlineKeyboardButton("⬅️ Назад", callback_data="admin"))
    edit(c, "Что изменить?", k)
    bot.answer_callback_query(c.id)

@bot.callback_query_handler(func=lambda c: c.data in ("t_welcome", "t_info"))
def cb_settext(c):
    if not is_admin(c.from_user.id): return
    which = "welcome" if c.data == "t_welcome" else "info"
    states[c.from_user.id] = ("text", which)
    name = "приветствия (главное меню)" if which == "welcome" else "информации"
    edit(c, f"✏️ Пришли новый текст {name}.\n\nОтмена — /start", kb_back("admin"))
    bot.answer_callback_query(c.id)

@bot.callback_query_handler(func=lambda c: c.data == "a_channel")
def cb_channel(c):
    if not is_admin(c.from_user.id): return
    states[c.from_user.id] = ("channel", None)
    edit(c, f"Сейчас канал обязательной подписки: <b>{channel()}</b>\n\nПришли новый (например <code>@logovo_hunter</code>), или «-» чтобы отключить обязательную подписку.\n\n⚠️ Бот должен быть <b>администратором</b> этого канала, иначе проверка подписки не работает.\n\nОтмена — /start", kb_cancel("admin"))
    bot.answer_callback_query(c.id)

@bot.callback_query_handler(func=lambda c: c.data == "a_admins")
def cb_admins(c):
    if c.from_user.id != OWNER_ID:
        bot.answer_callback_query(c.id, "Только владелец"); return
    rows = db().execute("SELECT id FROM admins").fetchall()
    lst = "\n".join(f"• <code>{r[0]}</code>" for r in rows) or "никого"
    txt = ("👑 <b>Админы</b>\n\n" + lst +
           "\n\nВыдать: <code>/addadmin ID</code>\nУбрать: <code>/deladmin ID</code>\n\n"
           "ID человека: пусть напишет боту /id")
    edit(c, txt, kb_back("admin"))
    bot.answer_callback_query(c.id)


@bot.callback_query_handler(func=lambda c: c.data == "a_emoji")
def cb_emoji(c):
    if not is_admin(c.from_user.id): return
    k = types.InlineKeyboardMarkup()
    k.add(types.InlineKeyboardButton(f'{get("emoji_dl","📥")} Скачать', callback_data="em:dl"))
    k.add(types.InlineKeyboardButton(f'{get("emoji_top","🏆")} Топ скачиваний', callback_data="em:top"))
    k.add(types.InlineKeyboardButton(f'{get("emoji_info","ℹ️")} Информация', callback_data="em:info"))
    k.add(types.InlineKeyboardButton("⬅️ Назад", callback_data="admin"))
    edit(c, "Нажми на кнопку и пришли новый эмодзи для неё.\n\n⚠️ На кнопках Telegram работают только обычные эмодзи, премиум/кастомные там не показываются (это ограничение Telegram, не бота). Премиум-эмодзи можно вставлять в тексты — приветствие и «Информация».", k)
    bot.answer_callback_query(c.id)

@bot.callback_query_handler(func=lambda c: c.data.startswith("em:"))
def cb_emoji_set(c):
    if not is_admin(c.from_user.id): return
    states[c.from_user.id] = ("emoji", c.data[3:])
    edit(c, "Пришли эмодзи, который поставить на эту кнопку.\n\nОтмена — /start", kb_back("a_emoji"))
    bot.answer_callback_query(c.id)

@bot.callback_query_handler(func=lambda c: c.data == "a_buttons")
def cb_buttons(c):
    if not is_admin(c.from_user.id): return
    k = types.InlineKeyboardMarkup(row_width=2)
    for key, title in (("dl", "Скачать"), ("top", "Топ"), ("info", "Инфо")):
        k.add(types.InlineKeyboardButton(f"😀 {title}: эмодзи", callback_data=f"em:{key}"),
              types.InlineKeyboardButton(f"✏️ {title}: текст", callback_data=f"lbl:{key}"))
    k.add(types.InlineKeyboardButton("⬅️ Назад", callback_data="admin"))
    edit(c, "Настройка кнопок меню — эмодзи и текст:\n\n⚠️ Премиум/кастомные эмодзи на кнопках Telegram не показывает (ограничение Telegram). Их можно в текстах — приветствие и «Информация».", k)
    bot.answer_callback_query(c.id)

@bot.callback_query_handler(func=lambda c: c.data.startswith("lbl:"))
def cb_label_set(c):
    if not is_admin(c.from_user.id): return
    states[c.from_user.id] = ("label", c.data[4:])
    edit(c, "Пришли новый текст для этой кнопки.\n\nОтмена — /start", kb_cancel("a_buttons"))
    bot.answer_callback_query(c.id)

@bot.callback_query_handler(func=lambda c: c.data == "a_dlcap")
def cb_dlcap(c):
    if not is_admin(c.from_user.id): return
    states[c.from_user.id] = ("dlcap", None)
    edit(c, "Подпись, которая идёт вместе с файлом при скачивании (название файла добавляется сверху автоматически).\n\nПришли новый текст — можно с форматированием Telegram (жирный, цитата, спойлер и т.д.).\n\nОтмена — /start", kb_cancel("admin"))
    bot.answer_callback_query(c.id)

# ── приём ввода от админа (файлы, картинки, тексты) ────────────────────────
@bot.message_handler(content_types=["document", "photo", "video", "audio", "animation"])
def on_media(m):
    st = states.get(m.from_user.id)
    if not st or not is_admin(m.from_user.id):
        return
    action, data = st
    if action == "fprev":
        if m.content_type != "photo":
            bot.reply_to(m, "Нужна именно картинка."); return
        conn = db(); conn.execute("UPDATE files SET preview=? WHERE id=?", (m.photo[-1].file_id, data)); conn.commit(); conn.close()
        states.pop(m.from_user.id, None)
        bot.reply_to(m, "✅ Превью обновлено.")
        render_afcard(m.chat.id, data); return
    if action == "ffile":
        if m.content_type == "document": fid, ftype = m.document.file_id, "document"
        elif m.content_type == "photo":  fid, ftype = m.photo[-1].file_id, "photo"
        elif m.content_type == "video":  fid, ftype = m.video.file_id, "video"
        elif m.content_type == "audio":  fid, ftype = m.audio.file_id, "audio"
        else:                            fid, ftype = m.animation.file_id, "animation"
        conn = db(); conn.execute("UPDATE files SET file_id=?, ftype=? WHERE id=?", (fid, ftype, data)); conn.commit(); conn.close()
        states.pop(m.from_user.id, None)
        bot.reply_to(m, "✅ Файл заменён.")
        render_afcard(m.chat.id, data); return
    if action == "cover":
        if m.content_type != "photo":
            bot.reply_to(m, "Нужна именно картинка.")
            return
        put("cover", m.photo[-1].file_id)
        states.pop(m.from_user.id, None)
        bot.reply_to(m, "✅ Обложка обновлена.")
        send_main(m.chat.id, m.from_user.id)
    elif action == "upload":
        if m.content_type == "document":
            fid, ftype, default = m.document.file_id, "document", m.document.file_name or "Файл"
        elif m.content_type == "photo":
            fid, ftype, default = m.photo[-1].file_id, "photo", "Картинка"
        elif m.content_type == "video":
            fid, ftype, default = m.video.file_id, "video", "Видео"
        elif m.content_type == "audio":
            fid, ftype, default = m.audio.file_id, "audio", (m.audio.file_name or "Аудио")
        else:
            fid, ftype, default = m.animation.file_id, "animation", "Гифка"
        states[m.from_user.id] = ("name", (fid, ftype, default))
        bot.reply_to(m, f"Как назвать файл? (как будет в списке)\nПришли название или отправь точку «.» чтобы оставить «{default}».",
                     reply_markup=kb_cancel("admin"))

@bot.message_handler(func=lambda m: True, content_types=["text"])
def on_text(m):
    st = states.get(m.from_user.id)
    if not st or not is_admin(m.from_user.id):
        return
    action, data = st
    if action == "fname":
        conn = db(); conn.execute("UPDATE files SET name=? WHERE id=?", (m.text.strip()[:60], data)); conn.commit(); conn.close()
        states.pop(m.from_user.id, None)
        bot.reply_to(m, "✅ Название изменено.")
        render_afcard(m.chat.id, data); return
    if action == "fdesc":
        if m.text.strip() == "-":
            desc, ent_json = "", ""
        else:
            desc, ent_json = m.text[:1000], ser_ents(m.entities)
        conn = db(); conn.execute("UPDATE files SET description=?, desc_ent=? WHERE id=?", (desc, ent_json, data)); conn.commit(); conn.close()
        states.pop(m.from_user.id, None)
        bot.reply_to(m, "✅ Описание обновлено.")
        render_afcard(m.chat.id, data); return
    if action == "channel":
        ch = m.text.strip()
        put("channel", "" if ch == "-" else ch)
        states.pop(m.from_user.id, None)
        bot.reply_to(m, "✅ Готово." + ("" if ch == "-" else " Не забудь сделать бота админом канала."))
        return
    if action == "text":
        put_rich(data, m.text, m.entities)   # сохраняем вместе с премиум-эмодзи, если они есть
        states.pop(m.from_user.id, None)
        bot.reply_to(m, "✅ Сохранил.")
        send_main(m.chat.id, m.from_user.id)
    elif action == "emoji":
        em = (m.text or "").strip()[:8]
        if not em:
            bot.reply_to(m, "Пришли именно эмодзи."); return
        put("emoji_" + data, em)
        states.pop(m.from_user.id, None)
        bot.reply_to(m, "✅ Эмодзи обновлён.")
        send_main(m.chat.id, m.from_user.id)
    elif action == "label":
        put("label_" + data, m.text.strip()[:40])
        states.pop(m.from_user.id, None)
        bot.reply_to(m, "✅ Текст кнопки обновлён.")
        send_main(m.chat.id, m.from_user.id)
    elif action == "dlcap":
        put_rich("dlcap", m.text, m.entities)
        states.pop(m.from_user.id, None)
        bot.reply_to(m, "✅ Подпись к файлам обновлена.")
    elif action == "name":
        fid, ftype, default = data
        name = default if m.text.strip() == "." else m.text.strip()[:60]
        conn = db()
        cur = conn.execute("INSERT INTO files(name,file_id,ftype,added) VALUES(?,?,?,?)",
                           (name, fid, ftype, int(time.time())))
        new_id = cur.lastrowid
        conn.commit(); conn.close()
        states.pop(m.from_user.id, None)
        bot.reply_to(m, f"✅ Файл «{name}» добавлен. Можешь задать описание и превью:")
        render_afcard(m.chat.id, new_id)


if __name__ == "__main__":
    if BOT_TOKEN == "ВСТАВЬ_ТОКЕН_СЮДА" or not OWNER_ID:
        print("!! Открой bot.py и впиши BOT_TOKEN и OWNER_ID (или задай их в переменных окружения).")
    init_db()
    def keepalive():
        while True:
            time.sleep(300)   # каждые 5 минут лёгкий запрос, чтобы процесс не простаивал
            try: bot.get_me()
            except Exception: pass
    threading.Thread(target=keepalive, daemon=True).start()
    print("Бот запущен. Нажми Ctrl+C для остановки.")
    bot.infinity_polling(skip_pending=True, timeout=30)
