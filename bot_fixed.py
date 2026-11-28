"""
Jupiter memecoin bot (Solana). Python 3.10+
Default: PAPER mode (soxta pul). LIVE faqat .env da LIVE=1 bo'lsa.
Ishga tushirish:  python bot_fixed.py --capital 40 --goal 2400
O'rnatish:        pip install httpx python-dotenv solders base58
"""
import argparse, base64, json, logging, os, signal, sys, time, traceback
import httpx
from dotenv import load_dotenv

load_dotenv()

# Telegram bildirishnomalar
try:
    import notifier as tg
except ImportError:
    tg = None

# Telegram buyruqlar va tugmalar
try:
    import tg_commands
except ImportError:
    tg_commands = None

# ---------- LOGGING ----------
LOG_DIR = os.path.dirname(os.path.abspath(__file__))
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler(os.path.join(LOG_DIR, "bot.log"), encoding="utf-8"),
    ],
)
log = logging.getLogger("jupiter-bot")

# ---------- SOZLAMALAR ----------
CASH_FRACTION = 0.50      # har xaridga bo'sh pulning 50%
MAX_POSITIONS = 2
STOP_LOSS = 0.18          # -18% da sotish
TRAIL_STOP = 0.25         # cho'qqidan -25% da sotish
TAKE_PROFIT = 3.0         # +200% (3x) da foyda olish
MIN_LIQUIDITY = 50_000    # USD
MAX_DEV_PCT = 10          # dev ulushi % dan oshsa o'tkazib yuborish
SLIPPAGE_BPS = 100        # 1%
MIN_BUY_USD = 1.5         # eng kichik xarid
MAX_FEE_USD = 0.03        # bitta savdo uchun maksimal komissiya
LOOP_SEC = 10
FEE_RESERVE_SOL = 0.01    # komissiya + token akkaunt rent uchun qoldiriladi
MISS_LIMIT = 12           # narx ketma-ket shuncha marta kelmasa (~2 daqiqa) pozitsiya yopiladi
CONFIRM_TIMEOUT = 90      # tranzaksiya tasdig'ini kutish (soniya)
STATE_FILE = "positions.json"   # LIVE rejimda pozitsiyalar shu yerga saqlanadi
MAX_HOLD_SEC = 3600       # pozitsiya maksimal ushlab turish vaqti (1 soat)
MIN_TOKEN_AGE_SEC = 300   # token kamida 5 daqiqa oldin yaratilgan bo'lishi kerak (rug-pull himoya)
COOLDOWN_BAD_SEC = 600    # xato bergan token uchun kutish vaqti (10 daqiqa)
COOLDOWN_SKIP_SEC = 120   # skip qilingan token uchun kutish vaqti (2 daqiqa)

SOL = "So11111111111111111111111111111111111111112"
JUP = os.getenv("JUP_BASE", "https://api.jup.ag")
RPC = os.getenv("RPC_URL", "https://api.mainnet-beta.solana.com")

_api_key = (os.getenv("JUP_API_KEY") or "").strip()
HEADERS = {"x-api-key": _api_key} if _api_key else {}

http = httpx.Client(
    timeout=httpx.Timeout(connect=5, read=15, write=10, pool=5),
    headers=HEADERS,
    transport=httpx.HTTPTransport(retries=2),
)

BAD = {}  # mint -> qaysi vaqtgacha o'tkazib yuboriladi (xato bergan tokenlar)

# Graceful shutdown
_shutdown = False


def _handle_signal(sig, frame):
    global _shutdown
    _shutdown = True
    log.warning("To'xtatish signali qabul qilindi, sikl tugatiladi...")


signal.signal(signal.SIGINT, _handle_signal)
try:
    signal.signal(signal.SIGTERM, _handle_signal)
except (OSError, AttributeError):
    pass  # Windows da SIGTERM ba'zan ishlamaydi


def _json(r):
    if r.status_code >= 400:
        raise RuntimeError(f"HTTP {r.status_code}: {r.text[:300]}")
    return r.json()


