"""
Shared database functions for PostgreSQL (used by bot and webhook)
This allows bot and webhook to share telegram_usernames table
Uses psycopg v3 directly (no SQLAlchemy) for Python 3.14 compatibility
"""
import os
import psycopg
from contextlib import contextmanager

DATABASE_URL = os.getenv("DATABASE_URL")

@contextmanager
def get_pg_connection():
    """Get PostgreSQL connection using psycopg v3"""
    if not DATABASE_URL:
        raise ValueError("DATABASE_URL not configured")
    
    conn = psycopg.connect(DATABASE_URL)
    try:
        yield conn
    finally:
        conn.close()

def store_username_mapping_pg(user_id: int, username: str):
    """Store or update username → user_id mapping in PostgreSQL"""
    if not username or not DATABASE_URL:
        return
    
    clean_username = username.lstrip("@").lower()
    try:
        with get_pg_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("""
                    INSERT INTO telegram_usernames (username, user_id, updated_at)
                    VALUES (%s, %s, NOW())
                    ON CONFLICT (username) 
                    DO UPDATE SET user_id = %s, updated_at = NOW()
                """, (clean_username, user_id, user_id))
                conn.commit()
                print(f"✅ Stored @{clean_username} → {user_id} in PostgreSQL")
    except Exception as e:
        print(f"⚠️ Failed to store in PostgreSQL: {e}")

def get_user_id_by_username_pg(username: str) -> int | None:
    """Get user_id from username from PostgreSQL"""
    if not DATABASE_URL:
        return None
    
    clean_username = username.lstrip("@").lower()
    try:
        with get_pg_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT user_id FROM telegram_usernames WHERE username = %s",
                    (clean_username,)
                )
                result = cur.fetchone()
                return result[0] if result else None
    except Exception as e:
        print(f"⚠️ Failed to query PostgreSQL: {e}")
        return None

def get_tokens_pg(telegram_user_id: int) -> int:
    """Get token balance from PostgreSQL users table"""
    if not DATABASE_URL:
        return 0
    
    try:
        with get_pg_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT tokens FROM users WHERE telegram_user_id = %s",
                    (telegram_user_id,)
                )
                result = cur.fetchone()
                return result[0] if result else 0
    except Exception as e:
        print(f"⚠️ Failed to get tokens from PostgreSQL: {e}")
        return 0

def consume_tokens_pg(telegram_user_id: int, amount: int, admin_username: str = "") -> bool:
    """
    Consume tokens from PostgreSQL. 
    Admin users (by telegram_username match) always pass without consuming.
    Returns True if successful, False if insufficient tokens.
    """
    if not DATABASE_URL:
        return False
    
    try:
        with get_pg_connection() as conn:
            with conn.cursor() as cur:
                # Check if user is admin
                if admin_username:
                    clean_admin = admin_username.lstrip("@").lower()
                    cur.execute(
                        "SELECT telegram_username FROM users WHERE telegram_user_id = %s",
                        (telegram_user_id,)
                    )
                    result = cur.fetchone()
                    if result and result[0] and result[0].lower() == clean_admin:
                        print(f"👑 Admin @{clean_admin} bypass token check")
                        return True
                
                # Get current balance
                cur.execute(
                    "SELECT tokens FROM users WHERE telegram_user_id = %s",
                    (telegram_user_id,)
                )
                result = cur.fetchone()
                if not result or result[0] < amount:
                    print(f"❌ Insufficient tokens: {result[0] if result else 0} < {amount}")
                    return False
                
                # Deduct tokens
                cur.execute(
                    "UPDATE users SET tokens = tokens - %s WHERE telegram_user_id = %s",
                    (amount, telegram_user_id)
                )
                conn.commit()
                print(f"✅ Consumed {amount} tokens from user {telegram_user_id}")
                return True
    except Exception as e:
        print(f"⚠️ Failed to consume tokens from PostgreSQL: {e}")
        return False

