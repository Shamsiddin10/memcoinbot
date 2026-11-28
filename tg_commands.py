"""
Telegram buyruqlar va tugmalar moduli.
Bot bilan Telegram orqali boshqarish: holat, pozitsiyalar, statistika, sotish, to'xtatish.

Bu modul bot_fixed.py bilan birga ishlaydi — background thread da Telegram xabarlarni qabul qiladi.
"""
import json
import logging
import os
import threading
import time

import httpx
from dotenv import load_dotenv

load_dotenv()
log = logging.getLogger("jupiter-bot")

# Admin panel
try:
    import admin_panel
except ImportError:
    admin_panel = None

TG_TOKEN = (os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()
TG_CHAT_ID = (os.getenv("TELEGRAM_CHAT_ID") or "").strip()
TG_API = f"https://api.telegram.org/bot{TG_TOKEN}" if TG_TOKEN else ""
ENABLED = bool(TG_TOKEN and TG_CHAT_ID)

# Bot holati — main loop bilan ulashiladi
_state = {
    "pos": {},          # pozitsiyalar dict
    "stats": None,      # Stats obyekti
    "acct": None,       # Paper/Live obyekti
    "goal": 0,
    "mode": "PAPER",
    "running": True,    # bot ishlayaptimi
    "sell_all": False,  # hamma pozitsiyalarni sotish buyrug'i
    "shutdown": False,  # botni to'xtatish buyrug'i
    "paused": False,    # yangi xarid to'xtatilgan
    "started_at": 0,
}

_last_update_id = 0
_worker_thread = None


def init(pos, stats, acct, goal, mode):
    """Bot holatini ulash — main() dan chaqiriladi."""
    _state["pos"] = pos
    _state["stats"] = stats
    _state["acct"] = acct
    _state["goal"] = goal
    _state["mode"] = mode
    _state["started_at"] = time.time()
    # Admin panelga holatni ulash
    if admin_panel:
        admin_panel.init(_state)


def _send(chat_id, text, keyboard=None, parse_mode="HTML"):
    """Telegram ga xabar yuborish."""
    if not ENABLED:
        return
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
        log.warning(f"TG send xato: {e}")


def _answer_callback(callback_id, text=""):
    """Callback query ga javob (tugma bosilganda)."""
    try:
        httpx.post(f"{TG_API}/answerCallbackQuery", json={
            "callback_query_id": callback_id,
            "text": text[:200],
        }, timeout=5)
    except Exception:
        pass


def _main_menu():
    """Asosiy menyu tugmalari."""
    return [
        [{"text": "📊 Holat", "callback_data": "status"},
         {"text": "📈 Pozitsiyalar", "callback_data": "positions"}],
        [{"text": "📉 Statistika", "callback_data": "stats"},
         {"text": "💰 Balans", "callback_data": "balance"}],
        [{"text": "⏸ Pauza" if not _state["paused"] else "▶️ Davom",
          "callback_data": "pause"},
         {"text": "💥 Hammasini sot", "callback_data": "sell_all"}],
        [{"text": "🛑 Botni to'xtat", "callback_data": "stop"}],
    ]


def _confirm_keyboard(action):
    """Tasdiqlash tugmalari."""
    return [
        [{"text": "✅ Ha, bajar", "callback_data": f"confirm_{action}"},
         {"text": "❌ Bekor", "callback_data": "cancel"}],
    ]


def _handle_status(chat_id):
    pos = _state["pos"]
    acct = _state["acct"]
    stats = _state["stats"]

    if not acct:
        _send(chat_id, "⚠️ Bot hali ishga tushmagan.", _main_menu())
        return

    # Equity hisoblash
    cash = acct.cash_usd()
    pos_value = sum(p.get("units", 0) * p.get("last", p.get("entry", 0)) for p in pos.values())
    equity = cash + pos_value

    elapsed = time.time() - _state["started_at"]
    hours = elapsed / 3600

    status_icon = "🟢" if _state["running"] and not _state["paused"] else "⏸" if _state["paused"] else "🔴"
    status_text = "Ishlayapti" if _state["running"] and not _state["paused"] else "Pauzada" if _state["paused"] else "To'xtagan"

    text = (
        f"{status_icon} <b>BOT HOLATI</b>\n\n"
        f"📋 Rejim: <b>{_state['mode']}</b>\n"
        f"🔄 Holat: <b>{status_text}</b>\n"
        f"⏱ Ishlagan vaqt: <b>{hours:.1f} soat</b>\n\n"
        f"💰 Equity: <b>${equity:.2f}</b>\n"
        f"💵 Naqd: <b>${cash:.2f}</b>\n"
        f"📦 Pozitsiyalar: <b>{len(pos)}</b>\n"
        f"🎯 Maqsad: <b>${_state['goal']:.2f}</b>\n"
        f"📏 Maqsadga: <b>{equity / _state['goal'] * 100:.1f}%</b>"
    )
    _send(chat_id, text, _main_menu())


def _handle_positions(chat_id):
    pos = _state["pos"]
    if not pos:
        _send(chat_id, "📈 Hozirda ochiq pozitsiya yo'q.", _main_menu())
        return

    text = "📈 <b>OCHIQ POZITSIYALAR</b>\n\n"
    for mint, p in pos.items():
        entry = p.get("entry", 0)
        last = p.get("last", entry)
        peak = p.get("peak", entry)
        cost = p.get("cost", 0)
        units = p.get("units", 0)
        current_val = units * last
        pnl = current_val - cost
        pnl_pct = (last / entry - 1) * 100 if entry > 0 else 0
        emoji = "🟢" if pnl >= 0 else "🔴"

        # Qancha vaqt ushlab turilgan
        bought_at = p.get("bought_at", 0)
        hold_min = (time.time() - bought_at) / 60 if bought_at else 0

        text += (
            f"{emoji} <b>{p.get('sym', '???')}</b>\n"
            f"   Xarid: ${cost:.2f} @ {entry:.8g}\n"
            f"   Hozir: ${current_val:.2f} @ {last:.8g}\n"
            f"   PnL: <b>${pnl:+.2f}</b> ({pnl_pct:+.1f}%)\n"
            f"   Cho'qqi: {peak:.8g}\n"
            f"   Vaqt: {hold_min:.0f} daqiqa\n\n"
        )
    _send(chat_id, text, _main_menu())


def _handle_stats(chat_id):
    stats = _state["stats"]
    if not stats:
        _send(chat_id, "📉 Statistika hali mavjud emas.", _main_menu())
        return

    text = (
        f"📉 <b>STATISTIKA</b>\n\n"
        f"🔢 Jami savdolar: <b>{stats.total_trades}</b>\n"
        f"✅ Yutish: <b>{stats.wins}</b>\n"
        f"❌ Yutqazish: <b>{stats.losses}</b>\n"
        f"📊 Win rate: <b>{stats.win_rate:.0f}%</b>\n\n"
        f"💰 Jami PnL: <b>${stats.total_pnl_usd:+.2f}</b>\n"
        f"🏆 Eng yaxshi: <b>${stats.best_trade:+.2f}</b>\n"
        f"💀 Eng yomon: <b>${stats.worst_trade:+.2f}</b>\n"
    )
    _send(chat_id, text, _main_menu())


def _handle_balance(chat_id):
    acct = _state["acct"]
    if not acct:
        _send(chat_id, "⚠️ Bot hali ishga tushmagan.", _main_menu())
        return

    cash = acct.cash_usd()
    pos = _state["pos"]
    pos_value = sum(p.get("units", 0) * p.get("last", p.get("entry", 0)) for p in pos.values())

    text = (
        f"💰 <b>BALANS</b>\n\n"
        f"💵 Naqd pul: <b>${cash:.2f}</b>\n"
        f"📦 Pozitsiyalarda: <b>${pos_value:.2f}</b>\n"
        f"━━━━━━━━━━━━━━━\n"
        f"💰 Jami: <b>${cash + pos_value:.2f}</b>"
    )
    _send(chat_id, text, _main_menu())


def _handle_callback(callback):
    """Tugma bosilganda."""
    data = callback.get("data", "")
    chat_id = callback["message"]["chat"]["id"]
    cb_id = callback["id"]

    # Admin panel tugmalari (adm_ prefiksi bilan)
    if admin_panel and data.startswith("adm_"):
        if admin_panel.handle_admin_callback(chat_id, data, cb_id):
            return

    if str(chat_id) != TG_CHAT_ID:
        _answer_callback(cb_id, "⛔ Ruxsat yo'q!")
        return

    if data == "status":
        _answer_callback(cb_id)
        _handle_status(chat_id)
    elif data == "positions":
        _answer_callback(cb_id)
        _handle_positions(chat_id)
    elif data == "stats":
        _answer_callback(cb_id)
        _handle_stats(chat_id)
    elif data == "balance":
        _answer_callback(cb_id)
        _handle_balance(chat_id)
    elif data == "pause":
        _state["paused"] = not _state["paused"]
        status = "⏸ Pauza qilindi — yangi xarid to'xtatildi" if _state["paused"] else "▶️ Davom ettirildi — xarid qayta yoqildi"
        _answer_callback(cb_id, status)
        _send(chat_id, status, _main_menu())
    elif data == "sell_all":
        _answer_callback(cb_id)
        _send(chat_id, "💥 <b>Hamma pozitsiyalarni sotishni tasdiqlaysizmi?</b>",
              _confirm_keyboard("sell"))
    elif data == "confirm_sell":
        _state["sell_all"] = True
        _answer_callback(cb_id, "✅ Sotish buyrug'i qabul qilindi!")
        _send(chat_id, "✅ Hamma pozitsiyalar sotilmoqda...", _main_menu())
    elif data == "stop":
        _answer_callback(cb_id)
        _send(chat_id, "🛑 <b>Botni to'xtatishni tasdiqlaysizmi?</b>",
              _confirm_keyboard("stop"))
    elif data == "confirm_stop":
        _state["shutdown"] = True
        _answer_callback(cb_id, "🛑 Bot to'xtatilmoqda...")
        _send(chat_id, "🛑 Bot to'xtatilmoqda...", _main_menu())
    elif data == "cancel":
        _answer_callback(cb_id, "❌ Bekor qilindi")
        _send(chat_id, "❌ Bekor qilindi.", _main_menu())
    else:
        _answer_callback(cb_id)


def _handle_message(msg):
    """Matnli xabar."""
    chat_id = msg["chat"]["id"]
    text = (msg.get("text") or "").strip()
    msg_id = msg.get("message_id")

    if str(chat_id) != TG_CHAT_ID:
        return

    # Admin panel kirish jarayonidagi inputni tekshirish
    if admin_panel and not text.startswith("/"):
        if admin_panel.handle_admin_input(chat_id, text, msg_id):
            return

    if text in ("/start", "/menu"):
        _send(chat_id,
              "🤖 <b>Jupiter Memecoin Bot</b>\n\n"
              "Quyidagi tugmalardan foydalaning:",
              _main_menu())
    elif text == "/admin":
        if admin_panel:
            admin_panel.handle_admin_command(chat_id, msg_id)
        else:
            _send(chat_id, "⚠️ Admin panel moduli topilmadi.")
    elif text == "/status":
        _handle_status(chat_id)
    elif text == "/positions":
        _handle_positions(chat_id)
    elif text == "/stats":
        _handle_stats(chat_id)
    elif text == "/balance":
        _handle_balance(chat_id)
    elif text == "/pause":
        _state["paused"] = not _state["paused"]
        status = "⏸ Pauza" if _state["paused"] else "▶️ Davom"
        _send(chat_id, status, _main_menu())
    elif text == "/sell_all":
        _send(chat_id, "💥 <b>Hamma pozitsiyalarni sotishni tasdiqlaysizmi?</b>",
              _confirm_keyboard("sell"))
    elif text == "/stop":
        _send(chat_id, "🛑 <b>Botni to'xtatishni tasdiqlaysizmi?</b>",
              _confirm_keyboard("stop"))
    elif text == "/help":
        _send(chat_id,
              "📖 <b>BUYRUQLAR</b>\n\n"
              "/start — Asosiy menyu\n"
              "/status — Bot holati\n"
              "/positions — Ochiq pozitsiyalar\n"
              "/stats — Savdo statistikasi\n"
              "/balance — Balans\n"
              "/pause — Xaridni to'xtatish/davom ettirish\n"
              "/sell_all — Hamma pozitsiyalarni sotish\n"
              "/stop — Botni to'xtatish\n"
              "/admin — 🔐 Admin panel\n"
              "/help — Yordam",
              _main_menu())
    else:
        _send(chat_id,
              "🤖 Buyruq tushunilmadi.\n/help — barcha buyruqlar ro'yxati",
              _main_menu())


def _poll():
    """Telegram dan yangilanishlarni olish (background thread)."""
    global _last_update_id
    while _state["running"] and not _state["shutdown"]:
        try:
            r = httpx.get(f"{TG_API}/getUpdates", params={
                "offset": _last_update_id + 1,
                "timeout": 10,
                "allowed_updates": json.dumps(["message", "callback_query"]),
            }, timeout=15)
            data = r.json()
            if not data.get("ok"):
                time.sleep(5)
                continue

            for upd in data.get("result", []):
                _last_update_id = upd["update_id"]
                if "callback_query" in upd:
                    _handle_callback(upd["callback_query"])
                elif "message" in upd:
                    _handle_message(upd["message"])

        except httpx.TimeoutException:
            continue
        except Exception as e:
            log.warning(f"TG poll xato: {e}")
            time.sleep(5)


def start():
    """Telegram buyruqlar qabul qilishni boshlash (background thread)."""
    global _worker_thread
    if not ENABLED:
        log.info("Telegram buyruqlar o'chirilgan (token/chat_id yo'q)")
        return
    _worker_thread = threading.Thread(target=_poll, daemon=True, name="tg-commands")
    _worker_thread.start()
    log.info("Telegram buyruqlar yoqildi — /start yoki /help yuboring")

    # Boshlang'ich menyu yuborish
    _send(TG_CHAT_ID,
          "🤖 <b>Jupiter Bot ishga tushdi!</b>\n\nQuyidagi tugmalardan foydalaning:",
          _main_menu())


def stop():
    """Telegram polling ni to'xtatish."""
    _state["running"] = False


def should_sell_all():
    """Main loop tekshiradi — foydalanuvchi 'hammasini sot' bosdimi."""
    if _state["sell_all"]:
        _state["sell_all"] = False
        return True
    return False


def should_shutdown():
    """Main loop tekshiradi — foydalanuvchi 'to'xtat' bosdimi."""
    return _state["shutdown"]


def is_paused():
    """Main loop tekshiradi — xarid pauzadami."""
    return _state["paused"]