# ---------- JUPITER ----------
def prices(mints):
    """Jupiter Price API v3 — javob {"data": {mint: {...}}} formatda."""
    if not mints:
        return {}
    # API ba'zan katta so'rovlarda xato beradi, 50 tadan bo'lib yuboramiz
    out = {}
    for i in range(0, len(mints), 50):
        batch = mints[i:i + 50]
        try:
            r = _json(http.get(f"{JUP}/price/v3", params={"ids": ",".join(batch)}))
        except Exception as e:
            log.warning(f"prices() xato (batch {i}): {e}")
            continue
        data = r.get("data", r)
        for m in batch:
            entry = data.get(m)
            if entry and entry.get("usdPrice"):
                try:
                    out[m] = float(entry["usdPrice"])
                except (ValueError, TypeError):
                    pass
    return out


def trending():
    """Jupiter trending API — javob {"tokens": [...]} formatda."""
    try:
        r = _json(http.get(f"{JUP}/tokens/v2/toptrending/1h", params={"limit": 30}))
    except Exception as e:
        log.warning(f"trending() xato: {e}")
        return []
    # API turli formatda javob berishi mumkin
    if isinstance(r, list):
        return r
    if isinstance(r, dict):
        return r.get("tokens", r.get("items", []))
    return []


def quote(inp, out, amount):
    q = _json(http.get(f"{JUP}/swap/v1/quote", params={
        "inputMint": inp, "outputMint": out,
        "amount": int(amount), "slippageBps": SLIPPAGE_BPS}))
    if "outAmount" not in q:
        raise RuntimeError(f"quote xato: {q}")
    return q


def scan(held):
    """Scanner: likvidlik, mint/freeze authority va dev ulushi bo'yicha filtr."""
    now = time.time()
    for t in trending():
        mint = t.get("id")
        if not mint or mint in held or BAD.get(mint, 0) > now:
            continue

        # --- Token yoshi tekshiruvi (juda yangi tokenlardan qochish) ---
        created = t.get("createdAt")
        if created:
            try:
                # Unix timestamp yoki ISO format bo'lishi mumkin
                if isinstance(created, (int, float)):
                    age = now - created
                elif isinstance(created, str):
                    # ISO format "2026-01-01T00:00:00Z"
                    import datetime
                    dt = datetime.datetime.fromisoformat(created.replace("Z", "+00:00"))
                    age = now - dt.timestamp()
                else:
                    age = MIN_TOKEN_AGE_SEC + 1
                if age < MIN_TOKEN_AGE_SEC:
                    log.debug(f"skip {t.get('symbol')}: juda yangi ({age:.0f}s)")
                    continue
            except Exception:
                pass  # vaqtni tahlil qilib bo'lmasa, davom etamiz

        audit = t.get("audit") or {}
        dev = audit.get("devBalancePercentage")
        if dev is None:  # ma'lumot yo'q = noma'lum xavf
            continue
        try:
            dev = float(dev)
        except (ValueError, TypeError):
            continue
        liq = t.get("liquidity") or 0
        try:
            liq = float(liq)
        except (ValueError, TypeError):
            continue
        if liq < MIN_LIQUIDITY:
            log.debug(f"skip {t.get('symbol')}: likvidlik {liq} < {MIN_LIQUIDITY}")
            continue
        if dev > MAX_DEV_PCT:
            log.info(f"skip {t.get('symbol')}: dev {dev:.0f}%")
            continue
        if not audit.get("mintAuthorityDisabled", False):
            log.debug(f"skip {t.get('symbol')}: mintAuthority faol")
            continue
        if not audit.get("freezeAuthorityDisabled", False):
            log.debug(f"skip {t.get('symbol')}: freezeAuthority faol")
            continue
        yield t


# ---------- STATISTIKA ----------
class Stats:
    """Bot ishlash statistikasi — foydali ma'lumotlarni yig'adi."""

    def __init__(self):
        self.total_trades = 0
        self.wins = 0
        self.losses = 0
        self.total_pnl_usd = 0.0
        self.best_trade = 0.0
        self.worst_trade = 0.0
        self.start_time = time.time()

    def record_sell(self, cost, revenue):
        self.total_trades += 1
        pnl = revenue - cost
        self.total_pnl_usd += pnl
        if pnl >= 0:
            self.wins += 1
        else:
            self.losses += 1
        self.best_trade = max(self.best_trade, pnl)
        self.worst_trade = min(self.worst_trade, pnl)

    @property
    def win_rate(self):
        return (self.wins / self.total_trades * 100) if self.total_trades else 0

    def summary(self):
        elapsed = time.time() - self.start_time
        hours = elapsed / 3600
        return (
            f"📊 STATISTIKA: {self.total_trades} ta savdo | "
            f"Win rate: {self.win_rate:.0f}% ({self.wins}W/{self.losses}L) | "
            f"Jami PnL: ${self.total_pnl_usd:+.2f} | "
            f"Eng yaxshi: ${self.best_trade:+.2f} | Eng yomon: ${self.worst_trade:+.2f} | "
            f"Vaqt: {hours:.1f} soat"
        )