def add_tokens_pg(telegram_user_id: int, amount: int) -> int:
    """Add tokens to PostgreSQL users table. Returns new balance.

    If the user has not linked a wallet yet (no row with this telegram_user_id),
    a placeholder row keyed by `telegram:{id}` is created so gifted tokens are
    never lost. When the user later links a real wallet via /verify, those
    tokens are transferred to the real wallet row.
    """
    if not DATABASE_URL:
        return 0
    
    try:
        with get_pg_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("""
                    UPDATE users 
                    SET tokens = tokens + %s, updated_at = NOW()
                    WHERE telegram_user_id = %s
                    RETURNING tokens
                """, (amount, telegram_user_id))
                result = cur.fetchone()

                if result is None:
                    # No wallet-linked row yet — store the gift on a placeholder row.
                    placeholder_wallet = f"telegram:{telegram_user_id}"
                    cur.execute("""
                        INSERT INTO users (wallet_address, tokens, telegram_user_id, telegram_verified)
                        VALUES (%s, %s, %s, FALSE)
                        ON CONFLICT (wallet_address)
                        DO UPDATE SET tokens = users.tokens + EXCLUDED.tokens, updated_at = NOW()
                        RETURNING tokens
                    """, (placeholder_wallet, amount, telegram_user_id))
                    result = cur.fetchone()
                    print(f"🆕 No linked wallet for {telegram_user_id}, stored gift on placeholder row")

                conn.commit()
                new_balance = result[0] if result else 0
                print(f"✅ Added {amount} tokens to user {telegram_user_id}, new balance: {new_balance}")
                return new_balance
    except Exception as e:
        print(f"⚠️ Failed to add tokens to PostgreSQL: {e}")
        return 0


def get_wallet_by_telegram_id_pg(telegram_user_id: int) -> str:
    """
    Get wallet address for a Telegram user from PostgreSQL.
    Returns wallet address or empty string if not found/verified.
    """
    if not DATABASE_URL:
        return ""
    
    try:
        with get_pg_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("""
                    SELECT wallet_address 
                    FROM users 
                    WHERE telegram_user_id = %s 
                      AND telegram_verified = TRUE
                    LIMIT 1
                """, (telegram_user_id,))
                result = cur.fetchone()
                return result[0] if result else ""
    except Exception as e:
        print(f"⚠️ Failed to get wallet from PostgreSQL: {e}")
        return ""


# ============================================================
# USD CREDITS FUNCTIONS (NEW SYSTEM)
# ============================================================

def get_credits_usd_pg(telegram_user_id: int) -> dict:
    """
    Get USD credits balance for a Telegram user.
    Returns dict: {credits_usd: float, tokens: int, total_usd_equivalent: float}
    
    Searches by:
    1. telegram_user_id (direct link)
    2. telegram_verification table (if wallet linked but not yet synced to users)
    """
    if not DATABASE_URL:
        return {"credits_usd": 0.0, "tokens": 0, "total_usd_equivalent": 0.0}
    
    try:
        with get_pg_connection() as conn:
            with conn.cursor() as cur:
                # Try direct search by telegram_user_id first
                cur.execute("""
                    SELECT COALESCE(credits_usd, 0.0), COALESCE(tokens, 0)
                    FROM users 
                    WHERE telegram_user_id = %s
                    ORDER BY credits_usd DESC, updated_at DESC
                    LIMIT 1
                """, (telegram_user_id,))
                result = cur.fetchone()
                
                if result:
                    print(f"✅ Found user via direct telegram_user_id={telegram_user_id}")
                else:
                    print(f"ℹ️ No direct user found for telegram_user_id={telegram_user_id}, trying telegram_verification fallback...")
                
                # If not found, try via telegram_verification table (wallet linked)
                if not result:
                    cur.execute("""
                        SELECT COALESCE(u.credits_usd, 0.0), COALESCE(u.tokens, 0)
                        FROM users u
                        INNER JOIN telegram_verification tv ON u.wallet_address = tv.wallet_address
                        WHERE tv.verified = TRUE AND tv.telegram_user_id = %s
                        ORDER BY u.credits_usd DESC, u.updated_at DESC
                        LIMIT 1
                    """, (telegram_user_id,))
                    result = cur.fetchone()
                    if result:
                        print(f"✅ Found user via telegram_verification fallback for telegram_user_id={telegram_user_id}")
                    else:
                        print(f"⚠️ No user found via either method for telegram_user_id={telegram_user_id}")
                
                if result:
                    # NUMERIC columns come back as Decimal
                    credits_usd, tokens = float(result[0]), int(result[1])
                    # Convert tokens to USD at 1 token = $0.01
                    tokens_usd_equivalent = tokens * 0.01
                    total_usd = credits_usd + tokens_usd_equivalent
                    return {
                        "credits_usd": float(credits_usd),
                        "tokens": int(tokens),
                        "total_usd_equivalent": float(total_usd)
                    }
                else:
                    return {"credits_usd": 0.0, "tokens": 0, "total_usd_equivalent": 0.0}
    except Exception as e:
        print(f"⚠️ Failed to get USD credits from PostgreSQL: {e}")
        import traceback
        traceback.print_exc()
        return {"credits_usd": 0.0, "tokens": 0, "total_usd_equivalent": 0.0}


