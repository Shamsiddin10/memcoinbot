"""
Admin Panel moduli — Telegram bot uchun to'liq boshqaruv paneli.

Xavfsizlik:
  - Telefon raqam + parol bilan kirish
  - Sessiya 30 daqiqa amal qiladi
  - Noto'g'ri urinishlar logga yoziladi
  - Faqat 1 ta admin (multi-admin kengaytirish mumkin)

.env ga qo'shing:
  ADMIN_PHONE=+998901234567
  ADMIN_PASSWORD=sizning_parol
"""
import hashlib
import json
import logging
import os
import time

import httpx
from dotenv import load_dotenv

load_dotenv()
log = logging.getLogger("jupiter-bot")

TG_TOKEN = (os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()
TG_CHAT_ID = (os.getenv("TELEGRAM_CHAT_ID") or "").strip()
TG_API = f"https://api.telegram.org/bot{TG_TOKEN}" if TG_TOKEN else ""

# Admin sozlamalari
ADMIN_PHONE = (os.getenv("ADMIN_PHONE") or "").strip()
ADMIN_PASSWORD = (os.getenv("ADMIN_PASSWORD") or "").strip()

# Sessiyalar: chat_id -> {"authenticated": bool, "expires": timestamp, "step": str}
_sessions = {}
SESSION_TIMEOUT = 1800  # 30 daqiqa
MAX_ATTEMPTS = 5        # noto'g'ri urinishlar limiti
_failed_attempts = {}   # chat_id -> {"count": int, "locked_until": timestamp}
LOCKOUT_SEC = 300       # 5 daqiqa qulflash

# Bot holati — tg_commands dan ulashiladi
_state = {}


def init(state_ref):
    """Bot holatini ulash."""
    global _state
    _state = state_ref


def _send(chat_id, text, keyboard=None, parse_mode="HTML"):
    """Telegram ga xabar yuborish."""
    payload = {
        "chat_id": chat_id,
        "text": text[:4096],
        "parse_mode": parse_mode,
        "disable_web_page_preview": True,
    }
    if keyboard:
        payload["reply_markup"] = json.dumps({"inline_keyboard": keyboard})
    try:
        httpx.post(f"{TG_API}/sendMessage", json=payload, timeout=10)
    except Exception as e:
        log.warning(f"Admin panel send xato: {e}")


def _delete_msg(chat_id, msg_id):
    """Xabarni o'chirish (parolni yashirish uchun)."""
    try:
        httpx.post(f"{TG_API}/deleteMessage",
                   json={"chat_id": chat_id, "message_id": msg_id}, timeout=5)
    except Exception:
        pass


def _is_locked(chat_id):
    """Foydalanuvchi qulflanganmi."""
    fa = _failed_attempts.get(chat_id)
    if fa and fa.get("locked_until", 0) > time.time():
        remaining = int(fa["locked_until"] - time.time())
        return True, remaining
    return False, 0


def _record_fail(chat_id):
    """Noto'g'ri urinishni yozish."""
    if chat_id not in _failed_attempts:
        _failed_attempts[chat_id] = {"count": 0, "locked_until": 0}
    _failed_attempts[chat_id]["count"] += 1
    count = _failed_attempts[chat_id]["count"]
    log.warning(f"Admin kirish urinishi muvaffaqiyatsiz: chat_id={chat_id}, urinish={count}")
    if count >= MAX_ATTEMPTS:
        _failed_attempts[chat_id]["locked_until"] = time.time() + LOCKOUT_SEC
        log.warning(f"Admin panel qulflandi: chat_id={chat_id}, {LOCKOUT_SEC}s")
        return True  # qulflandi
    return False


def _reset_fails(chat_id):
    """Muvaffaqiyatli kirganda urinishlarni tozalash."""
    _failed_attempts.pop(chat_id, None)


def is_authenticated(chat_id):
    """Foydalanuvchi autentifikatsiya qilinganmi."""
    s = _sessions.get(chat_id)
    if s and s.get("authenticated") and s.get("expires", 0) > time.time():
        return True
    return False


def _authenticate(chat_id):
    """Sessiya yaratish."""
    _sessions[chat_id] = {
        "authenticated": True,
        "expires": time.time() + SESSION_TIMEOUT,
        "step": None,
    }
    _reset_fails(chat_id)
    log.info(f"Admin kirdi: chat_id={chat_id}")


def logout(chat_id):
    """Sessiyani tugatish."""
    _sessions.pop(chat_id, None)


# ---------- .ENV YANGILASH ----------

def _update_env(key, value):
    """
    .env fayldagi kalit qiymatini yangilash.
    Fayl mavjud bo'lsa o'zgartiradi, bo'lmasa qo'shadi.
    """
    env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
    try:
        with open(env_path, "r", encoding="utf-8") as f:
            lines = f.readlines()

        found = False
        new_lines = []
        for line in lines:
            stripped = line.strip()
            if stripped.startswith(f"{key}=") or stripped.startswith(f"{key} ="):
                new_lines.append(f"{key}={value}\n")
                found = True
            else:
                new_lines.append(line)

        if not found:
            new_lines.append(f"{key}={value}\n")

        with open(env_path, "w", encoding="utf-8") as f:
            f.writelines(new_lines)
        return True
    except Exception as e:
        log.error(f".env yangilashda xato: {e}")
        return False


def _page_credentials(chat_id):
    """Telefon/parol o'zgartirish sahifasi."""
    text = (
        f"🔑 <b>ADMIN SOZLAMALARI</b>\n"
        f"{'━' * 30}\n\n"
        f"📱 Telefon: <code>{ADMIN_PHONE}</code>\n"
        f"🔑 Parol: <code>{'*' * len(ADMIN_PASSWORD)}</code>\n\n"
        f"Quyidagi tugmalardan birini tanlang:"
    )
    keyboard = [
        [{"text": "📱 Telefon o'zgartirish", "callback_data": "adm_change_phone"},
         {"text": "🔑 Parol o'zgartirish", "callback_data": "adm_change_password"}],
        [{"text": "◀️ Orqaga", "callback_data": "adm_full_status"}],
    ]
    _send(chat_id, text, keyboard)


# ---------- ADMIN PANEL SAHIFALARI ----------

def _admin_menu():
    """Admin panel asosiy menyusi."""
    return [
        [{"text": "📊 To'liq holat", "callback_data": "adm_full_status"},
         {"text": "📈 Pozitsiyalar", "callback_data": "adm_positions"}],
        [{"text": "📉 Statistika", "callback_data": "adm_stats"},
         {"text": "💰 Moliyaviy hisobot", "callback_data": "adm_finance"}],
        [{"text": "⚙️ Sozlamalar", "callback_data": "adm_settings"},
         {"text": "📋 Log (oxirgi)", "callback_data": "adm_log"}],
        [{"text": "⏸ Pauza/Davom", "callback_data": "adm_pause"},
         {"text": "💥 Hammasini sot", "callback_data": "adm_sell_all"}],
        [{"text": "🔄 BAD list", "callback_data": "adm_badlist"},
         {"text": "🕐 Sessiya uzaytirish", "callback_data": "adm_extend"}],
        [{"text": "🔑 Parol/Telefon o'zgartirish", "callback_data": "adm_credentials"}],
        [{"text": "🛑 Bot to'xtatish", "callback_data": "adm_stop"},
         {"text": "🚪 Chiqish", "callback_data": "adm_logout"}],
    ]


def _page_full_status(chat_id):
    """To'liq holat — hamma ma'lumot bir joyda."""
    pos = _state.get("pos", {})
    acct = _state.get("acct")
    stats = _state.get("stats")
    goal = _state.get("goal", 0)

    if not acct:
        _send(chat_id, "⚠️ Bot hali ishga tushmagan.", _admin_menu())
        return

    cash = acct.cash_usd()
    pos_value = sum(p.get("units", 0) * p.get("last", p.get("entry", 0)) for p in pos.values())
    equity = cash + pos_value
    elapsed = time.time() - _state.get("started_at", time.time())
    hours = elapsed / 3600

    is_paused = _state.get("paused", False)
    is_running = _state.get("running", True)
    status_icon = "🟢" if is_running and not is_paused else "⏸" if is_paused else "🔴"
    status_text = "Ishlayapti" if is_running and not is_paused else "Pauzada" if is_paused else "To'xtagan"

    # PnL hisobi
    total_cost = sum(p.get("cost", 0) for p in pos.values())
    unrealized_pnl = pos_value - total_cost
    realized_pnl = stats.total_pnl_usd if stats else 0

    text = (
        f"🔐 <b>ADMIN PANEL — TO'LIQ HOLAT</b>\n"
        f"{'━' * 30}\n\n"
        f"{status_icon} Holat: <b>{status_text}</b>\n"
        f"📋 Rejim: <b>{_state.get('mode', '???')}</b>\n"
        f"⏱ Vaqt: <b>{hours:.1f} soat</b>\n\n"
        f"<b>💰 MOLIYA:</b>\n"
        f"  Equity: <b>${equity:.2f}</b>\n"
        f"  Naqd: ${cash:.2f}\n"
        f"  Pozitsiyalarda: ${pos_value:.2f}\n"
        f"  🎯 Maqsad: ${goal:.2f} ({equity / goal * 100:.1f}%)\n\n"
        f"<b>📊 PnL:</b>\n"
        f"  Realizatsiya: <b>${realized_pnl:+.2f}</b>\n"
        f"  Realizatsiyasiz: <b>${unrealized_pnl:+.2f}</b>\n"
        f"  Jami: <b>${realized_pnl + unrealized_pnl:+.2f}</b>\n\n"
        f"<b>📈 SAVDOLAR:</b>\n"
        f"  Jami: {stats.total_trades if stats else 0}\n"
        f"  Win/Loss: {stats.wins if stats else 0}/{stats.losses if stats else 0}\n"
        f"  Win rate: {stats.win_rate:.0f}%\n" if stats else ""
        f"  Ochiq pozitsiyalar: {len(pos)}\n"
    )
    _send(chat_id, text, _admin_menu())


def _page_positions(chat_id):
    """Pozitsiyalar batafsil."""
    pos = _state.get("pos", {})
    if not pos:
        _send(chat_id, "🔐 <b>ADMIN</b> — Ochiq pozitsiya yo'q.", _admin_menu())
        return

    text = "🔐 <b>ADMIN — POZITSIYALAR</b>\n\n"
    for i, (mint, p) in enumerate(pos.items(), 1):
        entry = p.get("entry", 0)
        last = p.get("last", entry)
        peak = p.get("peak", entry)
        cost = p.get("cost", 0)
        units = p.get("units", 0)
        current_val = units * last
        pnl = current_val - cost
        pnl_pct = (last / entry - 1) * 100 if entry > 0 else 0
        emoji = "🟢" if pnl >= 0 else "🔴"

        bought_at = p.get("bought_at", 0)
        hold_min = (time.time() - bought_at) / 60 if bought_at else 0

        # Stop-loss va take-profit masofasi
        sl_dist = (last / entry - 1 + 0.18) / 0.18 * 100 if entry > 0 else 0
        tp_dist = (last / entry) / 3.0 * 100 if entry > 0 else 0

        text += (
            f"{emoji} <b>#{i} {p.get('sym', '???')}</b>\n"
            f"  Mint: <code>{mint[:12]}...{mint[-6:]}</code>\n"
            f"  Xarid: ${cost:.2f} @ {entry:.8g}\n"
            f"  Hozir: ${current_val:.2f} @ {last:.8g}\n"
            f"  Cho'qqi: {peak:.8g}\n"
            f"  PnL: <b>${pnl:+.2f}</b> ({pnl_pct:+.1f}%)\n"
            f"  Units: {units:.4f}\n"
            f"  Vaqt: {hold_min:.0f} daqiqa\n"
            f"  SL gacha: {sl_dist:.0f}% | TP gacha: {tp_dist:.0f}%\n"
            f"  Miss: {p.get('miss', 0)}\n\n"
        )
    _send(chat_id, text, _admin_menu())


def _page_stats(chat_id):
    """Batafsil statistika."""
    stats = _state.get("stats")
    if not stats:
        _send(chat_id, "🔐 <b>ADMIN</b> — Statistika mavjud emas.", _admin_menu())
        return

    elapsed = time.time() - stats.start_time
    hours = elapsed / 3600
    trades_per_hour = stats.total_trades / hours if hours > 0 else 0
    avg_pnl = stats.total_pnl_usd / stats.total_trades if stats.total_trades else 0

    text = (
        f"🔐 <b>ADMIN — BATAFSIL STATISTIKA</b>\n"
        f"{'━' * 30}\n\n"
        f"<b>📊 SAVDOLAR:</b>\n"
        f"  Jami: <b>{stats.total_trades}</b>\n"
        f"  Yutish: ✅ {stats.wins}\n"
        f"  Yutqazish: ❌ {stats.losses}\n"
        f"  Win rate: <b>{stats.win_rate:.1f}%</b>\n"
        f"  Soatiga: {trades_per_hour:.1f} ta\n\n"
        f"<b>💰 PnL:</b>\n"
        f"  Jami: <b>${stats.total_pnl_usd:+.2f}</b>\n"
        f"  O'rtacha: ${avg_pnl:+.2f}\n"
        f"  Eng yaxshi: 🏆 ${stats.best_trade:+.2f}\n"
        f"  Eng yomon: 💀 ${stats.worst_trade:+.2f}\n\n"
        f"<b>⏱ VAQT:</b>\n"
        f"  Ishlagan: {hours:.1f} soat\n"
    )
    _send(chat_id, text, _admin_menu())


def _page_finance(chat_id):
    """Moliyaviy hisobot."""
    pos = _state.get("pos", {})
    acct = _state.get("acct")
    stats = _state.get("stats")
    goal = _state.get("goal", 0)

    if not acct:
        _send(chat_id, "⚠️ Bot hali ishga tushmagan.", _admin_menu())
        return

    cash = acct.cash_usd()
    pos_value = sum(p.get("units", 0) * p.get("last", p.get("entry", 0)) for p in pos.values())
    equity = cash + pos_value
    initial = getattr(acct, 'initial_capital', 40)
    total_return = (equity / initial - 1) * 100 if initial > 0 else 0

    text = (
        f"🔐 <b>ADMIN — MOLIYAVIY HISOBOT</b>\n"
        f"{'━' * 30}\n\n"
        f"<b>💵 BALANS:</b>\n"
        f"  Boshlang'ich: ${initial:.2f}\n"
        f"  Hozirgi equity: <b>${equity:.2f}</b>\n"
        f"  Naqd pul: ${cash:.2f}\n"
        f"  Pozitsiyalar: ${pos_value:.2f}\n\n"
        f"<b>📈 DAROMAD:</b>\n"
        f"  Jami: <b>{total_return:+.1f}%</b> (${equity - initial:+.2f})\n"
        f"  Realizatsiya: ${stats.total_pnl_usd:+.2f}\n" if stats else ""
        f"\n<b>🎯 MAQSAD:</b>\n"
        f"  Maqsad: ${goal:.2f}\n"
        f"  Qoldi: ${max(0, goal - equity):.2f}\n"
        f"  Progress: <b>{equity / goal * 100:.1f}%</b>\n"
        f"  {'✅ YETILDI!' if equity >= goal else '⏳ Davom etmoqda...'}"
    )
    _send(chat_id, text, _admin_menu())


def _page_settings(chat_id):
    """Bot sozlamalari."""
    # Import bot constants
    try:
        import bot_fixed as bf
        text = (
            f"🔐 <b>ADMIN — SOZLAMALAR</b>\n"
            f"{'━' * 30}\n\n"
            f"<b>📋 SAVDO:</b>\n"
            f"  Cash fraction: {bf.CASH_FRACTION * 100:.0f}%\n"
            f"  Max pozitsiyalar: {bf.MAX_POSITIONS}\n"
            f"  Min xarid: ${bf.MIN_BUY_USD}\n"
            f"  Slippage: {bf.SLIPPAGE_BPS / 100:.1f}%\n"
            f"  Max komissiya: ${bf.MAX_FEE_USD}\n\n"
            f"<b>🛡 HIMOYA:</b>\n"
            f"  Stop-loss: {bf.STOP_LOSS * 100:.0f}%\n"
            f"  Trail-stop: {bf.TRAIL_STOP * 100:.0f}%\n"
            f"  Take-profit: {bf.TAKE_PROFIT:.1f}x\n"
            f"  Max ushlab turish: {bf.MAX_HOLD_SEC / 60:.0f} daqiqa\n"
            f"  Token min yoshi: {bf.MIN_TOKEN_AGE_SEC / 60:.0f} daqiqa\n\n"
            f"<b>🔍 FILTR:</b>\n"
            f"  Min likvidlik: ${bf.MIN_LIQUIDITY:,.0f}\n"
            f"  Max dev ulushi: {bf.MAX_DEV_PCT}%\n\n"
            f"<b>🌐 API:</b>\n"
            f"  Jupiter: {bf.JUP}\n"
            f"  RPC: {bf.RPC[:40]}...\n"
            f"  API key: {'✅ bor' if bf._api_key else '❌ yo`q'}\n"
            f"  Loop: {bf.LOOP_SEC}s\n"
        )
    except Exception:
        text = "⚠️ Sozlamalarni o'qishda xato."
    _send(chat_id, text, _admin_menu())


def _page_log(chat_id):
    """Oxirgi log qatorlari."""
    try:
        log_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bot.log")
        with open(log_path, "r", encoding="utf-8") as f:
            lines = f.readlines()
        last = lines[-20:]  # oxirgi 20 qator
        text = (
            f"🔐 <b>ADMIN — OXIRGI LOG</b>\n"
            f"{'━' * 30}\n\n"
            f"<pre>{''.join(last)}</pre>"
        )
        # 4096 limitiga moslashtirish
        if len(text) > 4000:
            last = lines[-10:]
            text = (
                f"🔐 <b>ADMIN — OXIRGI LOG</b>\n\n"
                f"<pre>{''.join(last)}</pre>"
            )
    except Exception as e:
        text = f"⚠️ Log faylni o'qishda xato: {e}"
    _send(chat_id, text, _admin_menu())


def _page_badlist(chat_id):
    """BAD list (vaqtincha bloklangan tokenlar)."""
    try:
        import bot_fixed as bf
        now = time.time()
        active = {mint: exp for mint, exp in bf.BAD.items() if exp > now}
        if not active:
            text = "🔐 <b>ADMIN</b> — BAD list bo'sh (bloklangan token yo'q)."
        else:
            text = f"🔐 <b>ADMIN — BAD LIST</b> ({len(active)} ta)\n\n"
            for mint, exp in active.items():
                remaining = int(exp - now)
                text += f"  <code>{mint[:16]}...</code> — {remaining}s qoldi\n"
    except Exception:
        text = "⚠️ BAD list ni o'qishda xato."
    _send(chat_id, text, _admin_menu())


# ---------- AUTENTIFIKATSIYA ----------

def handle_admin_command(chat_id, msg_id=None):
    """Admin buyrug'i — kirish jarayonini boshlash."""
    if not ADMIN_PHONE or not ADMIN_PASSWORD:
        _send(chat_id, "⚠️ Admin panel sozlanmagan.\n\n"
              ".env ga qo'shing:\n"
              "<code>ADMIN_PHONE=+998XXXXXXXXX</code>\n"
              "<code>ADMIN_PASSWORD=parol</code>")
        return

    if is_authenticated(chat_id):
        _send(chat_id, "🔐 <b>ADMIN PANEL</b>\n\nSiz allaqachon kirdingiz.", _admin_menu())
        return

    locked, remaining = _is_locked(chat_id)
    if locked:
        _send(chat_id, f"🔒 Juda ko'p noto'g'ri urinish.\n{remaining}s kutib turing.")
        return

    _sessions[chat_id] = {"authenticated": False, "step": "phone", "expires": 0}
    _send(chat_id, "🔐 <b>ADMIN KIRISH</b>\n\n📱 Telefon raqamingizni kiriting:")


def handle_admin_input(chat_id, text, msg_id=None):
    """Admin kirish jarayonidagi matn."""
    global ADMIN_PHONE, ADMIN_PASSWORD
    s = _sessions.get(chat_id)
    if not s:
        return False  # bu admin jarayoni emas

    step = s.get("step")
    if not step:
        return False

    # Parolni yashirish uchun xabarni o'chirish
    if msg_id and step in ("password", "new_password", "new_phone"):
        _delete_msg(chat_id, msg_id)

    locked, remaining = _is_locked(chat_id)
    if locked:
        _send(chat_id, f"🔒 Qulflangan. {remaining}s kutib turing.")
        _sessions.pop(chat_id, None)
        return True

    if step == "phone":
        # Telefon raqamini tekshirish
        phone = text.strip().replace(" ", "").replace("-", "")
        if phone == ADMIN_PHONE:
            s["step"] = "password"
            _send(chat_id, "✅ Telefon raqam to'g'ri.\n\n🔑 Parolni kiriting:")
        else:
            was_locked = _record_fail(chat_id)
            if was_locked:
                _send(chat_id, f"🔒 Juda ko'p noto'g'ri urinish! {LOCKOUT_SEC}s qulflandi.")
                _sessions.pop(chat_id, None)
            else:
                remaining_attempts = MAX_ATTEMPTS - _failed_attempts.get(chat_id, {}).get("count", 0)
                _send(chat_id, f"❌ Telefon raqam noto'g'ri.\n{remaining_attempts} ta urinish qoldi.")
        return True

    elif step == "password":
        if text.strip() == ADMIN_PASSWORD:
            _authenticate(chat_id)
            _send(chat_id,
                  "✅ <b>Muvaffaqiyatli kirdingiz!</b>\n\n"
                  f"🔐 Admin panel 30 daqiqa amal qiladi.\n"
                  f"Xush kelibsiz!",
                  _admin_menu())
        else:
            was_locked = _record_fail(chat_id)
            if was_locked:
                _send(chat_id, f"🔒 Juda ko'p noto'g'ri urinish! {LOCKOUT_SEC}s qulflandi.")
                _sessions.pop(chat_id, None)
            else:
                remaining_attempts = MAX_ATTEMPTS - _failed_attempts.get(chat_id, {}).get("count", 0)
                _send(chat_id, f"❌ Parol noto'g'ri.\n{remaining_attempts} ta urinish qoldi.")
                s["step"] = "phone"
                _send(chat_id, "📱 Telefon raqamingizni qayta kiriting:")
        return True

    elif step == "new_phone":
        # Yangi telefon raqamini saqlash
        if msg_id:
            _delete_msg(chat_id, msg_id)
        new_phone = text.strip().replace(" ", "").replace("-", "")
        if not new_phone.startswith("+") or len(new_phone) < 10:
            _send(chat_id, "❌ Noto'g'ri format. +998XXXXXXXXX ko'rinishida kiriting:",
                  [[{"text": "❌ Bekor", "callback_data": "adm_credentials"}]])
            return True
        if _update_env("ADMIN_PHONE", new_phone):
            ADMIN_PHONE = new_phone
            s["step"] = None
            log.info(f"Admin telefon o'zgartirildi: {new_phone}")
            _send(chat_id,
                  f"✅ <b>Telefon raqam o'zgartirildi!</b>\n\n"
                  f"Yangi: <code>{new_phone}</code>",
                  _admin_menu())
        else:
            _send(chat_id, "❌ .env faylni yangilashda xato.", _admin_menu())
        return True

    elif step == "new_password":
        # Yangi parolni saqlash
        if msg_id:
            _delete_msg(chat_id, msg_id)
        new_pass = text.strip()
        if len(new_pass) < 4:
            _send(chat_id, "❌ Parol kamida 4 ta belgi bo'lishi kerak:",
                  [[{"text": "❌ Bekor", "callback_data": "adm_credentials"}]])
            return True
        if _update_env("ADMIN_PASSWORD", new_pass):
            ADMIN_PASSWORD = new_pass
            s["step"] = None
            log.info("Admin parol o'zgartirildi")
            _send(chat_id,
                  f"✅ <b>Parol o'zgartirildi!</b>\n\n"
                  f"Yangi parol saqlandi.",
                  _admin_menu())
        else:
            _send(chat_id, "❌ .env faylni yangilashda xato.", _admin_menu())
        return True

    return False


def handle_admin_callback(chat_id, data, cb_id):
    """Admin panel tugmalari."""
    if not is_authenticated(chat_id):
        try:
            httpx.post(f"{TG_API}/answerCallbackQuery",
                       json={"callback_query_id": cb_id, "text": "⛔ Avval /admin bilan kiring!"}, timeout=5)
        except Exception:
            pass
        return False

    # Sessiya yangilash
    _sessions[chat_id]["expires"] = time.time() + SESSION_TIMEOUT

    try:
        httpx.post(f"{TG_API}/answerCallbackQuery",
                   json={"callback_query_id": cb_id}, timeout=5)
    except Exception:
        pass

    if data == "adm_full_status":
        _page_full_status(chat_id)
    elif data == "adm_positions":
        _page_positions(chat_id)
    elif data == "adm_stats":
        _page_stats(chat_id)
    elif data == "adm_finance":
        _page_finance(chat_id)
    elif data == "adm_settings":
        _page_settings(chat_id)
    elif data == "adm_log":
        _page_log(chat_id)
    elif data == "adm_badlist":
        _page_badlist(chat_id)
    elif data == "adm_pause":
        _state["paused"] = not _state.get("paused", False)
        status = "⏸ Pauza" if _state["paused"] else "▶️ Davom"
        _send(chat_id, f"{status} — admin tomonidan o'zgartirildi.", _admin_menu())
    elif data == "adm_sell_all":
        _send(chat_id, "💥 <b>Hamma pozitsiyalarni sotishni tasdiqlaysizmi?</b>",
              [[{"text": "✅ Ha, sot", "callback_data": "adm_confirm_sell"},
                {"text": "❌ Bekor", "callback_data": "adm_cancel"}]])
    elif data == "adm_confirm_sell":
        _state["sell_all"] = True
        _send(chat_id, "✅ Sotish buyrug'i qabul qilindi!", _admin_menu())
    elif data == "adm_stop":
        _send(chat_id, "🛑 <b>Botni to'xtatishni tasdiqlaysizmi?</b>",
              [[{"text": "✅ Ha, to'xtat", "callback_data": "adm_confirm_stop"},
                {"text": "❌ Bekor", "callback_data": "adm_cancel"}]])
    elif data == "adm_confirm_stop":
        _state["shutdown"] = True
        _send(chat_id, "🛑 Bot to'xtatilmoqda...", _admin_menu())
    elif data == "adm_cancel":
        _send(chat_id, "❌ Bekor qilindi.", _admin_menu())
    elif data == "adm_extend":
        _sessions[chat_id]["expires"] = time.time() + SESSION_TIMEOUT
        _send(chat_id, f"🕐 Sessiya 30 daqiqaga uzaytirildi.", _admin_menu())
    elif data == "adm_credentials":
        _page_credentials(chat_id)
    elif data == "adm_change_phone":
        _sessions[chat_id]["step"] = "new_phone"
        _send(chat_id, "📱 <b>Yangi telefon raqamni kiriting:</b>\n\n"
              f"Hozirgi: <code>{ADMIN_PHONE}</code>")
    elif data == "adm_change_password":
        _sessions[chat_id]["step"] = "new_password"
        _send(chat_id, "🔑 <b>Yangi parolni kiriting:</b>\n\n"
              "(Xabar avtomatik o'chiriladi)")
    elif data == "adm_logout":
        logout(chat_id)
        _send(chat_id, "🚪 Admin paneldan chiqdingiz.")
    else:
        return False

    return True