# ---------- HISOBLAR ----------
class Paper:
    """Soxta pul. Tarmoq komissiyasi va token akkaunt rent hisobga olinmaydi,
    shuning uchun natija haqiqiydan optimistikroq chiqadi."""

    def __init__(self, capital):
        self.cash = capital
        self.initial_capital = capital

    def cash_usd(self):
        return self.cash

    def buy(self, tok, usd, price):
        if usd > self.cash:
            usd = self.cash  # kassadagidan ortiq sarflamaslik
        if usd < MIN_BUY_USD:
            return None
        self.cash -= usd
        fill = price * (1 + SLIPPAGE_BPS / 20000)  # taxminiy slippage
        return {"units": usd / fill, "raw": None, "cost": usd}

    def sell(self, pos, price):
        usd = pos["units"] * price * (1 - SLIPPAGE_BPS / 20000)
        self.cash += usd
        return usd


class Live:
    def __init__(self):
        import base58
        from solders.keypair import Keypair
        pk = (os.getenv("PRIVATE_KEY") or "").strip()
        if not pk:
            raise ValueError("PRIVATE_KEY .env da topilmadi yoki bo'sh!")
        try:
            self.kp = Keypair.from_bytes(base58.b58decode(pk))
        except Exception as e:
            raise ValueError(f"PRIVATE_KEY formati noto'g'ri: {e}")
        self.pub = str(self.kp.pubkey())
        self._sp = (0.0, 0.0)  # (SOL narxi, vaqt)
        self._bal_cache = (0.0, 0.0)  # (USD balans, vaqt)
        log.info(f"LIVE hamyon: {self.pub}")

    def _rpc(self, method, params):
        try:
            r = _json(http.post(RPC, json={"jsonrpc": "2.0", "id": 1,
                                           "method": method, "params": params}))
        except Exception as e:
            raise RuntimeError(f"RPC so'rov xatosi ({method}): {e}")
        if "error" in r:
            raise RuntimeError(f"RPC xato: {r['error']}")
        return r["result"]

    def sol_price(self):
        if time.time() - self._sp[1] > 15:
            p = prices([SOL])
            if SOL in p:
                self._sp = (p[SOL], time.time())
            else:
                log.warning("SOL narxini olishda xato, eski qiymat ishlatiladi")
        if self._sp[0] <= 0:
            raise RuntimeError("SOL narxini olish imkoni yo'q — tarmoq muammosi")
        return self._sp[0]

    def cash_usd(self):
        now = time.time()
        if now - self._bal_cache[1] > 10:  # 10 soniya cache
            lamports = self._rpc("getBalance", [self.pub, {"commitment": "confirmed"}])["value"]
            sol = max(lamports / 1e9 - FEE_RESERVE_SOL, 0)
            usd = sol * self.sol_price()
            self._bal_cache = (usd, now)
        return self._bal_cache[0]

    def invalidate_cache(self):
        """Xarid/sotishdan keyin cache ni tozalash."""
        self._bal_cache = (0.0, 0.0)

    def token_balance(self, mint):
        """Hamyondagi haqiqiy token miqdori (raw, decimals)."""
        res = self._rpc("getTokenAccountsByOwner", [
            self.pub, {"mint": mint},
            {"encoding": "jsonParsed", "commitment": "confirmed"}])
        raw, dec = 0, 0
        for a in res["value"]:
            ta = a["account"]["data"]["parsed"]["info"]["tokenAmount"]
            raw += int(ta["amount"])
            dec = ta["decimals"]
        return raw, dec

    def _prio_cap(self):
        """Priority fee chegarasi: MAX_FEE_USD ning 60% i tarmoq komissiyasiga."""
        sp = self.sol_price()
        if sp <= 0:
            return 5000
        budget = MAX_FEE_USD * 0.6 / sp * 1e9
        return max(int(budget) - 5000, 1000)

    def _cost_usd(self, q, usd):
        """Taxminiy jami komissiya: tarmoq + price impact."""
        net = (5000 + self._prio_cap()) / 1e9 * self.sol_price()
        impact = abs(float(q.get("priceImpactPct") or 0)) * usd
        return net + impact

    def _confirm(self, sig, last_valid):
        """Tranzaksiya haqiqatan o'tganini tekshiradi. O'tmasa xato ko'taradi."""
        deadline = time.time() + CONFIRM_TIMEOUT

        def status():
            st = self._rpc("getSignatureStatuses",
                           [[sig], {"searchTransactionHistory": False}])["value"][0]
            if st and st.get("err"):
                raise RuntimeError(f"tx muvaffaqiyatsiz: {st['err']}")
            return bool(st and st.get("confirmationStatus") in ("confirmed", "finalized"))

        while time.time() < deadline:
            if _shutdown:
                raise RuntimeError("shutdown signali — tranzaksiya tasdiqi to'xtatildi")
            try:
                if status():
                    return
            except RuntimeError:
                raise
            except Exception as e:
                log.warning(f"Tasdiq tekshiruvida xato: {e}")
            if last_valid:
                try:
                    bh = self._rpc("getBlockHeight", [{"commitment": "confirmed"}])
                    if bh > last_valid:
                        if status():
                            return
                        raise RuntimeError("tx muddati tugadi (blockhash expired), o'tmadi")
                except RuntimeError:
                    raise
                except Exception:
                    pass
            time.sleep(2)
        raise RuntimeError(f"tx {CONFIRM_TIMEOUT}s ichida tasdiqlanmadi: {sig}")

    def _swap(self, q):
        from solders.transaction import VersionedTransaction
        s = _json(http.post(f"{JUP}/swap/v1/swap", json={
            "quoteResponse": q, "userPublicKey": self.pub,
            "wrapAndUnwrapSol": True,
            "dynamicComputeUnitLimit": True,
            "prioritizationFeeLamports": {
                "priorityLevelWithMaxLamports": {
                    "maxLamports": self._prio_cap(),
                    "priorityLevel": "medium"}}}))
        if "swapTransaction" not in s:
            raise RuntimeError(f"swap xato: {s}")
        tx = VersionedTransaction.from_bytes(base64.b64decode(s["swapTransaction"]))
        signed = VersionedTransaction(tx.message, [self.kp])
        sig = self._rpc("sendTransaction", [
            base64.b64encode(bytes(signed)).decode(),
            {"encoding": "base64", "skipPreflight": False, "maxRetries": 3}])
        log.info(f"tx: {sig}")
        self._confirm(sig, s.get("lastValidBlockHeight"))
        return sig

    def buy(self, tok, usd, price):
        lamports = usd / self.sol_price() * 1e9
        q = quote(SOL, tok["id"], lamports)
        cost = self._cost_usd(q, usd)
        if cost > MAX_FEE_USD:
            log.info(f"skip {tok.get('symbol')}: komissiya ~${cost:.3f} > ${MAX_FEE_USD}")
            return None
        self._swap(q)
        self.invalidate_cache()
        raw, dec = self.token_balance(tok["id"])
        if raw <= 0:
            raise RuntimeError("xariddan keyin token balansi 0")
        return {"units": raw / 10 ** dec, "raw": raw, "cost": usd}

    def sell(self, pos, price):
        raw, _ = self.token_balance(pos["mint"])
        if raw <= 0:
            return 0.0  # allaqachon sotilgan
        q = quote(pos["mint"], SOL, raw)
        self._swap(q)
        self.invalidate_cache()
        return int(q["outAmount"]) / 1e9 * self.sol_price()


