"""
Database operations for TrappistAI
Uses SQLAlchemy with SQLite for testing
"""
import os
from decimal import Decimal, ROUND_CEILING
from sqlalchemy import create_engine, text
from sqlalchemy.pool import StaticPool
from dotenv import load_dotenv
import asyncpg

load_dotenv()

DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./trappistai.db")

TOKEN_USD = Decimal("0.01")  # 1 legacy token = $0.01

# Create engine
if DATABASE_URL.startswith("sqlite"):
    engine = create_engine(
        DATABASE_URL,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool
    )
else:
    engine = create_engine(
        DATABASE_URL,
        pool_pre_ping=True,
        pool_size=10,
        max_overflow=20
    )


# Asyncpg pool for news fetcher (PostgreSQL only)
_asyncpg_pool = None

async def get_db_pool():
    """Get asyncpg connection pool for async operations (news fetcher)."""
    global _asyncpg_pool
    
    if DATABASE_URL.startswith("sqlite"):
        # SQLite not supported for async pool
        raise RuntimeError("News fetcher requires PostgreSQL DATABASE_URL")
    
    if _asyncpg_pool is None:
        _asyncpg_pool = await asyncpg.create_pool(
            DATABASE_URL,
            min_size=2,
            max_size=10,
            command_timeout=60
        )
    
    return _asyncpg_pool

def get_db_session():
    """Get database connection"""
    return engine.connect()


async def get_user_balance(wallet_address: str) -> int:
    """Get user's token balance"""
    # Normalize to lowercase
    wallet_normalized = wallet_address.lower().strip()
    with engine.connect() as conn:
        result = conn.execute(
            text("SELECT tokens FROM users WHERE wallet_address = :wallet LIMIT 1"),
            {"wallet": wallet_normalized}
        )
        row = result.fetchone()
        return row[0] if row else 0


async def consume_user_tokens(wallet_address: str, tokens: int, gen_type: str, prompt: str) -> bool:
    """
    Consume tokens for generation
    Returns True if successful, False if insufficient balance
    """
    # Normalize to lowercase
    wallet_normalized = wallet_address.lower().strip()
    
    with engine.connect() as conn:
        # Start transaction
        trans = conn.begin()
        
        try:
            # Check balance
            result = conn.execute(
                text("SELECT tokens FROM users WHERE wallet_address = :wallet LIMIT 1"),
                {"wallet": wallet_normalized}
            )
            row = result.fetchone()
            current_tokens = row[0] if row else 0
            
            if current_tokens < tokens:
                trans.rollback()
                return False
            
            # Deduct tokens
            conn.execute(
                text("""
                    UPDATE users 
                    SET tokens = tokens - :tokens, updated_at = CURRENT_TIMESTAMP 
                    WHERE wallet_address = :wallet
                """),
                {"tokens": tokens, "wallet": wallet_normalized}
            )
            
            # Log generation
            conn.execute(
                text("""
                    INSERT INTO generations (wallet_address, type, prompt, tokens_spent)
                    VALUES (:wallet, :type, :prompt, :tokens)
                """),
                {
                    "wallet": wallet_normalized,
                    "type": gen_type,
                    "prompt": prompt[:500],  # Limit prompt length
                    "tokens": tokens
                }
            )
            
            trans.commit()
            return True
            
        except Exception as e:
            trans.rollback()
            print(f"[DB] Error consuming tokens: {e}")
            return False


async def get_user_credits_usd_balance(wallet_address: str) -> float:
    """Get user's USD credits balance (credits_usd + tokens converted to USD)."""
    wallet_normalized = wallet_address.lower().strip()
    with engine.connect() as conn:
        result = conn.execute(
            text("SELECT COALESCE(credits_usd, 0.0), COALESCE(tokens, 0) "
                 "FROM users WHERE wallet_address = :wallet LIMIT 1"),
            {"wallet": wallet_normalized}
        )
        row = result.fetchone()
        if not row:
            return 0.0
        credits_usd = float(row[0]) if row[0] else 0.0
        tokens = int(row[1]) if row[1] else 0
        return credits_usd + (tokens * 0.01)


