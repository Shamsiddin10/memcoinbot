"""
Telegram bildirishnoma moduli.
Bot xarid/sotish qilganda, xato bo'lganda yoki maqsadga yetganda Telegram ga xabar yuboradi.

Sozlash:
  1. @BotFather dan yangi bot yarating va tokenni oling
  2. .env ga qo'shing:
     TELEGRAM_BOT_TOKEN=123456:ABC-DEF...
     TELEGRAM_CHAT_ID=12345678
  3. Chat ID ni olish uchun botga /start yozing, keyin:
     curl https://api.telegram.org/bot<TOKEN>/getUpdates
     javobdagi "chat":{"id": ...} ni oling
"""
import logging
import os
import threading
import time
from queue import Queue, Empty

log = logging.getLogger("jupiter-bot")

# Telegram sozlamalari
TG_TOKEN = (os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()
TG_CHAT_ID = (os.getenv("TELEGRAM_CHAT_ID") or "").strip()
TG_ENABLED = bool(TG_TOKEN and TG_CHAT_ID)
TG_API = f"https://api.telegram.org/bot{TG_TOKEN}" if TG_TOKEN else ""

# Xabarlar navbati (asosiy siklni bloklamaslik uchun)
_queue: Queue = Queue(maxsize=100)
_worker_started = False


def _send_raw(text: str, parse_mode: str = "HTML") -> bool:
    """Telegram API ga xabar yuborish. Muvaffaqiyatli bo'lsa True."""
    if not TG_ENABLED:
        return False
    try:
        import httpx
        r = httpx.post(
            f"{TG_API}/sendMessage",
            json={
                "chat_id": TG_CHAT_ID,
                "text": text[:4096],  # Telegram limiti
                "parse_mode": parse_mode,
                "disable_web_page_preview": True,
            },
            timeout=10,
        )
        if r.status_code != 200:
            log.warning(f"Telegram xato: {r.status_code} {r.text[:200]}")
            return False
        return True
    except Exception as e:
        log.warning(f"Telegram yuborishda xato: {e}")
        return False


def _worker():
    """Background thread — navbatdan xabarlarni olib yuboradi."""
    while True:
        try:
            text = _queue.get(timeout=5)
            if text is None:  # shutdown signali
                break
            _send_raw(text)
            time.sleep(0.5)  # rate limit
        except Empty:
            continue
        except Exception as e:
            log.warning(f"Telegram worker xato: {e}")


def _ensure_worker():
    """Worker thread ishga tushirilganini ta'minlash."""
    global _worker_started
    if not _worker_started and TG_ENABLED:
        t = threading.Thread(target=_worker, daemon=True, name="tg-notifier")
        t.start()
        _worker_started = True


def send(text: str):
    """Xabarni navbatga qo'shish (non-blocking)."""
    if not TG_ENABLED:
        return
    _ensure_worker()
    try:
        _queue.put_nowait(text)
    except Exception:
        pass  # navbat to'la — o'tkazib yuborish


def shutdown():
    """Worker ni to'xtatish."""
    if _worker_started:
        try:
            _queue.put_nowait(None)
        except Exception:
            pass


# ---------- Tayyor xabar formatlari ----------

def notify_buy(symbol: str, usd: float, price: float, equity: float):
    send(
        f"🟢 <b>XARID</b>\n"
        f"Token: <code>{symbol}</code>\n"
        f"Summa: <b>${usd:.2f}</b>\n"
        f"Narx: {price:.10g}\n"
        f"Kapital: ${equity:.2f}"
    )


def notify_sell(symbol: str, usd: float, cost: float, reason: str, equity: float):
    pnl = usd - cost
    pnl_pct = (usd / cost - 1) * 100 if cost > 0 else 0
    emoji = "🟢" if pnl >= 0 else "🔴"
    send(
        f"{emoji} <b>SOTISH ({reason})</b>\n"
        f"Token: <code>{symbol}</code>\n"
        f"Tushum: <b>${usd:.2f}</b> (xarajat: ${cost:.2f})\n"
        f"PnL: <b>${pnl:+.2f}</b> ({pnl_pct:+.1f}%)\n"
        f"Kapital: ${equity:.2f}"
    )


def notify_goal(goal: float, equity: float, stats_summary: str):
    send(
        f"🎯 <b>MAQSADGA YETILDI!</b>\n"
        f"Maqsad: ${goal:.2f}\n"
        f"Kapital: ${equity:.2f}\n\n"
        f"{stats_summary}"
    )


def notify_error(message: str):
    send(f"⚠️ <b>XATO</b>\n{message[:500]}")


def notify_start(mode: str, capital: float, goal: float):
    send(
        f"🚀 <b>BOT ISHGA TUSHDI</b>\n"
        f"Rejim: {mode}\n"
        f"Kapital: ${capital:.2f}\n"
        f"Maqsad: ${goal:.2f}"
    )


def notify_stop(stats_summary: str, positions: list):
    pos_text = ", ".join(positions) if positions else "yo'q"
    send(
        f"🛑 <b>BOT TO'XTADI</b>\n"
        f"Ochiq pozitsiyalar: {pos_text}\n\n"
        f"{stats_summary}"
    )


def test_connection() -> bool:
    """Telegram ulanishini tekshirish. Muvaffaqiyatli bo'lsa True."""
    if not TG_ENABLED:
        log.info("Telegram sozlanmagan (TELEGRAM_BOT_TOKEN va TELEGRAM_CHAT_ID kerak)")
        return False
    ok = _send_raw("✅ Jupiter Bot — Telegram ulanishi muvaffaqiyatli!")
    if ok:
        log.info("Telegram ulanishi muvaffaqiyatli ✅")
    else:
        log.error("Telegram ulanishi muvaffaqiyatsiz ❌")
    return ok
