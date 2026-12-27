"""
TrappistAI Backend - Multi-modal AI Generation Platform
Supports: Image (FLUX), Music (HeartMuLa/MiniMax), 3D (Hunyuan/Tripo), Chat (Groq)
Payment: CSPR (Casper blockchain)
"""
import os
import hmac
import json
import asyncio
import random
import secrets
import requests
import psycopg2
from contextlib import asynccontextmanager
from datetime import datetime, timedelta

from fastapi import FastAPI, HTTPException, Request, Header
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.exception_handlers import http_exception_handler as default_http_exception_handler
from starlette.exceptions import HTTPException as StarletteHTTPException
from pydantic import BaseModel
from dotenv import load_dotenv
from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.util import get_remote_address
from slowapi.errors import RateLimitExceeded
from sqlalchemy import text

from cspr_listener import listen_payments
from db import get_db_session, get_user_balance, consume_user_tokens, get_payment_history, process_payment_usd, get_user_credits_usd, get_user_credits_usd_balance, consume_user_credits_usd
from pricing_usd import CREDIT_PACKS_USD
import permanent_storage
from prices import get_cspr_usd_rate
import wavespeed
import r2_storage
import tts
import casper_webhook  # Casper token creation notification (/api/webhook/token-created)
import agent_token  # Agent API to create a Casper token (/api/v1/agent/create-token)
import agent_payments  # x402 payment verification for agent endpoints
import agent_payments  # x402 payments to creator wallets
import background_removal  # Agent x402 + bot background removal
import payment_verification  # strict on-chain check shared by every credit purchase

load_dotenv()

# Database connection helper for marketplace endpoints
def get_db_connection():
    """Get PostgreSQL connection using psycopg2 (for Python 3.10 backend)"""
    DATABASE_URL = os.getenv("DATABASE_URL")
    if not DATABASE_URL:
        raise ValueError("DATABASE_URL not configured")
    return psycopg2.connect(DATABASE_URL)

# Groq Configuration
GROQ_API_KEY = os.getenv("GROQ_API_KEY", "")
GROQ_MODEL = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b")
conversation_history = {}  # Store per-user conversation history

# Jobs system for async generation (music, 3D, etc.)
import uuid
from typing import Optional
jobs = {}  # {job_id: {status, result, error, created_at, updated_at}}

def create_job(job_type: str) -> str:
    """Create a new job and return job_id"""
    job_id = str(uuid.uuid4())
    jobs[job_id] = {
        "job_id": job_id,
        "type": job_type,
        "status": "pending",  # pending, processing, completed, failed
        "result": None,
        "error": None,
        "created_at": datetime.now().isoformat(),
        "updated_at": datetime.now().isoformat()
    }
    return job_id

def update_job(job_id: str, status: str, result: Optional[dict] = None, error: Optional[str] = None):
    """Update job status"""
    if job_id in jobs:
        jobs[job_id]["status"] = status
        jobs[job_id]["updated_at"] = datetime.now().isoformat()
        if result:
            jobs[job_id]["result"] = result
        if error:
            jobs[job_id]["error"] = error

def get_job(job_id: str) -> Optional[dict]:
    """Get job by ID"""
    return jobs.get(job_id)

# Rate limiting
limiter = Limiter(key_func=get_remote_address)

def run_usd_migration():
    """
    Ensure USD credits schema exists (credits_usd columns).
    Safe to run multiple times (uses information_schema checks).
    """
    try:
        DATABASE_URL = os.getenv("DATABASE_URL")
        if not DATABASE_URL:
            print("⚠️ DATABASE_URL not set - skipping USD migration")
            return
        
        if "sqlite" in DATABASE_URL:
            print("⚠️ SQLite detected - skipping USD migration (not needed)")
            return
        
        print("🔧 Running USD credits migration...")
        conn = psycopg2.connect(DATABASE_URL)
        conn.autocommit = True
        cur = conn.cursor()
        
        # Check if credits_usd column exists using information_schema
        cur.execute("""
            SELECT EXISTS (
                SELECT FROM information_schema.columns 
                WHERE table_name = 'users' AND column_name = 'credits_usd'
            )
        """)
        credits_exists = cur.fetchone()[0]
        
        if not credits_exists:
            print("  📊 Adding credits_usd to users...")
            cur.execute("ALTER TABLE users ADD COLUMN credits_usd NUMERIC(14, 6) DEFAULT 0")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_users_credits ON users(credits_usd)")
            print("  ✅ Added credits_usd to users")
        else:
            print("  ✅ credits_usd already exists in users")
        
        # Check and add amount_usd to payments
        cur.execute("""
            SELECT EXISTS (
                SELECT FROM information_schema.columns 
                WHERE table_name = 'payments' AND column_name = 'amount_usd'
            )
        """)
        amount_usd_exists = cur.fetchone()[0]
        
        if not amount_usd_exists:
            print("  📊 Adding amount_usd to payments...")
            cur.execute("ALTER TABLE payments ADD COLUMN amount_usd NUMERIC(14, 6) DEFAULT NULL")
            print("  ✅ Added amount_usd to payments")
        else:
            print("  ✅ amount_usd already exists in payments")
        
        # Check and add credits_purchased to payments
        cur.execute("""
            SELECT EXISTS (
                SELECT FROM information_schema.columns 
                WHERE table_name = 'payments' AND column_name = 'credits_purchased'
            )
        """)
        credits_purchased_exists = cur.fetchone()[0]
        
        if not credits_purchased_exists:
            print("  📊 Adding credits_purchased to payments...")
            cur.execute("ALTER TABLE payments ADD COLUMN credits_purchased NUMERIC(14, 6) DEFAULT NULL")
            print("  ✅ Added credits_purchased to payments")
        else:
            print("  ✅ credits_purchased already exists in payments")
        
        # Check and add cost_usd to generations
        cur.execute("""
            SELECT EXISTS (
                SELECT FROM information_schema.columns 
                WHERE table_name = 'generations' AND column_name = 'cost_usd'
            )
        """)
        cost_usd_exists = cur.fetchone()[0]
        
        if not cost_usd_exists:
            print("  📊 Adding cost_usd to generations...")
            cur.execute("ALTER TABLE generations ADD COLUMN cost_usd NUMERIC(14, 6) DEFAULT NULL")
            print("  ✅ Added cost_usd to generations")
        else:
            print("  ✅ cost_usd already exists in generations")
        
        # Widen existing USD columns: NUMERIC(10,2) rounds away sub-cent debits ($0.005)
        for tbl, col in (("users", "credits_usd"), ("payments", "amount_usd"),
                         ("payments", "credits_purchased"), ("generations", "cost_usd")):
            cur.execute("""
                SELECT numeric_scale FROM information_schema.columns
                WHERE table_name = %s AND column_name = %s
            """, (tbl, col))
            row = cur.fetchone()
            if row and row[0] is not None and row[0] < 6:
                print(f"  📐 Widening {tbl}.{col} to NUMERIC(14, 6)...")
                cur.execute(f"ALTER TABLE {tbl} ALTER COLUMN {col} TYPE NUMERIC(14, 6)")

        # Fold legacy tokens (1 token = $0.01) into credits_usd. Placeholder rows
        # (telegram:<id>) are skipped: /verify transfers their tokens to the real wallet.
        cur.execute("""
            UPDATE users
            SET credits_usd = COALESCE(credits_usd, 0) + tokens * 0.01,
                tokens = 0
            WHERE tokens > 0 AND wallet_address NOT LIKE 'telegram:%'
        """)
        if cur.rowcount:
            print(f"  🔄 Converted legacy tokens to USD credits for {cur.rowcount} user(s)")

        # Check and add telegram_user_id to telegram_verification
        cur.execute("""
            SELECT EXISTS (
                SELECT FROM information_schema.columns 
                WHERE table_name = 'telegram_verification' AND column_name = 'telegram_user_id'
            )
        """)
        tv_user_id_exists = cur.fetchone()[0]
        
        if not tv_user_id_exists:
            print("  📊 Adding telegram_user_id to telegram_verification...")
            cur.execute("ALTER TABLE telegram_verification ADD COLUMN telegram_user_id BIGINT")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_telegram_verification_user_id ON telegram_verification(telegram_user_id)")
            print("  ✅ Added telegram_user_id to telegram_verification")
        else:
            print("  ✅ telegram_user_id already exists in telegram_verification")
        
        cur.close()
        conn.close()
        print("✅ USD credits migration complete!")
        
    except Exception as e:
        print(f"❌ USD migration error: {e}")
        import traceback
        traceback.print_exc()
        # Don't crash - this is non-fatal, but log it

# Lifecycle management
@asynccontextmanager
async def lifespan(app: FastAPI):
    """Start CSPR listener on startup"""
    # Initialize database
    try:
        print("🔧 Initializing database...")
        import init_db  # noqa: F401  (importing the module creates/updates the schema)
        print("✅ Database initialized")
    except Exception as e:
        print(f"⚠️ Database init warning: {e}")
    
    # Run USD migration
    try:
        run_usd_migration()
    except Exception as e:
        print(f"⚠️ USD migration error: {e}")

    try:
        ensure_trappy_sessions_table()
    except Exception as e:
        print(f"⚠️ trappy_sessions table error: {e}")
    
    listener_task = asyncio.create_task(listen_payments())
    print("🚀 CSPR payment listener started")
    
    yield
    
    listener_task.cancel()
    print("🛑 CSPR listener stopped")

# FastAPI app
app = FastAPI(
    title="TrappistAI API",
    description="Multi-modal AI generation (image, music, video, 3D, TTS) with CSPR payments + x402 agent API",
    version="1.1.0",
    lifespan=lifespan
)

# Add rate limiter
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

app.include_router(casper_webhook.router)
app.include_router(agent_token.router)

# CORS
ALLOWED_ORIGINS = [origin.strip() for origin in os.getenv("ALLOWED_ORIGINS", "http://localhost:3000,http://localhost:5173,https://trappsitland.netlify.app,https://play.trappist.land,https://trappist.land").split(",")]
print(f"🌐 CORS allowed origins: {ALLOWED_ORIGINS}")
app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ============================================
# MODELS
# ============================================

class GenerateImageRequest(BaseModel):
    walletAddress: str
    prompt: str

class EditImageRequest(BaseModel):
    walletAddress: str
    imageUrl: str
    prompt: str

class RemoveBackgroundRequest(BaseModel):
    walletAddress: str
    imageUrl: str

class AgentGenerateImageRequest(BaseModel):
    prompt: str
    wallet: str

class AgentEditImageRequest(BaseModel):
    prompt: str
    wallet: str
    image_url: str

class AgentUploadImageRequest(BaseModel):
    wallet: str
    image_base64: str

class AgentUploadAssetRequest(BaseModel):
    wallet: str
    image_base64: str
    ext: str = ".png"

class AgentSaveGenerationRequest(BaseModel):
    wallet: str
    asset_url: str
    asset_type: str
    prompt: str = ""
    telegram_user_id: Optional[int] = None

class AgentSaveSessionRequest(BaseModel):
    wallet: str
    name: str
    title: str = ""
    message_count: int = 0
    site_url: str = ""
    assets: dict = {}

class AgentDeleteSessionRequest(BaseModel):
    wallet: str
    name: str

class AgentPaymentProof(BaseModel):
    deployJson: dict
    wallet: str

class GenerateMusicRequest(BaseModel):
    walletAddress: str
    lyrics: str
    tags: str = "electronic, dark, cinematic"
    quality: str = "hm"  # hm or minimax

class Generate3DRequest(BaseModel):
    walletAddress: str
    imageUrl: str
    withTexture: bool = False

class GenerateVideoRequest(BaseModel):
    walletAddress: str
    prompt: str
    imageUrl: Optional[str] = None  # if set -> image-to-video, else text-to-video
    duration: int = 5               # seconds (5 or 10)
    aspectRatio: str = "16:9"       # 16:9, 9:16, 1:1
    audio: bool = True              # soundtrack (same price, included)

class TTSRequest(BaseModel):
    walletAddress: str
    text: str
    voice: Optional[str] = None  # fr-female, fr-male, en-female, en-male, raw voice id, or auto

class AgentTTSRequest(BaseModel):
    text: str
    voice: Optional[str] = None
    wallet: str

class AgentRemoveBackgroundRequest(BaseModel):
    imageUrl: str
    wallet: str

class AgentGenerateMusicRequest(BaseModel):
    lyrics: str = ""
    tags: str = "electronic, dark, cinematic"
    quality: str = "hm"  # hm or minimax
    wallet: str

class AgentGenerate3DRequest(BaseModel):
    imageUrl: str
    withTexture: bool = False
    wallet: str

class AgentGenerateVideoRequest(BaseModel):
    prompt: str
    imageUrl: Optional[str] = None  # if set -> image-to-video, else text-to-video
    duration: int = 5               # seconds (5 or 10)
    aspectRatio: str = "16:9"       # 16:9, 9:16, 1:1
    audio: bool = True              # soundtrack generation (cheaper if False)
    wallet: str

class ChatRequest(BaseModel):
    walletAddress: str
    message: str

class GenerateLyricsRequest(BaseModel):
    walletAddress: str
    style: str  # trap, drill, pop, rnb, rock, afrobeat
    voice: str  # male or female
    subject: str  # What the song is about (NOT the musical style)

class VerifyPaymentRequestLegacy(BaseModel):
    """Legacy payment verification (old flow - /api/payments/verify)"""
    walletAddress: str
    txHash: str

class X402BuyCreditsRequest(BaseModel):
    """x402 payment request (auto payment flow)"""
    wallet: str
    package: str  # starter, pro, etc.

class X402WebhookPayload(BaseModel):
    """x402 webhook payload from Facilitator"""
    payment_id: str
    payer_wallet: str
    recipient_wallet: str
    amount: float  # CSPR
    currency: str  # CSPR
    status: str  # completed, failed
    tx_hash: str
    signature: str  # x402 signature for verification

# ============================================
# GROQ CHAT HELPERS
# ============================================

def _groq_complete(messages: list, max_tokens: int = 800) -> str:
    """Call Groq API for chat completion"""
    if not GROQ_API_KEY:
        raise ValueError("GROQ_API_KEY not configured")
    
    try:
        response = requests.post(
            "https://api.groq.com/openai/v1/chat/completions",
            headers={
                "Authorization": f"Bearer {GROQ_API_KEY}",
                "Content-Type": "application/json"
            },
            json={
                "model": GROQ_MODEL,
                "messages": messages,
                "max_tokens": max_tokens,
                "temperature": 0.7,
                # gpt-oss reasoning tokens count against max_tokens; keep it low
                # so the actual answer isn't truncated.
                **({"reasoning_effort": "low"} if GROQ_MODEL.startswith("openai/gpt-oss") else {}),
            },
            timeout=30
        )
        if not response.ok:
            # Surface Groq's actual error body (model/key/quota issue) instead of
            # the generic "for url: ..." requests message, which hides the reason.
            try:
                detail = response.json().get("error", {}).get("message", response.text[:200])
            except ValueError:
                detail = response.text[:200]
            raise ValueError(f"Groq API error {response.status_code}: {detail}")
        return response.json()["choices"][0]["message"]["content"]
    except requests.exceptions.RequestException as e:
        raise ValueError(f"Groq API error: {str(e)}")

def _groq_chat_with_memory(wallet: str, prompt: str) -> str:
    """Chat with memory - remembers conversation history per wallet"""
    if wallet not in conversation_history:
        conversation_history[wallet] = []

    # Add new message
    conversation_history[wallet].append({"role": "user", "content": prompt})

    # Keep only last 10 messages (5 exchanges)
    if len(conversation_history[wallet]) > 10:
        conversation_history[wallet] = conversation_history[wallet][-10:]

    messages = [
        {
            "role": "system", 
            "content": "You are TrappistAI, a friendly, smart, and natural AI assistant. You love AI, crypto, and helping users create amazing content. You remember all previous conversations. Detect the user's language and always reply in that same language."
        }
    ] + conversation_history[wallet]

    try:
        answer = _groq_complete(messages, max_tokens=900)
        conversation_history[wallet].append({"role": "assistant", "content": answer})
        return answer
    except Exception as e:
        return f"❌ Chat error: {str(e)[:150]}"

def _groq_lyrics(style: str, voice: str, subject: str) -> str:
    """Generate lyrics with Groq - CRITICAL separation between STYLE and SUBJECT"""
    system_msg = (
        "You are a world-class songwriter and lyricist. "
        "CRITICAL: Understand the FUNDAMENTAL difference between MUSICAL STYLE and SONG SUBJECT. "
        "STYLE defines HOW you write (flow, rhythm, energy, delivery). "
        "SUBJECT defines WHAT you write about (the content, the topic). "
        "These are COMPLETELY SEPARATE concepts. A trap song can be about ANYTHING (love, dogs, cars, life). "
        "Detect the language of the subject description and write ALL lyrics in that EXACT same language. "
        "Write ONLY lyrics with structure markers. NO explanations, NO titles."
    )
    
    user_msg = (
        f"MUSICAL STYLE: {style}\n"
        f"(This defines your flow, rhythm, delivery, and energy - NOT the content)\n\n"
        f"VOICE TYPE: {voice} vocals\n\n"
        f"SONG SUBJECT: {subject}\n"
        f"(This is WHAT the lyrics talk about - completely independent of style)\n\n"
        "CRITICAL EXAMPLES to avoid confusion:\n"
        "- Style: 'Trap' + Subject: 'black dog, great companion' → Trap FLOW about a loyal dog (NOT a dog rapping)\n"
        "- Style: 'Pop' + Subject: 'broken laptop, frustration' → Catchy pop song about tech problems\n"
        "- Style: 'Drill' + Subject: 'grandmother, warm cookies' → Dark menacing delivery about grandma\n\n"
        "STRICT TECHNICAL REQUIREMENTS:\n"
        "- Structure markers: [intro-short] [Verse] [Chorus] [Bridge] [outro-short]\n"
        "- Every [Verse]: 6-8 lines with MANDATORY end-of-line rhymes (AABB or ABAB scheme)\n"
        "- Every [Chorus]: 4-6 catchy sticky hook lines (repeatable, memorable)\n"
        "- [Bridge]: 3-4 lines (emotional twist or shift in perspective)\n"
        "- TWO verses + chorus repeated + bridge\n"
        f"- Write ENTIRELY in the SAME language as this subject: '{subject}'\n"
        f"- Apply {style} style characteristics: flow, wordplay, delivery energy\n"
        f"- Make lyrics about: {subject}\n"
        "\nNOW WRITE:\n"
    )
    
    messages = [
        {"role": "system", "content": system_msg},
        {"role": "user", "content": user_msg}
    ]
    
    return _groq_complete(messages, max_tokens=1200)

# ============================================
# HEALTH CHECK
# ============================================

@app.get("/")
async def root():
    return {
        "name": "TrappistAI API",
        "version": "1.0.0",
        "status": "running",
        "timestamp": datetime.now().isoformat()
    }

@app.get("/health")
async def health():
    return {"status": "healthy"}


# ============================================
# X (Twitter) OpenGraph image proxy
# ============================================

from fastapi.responses import HTMLResponse

@app.get("/x/{image_path:path}")
async def x_og_image(image_path: str):
    """Serve an HTML page with OpenGraph metadata so X shows the image inline.

    Usage: https://trappist.land/x/<cloudfront-or-r2-image-url>
    X will scrape this page and display the image as a card.
    """
    # Reconstruct the full image URL from the path
    if image_path.startswith("http"):
        image_url = image_path
    else:
        image_url = f"https://{image_path}"

    # Trappist.land page title for the card
    title = "Piranewz - Crypto News by TrappistAI"

    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta property="og:title" content="{title}">
    <meta property="og:description" content="AI-generated crypto news illustration by Piranewz">
    <meta property="og:image" content="{image_url}">
    <meta property="og:image:width" content="768">
    <meta property="og:image:height" content="768">
    <meta property="og:type" content="article">
    <meta property="og:site_name" content="Piranewz">
    <meta name="twitter:card" content="summary_large_image">
    <meta name="twitter:title" content="{title}">
    <meta name="twitter:image" content="{image_url}">
    <title>{title}</title>
</head>
<body style="margin:0;padding:0;background:#0a0a0a;display:flex;align-items:center;justify-content:center;min-height:100vh">
    <img src="{image_url}" alt="Piranewz AI illustration" style="max-width:100%;max-height:100vh;object-fit:contain">
</body>
</html>"""
    return HTMLResponse(content=html)

# ============================================
# USER BALANCE
# ============================================

@app.get("/api/user/{wallet_address}/balance")
@limiter.limit("100/minute")
async def get_balance(request: Request, wallet_address: str):
    """Get user's USD credits balance (with token fallback for legacy users)"""
    try:
        # Normalize to lowercase
        wallet_normalized = wallet_address.lower().strip()
        print(f"💰 Balance request for: {wallet_normalized[:20]}...")
        credits_data = await get_user_credits_usd(wallet_normalized)
        print(f"💰 Balance returned: ${credits_data['total_usd']:.3f} USD ({credits_data['credits_usd']:.3f} USD + {credits_data['tokens']} tokens fallback)")
        return {
            "success": True,
            "credits_usd": credits_data["credits_usd"],
            "tokens": credits_data["tokens"],
            "total_usd": credits_data["total_usd"],
            "currency": "USD"
        }
    except Exception as e:
        print(f"❌ Error in get_balance: {e}")
        import traceback
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"Database error: {str(e)}")

@app.get("/api/user/{wallet_address}/payments")
@limiter.limit("50/minute")
async def get_payments(request: Request, wallet_address: str):
    """Get user's payment history"""
    try:
        payments = await get_payment_history(wallet_address)
        return {"success": True, "payments": payments}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