def consume_credits_usd_pg(telegram_user_id: int, amount_usd: float, admin_username: str = "") -> dict:
    """
    Consume USD credits from user balance. Implements priority:
    1. Deduct from credits_usd first
    2. Fall back to tokens (1 token = $0.01)
    
    Finds the user by telegram_user_id (direct) or via telegram_verification
    (wallet linked but not synced). Uses wallet_address for UPDATEs so it
    works in both cases.
    
    Admin users (by telegram_username match) always pass without consuming.
    
    Returns dict: {
        success: bool,
        message: str,
        credits_usd_remaining: float,
        tokens_remaining: int,
        cost_breakdown: {usd_consumed: float, tokens_consumed: int}
    }
    """
    if not DATABASE_URL:
        return {
            "success": False,
            "message": "Database not configured",
            "credits_usd_remaining": 0.0,
            "tokens_remaining": 0,
            "cost_breakdown": {"usd_consumed": 0.0, "tokens_consumed": 0}
        }
    
    try:
        with get_pg_connection() as conn:
            with conn.cursor() as cur:
                # Check if user is admin
                if admin_username:
                    clean_admin = admin_username.lstrip("@").lower()
                    cur.execute(
                        "SELECT telegram_username FROM users WHERE telegram_user_id = %s",
                        (telegram_user_id,)
                    )
                    result = cur.fetchone()
                    if result and result[0] and result[0].lower() == clean_admin:
                        print(f"👑 Admin @{clean_admin} bypass USD credit check")
                        return {
                            "success": True,
                            "message": "Admin bypass",
                            "credits_usd_remaining": 0.0,
                            "tokens_remaining": 0,
                            "cost_breakdown": {"usd_consumed": 0.0, "tokens_consumed": 0}
                        }
                
                # Get current balance + wallet_address
                # Try direct telegram_user_id first, then fallback to telegram_verification
                # ORDER BY credits_usd DESC to always pick the wallet with the most credits
                # (in case of duplicate rows with the same telegram_user_id)
                cur.execute(
                    "SELECT wallet_address, COALESCE(credits_usd, 0.0), COALESCE(tokens, 0) "
                    "FROM users WHERE telegram_user_id = %s "
                    "ORDER BY credits_usd DESC, updated_at DESC LIMIT 1",
                    (telegram_user_id,)
                )
                result = cur.fetchone()
                
                if not result:
                    # Fallback: find user via telegram_verification (wallet linked but not synced)
                    cur.execute(
                        """SELECT u.wallet_address, COALESCE(u.credits_usd, 0.0), COALESCE(u.tokens, 0)
                           FROM users u
                           INNER JOIN telegram_verification tv ON u.wallet_address = tv.wallet_address
                           WHERE tv.verified = TRUE AND tv.telegram_user_id = %s
                           ORDER BY u.credits_usd DESC, u.updated_at DESC
                           LIMIT 1""",
                        (telegram_user_id,)
                    )
                    result = cur.fetchone()
                
                if not result:
                    return {
                        "success": False,
                        "message": "User not found",
                        "credits_usd_remaining": 0.0,
                        "tokens_remaining": 0,
                        "cost_breakdown": {"usd_consumed": 0.0, "tokens_consumed": 0}
                    }
                
                wallet_address, credits_usd, tokens = result[0], float(result[1]), int(result[2])
                usd_consumed = 0.0
                tokens_consumed = 0
                
                # Priority 1: Deduct from credits_usd
                if credits_usd >= amount_usd:
                    cur.execute(
                        "UPDATE users SET credits_usd = credits_usd - %s WHERE wallet_address = %s",
                        (amount_usd, wallet_address)
                    )
                    usd_consumed = amount_usd
                    remaining_cost = 0.0
                else:
                    # Deduct all USD credits
                    if credits_usd > 0:
                        cur.execute(
                            "UPDATE users SET credits_usd = 0 WHERE wallet_address = %s",
                            (wallet_address,)
                        )
                        usd_consumed = credits_usd
                    
                    # Priority 2: Fall back to tokens (1 token = $0.01)
                    remaining_cost = amount_usd - usd_consumed
                    tokens_needed = int(remaining_cost / 0.01)  # Round up implicitly
                    
                    if tokens >= tokens_needed:
                        cur.execute(
                            "UPDATE users SET tokens = tokens - %s WHERE wallet_address = %s",
                            (tokens_needed, wallet_address)
                        )
                        tokens_consumed = tokens_needed
                        remaining_cost = 0.0
                    else:
                        # Insufficient balance
                        conn.commit()
                        return {
                            "success": False,
                            "message": f"Insufficient balance: need ${amount_usd:.3f}, have ${(credits_usd + tokens*0.01):.3f}",
                            "credits_usd_remaining": float(credits_usd),
                            "tokens_remaining": int(tokens),
                            "cost_breakdown": {"usd_consumed": 0.0, "tokens_consumed": 0}
                        }
                
                conn.commit()
                
                # Get updated balance
                cur.execute(
                    "SELECT COALESCE(credits_usd, 0.0), COALESCE(tokens, 0) FROM users WHERE wallet_address = %s",
                    (wallet_address,)
                )
                updated = cur.fetchone()
                updated_usd, updated_tokens = updated if updated else (0.0, 0)
                
                print(f"✅ Consumed ${usd_consumed:.3f} USD + {tokens_consumed} tokens from user {telegram_user_id} (wallet {wallet_address[:10]}...)")
                
                return {
                    "success": True,
                    "message": "Credit consumed",
                    "credits_usd_remaining": float(updated_usd),
                    "tokens_remaining": int(updated_tokens),
                    "cost_breakdown": {"usd_consumed": usd_consumed, "tokens_consumed": tokens_consumed}
                }
    
    except Exception as e:
        print(f"⚠️ Failed to consume USD credits from PostgreSQL: {e}")
        return {
            "success": False,
            "message": str(e),
            "credits_usd_remaining": 0.0,
            "tokens_remaining": 0,
            "cost_breakdown": {"usd_consumed": 0.0, "tokens_consumed": 0}
        }