# ---------- HOLATNI SAQLASH (LIVE) ----------
def save_state(pos, stats=None):
    """Pozitsiyalarni JSON faylga saqlash (atomik yozish)."""
    tmp = STATE_FILE + ".tmp"
    try:
        data = {
            "positions": pos,
            "saved_at": time.time(),
        }
        if stats:
            data["stats"] = {
                "total_trades": stats.total_trades,
                "wins": stats.wins,
                "losses": stats.losses,
                "total_pnl_usd": stats.total_pnl_usd,
                "best_trade": stats.best_trade,
                "worst_trade": stats.worst_trade,
            }
        with open(tmp, "w") as f:
            json.dump(data, f, default=str, indent=2)
        os.replace(tmp, STATE_FILE)  # atomik — yarim yozilgan fayl bo'lmaydi
    except Exception as e:
        log.error(f"Holatni saqlashda xato: {e}")


def load_state():
    try:
        with open(STATE_FILE) as f:
            raw_data = json.load(f)
            # Yangi format (positions kaliti bilan) va eski format qo'llab-quvvatlash
            if isinstance(raw_data, dict) and "positions" in raw_data:
                data = raw_data["positions"]
            else:
                data = raw_data
            # Tiplarni tiklash (default=str tufayli string bo'lib qolishi mumkin)
            for m, p in data.items():
                for k in ("entry", "peak", "last", "cost", "units", "bought_at"):
                    if k in p and isinstance(p[k], str):
                        try:
                            p[k] = float(p[k])
                        except ValueError:
                            pass
                if "miss" in p and isinstance(p["miss"], str):
                    try:
                        p["miss"] = int(p["miss"])
                    except ValueError:
                        p["miss"] = 0
                # mint kaliti mavjudligini ta'minlash
                if "mint" not in p:
                    p["mint"] = m
            return data
    except FileNotFoundError:
        return {}
    except json.JSONDecodeError as e:
        log.error(f"positions.json formati buzilgan: {e}")
        # Buzilgan faylni zaxira nusxasini olish
        try:
            backup = STATE_FILE + f".corrupt.{int(time.time())}"
            os.rename(STATE_FILE, backup)
            log.info(f"Buzilgan fayl {backup} ga ko'chirildi")
        except Exception:
            pass
        return {}