# ============================================
# JOB STATUS
# ============================================

@app.get("/api/jobs/{job_id}")
@limiter.limit("60/minute")
async def get_job_status(request: Request, job_id: str):
    """Get job status for async generation (music, 3D, etc.)
    
    Status values:
    - pending: Job created, not started yet
    - processing: Generation in progress
    - completed: Generation successful, result available
    - failed: Generation failed, error available
    """
    job = get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    return job

# ============================================
# PROFILE & TELEGRAM LINKING
# ============================================

class LinkTelegramRequest(BaseModel):
    walletAddress: str
    telegramUsername: str

class UnlinkTelegramRequest(BaseModel):
    walletAddress: str

class VerifyCodeRequest(BaseModel):
    walletAddress: str
    code: str

@app.get("/api/profile/{wallet_address}")
@limiter.limit("50/minute")
async def get_profile(request: Request, wallet_address: str):
    """Get user profile info including Telegram link status and pending verification code"""
    wallet_normalized = wallet_address.lower().strip()
    
    with get_db_session() as conn:
        result = conn.execute(
            text("""
                SELECT telegram_username, telegram_user_id, telegram_verified, created_at
                FROM users 
                WHERE wallet_address = :wallet
                LIMIT 1
            """),
            {"wallet": wallet_normalized}
        )
        row = result.fetchone()
        
        if not row:
            # Create user if doesn't exist
            conn.execute(
                text("INSERT INTO users (wallet_address, tokens) VALUES (:wallet, 0)"),
                {"wallet": wallet_normalized}
            )
            conn.commit()
            return {
                "wallet_address": wallet_address,
                "telegram_username": None,
                "telegram_verified": False,
                "created_at": datetime.now().isoformat(),
                "pending_code": None
            }
        
        # Check for pending verification code
        pending_code = None
        if row[0] and not row[2]:  # Has username but not verified
            code_result = conn.execute(
                text("""
                    SELECT verification_code, expires_at
                    FROM telegram_verification
                    WHERE wallet_address = :wallet AND verified = FALSE
                    ORDER BY created_at DESC
                    LIMIT 1
                """),
                {"wallet": wallet_normalized}
            )
            code_row = code_result.fetchone()
            if code_row and datetime.now() < code_row[1]:  # Code exists and not expired
                pending_code = code_row[0]
        
        return {
            "wallet_address": wallet_address,
            "telegram_username": row[0],
            "telegram_user_id": row[1],
            "telegram_verified": bool(row[2]),
            "created_at": row[3].isoformat() if row[3] else None,
            "pending_code": pending_code
        }

@app.post("/api/profile/link-telegram")
@limiter.limit("10/minute")
async def link_telegram(request: Request, data: LinkTelegramRequest):
    """Generate verification code and display to user (site-generated)"""
    wallet_normalized = data.walletAddress.lower().strip()
    username = data.telegramUsername.strip().replace('@', '').lower()
    
    if not username:
        raise HTTPException(status_code=400, detail="Telegram username required")
    
    # Generate 6-digit code
    code = ''.join([str(random.randint(0, 9)) for _ in range(6)])
    expires_at = datetime.now() + timedelta(minutes=10)
    
    with get_db_session() as conn:
        # Ensure user exists
        result = conn.execute(
            text("SELECT id FROM users WHERE wallet_address = :wallet"),
            {"wallet": wallet_normalized}
        )
        if not result.fetchone():
            conn.execute(
                text("INSERT INTO users (wallet_address, tokens) VALUES (:wallet, 0)"),
                {"wallet": wallet_normalized}
            )
        
        # Store username as pending
        conn.execute(
            text("""
                UPDATE users 
                SET telegram_username = :username, telegram_verified = FALSE
                WHERE wallet_address = :wallet
            """),
            {"wallet": wallet_normalized, "username": username}
        )
        
        # Delete old codes
        conn.execute(
            text("DELETE FROM telegram_verification WHERE wallet_address = :wallet AND verified = FALSE"),
            {"wallet": wallet_normalized}
        )
        
        # Store verification code
        conn.execute(
            text("""
                INSERT INTO telegram_verification 
                (wallet_address, telegram_username, verification_code, expires_at, verified)
                VALUES (:wallet, :username, :code, :expires, FALSE)
            """),
            {"wallet": wallet_normalized, "username": username, "code": code, "expires": expires_at}
        )
        
        conn.commit()
    
    print(f"📝 Generated a verification code for @{username} (wallet {wallet_normalized[:10]}...)")
    
    return {
        "success": True,
        "code": code,
        "telegram_username": username,
        "message": f"Go to @TrappistAI_bot and type: /verify {code}",
        "instructions": f"Open Telegram, go to @TrappistAI_bot, and send: /verify {code}"
    }

@app.post("/api/profile/verify-code")
@limiter.limit("20/minute")
async def verify_code(request: Request, data: VerifyCodeRequest):
    """Check if bot has verified the code (user already typed /verify CODE on Telegram)"""
    wallet_normalized = data.walletAddress.lower().strip()
    code = data.code.strip()
    
    if len(code) != 6 or not code.isdigit():
        raise HTTPException(status_code=400, detail="Invalid code format (must be 6 digits)")
    
    with get_db_session() as conn:
        # Check if code was verified by bot
        result = conn.execute(
            text("""
                SELECT telegram_username, wallet_address, verified
                FROM telegram_verification
                WHERE verification_code = :code
                ORDER BY created_at DESC
                LIMIT 1
            """),
            {"code": code}
        )
        row = result.fetchone()
        
        if not row:
            raise HTTPException(
                status_code=400, 
                detail="Code not found. Make sure you got the code from trappistai.netlify.app/profile"
            )
        
        username, stored_wallet, verified = row
        
        # Verify wallet matches
        if stored_wallet.lower() != wallet_normalized:
            raise HTTPException(
                status_code=400, 
                detail=f"This code belongs to a different wallet"
            )
        
        # Check if bot has verified
        if not verified:
            raise HTTPException(
                status_code=400, 
                detail="Code not verified yet. Go to @TrappistAI_bot on Telegram and type: /verify " + code
            )
        
        # Bot has already verified - return success
        print(f"✅ Frontend confirmed: @{username} linked to wallet {wallet_normalized[:10]}...")
        
        return {
            "success": True,
            "message": "Telegram account verified successfully",
            "telegram_username": username
        }

@app.post("/api/profile/unlink-telegram")
@limiter.limit("10/minute")
async def unlink_telegram(request: Request, data: UnlinkTelegramRequest):
    """Disconnect Telegram account from wallet"""
    wallet_normalized = data.walletAddress.lower().strip()
    
    with get_db_session() as conn:
        # Clear Telegram data
        conn.execute(
            text("""
                UPDATE users 
                SET telegram_username = NULL, 
                    telegram_user_id = NULL, 
                    telegram_verified = FALSE
                WHERE wallet_address = :wallet
            """),
            {"wallet": wallet_normalized}
        )
        
        # Delete pending verification codes
        conn.execute(
            text("DELETE FROM telegram_verification WHERE wallet_address = :wallet"),
            {"wallet": wallet_normalized}
        )
        
        conn.commit()
    
    print(f"🔓 Telegram account unlinked from wallet {wallet_normalized[:10]}...")
    
    return {
        "success": True,
        "message": "Telegram account disconnected successfully"
    }

# ============================================
# TELEGRAM BOT WEBHOOK (Internal)
# ============================================

@app.post("/webhook/verification")
async def webhook_verification(request: Request):
    """
    Internal webhook: Receives verification codes from link_telegram endpoint
    and sends them to users via Telegram Bot API
    """
    try:
        data = await request.json()
        
        # Security check: the secret is mandatory (an unset one must not match an empty request) and compared in constant time
        secret = str(data.get("secret", ""))
        expected_secret = os.getenv("WEBHOOK_SECRET", "")
        if not expected_secret or not hmac.compare_digest(secret.encode(), expected_secret.encode()):
            print("❌ Invalid webhook secret")
            return JSONResponse({"error": "Invalid secret"}, status_code=403)
        
        username = data.get("username", "").replace("@", "")
        code = data.get("code", "")
        wallet = data.get("wallet", "")
        
        if not username or not code:
            return JSONResponse({"error": "Missing username or code"}, status_code=400)
        
        print(f"📬 Webhook received for @{username}")
        
        # Lookup telegram_user_id from PostgreSQL
        with get_db_session() as conn:
            result = conn.execute(
                text("SELECT user_id FROM telegram_usernames WHERE username = :username"),
                {"username": username.lower()}
            ).fetchone()
        
        if not result:
            print(f"⚠️ User @{username} not found in telegram_usernames table")
            return JSONResponse({
                "error": "User not found",
                "message": f"@{username} needs to run /start in @TrappistAI_bot first",
                "hint": "Ask user to open Telegram and send /start to @TrappistAI_bot"
            }, status_code=404)
        
        telegram_user_id = result[0]
        
        # Send message via Telegram Bot API
        BOT_TOKEN = os.getenv("BOT_TOKEN", "")
        if not BOT_TOKEN:
            print(f"❌ BOT_TOKEN not configured")
            return JSONResponse({"error": "Bot not configured"}, status_code=500)
        
        url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
        message = f"""Hi @{username}!

🔐 **TrappistAI Verification Code**

Your verification code is: `{code}`

Enter this code on [trappistai.netlify.app/profile](https://trappistai.netlify.app/profile) to link your account.

⏰ Code expires in 10 minutes.

🎨 Once linked, all your generations will sync between the website and Telegram bot!
        """.strip()
        
        payload = {
            "chat_id": telegram_user_id,
            "text": message,
            "parse_mode": "Markdown",
            "disable_web_page_preview": True
        }
        
        import httpx
        async with httpx.AsyncClient(timeout=5.0) as client:
            response = await client.post(url, json=payload)
            response.raise_for_status()
        
        print(f"✅ Sent verification code to @{username} (user_id: {telegram_user_id})")
        
        return {
            "success": True,
            "message": f"Verification code sent to @{username}",
            "telegram_user_id": telegram_user_id
        }
        
    except Exception as e:
        # an httpx error carries the Telegram URL, which contains the bot token: never log or return it
        error = str(e).replace(os.getenv("BOT_TOKEN", "") or "\0", "<bot-token>")
        print(f"❌ Webhook error: {type(e).__name__}: {error}")
        return JSONResponse({"error": "Could not send the verification code"}, status_code=500)

# ============================================
# PAYMENT VERIFICATION
# ============================================

class SendDeployRequest(BaseModel):
    deployJson: dict

class VerifyPaymentRequest(BaseModel):
    wallet: str
    deployHash: str
    amount: float
    tokens: int

@app.post("/api/casper/send-deploy")
@limiter.limit("10/minute")
async def send_deploy(request: Request, data: SendDeployRequest):
    """Send signed deploy to Casper RPC (Step 1 of payment flow - like ScreenerLand)"""
    try:
        import httpx
        
        if not data.deployJson:
            raise HTTPException(status_code=400, detail="Missing deployJson")
        
        # Extract the actual deploy (frontend sends { deploy: {...} })
        actual_deploy = data.deployJson.get("deploy", data.deployJson)
        
        print("📤 Submitting signed deploy to blockchain...")
        print(f"Deploy hash: {actual_deploy.get('hash', 'N/A')}")
        print(f"Deploy chain_name: {actual_deploy.get('header', {}).get('chain_name', 'N/A')}")
        print(f"Deploy approvals count: {len(actual_deploy.get('approvals', []))}")
        
        # RPC node (mainnet) - ONLY working endpoint
        rpc_nodes = [
            "https://node.mainnet.casper.network/rpc"
        ]
        
        result = None
        last_error = None
        
        for rpc_url in rpc_nodes:
            try:
                print(f"🔄 Trying MAINNET RPC node: {rpc_url}")
                
                async with httpx.AsyncClient(timeout=30.0, verify=False) as client:
                    response = await client.post(
                        rpc_url,
                        json={
                            "jsonrpc": "2.0",
                            "id": 1,
                            "method": "account_put_deploy",
                            "params": {
                                "deploy": actual_deploy
                            }
                        }
                    )
                    
                    # Check response validity
                    if response.status_code != 200:
                        raise Exception(f"RPC returned status {response.status_code}")
                    
                    if not response.content:
                        raise Exception("RPC returned empty response")
                    
                    try:
                        rpc_data = response.json()
                    except Exception as json_err:
                        raise Exception(f"Invalid JSON: {str(json_err)}")
                    
                    print(f"📥 RPC Response from {rpc_url}: {rpc_data}")
                    
                    if "error" in rpc_data:
                        raise Exception(rpc_data["error"].get("message", str(rpc_data["error"])))
                    
                    result = rpc_data["result"]
                    print(f"✅ Deploy sent via {rpc_url}: {result.get('deploy_hash')}")
                    break  # Success!
                    
            except Exception as node_error:
                print(f"⚠️ Failed {rpc_url}: {str(node_error)}")
                last_error = node_error
        
        if not result:
            raise Exception(f"All MAINNET RPC nodes failed: {str(last_error)}")
        
        return {
            "success": True,
            "deployHash": result["deploy_hash"]
        }
        
    except Exception as e:
        print(f"❌ Error sending deploy: {str(e)}")
        raise HTTPException(status_code=500, detail=str(e))

async def _verified_credit(deploy_hash: str, wallet: Optional[str]) -> dict:
    """Credit a mainnet CSPR payment after checking it on the chain (see payment_verification.py).

    The amount credited is the on-chain amount at the live rate: nothing the caller sends can change it."""
    try:
        rate = get_cspr_usd_rate()
    except Exception:
        rate = 0.0
    try:
        done = await payment_verification.credit_deploy(deploy_hash, wallet, rate, process_payment_usd)
    except payment_verification.PaymentPending:
        return {"pending": True, "deployHash": deploy_hash,
                "message": "Not confirmed on the blockchain yet, try again in a minute"}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"success": True, "tokens": 0, "creditsUsd": done["amountUsd"], **done,
            "message": "Payment credited" if done["credited"] else "Payment already credited"}


@app.post("/api/payment/verify")
@limiter.limit("10/minute")
async def verify_payment(request: Request, data: VerifyPaymentRequest):
    """Verify a payment on the blockchain and credit its USD value (amount and tokens in the body are ignored)"""
    return await _verified_credit(data.deployHash, data.wallet)


async def _unused_legacy_verify_payment(request: Request, data: VerifyPaymentRequest):
    """Verify payment on blockchain and credit tokens (Step 2 - like ScreenerLand)"""
    try:
        import httpx
        
        if not data.wallet or not data.deployHash:
            raise HTTPException(status_code=400, detail="Missing wallet or deployHash")
        
        # Normalize wallet address to lowercase
        normalized_wallet = data.wallet.lower().strip()
        print(f"🔐 Verifying payment: wallet={normalized_wallet[:20]}..., deploy={data.deployHash[:20]}...")
        
        # Clean hashes
        clean_deploy = data.deployHash.lower().replace("hash-", "").replace("deploy-", "")
        
        # RPC node - ONLY working endpoint
        rpc_nodes = [
            "https://node.mainnet.casper.network/rpc"
        ]
        
        # Wait for deploy to be executed (max 30 attempts * 3s = 90s - same as ScreenerLand)
        deploy_info = None
        max_attempts = 30
        delay_ms = 3000
        
        for attempt in range(1, max_attempts + 1):
            print(f"🔍 Attempt {attempt}/{max_attempts} to fetch deploy info...")
            
            for rpc_url in rpc_nodes:
                try:
                    print(f"📡 Trying RPC node: {rpc_url}")
                    
                    async with httpx.AsyncClient(timeout=30.0, verify=False) as client:
                        response = await client.post(
                            rpc_url,
                            json={
                                "jsonrpc": "2.0",
                                "id": 1,
                                "method": "info_get_deploy",
                                "params": {
                                    "deploy_hash": clean_deploy
                                }
                            }
                        )
                        
                        # Check response validity
                        if response.status_code != 200:
                            print(f"⚠️ RPC returned status {response.status_code}")
                            continue
                        
                        if not response.content:
                            print(f"⚠️ RPC returned empty response")
                            continue
                        
                        try:
                            rpc_data = response.json()
                        except Exception as json_err:
                            print(f"⚠️ Invalid JSON from {rpc_url}: {str(json_err)}")
                            continue
                        
                        if "error" in rpc_data:
                            print(f"⏳ RPC returned error: {rpc_data['error'].get('message', 'Unknown')}")
                            continue
                        
                        # Check BOTH formats like ScreenerLand (execution_results AND execution_info)
                        result = rpc_data.get("result")
                        if result and (result.get("execution_results") or result.get("execution_info")):
                            deploy_info = result
                            print(f"✅ Deploy found with execution result from {rpc_url}")
                            break
                        elif result:
                            print("⏳ Deploy found but not executed yet, waiting...")
                        else:
                            print("⏳ No result yet, waiting...")
                    
                except Exception as fetch_error:
                    print(f"⚠️ Fetch error on {rpc_url}: {str(fetch_error)}")
            
            # Check both formats like ScreenerLand
            if deploy_info and (deploy_info.get("execution_results") or deploy_info.get("execution_info")):
                break
            
            if attempt < max_attempts:
                await asyncio.sleep(delay_ms / 1000)
        
        # Check both old and new API formats (like ScreenerLand)
        has_execution = deploy_info and (deploy_info.get("execution_results") or deploy_info.get("execution_info"))
        
        if not has_execution:
            print("❌ Deploy not executed after 90 seconds")
            return {
                "error": "Payment not confirmed yet. Mainnet confirmation is taking longer than expected - wait 1 minute and refresh the page to check again.",
                "pending": True,
                "deployHash": clean_deploy,
                "message": "Your payment was sent successfully but blockchain confirmation is taking longer than expected. Please wait and refresh the page."
            }
        
        # At this point deploy_info is guaranteed to not be None
        assert deploy_info is not None, "deploy_info should not be None after has_execution check"
        
        # Extract execution result from either format (like ScreenerLand)
        error_message = None
        
        if deploy_info.get("execution_info"):
            # New format (execution_info can be dict or None)
            exec_info = deploy_info.get("execution_info")
            if exec_info and isinstance(exec_info, dict):
                execution_result = exec_info.get("execution_result", {})
                if execution_result and isinstance(execution_result, dict):
                    version2 = execution_result.get("Version2", {})
                    if version2 and isinstance(version2, dict):
                        error_message = version2.get("error_message")
        elif deploy_info.get("execution_results"):
            # Old format
            execution_results = deploy_info.get("execution_results", [])
            if execution_results and len(execution_results) > 0:
                first_result = execution_results[0]
                if first_result and isinstance(first_result, dict):
                    result = first_result.get("result", {})
                    if result and isinstance(result, dict) and "Failure" in result:
                        failure = result.get("Failure", {})
                        if failure and isinstance(failure, dict):
                            error_message = failure.get("error_message", "Unknown error")
        
        # Check if deploy failed
        if error_message:
            print(f"❌ Deploy FAILED on blockchain: {error_message}")
            raise HTTPException(
                status_code=400,
                detail=f"Payment failed on blockchain: {error_message}"
            )
        
        print("✅ Deploy succeeded on blockchain!")
        
        # Credit tokens
        from db import process_payment_manual
        
        package_name = "Custom"
        if data.amount == 10 and data.tokens == 100:
            package_name = "Starter"
        
        await process_payment_manual(
            normalized_wallet, 
            clean_deploy, 
            data.amount, 
            data.tokens, 
            package_name
        )
        
        print(f"💰 Credited {data.tokens} tokens to {normalized_wallet}")
        
        return {
            "success": True,
            "deployHash": clean_deploy,
            "tokens": data.tokens,
            "message": f"Payment successful! {data.tokens} tokens credited."
        }
        
    except HTTPException:
        raise
    except Exception as e:
        print(f"❌ Payment processing error: {str(e)}")
        raise HTTPException(status_code=500, detail=str(e))

# ============================================================
# x402 Payment (TESTNET, native CSPR) — ADDITIVE.
# Does NOT touch the mainnet manual flow above.
# x402 = HTTP envelope (402 challenge + cryptographic on-chain proof)
# around a native CSPR transfer to the SAME treasury wallet, on TESTNET.
# ============================================================
import base64 as _x402_b64
import json as _x402_json

X402_NETWORK = "casper:casper-test"
X402_TESTNET_RPC = os.getenv("X402_TESTNET_RPC", "https://node.testnet.casper.network/rpc")
X402_TREASURY = os.getenv(
    "X402_TREASURY_WALLET",
    "0202e5a88e2baf0306484eced583f8642902752668b4b91070dc2abd01d6304d2cd8",
)
X402_PRICE_CSPR = int(os.getenv("X402_PRICE_CSPR", "1000"))   # same as mainnet Starter pack
X402_TOKENS = int(os.getenv("X402_TOKENS", "100"))
X402_AMOUNT_MOTES = str(X402_PRICE_CSPR * 1_000_000_000)
X402_SITE = os.getenv("X402_SITE", "trappist.land")
X402_MEMO = f"Achat de {X402_TOKENS} credits sur {X402_SITE}"
# On-chain numeric marker for the native transfer-id: starts with 402 so the
# payment is recognizable as an x402 purchase on the explorer.
X402_TRANSFER_ID_PREFIX = os.getenv("X402_TRANSFER_ID_PREFIX", "402")


