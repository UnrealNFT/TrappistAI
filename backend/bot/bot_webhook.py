"""
Flask Webhook Handler for TrappistAI Bot
Receives verification codes from TrappistAI backend and sends to Telegram users

Run alongside bot.py:
1. Terminal 1: python bot.py
2. Terminal 2: python bot_webhook.py
3. Terminal 3: ngrok http 5001
"""
import hmac
import os

import requests
from dotenv import load_dotenv
from flask import Flask, request, jsonify
from shared_db import get_user_id_by_username_pg

load_dotenv()

app = Flask(__name__)

BOT_TOKEN = os.getenv("BOT_TOKEN")
if not BOT_TOKEN:
    raise ValueError("BOT_TOKEN environment variable is required!")

# No default: a known default secret would let anyone send messages through the bot
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "")
if not WEBHOOK_SECRET:
    raise ValueError("WEBHOOK_SECRET environment variable is required!")


def _redact(text) -> str:
    """Telegram URLs and some errors contain the bot token: never log it"""
    return str(text).replace(BOT_TOKEN, "<bot-token>")


@app.route('/webhook/verification', methods=['POST'])
def handle_verification():
    """Receive verification code from TrappistAI backend"""
    try:
        data = request.get_json(silent=True) or {}

        # Security check (constant time; the received value is never logged)
        if not hmac.compare_digest(str(data.get("secret", "")).encode(), WEBHOOK_SECRET.encode()):
            print("❌ Invalid webhook secret")
            return jsonify({"error": "Invalid secret"}), 403
        
        username = data.get("username", "").replace("@", "")
        code = data.get("code", "")
        wallet = data.get("wallet", "")
        
        if not username or not code:
            return jsonify({"error": "Missing username or code"}), 400
        
        print(f"📬 Verification request for @{username}")
        
        # Lookup telegram_user_id from PostgreSQL database
        telegram_user_id = get_user_id_by_username_pg(username)
        
        if not telegram_user_id:
            print(f"⚠️  User @{username} not found in PostgreSQL")
            print(f"💡 User needs to run /link in @TrappistAI_bot first!")
            return jsonify({
                "error": "User not found",
                "message": f"@{username} needs to run /link in @TrappistAI_bot first",
                "hint": "Ask user to open Telegram and send /link to @TrappistAI_bot"
            }), 404
        
        # Send message via Telegram Bot API
        success = send_telegram_message(telegram_user_id, code, username)
        
        if success:
            return jsonify({
                "success": True,
                "message": f"Verification code sent to @{username}",
                "telegram_user_id": telegram_user_id
            })
        else:
            return jsonify({
                "error": "Failed to send Telegram message",
                "telegram_user_id": telegram_user_id
            }), 500
        
    except Exception as e:
        print(f"❌ Webhook error: {_redact(e)}")
        return jsonify({"error": "Internal error"}), 500

def send_telegram_message(chat_id: int, code: str, username: str = "") -> bool:
    """Send verification code via Telegram Bot API"""
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    
    greeting = f"Hi @{username}!\\n\\n" if username else ""
    
    message = f"""{greeting}🔐 **TrappistAI Verification Code**

Your verification code is: `{code}`

Enter this code on [trappisai.netlify.app/profile](https://trappisai.netlify.app/profile) to link your account.

⏰ Code expires in 10 minutes.

🎨 Once linked, all your generations will sync between the website and Telegram bot!
    """.strip()
    
    payload = {
        "chat_id": chat_id,
        "text": message,
        "parse_mode": "Markdown",
        "disable_web_page_preview": True
    }
    
    try:
        response = requests.post(url, json=payload, timeout=5)
        response.raise_for_status()
        print(f"✅ Sent verification code to @{username} (user_id: {chat_id})")
        return True
    except Exception as e:
        print(f"❌ Failed to send Telegram message: {_redact(e)}")
        return False

@app.route('/health', methods=['GET'])
def health():
    """Health check endpoint"""
    return jsonify({"status": "ok", "service": "TrappistAI Webhook Handler"})

if __name__ == '__main__':
    port = int(os.getenv("PORT", 5001))
    print(f"🚀 Starting TrappistAI Webhook Handler on port {port}")
    print("🔐 Webhook secret configured" if WEBHOOK_SECRET else "⚠️ Webhook secret missing")
    print(f"📊 Database: {DB_PATH}")
    
    # Production mode with gunicorn (don't run app.run)
    if os.getenv("RENDER"):
        print("✅ Running in Render production mode (gunicorn)")
    else:
        print("\n📋 Local development mode")
        print("   For production, use: gunicorn bot_webhook:app --bind 0.0.0.0:$PORT")
        app.run(host='0.0.0.0', port=port, debug=True)
