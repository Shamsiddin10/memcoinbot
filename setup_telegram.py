"""Telegram bot chat ID ni olish skripti."""
import httpx
import os
from dotenv import load_dotenv

load_dotenv()
token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()

if not token:
    print("XATO: TELEGRAM_BOT_TOKEN .env da topilmadi!")
    exit(1)

print(f"Bot token: {token[:10]}...{token[-5:]}")
print("Telegram API ga so'rov yuborilmoqda...\n")

try:
    # Bot haqida ma'lumot
    me = httpx.get(f"https://api.telegram.org/bot{token}/getMe", timeout=10).json()
    if me.get("ok"):
        bot = me["result"]
        print(f"Bot: @{bot.get('username')} ({bot.get('first_name')})")
    else:
        print(f"XATO: Bot token noto'g'ri! {me}")
        exit(1)

    # Xabarlarni olish
    r = httpx.get(f"https://api.telegram.org/bot{token}/getUpdates", timeout=10).json()
    results = r.get("result", [])

    if not results:
        print("\n⚠️  Hech qanday xabar topilmadi!")
        print("   1. Telegram da botni oching (@" + bot.get('username', '') + ")")
        print("   2. /start bosing")
        print("   3. Bu skriptni qayta ishga tushiring")
        exit(0)

    # Chat ID larni yig'ish
    chat_ids = {}
    for upd in results:
        msg = upd.get("message") or upd.get("channel_post")
        if msg and "chat" in msg:
            chat = msg["chat"]
            cid = chat["id"]
            name = chat.get("first_name", "") or chat.get("title", "")
            chat_ids[cid] = name

    print(f"\nTopilgan chat(lar):")
    for cid, name in chat_ids.items():
        print(f"  Chat ID: {cid}  |  Nomi: {name}")

    if len(chat_ids) == 1:
        chat_id = list(chat_ids.keys())[0]
        print(f"\n✅ Sizning Chat ID: {chat_id}")
        print(f"   .env ga yozing: TELEGRAM_CHAT_ID={chat_id}")

        # Test xabar yuborish
        print("\n📤 Test xabar yuborilmoqda...")
        send = httpx.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat_id, "text": "✅ Jupiter Bot — Telegram muvaffaqiyatli ulandi!"},
            timeout=10
        ).json()
        if send.get("ok"):
            print("✅ Test xabar yuborildi! Telegram ni tekshiring.")
        else:
            print(f"❌ Xabar yuborishda xato: {send}")

        # .env ga avtomatik yozish
        env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
        with open(env_path, "r") as f:
            content = f.read()
        if "TELEGRAM_CHAT_ID=" in content:
            content = content.replace("TELEGRAM_CHAT_ID=", f"TELEGRAM_CHAT_ID={chat_id}")
            with open(env_path, "w") as f:
                f.write(content)
            print(f"\n✅ .env ga TELEGRAM_CHAT_ID={chat_id} avtomatik yozildi!")
        print("\nTayyor! Botni qayta ishga tushiring.")
    else:
        print("\nBir nechta chat topildi. Kerakli Chat ID ni .env ga yozing:")
        print("   TELEGRAM_CHAT_ID=<sizning_chat_id>")

except Exception as e:
    print(f"XATO: {e}")