def _x402_requirements():
    """Build the x402 PaymentRequirements object (testnet, native CSPR)."""
    return {
        "x402Version": 1,
        "accepts": [
            {
                "scheme": "exact",
                "network": X402_NETWORK,
                "payTo": X402_TREASURY,
                "asset": "CSPR",
                "amount": X402_AMOUNT_MOTES,
                "resource": X402_SITE,
                "description": X402_MEMO,
                "extra": {
                    "symbol": "CSPR",
                    "decimals": 9,
                    "tokens": X402_TOKENS,
                    "site": X402_SITE,
                    "memo": X402_MEMO,
                    "transferIdPrefix": X402_TRANSFER_ID_PREFIX,
                },
            }
        ],
        "resource": {
            "url": "/api/buy-credits-x402",
            "description": X402_MEMO,
            "site": X402_SITE,
        },
    }


def _x402_challenge_response():
    reqs = _x402_requirements()
    header_b64 = _x402_b64.b64encode(_x402_json.dumps(reqs).encode()).decode()
    return JSONResponse(
        status_code=402,
        content=reqs,
        headers={
            "PAYMENT-REQUIRED": header_b64,
            "Access-Control-Expose-Headers": "PAYMENT-REQUIRED, PAYMENT-RESPONSE",
        },
    )


# ============================================================
# x402 Payment (MAINNET, USD-backed credits)
# Dollar-backed system: prices in USD, dynamically converted to CSPR
# ============================================================

X402_MAINNET_NETWORK = "casper:casper-mainnet"
X402_MAINNET_RPC = os.getenv("X402_MAINNET_RPC", "https://node.mainnet.casper.network/rpc")
X402_MAINNET_TREASURY = os.getenv(
    "X402_MAINNET_TREASURY_WALLET",
    "0202e5a88e2baf0306484eced583f8642902752668b4b91070dc2abd01d6304d2cd8",
)
X402_MAINNET_SITE = os.getenv("X402_MAINNET_SITE", "trappist.land")
X402_MAINNET_TRANSFER_ID_PREFIX = os.getenv("X402_MAINNET_TRANSFER_ID_PREFIX", "402")


def _x402_mainnet_requirements(pack_name: str, amount_usd: float, amount_cspr: float):
    """Build x402 PaymentRequirements for mainnet USD credits."""
    amount_motes = str(int(amount_cspr * 1_000_000_000))
    memo = f"Achat de ${amount_usd:.2f} en crédits via {X402_MAINNET_SITE}"
    
    return {
        "x402Version": 1,
        "accepts": [
            {
                "scheme": "exact",
                "network": X402_MAINNET_NETWORK,
                "payTo": X402_MAINNET_TREASURY,
                "asset": "CSPR",
                "amount": amount_motes,
                "resource": X402_MAINNET_SITE,
                "description": memo,
                "extra": {
                    "symbol": "CSPR",
                    "decimals": 9,
                    "amountUsd": amount_usd,
                    "pack": pack_name,
                    "site": X402_MAINNET_SITE,
                    "memo": memo,
                    "transferIdPrefix": X402_MAINNET_TRANSFER_ID_PREFIX,
                },
            }
        ],
        "resource": {
            "url": "/api/v1/agent/buy-credits",
            "description": memo,
            "site": X402_MAINNET_SITE,
        },
    }


def _x402_mainnet_challenge_response(pack_name: str, amount_usd: float, amount_cspr: float):
    """Return HTTP 402 with PAYMENT-REQUIRED header (mainnet USD credits)."""
    reqs = _x402_mainnet_requirements(pack_name, amount_usd, amount_cspr)
    header_b64 = _x402_b64.b64encode(_x402_json.dumps(reqs).encode()).decode()
    return JSONResponse(
        status_code=402,
        content=reqs,
        headers={
            "PAYMENT-REQUIRED": header_b64,
            "Access-Control-Expose-Headers": "PAYMENT-REQUIRED, PAYMENT-RESPONSE",
        },
    )


@app.get("/api/v1/agent/buy-credits")
@app.post("/api/v1/agent/buy-credits")
@limiter.limit("20/minute")
async def buy_credits_mainnet_x402(
    request: Request,
    pack: str = "starter",
    payment_signature: str = Header(None, alias="PAYMENT-SIGNATURE"),
):
    """
    x402 Mainnet USD Credits Purchase
    
    GET ?pack=starter|small|medium|large|xl
      → Return HTTP 402 + PAYMENT-REQUIRED (mainnet x402 challenge)
    
    POST with PAYMENT-SIGNATURE header
      → Verify on mainnet + settle + credit USD
    """
    try:
        import httpx
        
        # Validate pack
        if pack.lower() not in CREDIT_PACKS_USD:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid pack: {pack}. Valid: {', '.join(CREDIT_PACKS_USD.keys())}"
            )
        
        pack_name = pack.lower()
        amount_usd = CREDIT_PACKS_USD[pack_name]
        
        # Get live CSPR/USD rate
        try:
            rate_cspr_to_usd = get_cspr_usd_rate()
        except Exception as e:
            print(f"⚠️ Failed to fetch CSPR/USD rate: {e}")
            rate_cspr_to_usd = 0.0025  # Fallback
        
        if rate_cspr_to_usd <= 0:
            raise HTTPException(status_code=503, detail="Unable to fetch CSPR/USD rate")
        
        amount_cspr = amount_usd / rate_cspr_to_usd
        
        # ========================================
        # STEP 1: NO SIGNATURE → RETURN 402
        # ========================================
        if not payment_signature:
            print(f"🔵 x402-mainnet: No signature for {pack_name} pack (${amount_usd:.2f} = {amount_cspr:.2f} CSPR)")
            return _x402_mainnet_challenge_response(pack_name, amount_usd, amount_cspr)
        
        # ========================================
        # STEP 2: SIGNATURE PRESENT → VERIFY & SETTLE ON MAINNET
        # ========================================
        print(f"🔐 x402-mainnet: Payment signature received for {pack_name} pack")
        
        try:
            payload = _x402_json.loads(_x402_b64.b64decode(payment_signature).decode())
        except Exception:
            raise HTTPException(status_code=400, detail="Invalid PAYMENT-SIGNATURE header (expected base64 JSON)")
        
        deploy_json = payload.get("deployJson") or payload.get("deploy")
        wallet = (payload.get("wallet") or "").lower().strip()
        
        if not deploy_json or not wallet:
            raise HTTPException(status_code=400, detail="Missing deployJson or wallet in payment payload")
        
        # Safety: prevent treasury from paying itself
        if wallet == X402_MAINNET_TREASURY.lower():
            raise HTTPException(
                status_code=400,
                detail="Cannot pay from treasury wallet. Connect a different wallet.",
            )
        
        actual_deploy = deploy_json.get("deploy", deploy_json)
        
        # Verify mainnet chain (accept both "casper" and "casper-mainnet")
        chain = actual_deploy.get("header", {}).get("chain_name", "").lower()
        if chain not in ("casper-mainnet", "casper"):
            raise HTTPException(
                status_code=400,
                detail=f"x402 payment must be on mainnet, got chain_name={chain}",
            )
        
        print(f"🧾 x402-mainnet: submitting deploy for {wallet[:16]}...")
        
        # Submit signed deploy to MAINNET RPC
        try:
            async with httpx.AsyncClient(timeout=30.0, verify=False) as client:
                send = await client.post(
                    X402_MAINNET_RPC,
                    json={
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "account_put_deploy",
                        "params": {"deploy": actual_deploy},
                    },
                )
                send_data = send.json()
            
            if "error" in send_data:
                raise HTTPException(
                    status_code=400,
                    detail=f"Mainnet RPC error: {send_data['error'].get('message', send_data['error'])}",
                )
            
            deploy_hash = send_data["result"]["deploy_hash"]
            print(f"✅ x402-mainnet: deploy submitted: {deploy_hash[:20]}...")
        
        except HTTPException:
            raise
        except Exception as e:
            raise HTTPException(status_code=502, detail=f"Failed to submit deploy to mainnet: {str(e)}")
        
        # ========================================
        # STEP 3: POLL FOR EXECUTION & VERIFY ON-CHAIN
        # ========================================
        exec_result = None
        for attempt in range(1, 26):  # up to ~75s
            try:
                async with httpx.AsyncClient(timeout=30.0, verify=False) as client:
                    r = await client.post(
                        X402_MAINNET_RPC,
                        json={
                            "jsonrpc": "2.0",
                            "id": 1,
                            "method": "info_get_deploy",
                            "params": {"deploy_hash": deploy_hash},
                        },
                    )
                    rd = r.json()
                
                result = rd.get("result") or {}
                er = None
                if isinstance(result.get("execution_info"), dict):
                    er = result["execution_info"].get("execution_result")
                elif isinstance(result.get("execution_results"), list) and result["execution_results"]:
                    first = result["execution_results"][0]
                    if isinstance(first, dict):
                        er = first.get("result")
                
                if isinstance(er, dict):
                    exec_result = er
                    break
            
            except Exception as fetch_err:
                print(f"⏳ x402-mainnet verify attempt {attempt}: {fetch_err}")
            
            await asyncio.sleep(3)
        
        if not isinstance(exec_result, dict):
            # Return 202 Accepted - still pending
            return JSONResponse(
                status_code=202,
                content={
                    "pending": True,
                    "deployHash": deploy_hash,
                    "message": "Mainnet confirmation in progress. Your payment is on-chain.",
                    "pack": pack_name,
                    "amountUsd": amount_usd,
                },
            )
        
        # Parse execution result
        error_message = None
        transfers = None
        v2 = exec_result.get("Version2")
        
        if isinstance(v2, dict):
            error_message = v2.get("error_message")
            transfers = v2.get("transfers")
        elif "Failure" in exec_result:
            error_message = exec_result["Failure"].get("error_message", "Unknown error")
        elif "Success" in exec_result:
            transfers = exec_result["Success"].get("transfers")
        
        if error_message:
            raise HTTPException(
                status_code=400,
                detail=f"x402 settlement failed on mainnet: {error_message}"
            )
        
        # Fail-closed: successful transfer MUST have moved funds
        if transfers is not None and len(transfers) == 0:
            raise HTTPException(
                status_code=400,
                detail="x402 settlement produced no transfer on-chain. Payment not credited.",
            )
        
        print("✅ x402-mainnet: mainnet settlement confirmed")

        # The deploy must be a transfer to OUR treasury, from this wallet, for the pack price
        # (a successful transfer to anyone else proves nothing). 5% tolerance for the rate moving meanwhile.
        try:
            payment_verification.check_treasury_transfer(
                result.get("deploy"), {X402_MAINNET_TREASURY}, wallet, int(amount_cspr * 1e9 * 0.95)
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=f"Payment not credited: {exc}")
        
        # ========================================
        # STEP 4: CREDIT USD CREDITS
        # ========================================
        try:
            await process_payment_usd(
                wallet_address=wallet,
                tx_hash=deploy_hash,
                amount_cspr=amount_cspr,
                amount_usd=amount_usd,
                package_name=pack_name
            )
            print(f"💰 x402-mainnet: credited ${amount_usd:.2f} USD to {wallet[:16]}...")
        
        except Exception as credit_err:
            if "already processed" in str(credit_err).lower():
                print(f"ℹ️ x402-mainnet: deploy {deploy_hash[:12]}... already credited (idempotent)")
            else:
                raise HTTPException(status_code=500, detail=f"Crediting failed: {credit_err}")
        
        # ========================================
        # STEP 5: BUILD RECEIPT & RETURN SUCCESS
        # ========================================
        receipt = {
            "success": True,
            "x402Version": 1,
            "network": X402_MAINNET_NETWORK,
            "scheme": "exact",
            "payer": wallet,
            "payTo": X402_MAINNET_TREASURY,
            "asset": "CSPR",
            "amountCspr": amount_cspr,
            "amountUsd": amount_usd,
            "pack": pack_name,
            "site": X402_MAINNET_SITE,
            "transaction": deploy_hash,
            "settled": True,
            "explorer": f"https://cspr.live/deploy/{deploy_hash}",
        }
        receipt_b64 = _x402_b64.b64encode(_x402_json.dumps(receipt).encode()).decode()
        
        return JSONResponse(
            status_code=200,
            content={
                "success": True,
                "amountUsd": amount_usd,
                "amountCspr": amount_cspr,
                "pack": pack_name,
                "deployHash": deploy_hash,
                "message": f"Payment settled! ${amount_usd:.2f} in credits added.",
                "receipt": receipt,
            },
            headers={
                "PAYMENT-RESPONSE": receipt_b64,
                "Access-Control-Expose-Headers": "PAYMENT-REQUIRED, PAYMENT-RESPONSE",
            },
        )
    
    except HTTPException:
        raise
    except Exception as e:
        print(f"❌ x402-mainnet error: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/buy-credits-x402")
@limiter.limit("30/minute")
async def buy_credits_x402_challenge(request: Request):
    """x402 step 1: return HTTP 402 + PaymentRequirements (testnet, native CSPR)."""
    return _x402_challenge_response()


async def _x402_finalize(deploy_hash: str, wallet: str):
    """
    Poll the testnet for a deploy's execution result, verify it fail-closed,
    credit tokens, and return the x402 receipt response.

    Shared by the settle (POST) and verify (GET) endpoints so that a payment
    whose confirmation was slow can be recovered later with just its hash.
    Crediting is idempotent (process_payment_manual dedupes on tx hash).
    """
    import httpx

    # Poll until the deploy has ACTUALLY executed. The key fix: we only stop
    # when execution_result is a real dict — `execution_info` can be present
    # while execution_result is still null (deploy not yet processed).
    exec_result = None
    for attempt in range(1, 26):  # up to ~75s
        try:
            async with httpx.AsyncClient(timeout=30.0, verify=False) as client:
                r = await client.post(
                    X402_TESTNET_RPC,
                    json={
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "info_get_deploy",
                        "params": {"deploy_hash": deploy_hash},
                    },
                )
                rd = r.json()
            result = rd.get("result") or {}
            er = None
            if isinstance(result.get("execution_info"), dict):
                er = result["execution_info"].get("execution_result")
            elif isinstance(result.get("execution_results"), list) and result["execution_results"]:
                first = result["execution_results"][0]
                if isinstance(first, dict):
                    er = first.get("result")
            if isinstance(er, dict):  # deploy actually executed
                exec_result = er
                break
        except Exception as fetch_err:
            print(f"⏳ x402 verify attempt {attempt}: {fetch_err}")
        await asyncio.sleep(3)

    if not isinstance(exec_result, dict):
        # Submitted but not executed/readable yet. DO NOT fail hard — the funds
        # may still settle. The client keeps the hash and retries verification.
        return JSONResponse(
            status_code=202,
            content={
                "pending": True,
                "deployHash": deploy_hash,
                "message": "Testnet confirmation is taking longer than usual. "
                           "Your payment is on-chain — click 'Verify payment' in ~1 min.",
            },
        )

    # Parse the verdict (Casper 2.0 Version2 + 1.x fallback).
    error_message = None
    transfers = None
    v2 = exec_result.get("Version2")
    if isinstance(v2, dict):
        error_message = v2.get("error_message")
        transfers = v2.get("transfers")
    elif "Failure" in exec_result:
        error_message = exec_result["Failure"].get("error_message", "Unknown error")
    elif "Success" in exec_result:
        transfers = exec_result["Success"].get("transfers")

    if error_message:
        raise HTTPException(status_code=400, detail=f"x402 settlement failed on testnet: {error_message}")

    # Fail-closed: a successful native transfer MUST have moved funds.
    if transfers is not None and len(transfers) == 0:
        raise HTTPException(
            status_code=400,
            detail="x402 settlement produced no transfer on-chain. Payment not credited.",
        )

    print("✅ x402: testnet settlement confirmed")

    # The deploy must be a transfer to OUR treasury, from this wallet, for the full price.
    try:
        payment_verification.check_treasury_transfer(
            result.get("deploy"), {X402_TREASURY}, wallet, int(X402_AMOUNT_MOTES)
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"Payment not credited: {exc}")

    # Credit tokens (reuse the proven manual path → also notifies Telegram).
    # Idempotent: a re-verify of an already-credited deploy must not double-credit.
    from db import process_payment_manual

    try:
        await process_payment_manual(wallet, deploy_hash, X402_PRICE_CSPR, X402_TOKENS, "x402-testnet")
        print(f"💰 x402: credited {X402_TOKENS} tokens to {wallet[:16]}...")
    except Exception as credit_err:
        if "already processed" in str(credit_err).lower():
            print(f"ℹ️ x402: deploy {deploy_hash[:12]}... already credited (idempotent)")
        else:
            raise HTTPException(status_code=500, detail=f"Crediting failed: {credit_err}")

    # Build the x402 receipt (proof of settlement).
    receipt = {
        "success": True,
        "x402Version": 1,
        "network": X402_NETWORK,
        "scheme": "exact",
        "payer": wallet,
        "payTo": X402_TREASURY,
        "asset": "CSPR",
        "amount": X402_AMOUNT_MOTES,
        "tokens": X402_TOKENS,
        "site": X402_SITE,
        "memo": X402_MEMO,
        "resource": X402_SITE,
        "transaction": deploy_hash,
        "settled": True,
        "explorer": f"https://testnet.cspr.live/deploy/{deploy_hash}",
    }
    receipt_b64 = _x402_b64.b64encode(_x402_json.dumps(receipt).encode()).decode()

    return JSONResponse(
        status_code=200,
        content={
            "success": True,
            "tokens": X402_TOKENS,
            "deployHash": deploy_hash,
            "message": f"x402 payment settled on testnet! {X402_TOKENS} credits added.",
            "receipt": receipt,
        },
        headers={
            "PAYMENT-RESPONSE": receipt_b64,
            "Access-Control-Expose-Headers": "PAYMENT-REQUIRED, PAYMENT-RESPONSE",
        },
    )


@app.get("/api/buy-credits-x402/verify")
@limiter.limit("30/minute")
async def buy_credits_x402_verify(request: Request, deployHash: str = "", wallet: str = ""):
    """Re-verify a previously submitted x402 deploy and credit if confirmed.

    Lets the frontend recover a payment whose on-chain confirmation was slow,
    without re-sending funds. Idempotent.
    """
    deploy_hash = (deployHash or "").strip()
    wallet = (wallet or "").lower().strip()
    if not deploy_hash or not wallet:
        raise HTTPException(status_code=400, detail="Missing deployHash or wallet")
    return await _x402_finalize(deploy_hash, wallet)


@app.post("/api/buy-credits-x402")
@limiter.limit("10/minute")
async def buy_credits_x402_settle(
    request: Request,
    payment_signature: str = Header(None, alias="PAYMENT-SIGNATURE"),
):
    """x402 step 2: settle a signed native-CSPR transfer on TESTNET and credit tokens.

    The client sends a base64(JSON) PAYMENT-SIGNATURE header containing:
        { "deployJson": <signed deploy>, "wallet": <payer public key hex> }
    Backend submits the deploy to the testnet RPC, verifies execution on-chain
    (this is the cryptographic x402 proof), credits tokens, and returns an
    x402 receipt in the PAYMENT-RESPONSE header.
    """
    import httpx

    if not payment_signature:
        # No payment attached yet → re-issue the challenge.
        return _x402_challenge_response()

    try:
        payload = _x402_json.loads(_x402_b64.b64decode(payment_signature).decode())
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid PAYMENT-SIGNATURE header (expected base64 JSON)")

    deploy_json = payload.get("deployJson") or payload.get("deploy")
    wallet = (payload.get("wallet") or "").lower().strip()
    if not deploy_json or not wallet:
        raise HTTPException(status_code=400, detail="Missing deployJson or wallet in payment payload")

    # Guard: you cannot pay the treasury from the treasury wallet itself
    # (a self-transfer fails on-chain with "Invalid purse").
    if wallet == X402_TREASURY.lower():
        raise HTTPException(
            status_code=400,
            detail="You cannot pay from the treasury wallet itself. Connect a different testnet account to pay.",
        )

    actual_deploy = deploy_json.get("deploy", deploy_json)

    # Safety guard: x402 here is TESTNET-ONLY. Refuse anything else.
    chain = actual_deploy.get("header", {}).get("chain_name")
    if chain != "casper-test":
        raise HTTPException(
            status_code=400,
            detail=f"x402 payment must be on testnet (casper-test), got chain_name={chain}",
        )

    print(f"🧾 x402: submitting testnet deploy for {wallet[:16]}...")

    # 1) Submit signed deploy to TESTNET RPC
    try:
        async with httpx.AsyncClient(timeout=30.0, verify=False) as client:
            send = await client.post(
                X402_TESTNET_RPC,
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "account_put_deploy",
                    "params": {"deploy": actual_deploy},
                },
            )
            send_data = send.json()
        if "error" in send_data:
            raise HTTPException(
                status_code=400,
                detail=f"Testnet RPC error: {send_data['error'].get('message', send_data['error'])}",
            )
        deploy_hash = send_data["result"]["deploy_hash"]
        print(f"✅ x402: testnet deploy submitted: {deploy_hash}")
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Failed to submit deploy to testnet: {str(e)}")

    # 2) Verify on testnet + credit (shared, recoverable, idempotent)
    return await _x402_finalize(deploy_hash, wallet)


@app.post("/api/payments/verify")
@limiter.limit("10/minute")
async def verify_payment_legacy(request: Request, data: VerifyPaymentRequestLegacy):
    """Manual payment verification (fallback if WebSocket missed it): credited at its on-chain value"""
    return await _verified_credit(data.txHash, None)