async def consume_user_credits_usd(wallet_address: str, amount_usd: float, gen_type: str, prompt: str) -> bool:
    """
    Consume USD credits for generation. Supports decimals (e.g. $0.005).
    Deducts from credits_usd first, then falls back to tokens (1 token = $0.01).
    Returns True if successful, False if insufficient balance.
    """
    wallet_normalized = wallet_address.lower().strip()

    with engine.connect() as conn:
        trans = conn.begin()
        try:
            result = conn.execute(
                text("SELECT COALESCE(credits_usd, 0.0), COALESCE(tokens, 0) "
                     "FROM users WHERE wallet_address = :wallet LIMIT 1"),
                {"wallet": wallet_normalized}
            )
            row = result.fetchone()
            if not row:
                trans.rollback()
                return False

            credits_usd = Decimal(str(row[0] or 0))
            tokens = int(row[1]) if row[1] else 0
            cost = Decimal(str(amount_usd))
            tokens_as_usd = Decimal(tokens) * TOKEN_USD

            if credits_usd + tokens_as_usd < cost:
                trans.rollback()
                return False

            credits_to_use = min(cost, credits_usd)
            remaining = cost - credits_to_use
            tokens_used = 0
            refund = Decimal(0)
            if remaining > 0:
                # Tokens are integers: round up, then give the excess back as credits
                tokens_used = int((remaining / TOKEN_USD).to_integral_value(rounding=ROUND_CEILING))
                refund = Decimal(tokens_used) * TOKEN_USD - remaining

            net_credits = credits_to_use - refund
            if net_credits != 0:
                conn.execute(
                    text("UPDATE users SET credits_usd = COALESCE(credits_usd, 0) - :amount, "
                         "updated_at = CURRENT_TIMESTAMP WHERE wallet_address = :wallet"),
                    {"amount": net_credits, "wallet": wallet_normalized}
                )
            if tokens_used > 0:
                conn.execute(
                    text("UPDATE users SET tokens = tokens - :tokens, "
                         "updated_at = CURRENT_TIMESTAMP WHERE wallet_address = :wallet"),
                    {"tokens": tokens_used, "wallet": wallet_normalized}
                )

            # Log generation
            conn.execute(
                text("INSERT INTO generations (wallet_address, type, prompt, tokens_spent) "
                     "VALUES (:wallet, :type, :prompt, :tokens)"),
                {"wallet": wallet_normalized, "type": gen_type,
                 "prompt": prompt[:500], "tokens": tokens_used}
            )

            trans.commit()
            return True

        except Exception as e:
            trans.rollback()
            print(f"[DB] Error consuming USD credits: {e}")
            return False


async def process_payment(wallet_address: str, tx_hash: str, amount_cspr: float, tokens: int, package_name: str) -> bool:
    """
    Process payment: save payment record and credit tokens
    Returns True if successful, False if already processed
    """
    with engine.connect() as conn:
        trans = conn.begin()
        
        try:
            # Check if already processed
            result = conn.execute(
                text("SELECT id FROM payments WHERE transaction_hash = :tx LIMIT 1"),
                {"tx": tx_hash}
            )
            if result.fetchone():
                trans.rollback()
                return False  # Already processed
            
            # Save payment
            conn.execute(
                text("""
                    INSERT INTO payments 
                    (wallet_address, amount_cspr, tokens_purchased, package_name, transaction_hash, network, status, confirmed_at)
                    VALUES (:wallet, :amount, :tokens, :package, :tx, 'mainnet', 'confirmed', CURRENT_TIMESTAMP)
                """),
                {
                    "wallet": wallet_address,
                    "amount": amount_cspr,
                    "tokens": tokens,
                    "package": package_name,
                    "tx": tx_hash
                }
            )
            
            # Credit tokens
            conn.execute(
                text("""
                    INSERT INTO users (wallet_address, tokens, created_at, updated_at)
                    VALUES (:wallet, :tokens, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
                    ON CONFLICT (wallet_address)
                    DO UPDATE SET 
                        tokens = users.tokens + :tokens,
                        updated_at = CURRENT_TIMESTAMP
                """),
                {"wallet": wallet_address, "tokens": tokens}
            )
            
            trans.commit()
            return True
            
        except Exception as e:
            trans.rollback()
            print(f"[DB] Error processing payment: {e}")
            return False


