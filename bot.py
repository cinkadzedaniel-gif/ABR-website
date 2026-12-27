#!/usr/bin/env python3
"""Small dependency-free Telegram reminder bot for ABR and ELL."""
from __future__ import annotations

import base64
import json
import os
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent
DB_PATH = Path(os.environ.get("BOT_DB_PATH", ROOT / "bot_state.sqlite3"))
TIMEZONE = ZoneInfo(os.environ.get("BOT_TIMEZONE", "Europe/Kyiv"))
BOT_USERNAME = os.environ.get("BOT_USERNAME", "ELLStudyReminderBot").lstrip("@")
SITES = {
    "abr": ("ABR · Always the Best Result", "https://alwaysthebestresult.vercel.app/"),
    "ell": ("ELL · Easy Language Learning", "https://ellschool.vercel.app/"),
}
SESSIONS: dict[int, dict] = {}
TOKEN = ""


def load_config() -> None:
    """Read only expected settings from .env; never print or log their values."""
    values = {}
    env_path = ROOT / ".env"
    if env_path.exists():
        for line in env_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("export "):
                line = line[7:].strip()
            if "=" not in line:
                continue
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip().strip("\"'")
    global TOKEN, BOT_USERNAME, TIMEZONE
    TOKEN = os.environ.get("BOT_TOKEN") or values.get("BOT_TOKEN", "")
    BOT_USERNAME = (os.environ.get("BOT_USERNAME") or values.get("BOT_USERNAME") or BOT_USERNAME).lstrip("@")
    timezone_name = os.environ.get("BOT_TIMEZONE") or values.get("BOT_TIMEZONE")
    if timezone_name:
        TIMEZONE = ZoneInfo(timezone_name)


def db() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("""CREATE TABLE IF NOT EXISTS users(
        chat_id INTEGER PRIMARY KEY, paused INTEGER NOT NULL DEFAULT 0,
        created_at INTEGER NOT NULL)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS reminders(
        id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id INTEGER NOT NULL,
        site TEXT NOT NULL, title TEXT NOT NULL, due_at INTEGER NOT NULL,
        status TEXT NOT NULL DEFAULT 'scheduled', created_at INTEGER NOT NULL)""")
    conn.execute("CREATE INDEX IF NOT EXISTS reminders_due ON reminders(status,due_at)")
    conn.execute("""CREATE TABLE IF NOT EXISTS bot_state(
        key TEXT PRIMARY KEY, value TEXT NOT NULL)""")
    conn.commit()
    return conn


def api(method: str, payload: dict | None = None) -> dict:
    if not TOKEN:
        raise RuntimeError("BOT_TOKEN is not configured")
    body = json.dumps(payload or {}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{TOKEN}/{method}",
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=35) as response:
            result = json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        # Avoid printing exception/request objects because URLs contain the token.
        raise RuntimeError(f"Telegram request failed ({type(exc).__name__})") from None
    if not result.get("ok"):
        raise RuntimeError("Telegram API rejected the request")
    return result


def keyboard(rows: list[list[tuple[str, str]]]) -> dict:
    return {"inline_keyboard": [[{"text": text, "callback_data": data} for text, data in row] for row in rows]}


def main_menu(chat_id: int, notice: str = "") -> None:
    conn = db()
    user = conn.execute("SELECT paused FROM users WHERE chat_id=?", (chat_id,)).fetchone()
    paused = bool(user["paused"]) if user else False
    conn.close()
    text = (notice + "\n\n" if notice else "") + "Привіт! Я нагадаю про урок і додам кнопку переходу до потрібного сайту."
    api("sendMessage", {"chat_id": chat_id, "text": text, "reply_markup": keyboard([
        [("＋ Створити нагадування", "create")],
        [("Мої нагадування", "list")],
        [("⏸ Пауза нагадувань" if not paused else "▶️ Увімкнути нагадування", "toggle")],
    ])})


def send_sites(chat_id: int, intro: str = "Для якого сайту поставити нагадування?") -> None:
    api("sendMessage", {"chat_id": chat_id, "text": intro, "reply_markup": keyboard([
        [("ABR · Python", "site:abr")], [("ELL · Мови", "site:ell")],
        [("Скасувати", "cancel-flow")],
    ])})