async def _unused_legacy_verify_payment_legacy(request: Request, data: VerifyPaymentRequestLegacy):
    """Manual payment verification (fallback if WebSocket missed it)"""
    try:
        import httpx
        
        # Fetch deploy from RPC
        rpc_url = "https://node.mainnet.casper.network/rpc"
        async with httpx.AsyncClient(timeout=30.0) as client:
            response = await client.post(
                rpc_url,
                json={
                    "jsonrpc": "2.0",
                    "method": "info_get_deploy",
                    "params": {"deploy_hash": data.txHash},
                    "id": 1
                }
            )
            rpc_data = response.json()
        
        if "error" in rpc_data:
            raise HTTPException(status_code=404, detail="Transaction not found")
        
        deploy = rpc_data["result"]["deploy"]
        sender = deploy["header"]["account"]
        
        # Extract amount
        transfer_args = deploy["session"]["Transfer"]["args"]
        amount_arg = next((a for a in transfer_args if a[0] == "amount"), None)
        if not amount_arg:
            raise HTTPException(status_code=400, detail="Invalid transfer")
        
        amount_motes = int(amount_arg[1]["parsed"])
        amount_cspr = amount_motes / 1e9
        
        # Match package
        PACKAGES = {
            10: {"tokens": 100, "name": "Starter"},
        }
        
        pkg = PACKAGES.get(round(amount_cspr))
        if not pkg:
            raise HTTPException(status_code=400, detail=f"Invalid amount: {amount_cspr} CSPR")
        
        # Save payment and credit tokens (via db.py)
        from db import process_payment_manual
        await process_payment_manual(sender, data.txHash, amount_cspr, pkg["tokens"], pkg["name"])
        
        return {
            "success": True,
            "tokens": pkg["tokens"],
            "package": pkg["name"],
            "sender": sender
        }
        
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/payment/recover")
@limiter.limit("5/minute")
async def recover_payment(request: Request, deployHash: str, wallet: str, amount: float = 0, tokens: int = 0):
    """Recover a payment that timed out: verified on the blockchain, credited at its on-chain value.
    ``amount`` and ``tokens`` are accepted for compatibility and ignored."""
    return await _verified_credit(deployHash, wallet)


async def _unused_legacy_recover_payment(request: Request, deployHash: str, wallet: str, amount: float, tokens: int):
    """Recover lost payment by verifying on blockchain (for payments that timed out)"""
    try:
        import httpx
        from db import process_payment_manual
        
        print(f"🔍 Recovering payment: deploy={deployHash[:20]}..., wallet={wallet[:20]}...")
        
        # Clean hash
        clean_deploy = deployHash.lower().replace("hash-", "").replace("deploy-", "")
        
        # RPC node - ONLY working endpoint
        rpc_nodes = [
            "https://node.mainnet.casper.network/rpc"
        ]
        
        # Fetch deploy info from blockchain
        deploy_info = None
        for rpc_url in rpc_nodes:
            try:
                print(f"📡 Checking blockchain via {rpc_url}")
                
                async with httpx.AsyncClient(timeout=30.0, verify=False) as client:
                    response = await client.post(
                        rpc_url,
                        json={
                            "jsonrpc": "2.0",
                            "method": "info_get_deploy",
                            "params": {"deploy_hash": clean_deploy},
                            "id": 1
                        }
                    )
                    
                    if response.status_code == 200 and response.content:
                        try:
                            result = response.json()
                            if result.get("result") and result["result"].get("deploy"):
                                deploy_info = result["result"]["deploy"]
                                print("✅ Deploy found on blockchain!")
                                break
                        except Exception as json_err:
                            print(f"⚠️ Invalid JSON from {rpc_url}: {str(json_err)}")
                            continue
                            
            except Exception as e:
                print(f"⚠️ RPC node {rpc_url} failed: {e}")
                continue
        
        if not deploy_info:
            raise HTTPException(status_code=404, detail="Deploy not found on blockchain. Wait a few minutes and try again.")
        
        # Check execution results
        execution_results = deploy_info.get("execution_results", [])
        if not execution_results:
            return {
                "error": "Deploy not yet executed on blockchain. Wait 1-2 minutes and try again.",
                "pending": True
            }
        
        # Check if successful
        result = execution_results[0].get("result", {})
        if "Failure" in result:
            error_msg = result["Failure"].get("error_message", "Unknown error")
            raise HTTPException(status_code=400, detail=f"Payment failed on blockchain: {error_msg}")
        
        print("✅ Deploy SUCCESS on blockchain!")
        
        # Determine package name
        package_name = "Custom"
        if amount == 10 and tokens == 100:
            package_name = "Starter"
        
        # Credit tokens (will check for duplicates)
        try:
            await process_payment_manual(wallet, clean_deploy, amount, tokens, package_name)
            print(f"💰 Credited {tokens} tokens to {wallet}")
            
            return {
                "success": True,
                "deployHash": clean_deploy,
                "tokens": tokens,
                "message": f"Payment recovered! {tokens} tokens credited."
            }
            
        except Exception as e:
            if "already processed" in str(e).lower():
                return {
                    "success": False,
                    "message": "Payment already credited",
                    "deployHash": clean_deploy
                }
            raise
        
    except HTTPException:
        raise
    except Exception as e:
        print(f"❌ Recovery error: {str(e)}")
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/payment/recover-batch")
@limiter.limit("3/minute")
async def recover_batch_payments(request: Request, wallet: str, deployHashes: list[str]):
    """Recover several payments at once. Each one is verified on the blockchain and credited at its on-chain value."""
    if len(deployHashes) > 20:
        raise HTTPException(status_code=400, detail="20 deploys maximum per request")
    results = {"credited": [], "already_credited": [], "failed": [], "pending": []}
    for deploy_hash in deployHashes:
        try:
            done = await _verified_credit(deploy_hash, wallet)
        except HTTPException as exc:
            results["failed"].append({"deployHash": deploy_hash, "reason": exc.detail})
            continue
        if done.get("pending"):
            results["pending"].append({"deployHash": deploy_hash, "reason": "Not yet executed"})
        elif done["credited"]:
            results["credited"].append({"deployHash": done["deployHash"], "creditsUsd": done["amountUsd"]})
        else:
            results["already_credited"].append({"deployHash": done["deployHash"]})
    return {
        "success": True,
        "summary": {
            "total_checked": len(deployHashes),
            "credited": len(results["credited"]),
            "already_credited": len(results["already_credited"]),
            "failed": len(results["failed"]),
            "pending": len(results["pending"]),
            "total_usd_credited": round(sum(r["creditsUsd"] for r in results["credited"]), 2),
        },
        "details": results,
    }


async def _unused_legacy_recover_batch_payments(
    request: Request, 
    wallet: str, 
    deployHashes: list[str],
    tokensPerDeploy: int = 100,
    csrpPerDeploy: float = 10.0
):
    """Recover multiple payments at once - for when multiple payments timed out"""
    try:
        import httpx
        from db import process_payment_manual
        
        print(f"🔍 Batch recovery for wallet: {wallet[:20]}...")
        print(f"📦 {len(deployHashes)} deploys to check")
        
        # RPC node - ONLY working endpoint
        rpc_nodes = [
            "https://node.mainnet.casper.network/rpc"
        ]
        
        results = {
            "credited": [],
            "already_credited": [],
            "failed": [],
            "pending": []
        }
        
        for deployHash in deployHashes:
            try:
                clean_deploy = deployHash.lower().replace("hash-", "").replace("deploy-", "")
                print(f"\n🔍 Checking deploy: {clean_deploy[:20]}...")
                
                # Fetch from blockchain
                deploy_info = None
                for rpc_url in rpc_nodes:
                    try:
                        async with httpx.AsyncClient(timeout=30.0, verify=False) as client:
                            response = await client.post(
                                rpc_url,
                                json={
                                    "jsonrpc": "2.0",
                                    "method": "info_get_deploy",
                                    "params": {"deploy_hash": clean_deploy},
                                    "id": 1
                                }
                            )
                            
                            if response.status_code == 200 and response.content:
                                try:
                                    result = response.json()
                                    if result.get("result") and result["result"].get("deploy"):
                                        deploy_info = result["result"]["deploy"]
                                        break
                                except:
                                    continue
                    except:
                        continue
                
                if not deploy_info:
                    results["failed"].append({
                        "deployHash": clean_deploy,
                        "reason": "Not found on blockchain"
                    })
                    continue
                
                # Check execution
                execution_results = deploy_info.get("execution_results", [])
                if not execution_results:
                    results["pending"].append({
                        "deployHash": clean_deploy,
                        "reason": "Not yet executed"
                    })
                    continue
                
                # Check if success
                result_data = execution_results[0].get("result", {})
                if "Failure" in result_data:
                    results["failed"].append({
                        "deployHash": clean_deploy,
                        "reason": result_data["Failure"].get("error_message", "Failed on blockchain")
                    })
                    continue
                
                # Try to credit
                try:
                    await process_payment_manual(
                        wallet, 
                        clean_deploy, 
                        csrpPerDeploy, 
                        tokensPerDeploy, 
                        "Starter"
                    )
                    results["credited"].append({
                        "deployHash": clean_deploy,
                        "tokens": tokensPerDeploy
                    })
                    print(f"✅ Credited {tokensPerDeploy} tokens for {clean_deploy[:20]}")
                    
                except Exception as credit_err:
                    if "already processed" in str(credit_err).lower():
                        results["already_credited"].append({
                            "deployHash": clean_deploy,
                            "tokens": tokensPerDeploy
                        })
                        print(f"⚠️ Already credited: {clean_deploy[:20]}")
                    else:
                        results["failed"].append({
                            "deployHash": clean_deploy,
                            "reason": str(credit_err)
                        })
                        
            except Exception as e:
                results["failed"].append({
                    "deployHash": deployHash,
                    "reason": str(e)
                })
        
        total_credited = sum(r["tokens"] for r in results["credited"])
        
        return {
            "success": True,
            "summary": {
                "total_checked": len(deployHashes),
                "credited": len(results["credited"]),
                "already_credited": len(results["already_credited"]),
                "failed": len(results["failed"]),
                "pending": len(results["pending"]),
                "total_tokens_credited": total_credited
            },
            "details": results
        }
        
    except Exception as e:
        print(f"❌ Batch recovery error: {str(e)}")
        raise HTTPException(status_code=500, detail=str(e))

# ============================================
# X402 PAYMENT (REAL PROTOCOL)
# ============================================

from x402_utils import (
    create_payment_required_header,
    parse_payment_signature,
    verify_payment_payload,
    verify_eip712_signature,
    create_payment_response_header
)

# In-memory nonce tracking to prevent replay attacks
# TODO(production): Move to Redis with TTL for distributed deployments
used_nonces = set()

class X402BuyRequest(BaseModel):
    """Optional body for x402 buy-credits (can be empty GET too)"""
    amount: int = 10  # CSPR amount (default 10)
    tokens: int = 100  # Tokens to receive (default 100)

@app.post("/api/buy-credits-x402")
@app.get("/api/buy-credits-x402")
@limiter.limit("20/minute")
async def buy_credits_x402_real(request: Request):
    """
    REAL x402 Protocol Implementation
    
    Flow:
    1. If no PAYMENT-SIGNATURE header → Return HTTP 402 with PAYMENT-REQUIRED
    2. If PAYMENT-SIGNATURE present → Verify signature + settle on-chain + credit tokens
    """
    try:
        # Check for PAYMENT-SIGNATURE header
        payment_signature = request.headers.get("payment-signature") or request.headers.get("PAYMENT-SIGNATURE")
        
        # ========================================
        # STEP 1: NO SIGNATURE → RETURN 402
        # ========================================
        if not payment_signature:
            print("🔵 x402: No signature, returning 402 Payment Required")
            
            # Create PAYMENT-REQUIRED header (base64 JSON)
            payment_required = create_payment_required_header(
                resource_url="/api/buy-credits-x402",
                description="Purchase 100 generation tokens",
                amount_cspr=10
            )
            
            # Return HTTP 402 with header
            return JSONResponse(
                status_code=402,
                content={"error": "payment_required", "message": "Payment signature required"},
                headers={"PAYMENT-REQUIRED": payment_required}
            )
        
        # ========================================
        # STEP 2: SIGNATURE PRESENT → VERIFY & SETTLE
        # ========================================
        print("🔐 x402: Payment signature received, verifying...")
        
        # Parse PaymentPayload from header
        try:
            payload = parse_payment_signature(payment_signature)
        except Exception as e:
            raise HTTPException(status_code=400, detail=f"Invalid PAYMENT-SIGNATURE: {str(e)}")
        
        # Verify payload structure
        is_valid, error_msg = verify_payment_payload(payload)
        if not is_valid:
            print(f"❌ x402: Invalid payload - {error_msg}")
            raise HTTPException(status_code=400, detail=f"Invalid payment payload: {error_msg}")
        
        print("✅ x402: Payload structure valid")
        
        # Extract data
        accepted = payload["accepted"]
        payment = payload["payload"]
        auth = payment["authorization"]
        
        # Check nonce (prevent replay attacks)
        nonce = auth["nonce"]
        if nonce in used_nonces:
            raise HTTPException(status_code=400, detail="Nonce already used (replay attack prevented)")
        
        # Verify EIP-712 signature
        is_valid_sig, sig_error = verify_eip712_signature(payment, accepted)
        if not is_valid_sig:
            print(f"❌ x402: Invalid signature - {sig_error}")
            raise HTTPException(status_code=400, detail=f"Invalid signature: {sig_error}")
        
        print("✅ x402: Signature valid")
        
        # Extract wallet and amount
        from_wallet = auth["from"].lower()
        amount_motes = int(auth["value"])
        amount_cspr = amount_motes / 1_000_000_000
        
        print(f"💰 x402: Payment from {from_wallet[:20]}... for {amount_cspr} CSPR")
        
        # ========================================
        # STEP 3: SETTLE ON-CHAIN
        # ========================================
        print("📡 x402: Settling on-chain via transfer_with_authorization...")
        
        # Import settlement module (requires python_condor SDK)
        try:
            from x402_settlement import settle_transfer_with_authorization
            
            # Get facilitator public key from env (must be set!)
            facilitator_pk = os.getenv("FACILITATOR_PUBLIC_KEY", "")
            if not facilitator_pk:
                print("⚠️ FACILITATOR_PUBLIC_KEY not set, falling back to simulation")
                raise ImportError("Facilitator key not configured")
            
            # Call CEP-18 on-chain
            settlement_result = await settle_transfer_with_authorization(
                authorization=auth,
                public_key=payment["publicKey"],
                signature=payment["signature"],
                facilitator_public_key=facilitator_pk
            )
            
            if not settlement_result["success"]:
                raise Exception(settlement_result["message"])
            
            deploy_hash = settlement_result["deploy_hash"]
            print(f"✅ x402: REAL settlement succeeded (deploy: {deploy_hash[:20]}...)")
            
        except (ImportError, Exception) as settlement_error:
            # Never credit anything without a real on-chain settlement
            print(f"⚠️ Settlement error: {settlement_error}")
            raise HTTPException(status_code=503, detail="Settlement unavailable: nothing was credited")

        # ========================================
        # STEP 4: CREDIT TOKENS
        # ========================================
        from db import process_payment_manual
        
        # Determine tokens (10 CSPR = 100 tokens)
        tokens = 100 if amount_cspr == 10 else int(amount_cspr * 10)
        
        await process_payment_manual(
            from_wallet,
            deploy_hash,
            amount_cspr,
            tokens,
            "x402-Starter"
        )
        
        # Mark nonce as used
        used_nonces.add(nonce)
        
        print(f"✅ x402: Credited {tokens} tokens to {from_wallet[:20]}...")
        
        # ========================================
        # STEP 5: RETURN SUCCESS WITH PAYMENT-RESPONSE
        # ========================================
        # Note: status="simulated" in development; will be "settled" after on-chain verification
        payment_response = create_payment_response_header(
            deploy_hash=deploy_hash,
            status="simulated",
            message=f"Payment processed! {tokens} tokens credited."
        )
        
        return JSONResponse(
            status_code=200,
            content={
                "success": True,
                "tokens": tokens,
                "deployHash": deploy_hash,
                "message": f"{tokens} tokens credited successfully"
            },
            headers={"PAYMENT-RESPONSE": payment_response}
        )
        
    except HTTPException:
        raise
    except Exception as e:
        print(f"❌ x402 error: {str(e)}")
        import traceback
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=str(e))

# ============================================
# GENERATION ENDPOINTS
# ============================================

# ---------------------------------------------------------------------------
# AGENT x402 GENERATION ENDPOINTS
# ---------------------------------------------------------------------------
from agent_payments import (
    create_agent_challenge,
    create_payment_response,
    settle_agent_payment,
    get_price_cspr,
    get_resource_price,
    get_video_price_usd,
    get_3d_price_usd,
    mark_agent_payment_failed,
    claim_agent_payment,
    _record_agent_payment,
)
from payment_gate import create_payment_challenge

@app.post("/api/v1/agent/generate/image")
@limiter.limit("10/minute")
async def agent_generate_image(
    request: Request,
    data: AgentGenerateImageRequest,
    payment_signature: str = Header(None, alias="PAYMENT-SIGNATURE"),
    payment_challenge: str = Header(None, alias="X-PAYMENT-CHALLENGE"),
):
    """
    Agent-only x402 endpoint for image generation.

    No proof  -> HTTP 402 + PAYMENT-REQUIRED header (price in CSPR, computed from USD).
    With proof -> verify native CSPR transfer on mainnet, then generate image.
    """
    resource = "image"
    resource_url = "/api/v1/agent/generate/image"
    description = "Generate 1 image with FLUX Schnell-1"

    # ------------------------------------------------------------------
    # STEP 1: NO PAYMENT PROOF -> CHALLENGE
    # ------------------------------------------------------------------
    if not payment_signature and not payment_challenge:
        try:
            challenge = create_agent_challenge(resource, resource_url, description)
            payment_gate_challenge = create_payment_challenge(
                resource_url,
                get_price_cspr(resource),
                currency="CSPR",
                ttl_seconds=300,
            )
        except Exception as e:
            raise HTTPException(status_code=503, detail=f"Pricing unavailable: {e}")

        return JSONResponse(
            status_code=402,
            content={
                "error": "payment_required",
                "message": "A native CSPR payment is required to generate this image.",
                "resource": resource_url,
                "costUsd": get_resource_price(resource),
                "costCspr": get_price_cspr(resource),
            },
            headers={
                "PAYMENT-REQUIRED": challenge,
                "X-PAYMENT-CHALLENGE": payment_gate_challenge,
                "Access-Control-Expose-Headers": "PAYMENT-REQUIRED, PAYMENT-RESPONSE, X-PAYMENT-CHALLENGE",
            },
        )

    # ------------------------------------------------------------------
    # STEP 2: PARSE PROOF
    # ------------------------------------------------------------------
    if payment_signature:
        try:
            import base64 as _b64
            proof_payload = json.loads(_b64.b64decode(payment_signature).decode())
        except Exception as e:
            raise HTTPException(status_code=400, detail=f"Invalid PAYMENT-SIGNATURE header: {e}")

        deploy_json = proof_payload.get("deployJson") or proof_payload.get("deploy")
        wallet = (proof_payload.get("wallet") or data.wallet).lower().strip()

        if not deploy_json or not wallet:
            raise HTTPException(status_code=400, detail="Missing deployJson or wallet in payment proof")

        # ------------------------------------------------------------------
        # STEP 2.5: CHECK WAVESPEED AVAILABILITY
        # ------------------------------------------------------------------
        if not wavespeed.check_wavespeed_status():
            raise HTTPException(status_code=503, detail="backend no debit - generation service unavailable")

        # ------------------------------------------------------------------
        # STEP 3: SETTLE PAYMENT
        # ------------------------------------------------------------------
        try:
            settlement = await settle_agent_payment(deploy_json, wallet, resource)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        except Exception as e:
            print(f"❌ Agent payment settlement error: {e}")
            raise HTTPException(status_code=500, detail=f"Settlement error: {e}")
        await _claim_settlement(settlement, wallet, resource)

        # ------------------------------------------------------------------
        # STEP 4: GENERATE IMAGE
        # ------------------------------------------------------------------
        try:
            url = await asyncio.get_event_loop().run_in_executor(
                None, wavespeed.generate_image, data.prompt
            )
        except Exception as gen_error:
            print(f"❌ Agent image generation failed: {gen_error}")
            # Payment taken but nothing delivered → mark refundable so the
            # agent can retry with the SAME deploy hash without paying twice.
            mark_agent_payment_failed(settlement["deploy_hash"], f"image gen: {gen_error}")
            raise HTTPException(status_code=500, detail=f"Generation failed: {gen_error}")

        # ------------------------------------------------------------------
        # STEP 5: RECORD + RETURN RECEIPT
        # ------------------------------------------------------------------
        try:
            from agent_payments import _record_agent_payment
            _record_agent_payment(
                settlement["deploy_hash"],
                wallet,
                settlement["amount_cspr"],
                settlement["amount_motes"],
                resource,
                settlement["cost_usd"],
                url,
            )
        except Exception as rec_err:
            # Do not fail the request; generation succeeded and payment is verified.
            print(f"⚠️ Could not record agent payment: {rec_err}")

        response_header = create_payment_response(
            settlement["deploy_hash"], url, settlement["amount_cspr"], settlement["cost_usd"]
        )

        return JSONResponse(
            status_code=200,
            content={
                "success": True,
                "url": url,
                "costUsd": settlement["cost_usd"],
                "costCspr": settlement["amount_cspr"],
                "transaction": settlement["deploy_hash"],
                "message": "Image generated successfully",
            },
            headers={
                "PAYMENT-RESPONSE": response_header,
                "Access-Control-Expose-Headers": "PAYMENT-REQUIRED, PAYMENT-RESPONSE",
            },
        )

    # The unsigned X-PAYMENT-CHALLENGE / X-PAYMENT-PROOF pair proves nothing (anyone can forge both),
    # so only an on-chain payment (PAYMENT-SIGNATURE) is accepted.
    raise HTTPException(status_code=402, detail="An on-chain CSPR payment (PAYMENT-SIGNATURE header) is required")