def _start_health_server():
    """Render yoki boshqa bulutli xizmatlar uchun health-check HTTP server."""
    port = os.getenv("PORT")
    if not port:
        return
    try:
        from http.server import HTTPServer, BaseHTTPRequestHandler
        import threading

        class HealthHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.end_headers()
                self.wfile.write(b"OK - Jupiter Bot is running")

            def log_message(self, format, *args):
                pass  # Render loglarini to'ldirmaslik uchun

        server = HTTPServer(("0.0.0.0", int(port)), HealthHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True, name="health-check")
        thread.start()
        log.info(f"Health-check HTTP server port {port} da ishga tushdi (Render)")
    except Exception as e:
        log.warning(f"Health serverni ishga tushirishda xato: {e}")


# ---------- ASOSIY SIKL ----------
def main():
    _start_health_server()

    default_capital = float(os.getenv("CAPITAL", 40))
    default_goal = float(os.getenv("GOAL", 2400))

    ap = argparse.ArgumentParser(description="Jupiter memecoin bot (Solana)")
    ap.add_argument("--capital", type=float, default=default_capital,
                    help=f"Boshlang'ich kapital USD (default: ${default_capital:.2f})")
    ap.add_argument("--goal", type=float, default=default_goal,
                    help=f"Maqsad USD (default: ${default_goal:.2f})")
    ap.add_argument("--dry-run", action="store_true",
                    help="LIVE rejimda ham savdo qilmay, faqat signallarni ko'rsatish")
    a = ap.parse_args()

    if a.goal <= 0:
        log.error("--goal musbat son bo'lishi kerak!")
        sys.exit(1)

    live = os.getenv("LIVE") == "1"
    dry_run = a.dry_run

    if live and not (os.getenv("PRIVATE_KEY") or "").strip():
        log.error("LIVE=1 lekin PRIVATE_KEY .env da topilmadi!")
        sys.exit(1)

    if live and a.capital != 40:
        log.warning("--capital LIVE rejimda e'tiborsiz qoldiriladi (haqiqiy balans ishlatiladi)")

    try:
        acct = Live() if live else Paper(a.capital)
    except Exception as e:
        log.error(f"Hisob yaratishda xato: {e}")
        sys.exit(1)

    mode = "LIVE (haqiqiy pul!)" if live else "PAPER"
    if dry_run:
        mode += " [DRY-RUN]"
    log.info(f"MODE: {mode} | goal: ${a.goal:.2f} | kapital: ${a.capital:.2f}")
    log.info(f"Sozlamalar: stop_loss={STOP_LOSS*100:.0f}%, trail={TRAIL_STOP*100:.0f}%, "
             f"take_profit={TAKE_PROFIT:.1f}x, max_pos={MAX_POSITIONS}")

    # Telegram bildirishnoma
    if tg:
        tg.notify_start(mode, a.capital, a.goal)

    pos = load_state() if live else {}  # mint -> dict
    stats = Stats()

    # Telegram buyruqlarni ishga tushirish
    if tg_commands:
        tg_commands.init(pos, stats, acct, a.goal, mode)
        tg_commands.start()

    if pos:
        log.info(f"Saqlangan pozitsiyalar: {[p['sym'] for p in pos.values()]}")

    def persist():
        if live:
            save_state(pos, stats)

    cycle_count = 0
    last_stats_log = time.time()

    try:
        while not _shutdown:
            # Telegram dan to'xtatish buyrug'ini tekshirish
            if tg_commands and tg_commands.should_shutdown():
                log.info("Telegram dan to'xtatish buyrug'i qabul qilindi")
                break

            try:
                cycle_count += 1
                mints = list(pos)
                px = prices(mints) if mints else {}

                # Telegram dan "hammasini sot" buyrug'i
                if tg_commands and tg_commands.should_sell_all() and pos:
                    log.info("Telegram dan 'hammasini sot' buyrug'i qabul qilindi")
                    for m in list(pos):
                        p = pos[m]
                        cur = px.get(m, p.get("last", p["entry"]))
                        try:
                            if not dry_run:
                                revenue = acct.sell(p, cur)
                                stats.record_sell(p.get("cost", 0), revenue)
                                if tg:
                                    tg.notify_sell(p['sym'], revenue, p.get('cost', 0),
                                                   "telegram-buyruq", acct.cash_usd())
                        except Exception as e:
                            log.error(f"TG sotish xato {p['sym']}: {e}")
                            continue
                        del pos[m]
                    persist()

                # 1) Chiqish qoidalari
                sold_any = False
                now = time.time()
                for m in list(pos):
                    p = pos[m]
                    cur = px.get(m)
                    reason = None

                    if cur:
                        p["miss"] = 0
                        p["last"] = cur
                        p["peak"] = max(p["peak"], cur)

                        # Stop-loss
                        if cur <= p["entry"] * (1 - STOP_LOSS):
                            reason = "stop-loss"

                        # Trailing stop (faqat foyda bo'lganda)
                        elif cur <= p["peak"] * (1 - TRAIL_STOP) and p["peak"] > p["entry"]:
                            reason = "trail-stop"

                        # Take-profit
                        elif cur >= p["entry"] * TAKE_PROFIT:
                            reason = "take-profit"

                    else:
                        p["miss"] = p.get("miss", 0) + 1
                        if p["miss"] >= MISS_LIMIT:
                            reason = "no-price"
                            cur = p.get("last", p["entry"]) if live else 0

                    # Vaqt bo'yicha chiqish (juda uzoq ushlab turmaslik)
                    if not reason and p.get("bought_at"):
                        hold_time = now - p["bought_at"]
                        if hold_time >= MAX_HOLD_SEC:
                            reason = "max-hold-time"
                            cur = cur or p.get("last", p["entry"])

                    if reason:
                        if dry_run:
                            log.info(f"[DRY-RUN] SELL {p['sym']} {reason} @ {cur}")
                            del pos[m]
                            sold_any = True
                            continue
                        try:
                            usd = acct.sell(p, cur)
                        except Exception as e:
                            log.error(f"SELL xato {p['sym']}: {e}")
                            continue
                        cost = p.get("cost", usd)
                        pnl = usd / cost if cost else 0
                        stats.record_sell(cost, usd)
                        log.info(f"SELL {p['sym']} {reason} ${usd:.2f} ({pnl:.2f}x) | PnL: ${usd - cost:+.2f}")
                        if tg:
                            tg.notify_sell(p['sym'], usd, cost, reason, equity
                                           if 'equity' in dir() else acct.cash_usd())
                        del pos[m]
                        sold_any = True

                if sold_any:
                    persist()  # faqat o'zgarish bo'lganda saqlash

                # 2) Maqsad tekshiruvi
                equity = acct.cash_usd() + sum(
                    p["units"] * px.get(m, p.get("last", p["entry"])) for m, p in pos.items())
                log.info(f"💰 equity: ${equity:.2f} | cash: ${acct.cash_usd():.2f} | "
                         f"open: {len(pos)} | cycle: {cycle_count}")

                if equity >= a.goal:
                    log.info(f"🎯 MAQSAD ${a.goal:.2f} ga yetdi! Hammasi sotilmoqda...")
                    for m in list(pos):
                        p = pos[m]
                        try:
                            if not dry_run:
                                revenue = acct.sell(p, px.get(m, p.get("last", p["entry"])))
                                stats.record_sell(p.get("cost", 0), revenue)
                        except Exception as e:
                            log.error(f"Maqsad sotish xato {p['sym']}: {e}")
                            continue
                        del pos[m]
                    persist()
                    log.info(stats.summary())
                    log.info(f"🎯 MAQSAD ${a.goal:.2f} ga yetdi. Bot to'xtadi.")
                    if tg:
                        tg.notify_goal(a.goal, equity, stats.summary())
                    break

                # 3) Yangi xarid
                is_paused = tg_commands and tg_commands.is_paused()
                if len(pos) < MAX_POSITIONS and not _shutdown and not is_paused:
                    usd = acct.cash_usd() * CASH_FRACTION
                    if usd >= MIN_BUY_USD:
                        scanner = scan(set(pos))
                        try:
                            for tok in scanner:
                                if len(pos) >= MAX_POSITIONS:
                                    break
                                price = tok.get("usdPrice")
                                if not price:
                                    p_dict = prices([tok["id"]])
                                    price = p_dict.get(tok["id"])
                                if not price:
                                    continue
                                try:
                                    price = float(price)
                                except (ValueError, TypeError):
                                    continue
                                if price <= 0:
                                    continue

                                if dry_run:
                                    log.info(f"[DRY-RUN] BUY {tok.get('symbol')} ${usd:.2f} @ {price}")
                                    break

                                try:
                                    r = acct.buy(tok, usd, price)
                                except Exception as e:
                                    log.warning(f"buy xato {tok.get('symbol')}: {e}")
                                    BAD[tok["id"]] = time.time() + COOLDOWN_BAD_SEC
                                    continue
                                if not r:
                                    BAD[tok["id"]] = time.time() + COOLDOWN_SKIP_SEC
                                    continue
                                actual_cost = r.get("cost", usd)
                                entry = actual_cost / r["units"] if r["units"] else price
                                pos[tok["id"]] = {
                                    "mint": tok["id"],
                                    "sym": tok.get("symbol", "???"),
                                    "entry": entry,
                                    "peak": entry,
                                    "last": entry,
                                    "cost": actual_cost,
                                    "miss": 0,
                                    "bought_at": time.time(),
                                    "units": r["units"],
                                    "raw": r.get("raw"),
                                }
                                persist()
                                log.info(f"BUY {tok.get('symbol')} ${actual_cost:.2f} @ {entry:.10f}")
                                if tg:
                                    tg.notify_buy(tok.get('symbol', '???'), actual_cost, entry, equity)
                                break
                        finally:
                            scanner.close()  # generator ni yopish (resource leak oldini olish)

                # Statistikani har 5 daqiqada chiqarish
                if time.time() - last_stats_log > 300:
                    log.info(stats.summary())
                    last_stats_log = time.time()

            except Exception as e:
                log.error(f"Sikl xatosi: {e}", exc_info=True)
            time.sleep(LOOP_SEC)
    except KeyboardInterrupt:
        pass

    # Graceful shutdown
    if tg_commands:
        tg_commands.stop()
    log.info(f"To'xtatildi. Ochiq pozitsiyalar: {[p['sym'] for p in pos.values()] or 'yo`q'}")
    log.info(stats.summary())
    if tg:
        tg.notify_stop(stats.summary(), [p['sym'] for p in pos.values()])
        tg.shutdown()
    if live and pos:
        persist()
        log.info(f"Pozitsiyalar {STATE_FILE} da saqlandi; botni qayta ishga tushirsangiz davom etadi.")


if __name__ == "__main__":
    main()