def answer_callback(callback_id: str, text: str = "") -> None:
    try:
        api("answerCallbackQuery", {"callback_query_id": callback_id, "text": text})
    except RuntimeError:
        pass


def pretty_dt(timestamp: int) -> str:
    return datetime.fromtimestamp(timestamp, TIMEZONE).strftime("%d.%m.%Y о %H:%M")


def list_reminders(chat_id: int) -> None:
    conn = db()
    rows = conn.execute("""SELECT id,site,title,due_at FROM reminders
        WHERE chat_id=? AND status='scheduled' ORDER BY due_at LIMIT 20""", (chat_id,)).fetchall()
    conn.close()
    if not rows:
        api("sendMessage", {"chat_id": chat_id, "text": "Активних нагадувань немає.", "reply_markup": keyboard([[ ("＋ Створити нагадування", "create") ]])})
        return
    for row in rows:
        site_name = SITES.get(row["site"], (row["site"], ""))[0]
        api("sendMessage", {
            "chat_id": chat_id,
            "text": f"{site_name}\n{row['title']}\n{pretty_dt(row['due_at'])}",
            "reply_markup": keyboard([[("Скасувати нагадування", f"cancel-rem:{row['id']}")]]),
        })
    api("sendMessage", {"chat_id": chat_id, "text": "Керування:", "reply_markup": keyboard([[("＋ Нове нагадування", "create")]])})


def parse_start_payload(payload: str) -> dict | None:
    # Site buttons use a compact payload to stay under Telegram's 64-byte limit.
    match = re.fullmatch(r"lesson_(abr|ell)_(\d{4}-\d{2}-\d{2})", payload or "")
    if match:
        return {"site": match.group(1), "date": match.group(2)}
    if payload.startswith("r_"):
        try:
            raw = base64.urlsafe_b64decode(payload[2:] + "=" * (-len(payload[2:]) % 4))
            value = json.loads(raw.decode("utf-8"))
            if value.get("site") in SITES and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value.get("date", "")):
                return {"site": value["site"], "date": value["date"], "title": str(value.get("title", ""))[:80]}
        except (ValueError, UnicodeDecodeError, json.JSONDecodeError):
            return None
    return None


def begin_from_site(chat_id: int, payload: str) -> bool:
    details = parse_start_payload(payload)
    if not details:
        return False
    SESSIONS[chat_id] = {**details, "step": "time" if details.get("date") else "date"}
    date_hint = f" на {datetime.strptime(details['date'], '%Y-%m-%d').strftime('%d.%m.%Y')}" if details.get("date") else ""
    api("sendMessage", {
        "chat_id": chat_id,
        "text": f"Поставимо нагадування для {SITES[details['site']][0]}{date_hint}.\n\nВведи час нагадування у форматі ГГ:ХХ (наприклад, 18:30). Напиши /cancel, щоб скасувати.",
        "reply_markup": keyboard([[("Скасувати", "cancel-flow")]]),
    })
    return True


