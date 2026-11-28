# 🚀 Solana Jupiter Memecoin Trading Bot

Solana tarmog'ida memecoinlar bilan avtomatlashtirilgan savdo qiluvchi aqlli bot (Python 3.10+). Jupiter DEX API orqali ishlaydi va Telegram orqali boshqariladi.

## ✨ Imkoniyatlari

- ⚡ **Jupiter DEX integratsiyasi**: Jupiter Price API v3 va Quote/Swap API orqali eng yaxshi narxlarda savdo.
- 🛡 **Aqlli rug-pull himoyasi**:
  - `mintAuthority` va `freezeAuthority` o'chirilganligini tekshirish.
  - Ishlab chiquvchi (Dev) ulushi tekshiruvi (maksimal 10%).
  - Minimal likvidlik filtri ($50,000+).
  - Yangi yaratilgan tokenlar vaqti filtri.
- 🎯 **Risk menejmenti**:
  - **Stop-loss**: -18% da zararni cheklash.
  - **Trailing-stop**: Cho'qqi narxdan -25% tushganda foydani saqlab sotish.
  - **Take-profit**: +200% (3x) da avtomatik foyda olish.
  - **Max hold time**: 1 soatdan ortiq ushlab turmaslik.
- 📱 **Telegram Bot va Tugmali Menyu**:
  - Jonli xarid/sotish xabarnomalari (PnL, daromad, narx).
  - Tugmalar: Holat, Pozitsiyalar, Statistika, Balans, Pauza, Hammasini sotish.
- 🔐 **Xavfsiz Admin Panel**:
  - Telefon raqam va parol bilan kirish (`/admin`).
  - Telegram orqali telefon va parolni o'zgartirish.
  - To'liq moliyaviy hisobot va oxirgi loglarni ko'rish.
  - Noto'g'ri urinishlardan himoya (5 martadan so'ng 5 daqiqa bloklanadi).
- 📊 **Backtesting moduli**:
  - 6 xil bozor ssenariylari bilan strategiyani simulyatsiya qilish (Monte Carlo).

---

## 📁 Loyiha tuzilmasi

```
memcoinbot/
├── bot_fixed.py         # Asosiy bot va savdo sikli
├── notifier.py          # Telegram xabarnoma moduli
├── tg_commands.py       # Telegram tugmali menyu va buyruqlar
├── admin_panel.py       # Admin panel va autentifikatsiya
├── backtest.py          # Backtesting va simulyatsiya tizimi
├── setup_commands.py    # Telegram buyruqlar menyusini sozlash
├── setup_telegram.py    # Telegram chat ID aniqlash yordamchisi
├── requirements.txt     # Kerakli Python kutubxonalari
├── _env.example         # Konfiguratsiya namunasi
└── .gitignore           # Git uchun istisnolar
```

---

## 🛠 O'rnatish va ishga tushirish

### 1. Loyihani yuklab olish va kutubxonalarni o'rnatish
```bash
git clone https://github.com/<username>/memcoinbot.git
cd memcoinbot
pip install -r requirements.txt
```

### 2. Konfiguratsiyani sozlash
`_env.example` faylidan nusxa olib `.env` yarating:
```bash
copy _env.example .env
```

`.env` faylini ochib, o'z parametrlaringizni kiriting:
```ini
LIVE=0                      # 0 - PAPER rejim (xavfsiz), 1 - LIVE rejim (haqiqiy pul)
JUP_API_KEY=                # Jupiter API kaliti (portal.jup.ag)
RPC_URL=https://api.mainnet-beta.solana.com
PRIVATE_KEY=                # LIVE rejim uchun hamyon maxfiy kaliti (Base58)
TELEGRAM_BOT_TOKEN=         # @BotFather dan olingan bot token
TELEGRAM_CHAT_ID=           # Telegram Chat ID
ADMIN_PHONE=+998901234567   # Admin telefon raqami
ADMIN_PASSWORD=admin123     # Admin paroli
```

### 3. Telegram buyruqlarini sozlash (ixtiyoriy)
```bash
python setup_commands.py
```

### 4. Botni ishga tushirish

**PAPER rejim (Soxta pul bilan xavfsiz sinov):**
```bash
python bot_fixed.py --capital 40 --goal 2400
```

**Dry-run rejim (Faqat signallarni tekshirish):**
```bash
python bot_fixed.py --capital 40 --goal 2400 --dry-run
```

**Backtesting o'tkazish:**
```bash
python backtest.py --capital 40 --goal 2400 --days 7 --tokens 50
```

---

## ⚠️ Muhim ogohlantirish

> [!WARNING]
> Memecoinlar yuqori xavfli moliyaviy aktivlar hisoblanadi. Hech qachon yo'qotishga tayyor bo'lmagan mablag'ingizni savdoga kiritmang. Dastlab botni uzoq vaqt **PAPER rejimda** sinab ko'rish tavsiya etiladi!