def add_credits_usd_pg(telegram_user_id: int, amount_usd: float) -> float:
    """
    Add USD credits to user balance. Returns new balance in USD.
    If user doesn't exist, creates placeholder row.
    """
    if not DATABASE_URL:
        return 0.0
    
    try:
        with get_pg_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("""
                    UPDATE users 
                    SET credits_usd = COALESCE(credits_usd, 0.0) + %s, updated_at = NOW()
                    WHERE telegram_user_id = %s
                    RETURNING credits_usd
                """, (amount_usd, telegram_user_id))
                result = cur.fetchone()
                
                if result is None:
                    # No wallet-linked row yet — store on placeholder row
                    placeholder_wallet = f"telegram:{telegram_user_id}"
                    cur.execute("""
                        INSERT INTO users (wallet_address, credits_usd, telegram_user_id, telegram_verified)
                        VALUES (%s, %s, %s, FALSE)
                        ON CONFLICT (wallet_address)
                        DO UPDATE SET credits_usd = COALESCE(users.credits_usd, 0.0) + EXCLUDED.credits_usd, updated_at = NOW()
                        RETURNING credits_usd
                    """, (placeholder_wallet, amount_usd, telegram_user_id))
                    result = cur.fetchone()
                    print(f"🆕 No linked wallet for {telegram_user_id}, stored USD credits on placeholder row")
                
                conn.commit()
                new_balance = float(result[0]) if result else 0.0
                print(f"✅ Added ${amount_usd:.2f} USD credits to user {telegram_user_id}, new balance: ${new_balance:.2f}")
                return new_balance
    
    except Exception as e:
        print(f"⚠️ Failed to add USD credits to PostgreSQL: {e}")
        return 0.0