def parse_local_date(value: str) -> str | None:
    value = value.strip()
    for fmt in ("%d.%m.%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(value, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def finish_reminder(chat_id: int, draft: dict, title: str) -> None:
    local = datetime.strptime(draft["date"] + " " + draft["time"], "%Y-%m-%d %H:%M").replace(tzinfo=TIMEZONE)
    if local.timestamp() <= time.time():
        SESSIONS[chat_id] = {**draft, "step": "time"}
        api("sendMessage", {"chat_id": chat_id, "text": "Цей час уже минув. Введи майбутній час у форматі ГГ:ХХ."})
        return
    conn = db()
    conn.execute("INSERT OR IGNORE INTO users(chat_id,paused,created_at) VALUES(?,0,?)", (chat_id, int(time.time())))
    conn.execute("INSERT INTO reminders(chat_id,site,title,due_at,created_at) VALUES(?,?,?,?,?)",
                 (chat_id, draft["site"], title.strip()[:180], int(local.timestamp()), int(time.time())))
    conn.commit(); conn.close()
    del SESSIONS[chat_id]
    site_name = SITES[draft["site"]][0]
    api("sendMessage", {"chat_id": chat_id,
        "text": f"Готово. Нагадаю про «{title.strip()[:180]}»\n{site_name} · {pretty_dt(int(local.timestamp()))}.",
        "reply_markup": {"inline_keyboard": [
            [{"text": "Відкрити сайт", "url": SITES[draft["site"]][1]}],
            [{"text": "Меню", "callback_data": "menu"}],
        ]}})


def handle_text(chat_id: int, text: str, message: dict) -> None:
    text = text.strip()
    if text.startswith("/"):
        command = text.split()[0].split("@", 1)[0].lower()
        if command == "/start":
            conn = db(); conn.execute("INSERT OR IGNORE INTO users(chat_id,paused,created_at) VALUES(?,0,?)", (chat_id, int(time.time()))); conn.commit(); conn.close()
            payload = text.partition(" ")[2].strip()
            if not begin_from_site(chat_id, payload):
                main_menu(chat_id, "Нагадування тут синхронізуються окремо для ABR та ELL.")
            return
        if command in ("/help", "/menu"):
            main_menu(chat_id); return
        if command in ("/new", "/remind"):
            send_sites(chat_id); return
        if command in ("/list", "/reminders"):
            list_reminders(chat_id); return
        if command == "/pause":
            set_paused(chat_id, True); return
        if command == "/resume":
            set_paused(chat_id, False); return
        if command == "/cancel":
            SESSIONS.pop(chat_id, None); main_menu(chat_id, "Створення скасовано."); return
        api("sendMessage", {"chat_id": chat_id, "text": "Не знаю такої команди. Напиши /help."}); return

    draft = SESSIONS.get(chat_id)
    if not draft:
        api("sendMessage", {"chat_id": chat_id, "text": "Щоб створити нагадування, скористайся /new або кнопками меню."})
        return
    if draft["step"] == "date":
        date = parse_local_date(text)
        if not date:
            api("sendMessage", {"chat_id": chat_id, "text": "Не розпізнав дату. Введи ДД.ММ.РРРР, наприклад 17.01.2027."}); return
        draft["date"] = date; draft["step"] = "time"
        api("sendMessage", {"chat_id": chat_id, "text": "Тепер введи час нагадування у форматі ГГ:ХХ, наприклад 18:30."}); return
    if draft["step"] == "time":
        match = re.fullmatch(r"([01]?\d|2[0-3]):([0-5]\d)", text)
        if not match:
            api("sendMessage", {"chat_id": chat_id, "text": "Введи час у форматі ГГ:ХХ, наприклад 18:30."}); return
        draft["time"] = f"{int(match.group(1)):02d}:{match.group(2)}"
        try:
            at = datetime.strptime(draft["date"] + " " + draft["time"], "%Y-%m-%d %H:%M").replace(tzinfo=TIMEZONE)
        except ValueError:
            api("sendMessage", {"chat_id": chat_id, "text": "Такої дати не існує. Почни з /new."}); SESSIONS.pop(chat_id, None); return
        if at.timestamp() <= time.time():
            api("sendMessage", {"chat_id": chat_id, "text": "Цей час уже минув. Введи майбутній час."}); return
        draft["step"] = "title"
        api("sendMessage", {"chat_id": chat_id, "text": "Як назвати нагадування? Напиши тему уроку або коротку назву."}); return
    if draft["step"] == "title":
        if not text:
            api("sendMessage", {"chat_id": chat_id, "text": "Додай коротку назву нагадування."}); return
        finish_reminder(chat_id, draft, text)


def set_paused(chat_id: int, paused: bool) -> None:
    conn = db(); conn.execute("INSERT INTO users(chat_id,paused,created_at) VALUES(?,?,?) ON CONFLICT(chat_id) DO UPDATE SET paused=excluded.paused", (chat_id, int(paused), int(time.time()))); conn.commit(); conn.close()
    main_menu(chat_id, "Нагадування поставлені на паузу." if paused else "Нагадування знову активні.")


def handle_callback(callback: dict) -> None:
    callback_id = callback.get("id", "")
    chat_id = callback.get("message", {}).get("chat", {}).get("id")
    value = callback.get("data", "")
    answer_callback(callback_id)
    if chat_id is None:
        return
    if value == "menu": main_menu(chat_id); return
    if value == "create": send_sites(chat_id); return
    if value == "list": list_reminders(chat_id); return
    if value == "toggle":
        conn = db(); row = conn.execute("SELECT paused FROM users WHERE chat_id=?", (chat_id,)).fetchone(); conn.close()
        set_paused(chat_id, not bool(row["paused"]) if row else True); return
    if value == "cancel-flow": SESSIONS.pop(chat_id, None); main_menu(chat_id, "Створення скасовано."); return
    if value.startswith("site:"):
        site = value.partition(":")[2]
        if site not in SITES: return
        SESSIONS[chat_id] = {"site": site, "step": "date"}
        api("sendMessage", {"chat_id": chat_id, "text": "На яку дату поставити нагадування? Введи ДД.ММ.РРРР, наприклад 17.01.2027.", "reply_markup": keyboard([[("Скасувати", "cancel-flow")]])}); return
    if value.startswith("cancel-rem:"):
        reminder_id = value.partition(":")[2]
        conn = db(); conn.execute("UPDATE reminders SET status='cancelled' WHERE id=? AND chat_id=? AND status='scheduled'", (reminder_id, chat_id)); conn.commit(); conn.close()
        api("editMessageText", {"chat_id": chat_id, "message_id": callback["message"]["message_id"], "text": "Нагадування скасовано."}); return


def deliver_due() -> None:
    conn = db()
    rows = conn.execute("""SELECT r.*,u.paused FROM reminders r JOIN users u USING(chat_id)
        WHERE r.status='scheduled' AND r.due_at<=? ORDER BY r.due_at LIMIT 50""", (int(time.time()),)).fetchall()
    for row in rows:
        if row["paused"]:
            continue
        title, url = SITES.get(row["site"], SITES["abr"])
        try:
            api("sendMessage", {
                "chat_id": row["chat_id"],
                "text": f"🔔 Нагадування\n{row['title']}\n{title} · {pretty_dt(row['due_at'])}",
                "reply_markup": {"inline_keyboard": [[{"text": "Відкрити сайт", "url": url}]]},
            })
            conn.execute("UPDATE reminders SET status='sent' WHERE id=?", (row["id"],))
        except RuntimeError as exc:
            # Do not reveal configuration values or request URLs in logs.
            print(f"Could not deliver reminder #{row['id']} ({type(exc).__name__})", file=sys.stderr)
    conn.commit(); conn.close()


def run() -> None:
    load_config()
    if not TOKEN:
        raise SystemExit("BOT_TOKEN не знайдено. Додай BOT_TOKEN=... у .env або змінну середовища.")
    conn = db()
    row = conn.execute("SELECT value FROM bot_state WHERE key='offset'").fetchone()
    offset = int(row["value"]) if row else 0
    conn.close()
    print("Telegram-нагадування ABR + ELL запущено. Токен не виводиться.")
    while True:
        try:
            updates = api("getUpdates", {"offset": offset, "timeout": 25, "allowed_updates": ["message", "callback_query"]}).get("result", [])
            for update in updates:
                offset = max(offset, int(update["update_id"]) + 1)
                if update.get("callback_query"):
                    handle_callback(update["callback_query"])
                elif update.get("message"):
                    message = update["message"]
                    if message.get("chat", {}).get("type") == "private" and message.get("text"):
                        handle_text(message["chat"]["id"], message["text"], message)
                conn = db(); conn.execute("INSERT INTO bot_state(key,value) VALUES('offset',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (str(offset),)); conn.commit(); conn.close()
            deliver_due()
        except KeyboardInterrupt:
            print("\nБота зупинено."); return
        except Exception as exc:
            # Keep the process alive, but never display a request URL or token.
            print(f"Тимчасова помилка бота: {type(exc).__name__}", file=sys.stderr)
            time.sleep(5)


if __name__ == "__main__":
    run()