# ---------------------------------------------------------------------------
# AGENT x402 — IMAGE UPLOAD (free, returns a URL for edit_image)
# ---------------------------------------------------------------------------

@app.post("/api/v1/agent/upload-image")
@limiter.limit("10/minute")
async def agent_upload_image(
    request: Request,
    data: AgentUploadImageRequest,
):
    """Upload an image (base64) to WaveSpeed storage and return its URL.
    Free endpoint: the agent uses this to get an https URL for edit_image."""
    if not data.image_base64 or len(data.image_base64) < 100:
        raise HTTPException(status_code=400, detail="image_base64 is required (at least 100 chars)")
    try:
        import base64 as _b64
        image_bytes = _b64.b64decode(data.image_base64)
        if len(image_bytes) > 10_000_000:
            raise HTTPException(status_code=400, detail="Image too big (10 MB maximum)")
        url = await asyncio.get_event_loop().run_in_executor(
            None, background_removal.upload_image, image_bytes, "photo.jpg"
        )
        return {"success": True, "url": url}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Upload failed: {e}")


@app.post("/api/v1/agent/upload-asset")
@limiter.limit("10/minute")
async def agent_upload_asset(
    request: Request,
    data: AgentUploadAssetRequest,
):
    """Upload any asset (image, music, video, 3D) as base64 to R2/CloudFront.
    Returns a permanent URL. Free endpoint for the Trappy agent."""
    if not data.image_base64 or len(data.image_base64) < 100:
        raise HTTPException(status_code=400, detail="image_base64 is required (at least 100 chars)")
    try:
        import base64 as _b64
        asset_bytes = _b64.b64decode(data.image_base64)
        if len(asset_bytes) > 50_000_000:
            raise HTTPException(status_code=400, detail="Asset too big (50 MB maximum)")
        # R2 first, catbox as a fallback; never a temporary WaveSpeed URL passed off as permanent
        try:
            url = await asyncio.get_event_loop().run_in_executor(
                None, permanent_storage.store_permanent, asset_bytes, data.ext
            )
        except permanent_storage.StorageError as e:
            raise HTTPException(status_code=502, detail=str(e))
        return {"success": True, "url": url}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Upload failed: {e}")


# ---------------------------------------------------------------------------
# TRAPPY CREDITS AGENT: private gallery + saved sessions shown on the website
# ---------------------------------------------------------------------------

MAX_TRAPPY_SESSIONS_PER_WALLET = 200


def ensure_trappy_sessions_table() -> None:
    """Session summaries pushed by the Telegram worker (no conversation text, only names, links and counts)."""
    with get_db_session() as session:
        session.execute(text("""
            CREATE TABLE IF NOT EXISTS trappy_sessions (
                wallet_address TEXT NOT NULL,
                name TEXT NOT NULL,
                title TEXT,
                message_count INTEGER DEFAULT 0,
                site_url TEXT,
                assets TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (wallet_address, name)
            )
        """))
        session.commit()


def _require_known_wallet(session, wallet: str) -> str:
    wallet = (wallet or "").strip()
    if len(wallet) < 10:
        raise HTTPException(status_code=400, detail="Invalid wallet address")
    known = session.execute(
        text("SELECT 1 FROM users WHERE wallet_address = :w LIMIT 1"), {"w": wallet.lower()}
    ).fetchone()
    if not known:
        raise HTTPException(status_code=404, detail="Unknown wallet")
    return wallet


@app.post("/api/v1/agent/save-generation")
@limiter.limit("60/minute")
async def agent_save_generation(request: Request, data: AgentSaveGenerationRequest):
    """Add a Trappy generation (already on permanent storage) to the user's private gallery."""
    if data.asset_type not in ("image", "music", "3d", "video"):
        raise HTTPException(status_code=400, detail="Invalid asset type")
    if not permanent_storage.is_permanent_url(data.asset_url):
        raise HTTPException(status_code=400, detail="Only permanent Trappist storage URLs can be saved")
    try:
        with get_db_session() as session:
            wallet = _require_known_wallet(session, data.wallet)
            existing = session.execute(
                text("SELECT token_id FROM rwa_tokens WHERE LOWER(wallet_address) = :w AND asset_url = :u LIMIT 1"),
                {"w": wallet.lower(), "u": data.asset_url},
            ).fetchone()
            if existing:
                return {"success": True, "tokenId": existing[0], "duplicate": True}
            row = session.execute(text("""
                INSERT INTO rwa_tokens (
                    wallet_address, asset_type, ipfs_hash, asset_url,
                    prompt, model, telegram_user_id, metadata, total_shares, is_public
                )
                VALUES (
                    :wallet, :type, '', :url, :prompt, 'trappy', :telegram_id,
                    CAST(:metadata AS jsonb), 100, FALSE
                )
                RETURNING token_id
            """), {
                "wallet": wallet, "type": data.asset_type, "url": data.asset_url,
                "prompt": (data.prompt or "")[:1000], "telegram_id": data.telegram_user_id,
                "metadata": json.dumps({"source": "trappy"}),
            }).fetchone()
            session.execute(text("""
                INSERT INTO rwa_ownership (token_id, wallet_address, shares_owned)
                VALUES (:token_id, :wallet, 100)
                ON CONFLICT (token_id, wallet_address) DO NOTHING
            """), {"token_id": row[0], "wallet": wallet})
            session.commit()
        return {"success": True, "tokenId": row[0]}
    except HTTPException:
        raise
    except Exception as e:
        print(f"❌ save-generation error: {e}")
        raise HTTPException(status_code=500, detail="Could not save the generation")


@app.post("/api/v1/agent/save-session")
@limiter.limit("60/minute")
async def agent_save_session(request: Request, data: AgentSaveSessionRequest):
    """Upsert the summary of a saved Trappy session so it shows on the website profile."""
    name = (data.name or "").strip()[:80]
    if not name:
        raise HTTPException(status_code=400, detail="Session name is required")
    assets = {
        str(k)[:40]: v for k, v in list((data.assets or {}).items())[:50]
        if isinstance(v, str) and permanent_storage.is_permanent_url(v)
    }
    site_url = data.site_url if (data.site_url or "").startswith("https://") else ""
    try:
        with get_db_session() as session:
            wallet = _require_known_wallet(session, data.wallet)
            params = {
                "w": wallet.lower(), "n": name, "t": (data.title or "")[:200],
                "c": max(0, int(data.message_count)), "s": site_url[:500], "a": json.dumps(assets),
            }
            updated = session.execute(text("""
                UPDATE trappy_sessions
                SET title = :t, message_count = :c, site_url = :s, assets = :a, updated_at = CURRENT_TIMESTAMP
                WHERE wallet_address = :w AND name = :n
            """), params).rowcount
            if not updated:
                total = session.execute(
                    text("SELECT COUNT(*) FROM trappy_sessions WHERE wallet_address = :w"), {"w": wallet.lower()}
                ).scalar()
                if total >= MAX_TRAPPY_SESSIONS_PER_WALLET:
                    raise HTTPException(status_code=409, detail="Too many saved sessions")
                session.execute(text("""
                    INSERT INTO trappy_sessions (wallet_address, name, title, message_count, site_url, assets)
                    VALUES (:w, :n, :t, :c, :s, :a)
                """), params)
            session.commit()
        return {"success": True}
    except HTTPException:
        raise
    except Exception as e:
        print(f"❌ save-session error: {e}")
        raise HTTPException(status_code=500, detail="Could not save the session")


@app.post("/api/v1/agent/delete-session")
@limiter.limit("60/minute")
async def agent_delete_session(request: Request, data: AgentDeleteSessionRequest):
    try:
        with get_db_session() as session:
            session.execute(
                text("DELETE FROM trappy_sessions WHERE wallet_address = :w AND name = :n"),
                {"w": data.wallet.strip().lower(), "n": data.name.strip()[:80]},
            )
            session.commit()
        return {"success": True}
    except Exception as e:
        print(f"❌ delete-session error: {e}")
        raise HTTPException(status_code=500, detail="Could not delete the session")


@app.get("/api/trappy/sessions/{wallet_address}")
@limiter.limit("30/minute")
async def get_trappy_sessions(request: Request, wallet_address: str):
    """Saved Trappy sessions of a wallet, newest first (summaries only)."""
    try:
        with get_db_session() as session:
            rows = session.execute(text("""
                SELECT name, title, message_count, site_url, assets, created_at, updated_at
                FROM trappy_sessions
                WHERE wallet_address = :w
                ORDER BY updated_at DESC
            """), {"w": wallet_address.strip().lower()}).fetchall()
        sessions = []
        for name, title, count, site_url, assets, created_at, updated_at in rows:
            try:
                assets = json.loads(assets) if assets else {}
            except ValueError:
                assets = {}
            sessions.append({
                "name": name, "title": title or name, "messageCount": count or 0, "siteUrl": site_url or "",
                "assets": assets, "createdAt": created_at.isoformat() if created_at else None,
                "updatedAt": updated_at.isoformat() if updated_at else None,
            })
        return {"success": True, "count": len(sessions), "sessions": sessions}
    except Exception as e:
        print(f"❌ trappy sessions fetch error: {e}")
        raise HTTPException(status_code=500, detail="Could not load sessions")


# ---------------------------------------------------------------------------
# AGENT x402 — IMAGE EDIT (FLUX Kontext Dev, $0.02)
# ---------------------------------------------------------------------------

@app.post("/api/v1/agent/edit-image")
@limiter.limit("20/minute")
async def agent_edit_image(
    request: Request,
    data: AgentEditImageRequest,
    payment_signature: str = Header(None, alias="PAYMENT-SIGNATURE"),
    payment_challenge: str = Header(None, alias="X-PAYMENT-CHALLENGE"),
):
    """Agent-only x402 endpoint for image editing with FLUX Kontext Dev ($0.02, paid in CSPR).
    Takes an image URL + a prompt and returns the edited image URL."""
    resource = "edit_image"
    resource_url = "/api/v1/agent/edit-image"
    description = "Edit 1 image with FLUX Kontext Dev"

    # STEP 1: NO PAYMENT PROOF -> CHALLENGE
    if not payment_signature and not payment_challenge:
        try:
            challenge = create_agent_challenge(resource, resource_url, description)
            payment_gate_challenge = create_payment_challenge(
                resource_url,
                get_price_cspr(resource),
                currency="CSPR",
                ttl_seconds=300,
            )
        except Exception as e:
            raise HTTPException(status_code=503, detail=f"Pricing unavailable: {e}")

        return JSONResponse(
            status_code=402,
            content={
                "error": "payment_required",
                "message": "A native CSPR payment is required to edit this image.",
                "resource": resource_url,
                "costUsd": get_resource_price(resource),
                "costCspr": get_price_cspr(resource),
            },
            headers={
                "PAYMENT-REQUIRED": challenge,
                "X-PAYMENT-CHALLENGE": payment_gate_challenge,
                "Access-Control-Expose-Headers": "PAYMENT-REQUIRED, PAYMENT-RESPONSE, X-PAYMENT-CHALLENGE",
            },
        )

    # STEP 2: PARSE PROOF
    if payment_signature:
        try:
            import base64 as _b64
            proof_payload = json.loads(_b64.b64decode(payment_signature).decode())
        except Exception as e:
            raise HTTPException(status_code=400, detail=f"Invalid PAYMENT-SIGNATURE header: {e}")

        deploy_json = proof_payload.get("deployJson") or proof_payload.get("deploy")
        wallet = (proof_payload.get("wallet") or data.wallet).lower().strip()

        if not deploy_json or not wallet:
            raise HTTPException(status_code=400, detail="Missing deployJson or wallet in payment proof")
        if not data.image_url or not data.image_url.startswith("https://"):
            raise HTTPException(status_code=400, detail="image_url must be a valid https URL")
        if not data.prompt or len(data.prompt) < 3:
            raise HTTPException(status_code=400, detail="prompt must be at least 3 characters")

        if not wavespeed.check_wavespeed_status():
            raise HTTPException(status_code=503, detail="backend no debit - generation service unavailable")

        try:
            settlement = await settle_agent_payment(deploy_json, wallet, resource)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        except Exception as e:
            print(f"❌ Agent payment settlement error: {e}")
            raise HTTPException(status_code=500, detail=f"Settlement error: {e}")
        await _claim_settlement(settlement, wallet, resource)

        try:
            url = await asyncio.get_event_loop().run_in_executor(
                None, wavespeed.generate_image_kontext, data.image_url, data.prompt
            )
        except Exception as gen_error:
            print(f"❌ Agent image edit failed: {gen_error}")
            mark_agent_payment_failed(settlement["deploy_hash"], f"image edit: {gen_error}")
            raise HTTPException(status_code=500, detail=f"Edit failed: {gen_error}")

        try:
            from agent_payments import _record_agent_payment
            _record_agent_payment(
                settlement["deploy_hash"], wallet, settlement["amount_cspr"], settlement["amount_motes"],
                resource, settlement["cost_usd"], url,
            )
        except Exception as rec_err:
            print(f"⚠️ Could not record agent payment: {rec_err}")

        response_header = create_payment_response(
            settlement["deploy_hash"], url, settlement["amount_cspr"], settlement["cost_usd"]
        )
        return JSONResponse(
            status_code=200,
            content={
                "success": True,
                "url": url,
                "costUsd": settlement["cost_usd"],
                "costCspr": settlement["amount_cspr"],
                "transaction": settlement["deploy_hash"],
                "message": "Image edited successfully",
            },
            headers={
                "PAYMENT-RESPONSE": response_header,
                "Access-Control-Expose-Headers": "PAYMENT-REQUIRED, PAYMENT-RESPONSE",
            },
        )

    raise HTTPException(status_code=402, detail="An on-chain CSPR payment (PAYMENT-SIGNATURE header) is required")


# ---------------------------------------------------------------------------
# AGENT x402 — SHARED PAYWALL + LONG-RUNNING GENERATION (music / 3D / video)
# ---------------------------------------------------------------------------

async def _claim_settlement(settlement: dict, wallet: str, resource: str) -> None:
    """Reserve a verified payment for ONE request. Without this, the same proof sent several times at once could
    pay for several generations: the payment is only recorded once the work is done."""
    claimed = await asyncio.get_event_loop().run_in_executor(
        None, claim_agent_payment, settlement["deploy_hash"], wallet, settlement["amount_cspr"],
        settlement["amount_motes"], resource, settlement["cost_usd"],
    )
    if not claimed:
        raise HTTPException(status_code=400, detail="Deploy hash already used")


async def _agent_verify_payment(
    request: Request,
    resource: str,
    resource_url: str,
    description: str,
    payment_signature: Optional[str],
    payment_challenge: Optional[str],
    default_wallet: str = "",
    price_usd: Optional[float] = None,
):
    """Shared x402 paywall for agent endpoints.

    price_usd overrides the flat resource price for dynamic pricing
    (e.g. video billed per duration block). It must be provided identically
    on the challenge AND on the paid retry.

    Returns (mode, payload, wallet):
      - ("challenge", JSONResponse, None)  -> return the response immediately (402)
      - ("settled", settlement_dict, wallet) -> on-chain payment verified
    Raises HTTPException on invalid/missing proof.
    """
    if not payment_signature and not payment_challenge:
        try:
            challenge = create_agent_challenge(resource, resource_url, description, price_usd=price_usd)
            gate_challenge = create_payment_challenge(
                resource_url,
                get_price_cspr(resource, price_usd),
                currency="CSPR",
                ttl_seconds=300,
            )
        except Exception as e:
            raise HTTPException(status_code=503, detail=f"Pricing unavailable: {e}")

        return "challenge", JSONResponse(
            status_code=402,
            content={
                "error": "payment_required",
                "message": f"A native CSPR payment is required: {description}.",
                "resource": resource_url,
                "costUsd": price_usd if price_usd is not None else get_resource_price(resource),
                "costCspr": get_price_cspr(resource, price_usd),
            },
            headers={
                "PAYMENT-REQUIRED": challenge,
                "X-PAYMENT-CHALLENGE": gate_challenge,
                "Access-Control-Expose-Headers": "PAYMENT-REQUIRED, PAYMENT-RESPONSE, X-PAYMENT-CHALLENGE",
            },
        ), None

    if payment_signature:
        import base64 as _b64
        try:
            proof_payload = json.loads(_b64.b64decode(payment_signature).decode())
        except Exception as e:
            raise HTTPException(status_code=400, detail=f"Invalid PAYMENT-SIGNATURE header: {e}")

        deploy_json = proof_payload.get("deployJson") or proof_payload.get("deploy")
        wallet = (proof_payload.get("wallet") or default_wallet).lower().strip()
        if not deploy_json or not wallet:
            raise HTTPException(status_code=400, detail="Missing deployJson or wallet in payment proof")

        try:
            settlement = await settle_agent_payment(deploy_json, wallet, resource, price_usd=price_usd)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        except Exception as e:
            print(f"❌ Agent payment settlement error: {e}")
            raise HTTPException(status_code=500, detail=f"Settlement error: {e}")
        await _claim_settlement(settlement, wallet, resource)
        return "settled", settlement, wallet

    # The unsigned X-PAYMENT-CHALLENGE / X-PAYMENT-PROOF pair proves nothing (anyone can forge both),
    # so only an on-chain payment (PAYMENT-SIGNATURE) is accepted.
    raise HTTPException(status_code=402, detail="An on-chain CSPR payment (PAYMENT-SIGNATURE header) is required")


def _agent_paid_job_response(
    mode: str,
    settlement: Optional[dict],
    payment_challenge: Optional[str],
    resource: str,
    job_id: str,
    estimated_time: str,
    extra: Optional[dict] = None,
    price_usd: Optional[float] = None,
) -> JSONResponse:
    """Build the 200 response for a paid long-running agent job."""
    content = {
        "success": True,
        "job_id": job_id,
        "status": "pending",
        "pollUrl": f"/api/jobs/{job_id}",
        "estimatedTime": estimated_time,
        "message": f"{resource} generation started. Poll pollUrl until status=completed.",
    }
    if extra:
        content.update(extra)

    headers = {"Access-Control-Expose-Headers": "PAYMENT-REQUIRED, PAYMENT-RESPONSE"}

    if mode == "settled":
        content["costUsd"] = settlement["cost_usd"]
        content["costCspr"] = settlement["amount_cspr"]
        content["transaction"] = settlement["deploy_hash"]
        headers["PAYMENT-RESPONSE"] = create_payment_response(
            settlement["deploy_hash"], f"job:{job_id}",
            settlement["amount_cspr"], settlement["cost_usd"],
        )
        try:
            from agent_payments import _record_agent_payment
            _record_agent_payment(
                settlement["deploy_hash"],
                (settlement.get("wallet") or "").lower(),
                settlement["amount_cspr"],
                settlement["amount_motes"],
                resource,
                settlement["cost_usd"],
                f"job:{job_id}",
            )
        except Exception as rec_err:
            print(f"⚠️ Could not record agent payment: {rec_err}")
    else:  # gate mode
        content["costUsd"] = price_usd if price_usd is not None else get_resource_price(resource)
        content["costCspr"] = get_price_cspr(resource, price_usd)
        headers["PAYMENT-RESPONSE"] = create_payment_response(
            (payment_challenge or "")[:16], f"job:{job_id}",
            content["costCspr"], content["costUsd"],
        )

    return JSONResponse(status_code=200, content=content, headers=headers)


async def _agent_music_background(
    job_id: str,
    lyrics: str,
    tags: str,
    quality: str,
    settlement: Optional[dict] = None,
):
    """Background music generation for agent x402 (no token consumption).

    If generation fails and an on-chain settlement was taken, the payment is
    marked 'failed' so the agent can retry with the same deploy hash.
    """
    try:
        update_job(job_id, "processing")
        try:
            if quality == "minimax":
                url = await asyncio.get_event_loop().run_in_executor(
                    None, wavespeed.generate_music_minimax, lyrics, tags
                )
            else:
                try:
                    url = await asyncio.get_event_loop().run_in_executor(
                        None, wavespeed.generate_music, lyrics, tags
                    )
                except Exception as hm_error:
                    print(f"⚠️ Agent HeartMuLa failed, falling back to MiniMax: {hm_error}")
                    url = await asyncio.get_event_loop().run_in_executor(
                        None, wavespeed.generate_music_minimax, lyrics, tags
                    )
        except Exception as gen_error:
            print(f"❌ Agent music generation failed: {gen_error}")
            if settlement:
                mark_agent_payment_failed(
                    settlement["deploy_hash"], f"music gen: {gen_error}"
                )
            update_job(job_id, "failed", error=f"Generation failed: {str(gen_error)}")
            return
        update_job(job_id, "completed", result={"url": url})
        print(f"✅ Agent music generation completed: {job_id}")
    except Exception as e:
        print(f"❌ Agent music background error: {e}")
        if settlement:
            mark_agent_payment_failed(settlement["deploy_hash"], f"music bg: {e}")
        update_job(job_id, "failed", error=str(e))


