"""BotFather ga buyruqlar ro'yxatini o'rnatish (admin bilan)."""
import httpx
import os
from dotenv import load_dotenv

load_dotenv()
token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()

commands = [
    {"command": "start", "description": "Asosiy menyu"},
    {"command": "status", "description": "Bot holati"},
    {"command": "positions", "description": "Ochiq pozitsiyalar"},
    {"command": "stats", "description": "Savdo statistikasi"},
    {"command": "balance", "description": "Balans"},
    {"command": "pause", "description": "Xaridni to'xtatish/davom"},
    {"command": "sell_all", "description": "Hamma pozitsiyalarni sotish"},
    {"command": "stop", "description": "Botni to'xtatish"},
    {"command": "admin", "description": "🔐 Admin panel"},
    {"command": "help", "description": "Barcha buyruqlar"},
]

r = httpx.post(f"https://api.telegram.org/bot{token}/setMyCommands",
               json={"commands": commands}, timeout=10)
data = r.json()
if data.get("ok"):
    print("Buyruqlar o'rnatildi!")
    for c in commands:
        print(f"  /{c['command']} — {c['description']}")
else:
    print(f"XATO: {data}")