async def process_payment_manual(wallet_address: str, tx_hash: str, amount_cspr: float, tokens: int, package_name: str):
    """Manual payment processing (same as process_payment but raises exceptions)"""
    # Normalize to lowercase
    wallet_normalized = wallet_address.lower().strip()
    tx_normalized = tx_hash.lower().strip()
    
    with engine.connect() as conn:
        trans = conn.begin()
        
        try:
            # Check if already processed
            result = conn.execute(
                text("SELECT id FROM payments WHERE transaction_hash = :tx LIMIT 1"),
                {"tx": tx_normalized}
            )
            if result.fetchone():
                trans.rollback()
                raise Exception("Payment already processed")
            
            # Save payment
            conn.execute(
                text("""
                    INSERT INTO payments 
                    (wallet_address, amount_cspr, tokens_purchased, package_name, transaction_hash, network, status, confirmed_at)
                    VALUES (:wallet, :amount, :tokens, :package, :tx, 'mainnet', 'confirmed', CURRENT_TIMESTAMP)
                """),
                {
                    "wallet": wallet_normalized,
                    "amount": amount_cspr,
                    "tokens": tokens,
                    "package": package_name,
                    "tx": tx_normalized
                }
            )
            
            # Credit tokens
            conn.execute(
                text("""
                    INSERT INTO users (wallet_address, tokens, created_at, updated_at)
                    VALUES (:wallet, :tokens, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
                    ON CONFLICT (wallet_address)
                    DO UPDATE SET 
                        tokens = users.tokens + :tokens,
                        updated_at = CURRENT_TIMESTAMP
                """),
                {"wallet": wallet_normalized, "tokens": tokens}
            )
            
            # Read back telegram link + new balance for notification
            info = conn.execute(
                text("""
                    SELECT telegram_user_id, telegram_verified, tokens
                    FROM users WHERE wallet_address = :wallet LIMIT 1
                """),
                {"wallet": wallet_normalized}
            ).fetchone()
            
            trans.commit()
            
            # Notify the user on Telegram if their account is linked (best-effort)
            if info and info[0] and info[1]:
                await _notify_telegram_topup(info[0], tokens, info[2])
            
        except Exception as e:
            trans.rollback()
            raise e


async def _notify_telegram_topup(telegram_user_id: int, tokens_added: int, new_balance: int):
    """Send a 'credits received' message to the user on Telegram. Best-effort."""
    bot_token = os.getenv("BOT_TOKEN", "")
    if not bot_token:
        print("⚠️ BOT_TOKEN not set — skipping Telegram top-up notification")
        return
    try:
        import httpx
        message = (
            "✅ *Credits received!*\n\n"
            f"💎 *+{tokens_added} tokens* added to your account\n"
            f"💰 New balance: *{new_balance} tokens*\n\n"
            "🖼 `/image your prompt` — generate AI images\n"
            "🎵 `/music` — create custom songs\n"
            "🧊 `/3d` — turn images into 3D models"
        )
        async with httpx.AsyncClient(timeout=5.0) as client:
            await client.post(
                f"https://api.telegram.org/bot{bot_token}/sendMessage",
                json={
                    "chat_id": telegram_user_id,
                    "text": message,
                    "parse_mode": "Markdown",
                    "disable_web_page_preview": True,
                },
            )
        print(f"✅ Notified Telegram user {telegram_user_id}: +{tokens_added} tokens")
    except Exception as e:
        print(f"⚠️ Could not send Telegram top-up notification: {e}")


async def get_payment_history(wallet_address: str) -> list:
    """Get user's payment history"""
    # Normalize to lowercase
    wallet_normalized = wallet_address.lower().strip()
    
    with engine.connect() as conn:
        result = conn.execute(
            text("""
                SELECT 
                    id, amount_cspr, tokens_purchased, package_name, 
                    transaction_hash, status, confirmed_at
                FROM payments 
                WHERE wallet_address = :wallet 
                ORDER BY confirmed_at DESC
                LIMIT 50
            """),
            {"wallet": wallet_normalized}
        )
        
        payments = []
        for row in result:
            payments.append({
                "id": row[0],
                "amount_cspr": float(row[1]),
                "tokens_purchased": row[2],
                "package_name": row[3],
                "transaction_hash": row[4],
                "status": row[5],
                "confirmed_at": row[6].isoformat() if row[6] else None
            })
        
        return payments


# ============================================================================
# USD CREDITS SYSTEM (NEW — 2026-12-04)
# ============================================================================
# Parallel system: users have both `tokens` (old) and `credits_usd` (new).
# When consuming credits, deduct from credits_usd first. If exhausted, fall
# back to tokens (converted at 1 token = $0.01).
# ============================================================================