async def _agent_3d_background(
    job_id: str,
    image_url: str,
    with_texture: bool,
    settlement: Optional[dict] = None,
):
    """Background 3D generation for agent x402 (no token consumption).

    If generation fails and an on-chain settlement was taken, the payment is
    marked 'failed' so the agent can retry with the same deploy hash.
    """
    try:
        update_job(job_id, "processing")
        try:
            if with_texture:
                url = await asyncio.get_event_loop().run_in_executor(
                    None, wavespeed.generate_3d_with_texture, image_url
                )
            else:
                url = await asyncio.get_event_loop().run_in_executor(
                    None, wavespeed.generate_3d_from_image, image_url
                )
        except Exception as gen_error:
            print(f"❌ Agent 3D generation failed: {gen_error}")
            if settlement:
                mark_agent_payment_failed(
                    settlement["deploy_hash"], f"3d gen: {gen_error}"
                )
            update_job(job_id, "failed", error=f"Generation failed: {str(gen_error)}")
            return
        update_job(job_id, "completed", result={"url": url, "withTexture": with_texture})
        print(f"✅ Agent 3D generation completed: {job_id}")
    except Exception as e:
        print(f"❌ Agent 3D background error: {e}")
        if settlement:
            mark_agent_payment_failed(settlement["deploy_hash"], f"3d bg: {e}")
        update_job(job_id, "failed", error=str(e))


async def _agent_video_background(
    job_id: str,
    prompt: str,
    image_url: Optional[str],
    duration: int,
    aspect_ratio: str,
    audio: bool,
    settlement: Optional[dict] = None,
):
    """Background video generation (Seedance 1.5) for agent x402.

    If generation fails and an on-chain settlement was taken, the payment is
    marked 'failed' so the agent can retry with the same deploy hash.
    """
    try:
        update_job(job_id, "processing")
        try:
            if image_url:
                url = await asyncio.get_event_loop().run_in_executor(
                    None,
                    lambda: wavespeed.generate_video_seedance_i2v(
                        image_url, prompt=prompt, duration=duration,
                        aspect_ratio=aspect_ratio, generate_audio=audio,
                    ),
                )
            else:
                url = await asyncio.get_event_loop().run_in_executor(
                    None,
                    lambda: wavespeed.generate_video_seedance_t2v(
                        prompt, duration=duration,
                        aspect_ratio=aspect_ratio, generate_audio=audio,
                    ),
                )
        except Exception as gen_error:
            print(f"❌ Agent video generation failed: {gen_error}")
            if settlement:
                mark_agent_payment_failed(
                    settlement["deploy_hash"], f"video gen: {gen_error}"
                )
            update_job(job_id, "failed", error=f"Generation failed: {str(gen_error)}")
            return
        update_job(job_id, "completed", result={
            "url": url,
            "duration": duration,
            "aspectRatio": aspect_ratio,
            "audio": audio,
        })
        print(f"✅ Agent video generation completed: {job_id}")
    except Exception as e:
        print(f"❌ Agent video background error: {e}")
        if settlement:
            mark_agent_payment_failed(settlement["deploy_hash"], f"video bg: {e}")
        update_job(job_id, "failed", error=str(e))


@app.post("/api/v1/agent/generate/music")
@limiter.limit("10/minute")
async def agent_generate_music(
    request: Request,
    data: AgentGenerateMusicRequest,
    payment_signature: str = Header(None, alias="PAYMENT-SIGNATURE"),
    payment_challenge: str = Header(None, alias="X-PAYMENT-CHALLENGE"),
):
    """
    Agent-only x402 endpoint for music generation (HeartMuLa / MiniMax).

    Long-running (2-10 min): after payment, returns a job_id immediately.
    Poll GET /api/jobs/{job_id} until status == "completed" (result.url = MP3).
    """
    if not wavespeed.check_wavespeed_status():
        raise HTTPException(status_code=503, detail="backend no debit - generation service unavailable")

    mode, payload, wallet = await _agent_verify_payment(
        request, "music", "/api/v1/agent/generate/music",
        "Generate a full song (HeartMuLa / MiniMax Music)",
        payment_signature, payment_challenge, data.wallet,
    )
    if mode == "challenge":
        return payload

    job_id = create_job("music")
    asyncio.create_task(_agent_music_background(
        job_id, data.lyrics, data.tags, data.quality,
        settlement=payload if mode == "settled" else None,
    ))
    return _agent_paid_job_response(
        mode, payload, payment_challenge, "music", job_id, "2-10 minutes"
    )


@app.post("/api/v1/agent/generate/3d")
@limiter.limit("10/minute")
async def agent_generate_3d(
    request: Request,
    data: AgentGenerate3DRequest,
    payment_signature: str = Header(None, alias="PAYMENT-SIGNATURE"),
    payment_challenge: str = Header(None, alias="X-PAYMENT-CHALLENGE"),
):
    """
    Agent-only x402 endpoint for 3D model generation (image -> GLB).

    Long-running (2-10 min): after payment, returns a job_id immediately.
    Poll GET /api/jobs/{job_id} until status == "completed" (result.url = GLB).
    """
    try:
        image_url = background_removal.check_image_url(data.imageUrl)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if not wavespeed.check_wavespeed_status():
        raise HTTPException(status_code=503, detail="backend no debit - generation service unavailable")

    # Dynamic price: $0.50 without texture / $0.75 with texture (parity website)
    td_price = get_3d_price_usd(data.withTexture)

    mode, payload, wallet = await _agent_verify_payment(
        request, "3d", "/api/v1/agent/generate/3d",
        f"Generate a 3D model (GLB) from an image ({'with' if data.withTexture else 'no'} texture)",
        payment_signature, payment_challenge, data.wallet,
        price_usd=td_price,
    )
    if mode == "challenge":
        return payload

    job_id = create_job("3d")
    asyncio.create_task(_agent_3d_background(
        job_id, image_url, data.withTexture,
        settlement=payload if mode == "settled" else None,
    ))
    return _agent_paid_job_response(
        mode, payload, payment_challenge, "3d", job_id, "2-10 minutes",
        price_usd=td_price,
        extra={"withTexture": data.withTexture},
    )


@app.post("/api/v1/agent/generate/video")
@limiter.limit("10/minute")
async def agent_generate_video(
    request: Request,
    data: AgentGenerateVideoRequest,
    payment_signature: str = Header(None, alias="PAYMENT-SIGNATURE"),
    payment_challenge: str = Header(None, alias="X-PAYMENT-CHALLENGE"),
):
    """
    Agent-only x402 endpoint for video generation (ByteDance Seedance 1.5 Pro).

    Text-to-video by default; image-to-video when imageUrl is provided.
    Long-running (2-10 min): after payment, returns a job_id immediately.
    Poll GET /api/jobs/{job_id} until status == "completed" (result.url = MP4).

    Pricing is dynamic: $0.50 per 5-second block (5s = $0.50, 10s = $1.00),
    same price with or without audio — mirrors the Telegram bot.
    """
    if not (data.prompt or "").strip():
        raise HTTPException(status_code=400, detail="prompt is required")
    if data.duration not in (5, 10):
        raise HTTPException(status_code=400, detail="duration must be 5 or 10 seconds")
    if data.aspectRatio not in ("16:9", "9:16", "1:1"):
        raise HTTPException(status_code=400, detail="aspectRatio must be 16:9, 9:16 or 1:1")

    image_url = None
    if (data.imageUrl or "").strip():
        try:
            image_url = background_removal.check_image_url(data.imageUrl)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
    if not wavespeed.check_wavespeed_status():
        raise HTTPException(status_code=503, detail="backend no debit - generation service unavailable")

    # Dynamic price based on duration (audio included at no extra cost)
    video_price = get_video_price_usd(data.duration)

    mode, payload, wallet = await _agent_verify_payment(
        request, "video", "/api/v1/agent/generate/video",
        f"Generate a {data.duration}s video (Seedance 1.5 Pro)",
        payment_signature, payment_challenge, data.wallet,
        price_usd=video_price,
    )
    if mode == "challenge":
        return payload

    job_id = create_job("video")
    asyncio.create_task(_agent_video_background(
        job_id, data.prompt, image_url, data.duration, data.aspectRatio, data.audio,
        settlement=payload if mode == "settled" else None,
    ))
    return _agent_paid_job_response(
        mode, payload, payment_challenge, "video", job_id, "2-10 minutes",
        price_usd=video_price,
        extra={
            "mode": "image-to-video" if image_url else "text-to-video",
            "duration": data.duration,
            "aspectRatio": data.aspectRatio,
            "audio": data.audio,
        },
    )
# ========== PARTNER API (SkyLaws) ==========
class PartnerImageRequest(BaseModel):
    prompt: str
    model: str = "schnell"
    image_url: Optional[str] = None

# An empty key must never match: an unset/blank SKYLAWS_API_KEY disables the partner API
PARTNER_WALLETS = {
    key: wallet for key, wallet in [(os.getenv("SKYLAWS_API_KEY", "").strip(), os.getenv("SKYLAWS_WALLET", "").strip())]
    if key and wallet
}

@app.post("/api/partner/generate/image")
async def partner_generate_image(
    data: PartnerImageRequest,
    api_key: str = Header(..., alias="X-API-Key")
):
    wallet = PARTNER_WALLETS.get(api_key)
    if not wallet:
        raise HTTPException(status_code=401, detail="Invalid API key")
    cost_usd = 0.03 if data.model in ("dev", "kontext") else 0.01
    current_balance = await get_user_credits_usd_balance(wallet)
    if current_balance < cost_usd:
        raise HTTPException(status_code=402, detail="Insufficient credits")
    try:
        if data.model == "kontext":
            if not data.image_url:
                raise HTTPException(status_code=400, detail="image_url required")
            url = wavespeed.generate_image_kontext(data.image_url, data.prompt)
        elif data.model == "dev":
            url = wavespeed.generate_image_hd(data.prompt)
        else:
            url = wavespeed.generate_image(data.prompt)
        consumed = await consume_user_credits_usd(wallet, cost_usd, "image", data.prompt)
        if not consumed:
            raise HTTPException(status_code=402, detail="Insufficient credits")
        return {
            "success": True,
            "url": url,
            "model": data.model,
            "costUsd": cost_usd,
            "remainingBalance": current_balance - cost_usd,
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
# ========== finish PARTNER API (SkyLaws) ==========

@app.post("/api/generate/image")
@limiter.limit("30/minute")
async def generate_image(request: Request, data: GenerateImageRequest):
    """Generate image with FLUX.1-schnell ($0.01)"""
    try:
        # Check USD credits balance WITHOUT consuming yet
        current_balance = await get_user_credits_usd_balance(data.walletAddress)
        if current_balance < 0.01:
            raise HTTPException(status_code=402, detail="Insufficient credits (need $0.01)")
        
        # Generate image FIRST
        try:
            url = await asyncio.get_event_loop().run_in_executor(
                None, wavespeed.generate_image, data.prompt
            )
        except Exception as gen_error:
            # API failed - DON'T consume credits
            print(f"❌ Image generation failed: {gen_error}")
            raise HTTPException(status_code=500, detail=f"Generation failed: {str(gen_error)}")

        # Only consume credits if generation succeeded
        consumed = await consume_user_credits_usd(data.walletAddress, 0.01, "image", data.prompt)
        if not consumed:
            raise HTTPException(status_code=402, detail="Insufficient credits")
        
        return {
            "success": True,
            "url": url,
            "costUsd": 0.01,
        }
        
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/generate/edit-image")
@limiter.limit("20/minute")
async def generate_edit_image(request: Request, data: EditImageRequest):
    """Edit an image with FLUX Kontext Dev ($0.03)"""
    try:
        current_balance = await get_user_credits_usd_balance(data.walletAddress)
        if current_balance < 0.03:
            raise HTTPException(status_code=402, detail="Insufficient credits (need $0.03)")

        if not data.imageUrl or not data.imageUrl.startswith("http"):
            raise HTTPException(status_code=400, detail="imageUrl required (must be a valid https URL)")
        if not data.prompt or len(data.prompt) < 3:
            raise HTTPException(status_code=400, detail="prompt must be at least 3 characters")

        try:
            url = await asyncio.get_event_loop().run_in_executor(
                None, wavespeed.generate_image_kontext, data.imageUrl, data.prompt
            )
        except Exception as gen_error:
            print(f"❌ Edit image failed: {gen_error}")
            raise HTTPException(status_code=500, detail=f"Edit failed: {str(gen_error)}")

        consumed = await consume_user_credits_usd(data.walletAddress, 0.03, "edit_image", data.prompt)
        if not consumed:
            raise HTTPException(status_code=402, detail="Insufficient credits")

        return {"success": True, "url": url, "costUsd": 0.03}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/generate/remove-background")
@limiter.limit("20/minute")
async def generate_remove_background(request: Request, data: RemoveBackgroundRequest):
    """Remove the background of an image ($0.015)"""
    try:
        current_balance = await get_user_credits_usd_balance(data.walletAddress)
        if current_balance < 0.015:
            raise HTTPException(status_code=402, detail="Insufficient credits (need $0.015)")

        if not data.imageUrl or not data.imageUrl.startswith("http"):
            raise HTTPException(status_code=400, detail="imageUrl required (must be a valid https URL)")

        try:
            url = await asyncio.get_event_loop().run_in_executor(
                None, background_removal.remove_background, data.imageUrl
            )
        except Exception as gen_error:
            print(f"❌ Remove background failed: {gen_error}")
            raise HTTPException(status_code=500, detail=f"Background removal failed: {str(gen_error)}")

        consumed = await consume_user_credits_usd(data.walletAddress, 0.015, "remove_bg", "remove background")
        if not consumed:
            raise HTTPException(status_code=402, detail="Insufficient credits")

        return {"success": True, "url": url, "costUsd": 0.015}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/generate/music")
@limiter.limit("10/minute")
async def generate_music(request: Request, data: GenerateMusicRequest):
    """Generate music with HeartMuLa or MiniMax ($0.35 flat, both engines)
    
    Returns job_id immediately. Use GET /api/jobs/{job_id} to check status.
    Generation runs in background and can take 2-10 minutes.
    """
    try:
        cost_usd = 0.35  # flat for both engines (parity TG bot + x402)
        
        # Check USD credits balance WITHOUT consuming yet
        current_balance = await get_user_credits_usd_balance(data.walletAddress)
        if current_balance < cost_usd:
            raise HTTPException(status_code=402, detail="Insufficient credits (need $0.35)")
        
        # Create job and return immediately
        job_id = create_job("music")
        
        # Launch background generation
        asyncio.create_task(_generate_music_background(
            job_id,
            data.walletAddress,
            data.lyrics,
            data.tags,
            data.quality,
            cost_usd
        ))
        
        return {
            "success": True,
            "job_id": job_id,
            "status": "pending",
            "message": "Music generation started. Use GET /api/jobs/{job_id} to check status.",
            "estimatedTime": "2-10 minutes"
        }
        
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


async def _generate_music_background(
    job_id: str,
    wallet_address: str,
    lyrics: str,
    tags: str,
    quality: str,
    cost_usd: float
):
    """Background task for music generation"""
    try:
        update_job(job_id, "processing")
        
        # Generate music with retry + fallback
        fallback_used = False
        try:
            if quality == "minimax":
                url = await asyncio.get_event_loop().run_in_executor(
                    None, wavespeed.generate_music_minimax, lyrics, tags
                )
            else:
                # HeartMuLa with auto-retry
                try:
                    url = await asyncio.get_event_loop().run_in_executor(
                        None, wavespeed.generate_music, lyrics, tags
                    )
                except Exception as hm_error:
                    print(f"⚠️ HeartMuLa failed (attempt 1): {hm_error}")
                    # Retry once
                    try:
                        print("🔄 Retrying HeartMuLa...")
                        url = await asyncio.get_event_loop().run_in_executor(
                            None, wavespeed.generate_music, lyrics, tags
                        )
                    except Exception as retry_error:
                        # Fallback to MiniMax
                        print(f"⚠️ HeartMuLa failed again: {retry_error}")
                        print("🔄 Falling back to MiniMax...")
                        url = await asyncio.get_event_loop().run_in_executor(
                            None, wavespeed.generate_music_minimax, lyrics, tags
                        )
                        fallback_used = True
                        cost_usd = 0.35  # flat pricing (parity)
        except Exception as gen_error:
            # Both failed - DON'T consume credits
            print(f"❌ Music generation failed completely: {gen_error}")
            update_job(job_id, "failed", error=f"Generation failed: {str(gen_error)}")
            return
        
        # Only consume credits if generation succeeded
        consumed = await consume_user_credits_usd(
            wallet_address, cost_usd, "music", f"{tags[:50]}..."
        )
        if not consumed:
            # Edge case: balance changed during generation
            update_job(job_id, "failed", error="Insufficient credits (balance changed)")
            return
        
        result = {
            "url": url,
            "costUsd": cost_usd
        }
        
        # Notify if fallback was used
        if fallback_used:
            result["warning"] = "HeartMuLa unavailable, used MiniMax instead"
        
        update_job(job_id, "completed", result=result)
        print(f"✅ Music generation completed: {job_id}")
        
    except Exception as e:
        print(f"❌ Background music generation error: {e}")
        update_job(job_id, "failed", error=str(e))

@app.post("/api/generate/3d")
@limiter.limit("20/minute")
async def generate_3d(request: Request, data: Generate3DRequest):
    """Generate 3D model ($0.50 without texture, $0.75 with texture)
    
    Returns job_id immediately. Use GET /api/jobs/{job_id} to check status.
    Generation runs in background and can take 5-10 minutes.
    """
    try:
        cost_usd = 0.75 if data.withTexture else 0.50
        
        # Check USD credits balance WITHOUT consuming yet
        current_balance = await get_user_credits_usd_balance(data.walletAddress)
        if current_balance < cost_usd:
            raise HTTPException(status_code=402, detail=f"Insufficient credits (need ${cost_usd})")
        
        # Create job and return immediately
        job_id = create_job("3d")
        
        # Launch background generation
        asyncio.create_task(_generate_3d_background(
            job_id,
            data.walletAddress,
            data.imageUrl,
            data.withTexture,
            cost_usd
        ))
        
        return {
            "success": True,
            "job_id": job_id,
            "status": "pending",
            "message": "3D generation started. Use GET /api/jobs/{job_id} to check status.",
            "estimatedTime": "5-10 minutes"
        }
        
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


async def _generate_3d_background(
    job_id: str,
    wallet_address: str,
    image_url: str,
    with_texture: bool,
    cost_usd: float
):
    """Background task for 3D generation"""
    try:
        update_job(job_id, "processing")
        
        # Generate 3D
        try:
            if with_texture:
                url = await asyncio.get_event_loop().run_in_executor(
                    None, wavespeed.generate_3d_with_texture, image_url
                )
            else:
                url = await asyncio.get_event_loop().run_in_executor(
                    None, wavespeed.generate_3d_from_image, image_url
                )
        except Exception as gen_error:
            # Generation failed - DON'T consume credits
            print(f"❌ 3D generation failed: {gen_error}")
            update_job(job_id, "failed", error=f"Generation failed: {str(gen_error)}")
            return
        
        # Only consume credits if generation succeeded
        consumed = await consume_user_credits_usd(
            wallet_address, cost_usd, "3d", f"texture={with_texture}"
        )
        if not consumed:
            update_job(job_id, "failed", error="Insufficient credits (balance changed)")
            return
        
        result = {
            "url": url,
            "costUsd": cost_usd
        }
        
        update_job(job_id, "completed", result=result)
        print(f"✅ 3D generation completed: {job_id}")

    except Exception as e:
        print(f"❌ Background 3D generation error: {e}")
        update_job(job_id, "failed", error=str(e))


@app.post("/api/generate/video")
@limiter.limit("20/minute")
async def generate_video(request: Request, data: GenerateVideoRequest):
    """Generate video with Seedance 1.5 Pro (25 tokens / 5s, 50 tokens / 10s).

    Text-to-video by default; image-to-video when imageUrl is provided.
    Audio soundtrack included at no extra cost (parity TG bot + x402).
    Returns job_id immediately. Use GET /api/jobs/{job_id} to check status.
    """
    try:
        if not (data.prompt or "").strip():
            raise HTTPException(status_code=400, detail="prompt is required")
        if data.duration not in (5, 10):
            raise HTTPException(status_code=400, detail="duration must be 5 or 10 seconds")
        if data.aspectRatio not in ("16:9", "9:16", "1:1"):
            raise HTTPException(status_code=400, detail="aspectRatio must be 16:9, 9:16 or 1:1")

        cost_usd = 1.0 if data.duration >= 10 else 0.50

        # Check USD credits balance WITHOUT consuming yet
        current_balance = await get_user_credits_usd_balance(data.walletAddress)
        if current_balance < cost_usd:
            raise HTTPException(status_code=402, detail=f"Insufficient credits (need ${cost_usd})")

        # Create job and return immediately
        job_id = create_job("video")

        asyncio.create_task(_generate_video_background(
            job_id,
            data.walletAddress,
            data.prompt,
            data.imageUrl,
            data.duration,
            data.aspectRatio,
            data.audio,
            cost_usd,
        ))

        return {
            "success": True,
            "job_id": job_id,
            "status": "pending",
            "message": "Video generation started. Use GET /api/jobs/{job_id} to check status.",
            "estimatedTime": "2-10 minutes"
        }

    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


async def _generate_video_background(
    job_id: str,
    wallet_address: str,
    prompt: str,
    image_url: Optional[str],
    duration: int,
    aspect_ratio: str,
    audio: bool,
    cost_usd: float
):
    """Background task for video generation"""
    try:
        update_job(job_id, "processing")

        try:
            if image_url:
                url = await asyncio.get_event_loop().run_in_executor(
                    None,
                    lambda: wavespeed.generate_video_seedance_i2v(
                        image_url, prompt=prompt, duration=duration,
                        aspect_ratio=aspect_ratio, generate_audio=audio,
                    ),
                )
            else:
                url = await asyncio.get_event_loop().run_in_executor(
                    None,
                    lambda: wavespeed.generate_video_seedance_t2v(
                        prompt, duration=duration,
                        aspect_ratio=aspect_ratio, generate_audio=audio,
                    ),
                )
        except Exception as gen_error:
            # Generation failed - DON'T consume credits
            print(f"❌ Video generation failed: {gen_error}")
            update_job(job_id, "failed", error=f"Generation failed: {str(gen_error)}")
            return

        # Only consume credits if generation succeeded
        consumed = await consume_user_credits_usd(
            wallet_address, cost_usd, "video", f"{duration}s {aspect_ratio} audio={audio}"
        )
        if not consumed:
            update_job(job_id, "failed", error="Insufficient credits (balance changed)")
            return

        result = {
            "url": url,
            "duration": duration,
            "aspectRatio": aspect_ratio,
            "audio": audio,
            "costUsd": cost_usd
        }

        update_job(job_id, "completed", result=result)
        print(f"✅ Video generation completed: {job_id}")

    except Exception as e:
        print(f"❌ Background video generation error: {e}")
        update_job(job_id, "failed", error=str(e))

# ---------------------------------------------------------------------------
# TEXT-TO-SPEECH (Edge TTS)
# ---------------------------------------------------------------------------

@app.post("/api/tts")
@limiter.limit("30/minute")
async def generate_tts(request: Request, data: TTSRequest):
    """Text-to-speech ($0.005 = 0.5 tokens in USD credits). Returns base64-encoded MP3 audio."""
    import base64 as _b64

    if not tts.TTS_AVAILABLE:
        raise HTTPException(status_code=503, detail="TTS service unavailable")

    text = (data.text or "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="text is required")

    mp3_path = None
    try:
        # Check USD credits balance (supports decimals — TTS costs $0.005)
        current_balance = await get_user_credits_usd_balance(data.walletAddress)
        if current_balance < 0.005:
            raise HTTPException(status_code=402, detail="Insufficient credits (need $0.005)")

        voice_id = tts.resolve_voice(data.voice, text)

        # Synthesize FIRST
        try:
            mp3_path = await tts.synthesize(text, voice_id)
        except Exception as gen_error:
            print(f"❌ TTS synthesis failed: {gen_error}")
            raise HTTPException(status_code=500, detail=f"TTS failed: {str(gen_error)}")

        with open(mp3_path, "rb") as f:
            audio_b64 = _b64.b64encode(f.read()).decode()

        # Only consume credits if synthesis succeeded ($0.005)
        consumed = await consume_user_credits_usd(data.walletAddress, 0.005, "tts", text[:50])
        if not consumed:
            raise HTTPException(status_code=402, detail="Insufficient credits")

        return {
            "success": True,
            "audioBase64": audio_b64,
            "contentType": "audio/mpeg",
            "voice": voice_id,
            "characters": len(text[:tts.MAX_CHARS]),
            "costUsd": 0.005,
        }

    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if mp3_path and os.path.exists(mp3_path):
            try:
                os.remove(mp3_path)
            except Exception:
                pass


@app.post("/api/v1/agent/tts")
@limiter.limit("10/minute")
async def agent_generate_tts(
    request: Request,
    data: AgentTTSRequest,
    payment_signature: str = Header(None, alias="PAYMENT-SIGNATURE"),
    payment_challenge: str = Header(None, alias="X-PAYMENT-CHALLENGE"),
):
    """
    Agent-only x402 endpoint for text-to-speech.

    No proof  -> HTTP 402 + PAYMENT-REQUIRED header (price in CSPR, computed from USD).
    With proof -> verify native CSPR transfer on mainnet, then synthesize speech.
    """
    import base64 as _b64

    resource = "tts"
    resource_url = "/api/v1/agent/tts"
    description = "Text-to-speech synthesis (Edge TTS, MP3 audio)"

    text = (data.text or "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="text is required")

    if not tts.TTS_AVAILABLE:
        raise HTTPException(status_code=503, detail="TTS service unavailable")

    # ------------------------------------------------------------------
    # STEP 1: NO PAYMENT PROOF -> CHALLENGE
    # ------------------------------------------------------------------
    if not payment_signature and not payment_challenge:
        try:
            challenge = create_agent_challenge(resource, resource_url, description)
            payment_gate_challenge = create_payment_challenge(
                resource_url,
                get_price_cspr(resource),
                currency="CSPR",
                ttl_seconds=300,
            )
        except Exception as e:
            raise HTTPException(status_code=503, detail=f"Pricing unavailable: {e}")

        return JSONResponse(
            status_code=402,
            content={
                "error": "payment_required",
                "message": "A native CSPR payment is required for text-to-speech.",
                "resource": resource_url,
                "costUsd": get_resource_price(resource),
                "costCspr": get_price_cspr(resource),
                "voices": tts.VOICES,
            },
            headers={
                "PAYMENT-REQUIRED": challenge,
                "X-PAYMENT-CHALLENGE": payment_gate_challenge,
                "Access-Control-Expose-Headers": "PAYMENT-REQUIRED, PAYMENT-RESPONSE, X-PAYMENT-CHALLENGE",
            },
        )

    # ------------------------------------------------------------------
    # STEP 2: PARSE PROOF
    # ------------------------------------------------------------------
    if payment_signature:
        try:
            proof_payload = json.loads(_b64.b64decode(payment_signature).decode())
        except Exception as e:
            raise HTTPException(status_code=400, detail=f"Invalid PAYMENT-SIGNATURE header: {e}")

        deploy_json = proof_payload.get("deployJson") or proof_payload.get("deploy")
        wallet = (proof_payload.get("wallet") or data.wallet).lower().strip()

        if not deploy_json or not wallet:
            raise HTTPException(status_code=400, detail="Missing deployJson or wallet in payment proof")

        # STEP 3: SETTLE PAYMENT
        try:
            settlement = await settle_agent_payment(deploy_json, wallet, resource)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        except Exception as e:
            print(f"❌ Agent payment settlement error: {e}")
            raise HTTPException(status_code=500, detail=f"Settlement error: {e}")
        await _claim_settlement(settlement, wallet, resource)

        # STEP 4: SYNTHESIZE
        mp3_path = None
        try:
            voice_id = tts.resolve_voice(data.voice, text)
            mp3_path = await tts.synthesize(text, voice_id)
            with open(mp3_path, "rb") as f:
                audio_b64 = _b64.b64encode(f.read()).decode()
        except HTTPException:
            raise
        except Exception as gen_error:
            print(f"❌ Agent TTS synthesis failed: {gen_error}")
            # Payment taken but nothing delivered → mark refundable so the
            # agent can retry with the SAME deploy hash without paying twice.
            mark_agent_payment_failed(settlement["deploy_hash"], f"tts gen: {gen_error}")
            raise HTTPException(status_code=500, detail=f"TTS failed: {gen_error}")
        finally:
            if mp3_path and os.path.exists(mp3_path):
                try:
                    os.remove(mp3_path)
                except Exception:
                    pass

        # STEP 5: RECORD + RETURN RECEIPT
        output_ref = f"tts://{voice_id}/{len(audio_b64)}b64"
        try:
            from agent_payments import _record_agent_payment
            _record_agent_payment(
                settlement["deploy_hash"],
                wallet,
                settlement["amount_cspr"],
                settlement["amount_motes"],
                resource,
                settlement["cost_usd"],
                output_ref,
            )
        except Exception as rec_err:
            print(f"⚠️ Could not record agent payment: {rec_err}")

        response_header = create_payment_response(
            settlement["deploy_hash"], output_ref, settlement["amount_cspr"], settlement["cost_usd"]
        )

        return JSONResponse(
            status_code=200,
            content={
                "success": True,
                "audioBase64": audio_b64,
                "contentType": "audio/mpeg",
                "voice": voice_id,
                "costUsd": settlement["cost_usd"],
                "costCspr": settlement["amount_cspr"],
                "transaction": settlement["deploy_hash"],
                "message": "Speech synthesized successfully",
            },
            headers={
                "PAYMENT-RESPONSE": response_header,
                "Access-Control-Expose-Headers": "PAYMENT-REQUIRED, PAYMENT-RESPONSE",
            },
        )

    # The unsigned X-PAYMENT-CHALLENGE / X-PAYMENT-PROOF pair proves nothing (anyone can forge both),
    # so only an on-chain payment (PAYMENT-SIGNATURE) is accepted.
    raise HTTPException(status_code=402, detail="An on-chain CSPR payment (PAYMENT-SIGNATURE header) is required")


async def _agent_paid_call(
    request: Request,
    resource: str,
    resource_url: str,
    description: str,
    wallet: str,
    payment_signature: Optional[str],
    payment_challenge: Optional[str],
    work,
    output_ref,
):
    """Shared flow of the single-call paid agent endpoints (remove-background, llm).

    ``work`` is an async callable returning the response content; ``output_ref(content)`` names the result for the
    payment is claimed atomically by _agent_verify_payment (one proof pays for ONE call, even when replayed in
    parallel) and released if the work fails, so the agent can retry with the same transaction.
    """
    mode, settlement, paid_wallet = await _agent_verify_payment(
        request, resource, resource_url, description, payment_signature, payment_challenge, wallet,
    )
    if mode == "challenge":
        return settlement

    loop = asyncio.get_event_loop()

    try:
        content = await work()
    except HTTPException:
        mark_agent_payment_failed(settlement["deploy_hash"], f"{resource}: rejected")
        raise
    except Exception as exc:
        print(f"❌ Agent {resource} failed: {exc}")
        mark_agent_payment_failed(settlement["deploy_hash"], f"{resource}: {exc}")
        raise HTTPException(
            status_code=502,
            detail=f"{resource} failed, nothing was delivered: retry with the SAME payment transaction",
        )

    ref = output_ref(content)
    try:
        await loop.run_in_executor(
            None, _record_agent_payment, settlement["deploy_hash"], paid_wallet, settlement["amount_cspr"],
            settlement["amount_motes"], resource, settlement["cost_usd"], ref,
        )
    except Exception as rec_err:
        print(f"⚠️ Could not record agent payment: {rec_err}")

    content.update({
        "success": True,
        "costUsd": settlement["cost_usd"],
        "costCspr": settlement["amount_cspr"],
        "transaction": settlement["deploy_hash"],
    })
    return JSONResponse(
        status_code=200,
        content=content,
        headers={
            "PAYMENT-RESPONSE": create_payment_response(
                settlement["deploy_hash"], ref, settlement["amount_cspr"], settlement["cost_usd"]
            ),
            "Access-Control-Expose-Headers": "PAYMENT-REQUIRED, PAYMENT-RESPONSE",
        },
    )


@app.post("/api/v1/agent/remove-background")
@limiter.limit("10/minute")
async def agent_remove_background(
    request: Request,
    data: AgentRemoveBackgroundRequest,
    payment_signature: str = Header(None, alias="PAYMENT-SIGNATURE"),
    payment_challenge: str = Header(None, alias="X-PAYMENT-CHALLENGE"),
):
    """
    Agent-only x402 endpoint: remove the background of an image ($0.05, paid in CSPR).

    Body: {"imageUrl": "https://...", "wallet": "<your public key>"}. Returns the URL of a transparent PNG.
    """
    try:
        image_url = background_removal.check_image_url(data.imageUrl)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if not wavespeed.check_wavespeed_status():
        raise HTTPException(status_code=503, detail="backend no debit - generation service unavailable")

    async def work():
        url = await asyncio.get_event_loop().run_in_executor(None, background_removal.remove_background, image_url)
        return {"url": url, "message": "Background removed"}

    return await _agent_paid_call(
        request, "remove_bg", "/api/v1/agent/remove-background", "Remove the background of an image",
        data.wallet, payment_signature, payment_challenge, work, lambda content: content["url"],
    )


@app.post("/api/chat")
@limiter.limit("50/minute")
async def chat(request: Request, data: ChatRequest):
    """Free chat with Groq (no tokens consumed)"""
    try:
        if not GROQ_API_KEY:
            raise HTTPException(
                status_code=503,
                detail="Chat service not configured - GROQ_API_KEY missing"
            )
        
        wallet = data.walletAddress
        message = data.message.strip()
        
        if not message:
            raise HTTPException(status_code=400, detail="Message cannot be empty")
        
        # Run chat in thread pool to avoid blocking
        loop = asyncio.get_event_loop()
        response = await loop.run_in_executor(None, _groq_chat_with_memory, wallet, message)
        
        return {
            "success": True,
            "response": response,
            "tokensUsed": 0  # Chat is free!
        }
        
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/generate/lyrics")
@limiter.limit("20/minute")
async def generate_lyrics(request: Request, data: GenerateLyricsRequest):
    """Generate lyrics with AI (FREE - no tokens consumed)"""
    try:
        if not GROQ_API_KEY:
            raise HTTPException(
                status_code=503,
                detail="Lyrics generation not configured - GROQ_API_KEY missing"
            )
        
        style = data.style.strip()
        voice = data.voice.strip()
        subject = data.subject.strip()
        
        if not style or not voice or not subject:
            raise HTTPException(status_code=400, detail="Style, voice, and subject are required")
        
        print(f"🎤 Generating {style} lyrics ({voice} voice) about: {subject[:50]}...")
        
        # Run lyrics generation in thread pool
        loop = asyncio.get_event_loop()
        lyrics = await loop.run_in_executor(None, _groq_lyrics, style, voice, subject)
        
        print(f"✅ Generated {len(lyrics)} chars of lyrics")
        
        return {
            "success": True,
            "lyrics": lyrics,
            "style": style,
            "voice": voice,
            "subject": subject,
            "tokensUsed": 0  # Lyrics generation is FREE!
        }
        
    except HTTPException:
        raise
    except Exception as e:
        print(f"❌ Lyrics generation error: {str(e)}")
        raise HTTPException(status_code=500, detail=str(e))

# ============================================
# RWA TOKENIZATION ENDPOINTS
# ============================================

class MintRWARequest(BaseModel):
    walletAddress: str
    assetType: str  # 'image', 'music', '3d', 'video'
    assetUrl: str
    ipfsHash: str = ""  # Will be added later
    prompt: str = ""
    model: str = ""
    telegramUserId: Optional[int] = None
    metadata: dict = {}
    totalShares: int = 100  # Customizable number of parts (100, 1000, 10000, etc.)
    isPublic: bool = False  # New: for public sharing

class RWAToken(BaseModel):
    token_id: int
    wallet_address: str
    asset_type: str
    ipfs_hash: str
    asset_url: str
    prompt: str
    model: str
    telegram_user_id: int
    cspr_tx_hash: str
    metadata: dict
    fractional: bool
    total_shares: int
    created_at: str

@app.post("/api/share")
@limiter.limit("10/minute")
async def share_asset(request: Request, data: MintRWARequest):
    """Save and share asset publicly (community feed, no tokenization)"""
    data.isPublic = True  # Force public
    return await mint_rwa_token(request, data)

@app.post("/api/rwa/mint")
@limiter.limit("10/minute")
async def mint_rwa_token(request: Request, data: MintRWARequest):
    """
    Mint a new RWA token (NFT) for an AI-generated asset
    Note: Casper smart contract integration pending (optional feature)
    """
    try:
        print(f"🎨 Minting RWA token: {data.assetType} for {data.walletAddress}")
        
        # Validate wallet address
        if not data.walletAddress or len(data.walletAddress) < 10:
            raise HTTPException(status_code=400, detail="Invalid wallet address")
        
        # Validate asset type
        if data.assetType not in ['image', 'music', '3d', 'video']:
            raise HTTPException(status_code=400, detail="Invalid asset type")
        
        # Persist the asset to Cloudflare R2 so the URL never expires.
        # Falls back to the original (temporary) URL if R2 is not configured.
        permanent_url = r2_storage.upload_asset(data.assetUrl, data.assetType)
        data.assetUrl = permanent_url
        
        # Insert into database
        with get_db_session() as session:
            result = session.execute(text("""
                INSERT INTO rwa_tokens (
                    wallet_address, asset_type, ipfs_hash, asset_url, 
                    prompt, model, telegram_user_id, metadata, total_shares, is_public
                )
                VALUES (
                    :wallet, :type, :ipfs, :url, 
                    :prompt, :model, :telegram_id, CAST(:metadata AS jsonb), :total_shares, :is_public
                )
                RETURNING token_id, created_at
            """), {
                "wallet": data.walletAddress,
                "type": data.assetType,
                "ipfs": data.ipfsHash or "",
                "url": data.assetUrl,
                "prompt": data.prompt,
                "model": data.model,
                "telegram_id": data.telegramUserId,
                "metadata": json.dumps(data.metadata) if data.metadata else "{}",
                "total_shares": data.totalShares,
                "is_public": data.isPublic
            })
            
            row = result.fetchone()
            token_id = row[0]
            created_at = row[1]
            
            # Give 100% ownership to creator (total_shares specified by user)
            session.execute(text("""
                INSERT INTO rwa_ownership (token_id, wallet_address, shares_owned)
                VALUES (:token_id, :wallet, :shares)
                ON CONFLICT (token_id, wallet_address) 
                DO UPDATE SET shares_owned = rwa_ownership.shares_owned + :shares
            """), {
                "token_id": token_id,
                "wallet": data.walletAddress,
                "shares": data.totalShares
            })
            
            session.commit()
        
        print(f"✅ RWA token #{token_id} minted with {data.totalShares} shares!")
        
        return {
            "success": True,
            "tokenId": token_id,
            "totalShares": data.totalShares,
            "message": f"RWA token #{token_id} successfully minted with {data.totalShares} shares!",
            "explorerUrl": f"https://cspr.live/token/{token_id}",  # Requires cspr.live integration
            "createdAt": created_at.isoformat()
        }
        
    except HTTPException:
        raise
    except Exception as e:
        print(f"❌ RWA mint error: {str(e)}")
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/rwa/my-tokens/{wallet_address}")
@limiter.limit("30/minute")
async def get_my_rwa_tokens(request: Request, wallet_address: str):
    """Get all RWA tokens owned by a wallet"""
    try:
        print(f"📋 Fetching RWA tokens for {wallet_address}")
        
        with get_db_session() as session:
            result = session.execute(text("""
                SELECT 
                    token_id, wallet_address, asset_type, ipfs_hash, asset_url,
                    prompt, model, telegram_user_id, cspr_tx_hash, metadata,
                    fractional, total_shares, created_at
                FROM rwa_tokens
                WHERE LOWER(wallet_address) = :wallet
                ORDER BY created_at DESC
            """), {"wallet": wallet_address.strip().lower()})
            
            tokens = []
            for row in result:
                tokens.append({
                    "tokenId": row[0],
                    "walletAddress": row[1],
                    "assetType": row[2],
                    "ipfsHash": row[3],
                    "assetUrl": row[4],
                    "prompt": row[5],
                    "model": row[6],
                    "telegramUserId": row[7],
                    "csprTxHash": row[8],
                    "metadata": row[9] if row[9] else {},
                    "fractional": row[10],
                    "totalShares": row[11],
                    "createdAt": row[12].isoformat()
                })
        
        print(f"✅ Found {len(tokens)} RWA tokens")
        
        return {
            "success": True,
            "count": len(tokens),
            "tokens": tokens
        }
        
    except Exception as e:
        print(f"❌ RWA fetch error: {str(e)}")
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/rwa/token/{token_id}")
@limiter.limit("30/minute")
async def get_rwa_token(request: Request, token_id: int):
    """Get a specific RWA token by ID"""
    try:
        print(f"🔍 Fetching RWA token #{token_id}")
        
        with get_db_session() as session:
            result = session.execute(text("""
                SELECT 
                    token_id, wallet_address, asset_type, ipfs_hash, asset_url,
                    prompt, model, telegram_user_id, cspr_tx_hash, metadata,
                    fractional, total_shares, created_at
                FROM rwa_tokens
                WHERE token_id = :id
            """), {"id": token_id})
            
            row = result.fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="Token not found")
            
            token = {
                "tokenId": row[0],
                "walletAddress": row[1],
                "assetType": row[2],
                "ipfsHash": row[3],
                "assetUrl": row[4],
                "prompt": row[5],
                "model": row[6],
                "telegramUserId": row[7],
                "csprTxHash": row[8],
                "metadata": row[9] if row[9] else {},
                "fractional": row[10],
                "totalShares": row[11],
                "createdAt": row[12].isoformat()
            }
        
        print(f"✅ Token #{token_id} found")
        
        return {
            "success": True,
            "token": token
        }
        
    except HTTPException:
        raise
    except Exception as e:
        print(f"❌ RWA token fetch error: {str(e)}")
        raise HTTPException(status_code=500, detail=str(e))

# ============================================
# RWA MARKETPLACE ENDPOINTS
# ============================================

class CreateListingRequest(BaseModel):
    tokenId: int
    sellerWallet: str
    partsForSale: int
    pricePerPart: float

class BuyPartsRequest(BaseModel):
    listingId: int
    buyerWallet: str
    partsToBuy: int
    csprTxHash: Optional[str] = None

@app.post("/api/marketplace/list")
async def create_listing(request: CreateListingRequest):
    """
    List RWA token for sale on marketplace
    """
    try:
        print(f"📝 Creating listing for token {request.tokenId}...")
        
        # Verify token exists and seller owns it
        conn = get_db_connection()
        cursor = conn.cursor()
        
        # Check if token exists
        cursor.execute("""
            SELECT wallet_address, total_shares, fractional
            FROM rwa_tokens
            WHERE token_id = %s
        """, (request.tokenId,))
        
        token = cursor.fetchone()
        if not token:
            raise HTTPException(status_code=404, detail="Token not found")
        
        token_owner, total_shares, is_fractional = token
        
        # Verify seller owns the token (for now, check creator)
        if token_owner.lower() != request.sellerWallet.lower():
            # Check if seller has ownership in rwa_ownership table
            cursor.execute("""
                SELECT shares_owned
                FROM rwa_ownership
                WHERE token_id = %s AND wallet_address = %s
            """, (request.tokenId, request.sellerWallet))
            
            ownership = cursor.fetchone()
            if not ownership:
                raise HTTPException(status_code=403, detail="Seller does not own this token")
            
            owned_shares = ownership[0]
        else:
            # Creator owns all shares initially
            owned_shares = total_shares
        
        # Verify seller has enough shares
        if request.partsForSale > owned_shares:
            raise HTTPException(
                status_code=400, 
                detail=f"Insufficient shares. You own {owned_shares}, trying to sell {request.partsForSale}"
            )
        
        # Create listing
        cursor.execute("""
            INSERT INTO rwa_listings 
            (token_id, seller_wallet, listing_type, parts_for_sale, price_per_part, status)
            VALUES (%s, %s, %s, %s, %s, 'active')
            RETURNING listing_id
        """, (
            request.tokenId,
            request.sellerWallet,
            'fractional',
            request.partsForSale,
            request.pricePerPart
        ))
        
        listing_id = cursor.fetchone()[0]
        conn.commit()
        
        print(f"✅ Listing {listing_id} created for token {request.tokenId}")
        
        return {
            "success": True,
            "listingId": listing_id,
            "message": f"Listed {request.partsForSale} parts at {request.pricePerPart} CSPR/part"
        }
        
    except HTTPException:
        raise
    except Exception as e:
        print(f"❌ Create listing error: {str(e)}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        cursor.close()
        conn.close()

@app.post("/api/marketplace/buy")
async def buy_parts(request: BuyPartsRequest):
    """
    Buy parts of RWA token from marketplace
    """
    try:
        print(f"💰 Processing purchase for listing {request.listingId}...")
        
        conn = get_db_connection()
        cursor = conn.cursor()
        
        # Get listing details
        cursor.execute("""
            SELECT l.token_id, l.seller_wallet, l.parts_for_sale, l.parts_sold, 
                   l.price_per_part, l.status, t.asset_type, t.asset_url, t.prompt
            FROM rwa_listings l
            JOIN rwa_tokens t ON l.token_id = t.token_id
            WHERE l.listing_id = %s
        """, (request.listingId,))
        
        listing = cursor.fetchone()
        if not listing:
            raise HTTPException(status_code=404, detail="Listing not found")
        
        token_id, seller_wallet, parts_for_sale, parts_sold, price_per_part, status, asset_type, asset_url, prompt = listing
        
        # Verify listing is active
        if status != 'active':
            raise HTTPException(status_code=400, detail="Listing is not active")
        
        # Calculate available parts
        available_parts = parts_for_sale - parts_sold
        
        # Verify enough parts available
        if request.partsToBuy > available_parts:
            raise HTTPException(
                status_code=400,
                detail=f"Not enough parts available. Available: {available_parts}, requested: {request.partsToBuy}"
            )
        
        # Calculate total price
        total_price = request.partsToBuy * price_per_part
        
        # Update listing (increment parts_sold)
        cursor.execute("""
            UPDATE rwa_listings
            SET parts_sold = parts_sold + %s,
                status = CASE 
                    WHEN parts_sold + %s >= parts_for_sale THEN 'sold'
                    ELSE 'active'
                END,
                updated_at = NOW()
            WHERE listing_id = %s
        """, (request.partsToBuy, request.partsToBuy, request.listingId))
        
        # Update or create ownership for buyer
        cursor.execute("""
            INSERT INTO rwa_ownership (token_id, wallet_address, shares_owned, acquired_at)
            VALUES (%s, %s, %s, NOW())
            ON CONFLICT (token_id, wallet_address)
            DO UPDATE SET 
                shares_owned = rwa_ownership.shares_owned + %s,
                acquired_at = NOW()
        """, (token_id, request.buyerWallet, request.partsToBuy, request.partsToBuy))
        
        # Record transaction
        cursor.execute("""
            INSERT INTO rwa_transactions 
            (token_id, listing_id, buyer_wallet, seller_wallet, parts_bought, price_per_part, total_price, cspr_tx_hash)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING transaction_id
        """, (
            token_id,
            request.listingId,
            request.buyerWallet,
            seller_wallet,
            request.partsToBuy,
            price_per_part,
            total_price,
            request.csprTxHash
        ))
        
        transaction_id = cursor.fetchone()[0]
        conn.commit()
        
        print(f"✅ Purchase complete! Transaction {transaction_id}")
        
        return {
            "success": True,
            "transactionId": transaction_id,
            "partsBought": request.partsToBuy,
            "totalPrice": float(total_price),
            "message": f"Successfully purchased {request.partsToBuy} parts for {total_price} CSPR"
        }
        
    except HTTPException:
        raise
    except Exception as e:
        print(f"❌ Buy parts error: {str(e)}")
        if conn:
            conn.rollback()
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        cursor.close()
        conn.close()

@app.get("/api/community/feed")
async def get_community_feed():
    """
    Get all public shared items (isPublic=True)
    """
    try:
        print("📋 Fetching community feed (public items)...")
        
        conn = get_db_connection()
        cursor = conn.cursor()
        
        cursor.execute("""
            SELECT 
                token_id,
                wallet_address,
                asset_type,
                asset_url,
                prompt,
                model,
                total_shares,
                created_at
            FROM rwa_tokens
            WHERE is_public = TRUE
            ORDER BY created_at DESC
            LIMIT 100
        """)
        
        items = []
        for row in cursor.fetchall():
            token_id, wallet_address, asset_type, asset_url, prompt, model, total_shares, created_at = row
            
            items.append({
                "listingId": token_id,  # For compatibility
                "tokenId": token_id,
                "walletAddress": wallet_address,
                "assetType": asset_type,
                "assetUrl": asset_url,
                "prompt": prompt,
                "model": model,
                "totalShares": total_shares,
                "createdAt": created_at.isoformat()
            })
        
        cursor.close()
        conn.close()
        
        return {"success": True, "listings": items, "count": len(items)}
        
    except Exception as e:
        print(f"❌ Community feed error: {str(e)}")
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/marketplace/listings")
async def get_marketplace_listings(status: str = "active"):
    """
    Get all marketplace listings (legacy - for sales)
    """
    try:
        print(f"📋 Fetching marketplace listings (status: {status})...")
        
        conn = get_db_connection()
        cursor = conn.cursor()
        
        cursor.execute("""
            SELECT 
                l.listing_id,
                l.token_id,
                l.seller_wallet,
                l.parts_for_sale,
                l.parts_sold,
                l.price_per_part,
                l.status,
                l.created_at,
                t.asset_type,
                t.asset_url,
                t.prompt,
                t.model,
                t.total_shares,
                t.ipfs_hash
            FROM rwa_listings l
            JOIN rwa_tokens t ON l.token_id = t.token_id
            WHERE l.status = %s
            ORDER BY l.created_at DESC
        """, (status,))
        
        listings = []
        for row in cursor.fetchall():
            listing_id, token_id, seller_wallet, parts_for_sale, parts_sold, price_per_part, \
            status, created_at, asset_type, asset_url, prompt, model, total_shares, ipfs_hash = row
            
            available_parts = parts_for_sale - parts_sold
            
            listings.append({
                "listingId": listing_id,
                "tokenId": token_id,
                "sellerWallet": seller_wallet,
                "partsForSale": parts_for_sale,
                "partsSold": parts_sold,
                "availableParts": available_parts,
                "pricePerPart": float(price_per_part),
                "totalValue": float(price_per_part * available_parts),
                "status": status,
                "createdAt": created_at.isoformat(),
                "asset": {
                    "type": asset_type,
                    "url": asset_url,
                    "prompt": prompt,
                    "model": model,
                    "totalShares": total_shares,
                    "ipfsHash": ipfs_hash
                }
            })
        
        print(f"✅ Found {len(listings)} listings")
        
        return {
            "success": True,
            "listings": listings,
            "count": len(listings)
        }
        
    except Exception as e:
        print(f"❌ Get listings error: {str(e)}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        cursor.close()
        conn.close()

@app.get("/api/marketplace/listing/{listing_id}")
async def get_listing_details(listing_id: int):
    """
    Get detailed info about a specific listing
    """
    try:
        print(f"🔍 Fetching listing {listing_id} details...")
        
        conn = get_db_connection()
        cursor = conn.cursor()
        
        cursor.execute("""
            SELECT 
                l.listing_id,
                l.token_id,
                l.seller_wallet,
                l.parts_for_sale,
                l.parts_sold,
                l.price_per_part,
                l.status,
                l.created_at,
                t.asset_type,
                t.asset_url,
                t.prompt,
                t.model,
                t.total_shares,
                t.ipfs_hash,
                t.metadata
            FROM rwa_listings l
            JOIN rwa_tokens t ON l.token_id = t.token_id
            WHERE l.listing_id = %s
        """, (listing_id,))
        
        row = cursor.fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Listing not found")
        
        listing_id, token_id, seller_wallet, parts_for_sale, parts_sold, price_per_part, \
        status, created_at, asset_type, asset_url, prompt, model, total_shares, ipfs_hash, metadata = row
        
        available_parts = parts_for_sale - parts_sold
        
        # Get transaction history for this listing
        cursor.execute("""
            SELECT transaction_id, buyer_wallet, parts_bought, total_price, created_at
            FROM rwa_transactions
            WHERE listing_id = %s
            ORDER BY created_at DESC
        """, (listing_id,))
        
        transactions = []
        for tx_row in cursor.fetchall():
            tx_id, buyer, parts, price, tx_time = tx_row
            transactions.append({
                "transactionId": tx_id,
                "buyer": buyer,
                "partsBought": parts,
                "price": float(price),
                "timestamp": tx_time.isoformat()
            })
        
        listing_details = {
            "listingId": listing_id,
            "tokenId": token_id,
            "sellerWallet": seller_wallet,
            "partsForSale": parts_for_sale,
            "partsSold": parts_sold,
            "availableParts": available_parts,
            "pricePerPart": float(price_per_part),
            "status": status,
            "createdAt": created_at.isoformat(),
            "asset": {
                "type": asset_type,
                "url": asset_url,
                "prompt": prompt,
                "model": model,
                "totalShares": total_shares,
                "ipfsHash": ipfs_hash,
                "metadata": metadata
            },
            "transactions": transactions
        }
        
        print(f"✅ Listing {listing_id} details fetched")
        
        return {
            "success": True,
            "listing": listing_details
        }
        
    except HTTPException:
        raise
    except Exception as e:
        print(f"❌ Get listing details error: {str(e)}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        cursor.close()
        conn.close()

@app.delete("/api/marketplace/listing/{listing_id}")
async def cancel_listing(listing_id: int, wallet_address: str):
    """
    Cancel an active listing
    """
    try:
        print(f"🚫 Cancelling listing {listing_id}...")
        
        conn = get_db_connection()
        cursor = conn.cursor()
        
        # Verify listing exists and belongs to wallet
        cursor.execute("""
            SELECT seller_wallet, status
            FROM rwa_listings
            WHERE listing_id = %s
        """, (listing_id,))
        
        result = cursor.fetchone()
        if not result:
            raise HTTPException(status_code=404, detail="Listing not found")
        
        seller_wallet, status = result
        
        if seller_wallet.lower() != wallet_address.lower():
            raise HTTPException(status_code=403, detail="Not authorized to cancel this listing")
        
        if status != 'active':
            raise HTTPException(status_code=400, detail="Can only cancel active listings")
        
        # Cancel listing
        cursor.execute("""
            UPDATE rwa_listings
            SET status = 'cancelled', updated_at = NOW()
            WHERE listing_id = %s
        """, (listing_id,))
        
        conn.commit()
        
        print(f"✅ Listing {listing_id} cancelled")
        
        return {
            "success": True,
            "message": "Listing cancelled successfully"
        }
        
    except HTTPException:
        raise
    except Exception as e:
        print(f"❌ Cancel listing error: {str(e)}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        cursor.close()
        conn.close()

# ============================================
# ADMIN ENDPOINTS
# ============================================

@app.post("/api/admin/fix-ownership")
async def fix_existing_token_ownership():
    """
    One-time fix: Give 100% ownership to creators of existing tokens without ownership entries
    DELETE THIS ENDPOINT after running once!
    """
    try:
        conn = get_db_connection()
        cursor = conn.cursor()
        
        # Find tokens without ownership
        cursor.execute("""
            SELECT token_id, wallet_address, asset_type, prompt
            FROM rwa_tokens
            WHERE token_id NOT IN (
                SELECT DISTINCT token_id FROM rwa_ownership
            )
        """)
        
        tokens_to_fix = cursor.fetchall()
        fixed_count = 0
        
        for token_id, wallet_address, asset_type, prompt in tokens_to_fix:
            cursor.execute("""
                INSERT INTO rwa_ownership (token_id, wallet_address, shares_owned)
                VALUES (%s, %s, 100)
                ON CONFLICT (token_id, wallet_address) DO NOTHING
            """, (token_id, wallet_address))
            fixed_count += 1
            print(f"✅ Fixed ownership for token #{token_id} ({asset_type})")
        
        conn.commit()
        
        return {
            "success": True,
            "message": f"Fixed ownership for {fixed_count} tokens",
            "tokens": [
                {"tokenId": t[0], "wallet": t[1], "type": t[2], "prompt": t[3]} 
                for t in tokens_to_fix
            ]
        }
        
    except Exception as e:
        print(f"❌ Fix ownership error: {str(e)}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        cursor.close()
        conn.close()

# ============================================
# ERROR HANDLERS
# ============================================

# ============================================
# ADMIN ENDPOINTS (TEMPORARY)
# ============================================

@app.get("/api/admin/delete-broken-tokens")
async def delete_broken_tokens_endpoint():
    """
    ADMIN ONLY: Delete RWA tokens #20 and #21 with malformed URLs
    These tokens were created with the old URL parsing bug (using : separator)
    Just open this URL in browser to execute, then remove this endpoint
    """
    try:
        conn = get_db_connection()
        cursor = conn.cursor()
        
        # Check tokens before deletion
        cursor.execute("""
            SELECT token_id, asset_type, asset_url, prompt, created_at 
            FROM rwa_tokens 
            WHERE token_id IN (20, 21)
        """)
        tokens = cursor.fetchall()
        
        if not tokens:
            return {
                "success": True,
                "message": "No broken tokens found (already deleted or don't exist)",
                "deleted": 0
            }
        
        tokens_info = []
        for token in tokens:
            token_id, asset_type, asset_url, prompt, created_at = token
            tokens_info.append({
                "token_id": token_id,
                "asset_type": asset_type,
                "asset_url": asset_url,
                "prompt": prompt,
                "created_at": str(created_at)
            })
        
        # Delete the broken tokens
        cursor.execute("DELETE FROM rwa_tokens WHERE token_id IN (20, 21)")
        deleted_count = cursor.rowcount
        conn.commit()
        
        cursor.close()
        conn.close()
        
        print(f"🗑️ Admin: Deleted {deleted_count} broken RWA tokens")
        
        return {
            "success": True,
            "message": f"Deleted {deleted_count} broken token(s)",
            "deleted": deleted_count,
            "tokens": tokens_info
        }
        
    except Exception as e:
        print(f"❌ Admin delete error: {str(e)}")
        raise HTTPException(status_code=500, detail=str(e))


# ============================================
# ADMIN MODERATION (community feed)
# ============================================

ADMIN_SECRET = os.getenv("ADMIN_SECRET", "")


def _check_admin(secret: str):
    """Raise 401/503 unless the provided secret matches ADMIN_SECRET."""
    if not ADMIN_SECRET:
        raise HTTPException(status_code=503, detail="Admin not configured (set ADMIN_SECRET)")
    if not secret or not secrets.compare_digest(secret, ADMIN_SECRET):
        raise HTTPException(status_code=401, detail="Invalid admin secret")


class AdminAuthRequest(BaseModel):
    secret: str


@app.post("/api/admin/verify")
@limiter.limit("10/minute")
async def admin_verify(request: Request, data: AdminAuthRequest):
    """Check whether an admin secret is valid (for the admin login screen)."""
    _check_admin(data.secret)
    return {"success": True}


@app.get("/api/admin/community")
@limiter.limit("30/minute")
async def admin_list_community(request: Request, x_admin_secret: str = Header(default="")):
    """List all public community items for moderation (admin only)."""
    _check_admin(x_admin_secret)
    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        cursor.execute("""
            SELECT token_id, wallet_address, asset_type, asset_url, prompt, model, created_at
            FROM rwa_tokens
            WHERE is_public = TRUE
            ORDER BY created_at DESC
            LIMIT 500
        """)
        items = []
        for row in cursor.fetchall():
            items.append({
                "tokenId": row[0],
                "walletAddress": row[1],
                "assetType": row[2],
                "assetUrl": row[3],
                "prompt": row[4],
                "model": row[5],
                "createdAt": row[6].isoformat() if row[6] else None,
            })
        return {"success": True, "items": items, "count": len(items)}
    finally:
        cursor.close()
        conn.close()


@app.delete("/api/admin/community/{token_id}")
@limiter.limit("60/minute")
async def admin_delete_community_item(request: Request, token_id: int, x_admin_secret: str = Header(default="")):
    """Delete a community/RWA item by token_id (admin only). Cascades to children."""
    _check_admin(x_admin_secret)
    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        # Fetch the asset URL first so we can also remove the R2 object.
        cursor.execute("SELECT asset_url FROM rwa_tokens WHERE token_id = %s", (token_id,))
        row = cursor.fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Item not found")
        asset_url = row[0]

        cursor.execute("DELETE FROM rwa_tokens WHERE token_id = %s", (token_id,))
        deleted = cursor.rowcount
        conn.commit()

        # Best-effort removal of the stored file from R2.
        try:
            r2_storage.delete_asset(asset_url)
        except Exception as e:
            print(f"⚠️ R2 cleanup skipped: {e}")

        print(f"🗑️ Admin deleted community item #{token_id}")
        return {"success": True, "deleted": deleted, "tokenId": token_id}
    except HTTPException:
        conn.rollback()
        raise
    except Exception as e:
        conn.rollback()
        print(f"❌ Admin delete community error: {str(e)}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        cursor.close()
        conn.close()


@app.post("/api/admin/migrate-r2")
@limiter.limit("3/minute")
async def admin_migrate_to_r2(request: Request, limit: int = 25, x_admin_secret: str = Header(default="")):
    """
    Migrate old temporary asset URLs (CloudFront/WaveSpeed) to permanent R2 storage.
    Re-downloads each still-valid asset, uploads it to R2, and updates asset_url.
    Expired/unreachable assets are skipped. Processes up to `limit` items per call.
    """
    _check_admin(x_admin_secret)
    if not r2_storage.is_configured():
        raise HTTPException(status_code=503, detail="R2 not configured")

    conn = get_db_connection()
    cursor = conn.cursor()
    migrated, skipped = [], []
    try:
        cursor.execute("""
            SELECT token_id, asset_type, asset_url
            FROM rwa_tokens
            WHERE asset_url LIKE %s OR asset_url LIKE %s
            ORDER BY created_at DESC
            LIMIT %s
        """, ('%cloudfront.net%', '%wavespeed%', max(1, min(limit, 100))))
        rows = cursor.fetchall()

        for token_id, asset_type, asset_url in rows:
            new_url = r2_storage.upload_asset(asset_url, asset_type or "image")
            if new_url and new_url.startswith(r2_storage.R2_PUBLIC_URL):
                cursor.execute(
                    "UPDATE rwa_tokens SET asset_url = %s WHERE token_id = %s",
                    (new_url, token_id),
                )
                conn.commit()
                migrated.append({"tokenId": token_id, "url": new_url})
            else:
                skipped.append({"tokenId": token_id, "reason": "expired or unreachable"})

        cursor.execute("""
            SELECT COUNT(*) FROM rwa_tokens
            WHERE asset_url LIKE %s OR asset_url LIKE %s
        """, ('%cloudfront.net%', '%wavespeed%'))
        remaining = cursor.fetchone()[0]

        print(f"🔄 Migration: {len(migrated)} migrated, {len(skipped)} skipped, {remaining} remaining")
        return {
            "success": True,
            "migrated": migrated,
            "skipped": skipped,
            "remaining": remaining,
        }
    except Exception as e:
        conn.rollback()
        print(f"❌ Migration error: {str(e)}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        cursor.close()
        conn.close()


def _redact_secrets(text: str) -> str:
    """Remove the secrets that can end up inside an exception message (Telegram URLs, database URL, API keys)"""
    for name in ("BOT_TOKEN", "DATABASE_URL", "WAVESPEED_API_KEY", "OPENROUTER_API_KEY", "GROQ_API_KEY",
                 "WEBHOOK_SECRET", "CSPR_CLOUD_KEY"):
        value = os.getenv(name, "")
        if len(value) >= 8:
            text = text.replace(value, f"<{name}>")
    return text


@app.exception_handler(StarletteHTTPException)
async def http_exception_with_hidden_internals(request: Request, exc: StarletteHTTPException):
    """A 500 is an unexpected failure: its message (``str(e)`` of the underlying error) can hold internals or secrets,
    so it is logged here and the caller only gets a generic answer. Every other status keeps its own message."""
    if exc.status_code == 500:
        print(f"❌ 500 on {request.url.path}: {_redact_secrets(str(exc.detail))}")
        return JSONResponse(status_code=500, content={"detail": "Internal server error"})
    return await default_http_exception_handler(request, exc)


@app.exception_handler(Exception)
async def general_exception_handler(request: Request, exc: Exception):
    print(f"❌ Unhandled {type(exc).__name__} on {request.url.path}: {_redact_secrets(str(exc))}")
    return JSONResponse(status_code=500, content={"detail": "Internal server error"})

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(
        "main:app",
        host="0.0.0.0",
        port=8000,
        reload=True,
        log_level="info"
    )