async def get_user_credits_usd(wallet_address: str) -> dict:
    """
    Get user's credit balance (USD credits + remaining tokens converted to USD).
    Returns:
    {
        "credits_usd": float,     # USD credits balance
        "tokens": int,            # Legacy tokens (may be 0)
        "total_usd": float,       # credits_usd + (tokens * 0.01)
        "has_usd_credits": bool   # True if credits_usd > 0
    }
    """
    try:
        wallet_normalized = wallet_address.lower().strip()
        with engine.connect() as conn:
            # First, check if credits_usd column exists
            try:
                col_check = conn.execute(
                    text("""
                        SELECT EXISTS (
                            SELECT FROM information_schema.columns 
                            WHERE table_name = 'users' AND column_name = 'credits_usd'
                        )
                    """)
                )
                col_exists = col_check.fetchone()[0]
            except Exception as e:
                print(f"⚠️ Could not check column existence: {e} - assuming column doesn't exist")
                col_exists = False
            
            if col_exists:
                # credits_usd column exists, use full query
                try:
                    result = conn.execute(
                        text("""
                            SELECT 
                                COALESCE(credits_usd, 0.0) as credits_usd,
                                COALESCE(tokens, 0) as tokens
                            FROM users 
                            WHERE wallet_address = :wallet 
                            LIMIT 1
                        """),
                        {"wallet": wallet_normalized}
                    )
                    row = result.fetchone()
                    if not row:
                        return {
                            "credits_usd": 0.0,
                            "tokens": 0,
                            "total_usd": 0.0,
                            "has_usd_credits": False
                        }
                    
                    credits_usd = float(row[0]) if row[0] else 0.0
                    tokens = int(row[1]) if row[1] else 0
                    total_usd = credits_usd + (tokens * 0.01)
                    
                    return {
                        "credits_usd": credits_usd,
                        "tokens": tokens,
                        "total_usd": total_usd,
                        "has_usd_credits": credits_usd > 0
                    }
                except Exception as e:
                    print(f"⚠️ Error querying with credits_usd: {e} - falling back to tokens only")
                    # Fall through to tokens-only query
            
            # Fallback: use tokens-only query (column doesn't exist or error occurred)
            # Create a new connection to reset transaction state if needed
            with engine.connect() as conn2:
                try:
                    result = conn2.execute(
                        text("SELECT COALESCE(tokens, 0) as tokens FROM users WHERE wallet_address = :wallet LIMIT 1"),
                        {"wallet": wallet_normalized}
                    )
                    row = result.fetchone()
                    tokens = int(row[0]) if row else 0
                    total_usd = tokens * 0.01
                    
                    return {
                        "credits_usd": 0.0,
                        "tokens": tokens,
                        "total_usd": total_usd,
                        "has_usd_credits": False
                    }
                except Exception as e:
                    print(f"⚠️ Fallback query also failed: {e}")
                    # Last resort: return zero balance
                    return {
                        "credits_usd": 0.0,
                        "tokens": 0,
                        "total_usd": 0.0,
                        "has_usd_credits": False
                    }
                    
    except Exception as e:
        print(f"❌ Error in get_user_credits_usd: {e}")
        import traceback
        traceback.print_exc()
        # Return safe default instead of raising
        return {
            "credits_usd": 0.0,
            "tokens": 0,
            "total_usd": 0.0,
            "has_usd_credits": False
        }


async def add_credits_usd(wallet_address: str, amount_usd: float) -> float:
    """
    Add USD credits to user account.
    Returns the new credit balance.
    """
    wallet_normalized = wallet_address.lower().strip()
    with engine.connect() as conn:
        trans = conn.begin()
        try:
            # Ensure user exists
            conn.execute(
                text("""
                    INSERT INTO users (wallet_address, credits_usd, created_at, updated_at)
                    VALUES (:wallet, :amount, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
                    ON CONFLICT (wallet_address)
                    DO UPDATE SET 
                        credits_usd = users.credits_usd + :amount,
                        updated_at = CURRENT_TIMESTAMP
                """),
                {"wallet": wallet_normalized, "amount": amount_usd}
            )
            
            # Read back new balance
            result = conn.execute(
                text("SELECT credits_usd FROM users WHERE wallet_address = :wallet LIMIT 1"),
                {"wallet": wallet_normalized}
            )
            row = result.fetchone()
            new_balance = float(row[0]) if row else 0.0
            
            trans.commit()
            return new_balance
        except Exception as e:
            trans.rollback()
            print(f"[DB] Error adding credits: {e}")
            raise


async def consume_credits_usd(wallet_address: str, cost_usd: float, gen_type: str, prompt: str) -> bool:
    """
    Consume USD credits for generation.
    Strategy:
      1. Try to deduct from credits_usd first
      2. If insufficient, fall back to tokens (1 token = $0.01)
      3. If still insufficient, return False
    
    Returns True if successful, False if insufficient balance.
    """
    wallet_normalized = wallet_address.lower().strip()
    with engine.connect() as conn:
        trans = conn.begin()
        try:
            # Get current balance
            result = conn.execute(
                text("""
                    SELECT 
                        COALESCE(credits_usd, 0.0) as credits_usd,
                        COALESCE(tokens, 0) as tokens
                    FROM users 
                    WHERE wallet_address = :wallet 
                    LIMIT 1
                """),
                {"wallet": wallet_normalized}
            )
            row = result.fetchone()
            if not row:
                trans.rollback()
                return False
            
            credits_usd = Decimal(str(row[0] or 0))
            tokens = int(row[1] or 0)
            cost = Decimal(str(cost_usd))

            if credits_usd + Decimal(tokens) * TOKEN_USD < cost:
                trans.rollback()
                return False

            credits_to_use = min(cost, credits_usd)
            remaining_cost = cost - credits_to_use
            tokens_to_use = 0
            refund = Decimal(0)
            if remaining_cost > 0:
                # Tokens are integers: round up, then give the excess back as credits
                tokens_to_use = int((remaining_cost / TOKEN_USD).to_integral_value(rounding=ROUND_CEILING))
                refund = Decimal(tokens_to_use) * TOKEN_USD - remaining_cost

            net_credits = credits_to_use - refund
            if net_credits != 0:
                conn.execute(
                    text("""
                        UPDATE users 
                        SET credits_usd = credits_usd - :amount,
                            updated_at = CURRENT_TIMESTAMP
                        WHERE wallet_address = :wallet
                    """),
                    {"amount": net_credits, "wallet": wallet_normalized}
                )

            if tokens_to_use > 0:
                conn.execute(
                    text("""
                        UPDATE users 
                        SET tokens = tokens - :tokens,
                            updated_at = CURRENT_TIMESTAMP
                        WHERE wallet_address = :wallet
                    """),
                    {"tokens": tokens_to_use, "wallet": wallet_normalized}
                )

            # Log generation
            conn.execute(
                text("""
                    INSERT INTO generations (wallet_address, type, prompt, tokens_spent, cost_usd)
                    VALUES (:wallet, :type, :prompt, :tokens, :cost_usd)
                """),
                {
                    "wallet": wallet_normalized,
                    "type": gen_type,
                    "prompt": prompt[:500] if prompt else "",
                    "tokens": tokens_to_use,
                    "cost_usd": cost_usd
                }
            )
            
            trans.commit()
            return True
        except Exception as e:
            trans.rollback()
            print(f"[DB] Error consuming credits: {e}")
            raise


async def process_payment_usd(wallet_address: str, tx_hash: str, amount_cspr: float, amount_usd: float, package_name: str) -> bool:
    """
    Process payment: save payment record and credit USD credits.
    Returns True if successful, False if already processed.
    """
    wallet_normalized = wallet_address.lower().strip()
    tx_normalized = tx_hash.lower().strip()
    
    with engine.connect() as conn:
        trans = conn.begin()
        try:
            # Check if already processed
            result = conn.execute(
                text("SELECT id FROM payments WHERE transaction_hash = :tx LIMIT 1"),
                {"tx": tx_normalized}
            )
            if result.fetchone():
                trans.rollback()
                return False  # Already processed
            
            # Save payment
            conn.execute(
                text("""
                    INSERT INTO payments 
                    (wallet_address, amount_cspr, amount_usd, credits_purchased, tokens_purchased, package_name, transaction_hash, network, status, confirmed_at)
                    VALUES (:wallet, :amount_cspr, :amount_usd, :credits, 0, :package, :tx, 'mainnet', 'confirmed', CURRENT_TIMESTAMP)
                """),
                {
                    "wallet": wallet_normalized,
                    "amount_cspr": amount_cspr,
                    "amount_usd": amount_usd,
                    "credits": amount_usd,
                    "package": package_name,
                    "tx": tx_normalized
                }
            )
            
            # Credit USD credits
            conn.execute(
                text("""
                    INSERT INTO users (wallet_address, credits_usd, created_at, updated_at)
                    VALUES (:wallet, :amount, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
                    ON CONFLICT (wallet_address)
                    DO UPDATE SET 
                        credits_usd = users.credits_usd + :amount,
                        updated_at = CURRENT_TIMESTAMP
                """),
                {"wallet": wallet_normalized, "amount": amount_usd}
            )
            
            trans.commit()
            return True
        except Exception as e:
            trans.rollback()
            print(f"[DB] Error processing USD payment: {e}")
            raise


if __name__ == "__main__":
    """Test database connection"""
    print("Testing database connection...")
    try:
        with engine.connect() as conn:
            result = conn.execute(text("SELECT 1"))
            print("✅ Database connection successful!")
    except Exception as e:
        print(f"❌ Database connection failed: {e}")
