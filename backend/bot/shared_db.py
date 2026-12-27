"""
Shared database functions for PostgreSQL (used by bot and webhook)
This allows bot and webhook to share telegram_usernames table
Uses psycopg v3 directly (no SQLAlchemy) for Python 3.14 compatibility
"""
import os
import psycopg
from contextlib import contextmanager
from decimal import Decimal, ROUND_CEILING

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
    
    Searches by:
    1. users WHERE telegram_user_id = X AND telegram_verified = TRUE
    2. telegram_verification WHERE telegram_user_id = X AND verified = TRUE
    3. users WHERE telegram_user_id = X (any row, even unverified)
    """
    if not DATABASE_URL:
        return ""
    
    try:
        with get_pg_connection() as conn:
            with conn.cursor() as cur:
                # Try direct in users (verified)
                cur.execute("""
                    SELECT wallet_address 
                    FROM users 
                    WHERE telegram_user_id = %s 
                      AND telegram_verified = TRUE
                    LIMIT 1
                """, (telegram_user_id,))
                result = cur.fetchone()
                if result:
                    return result[0]
                
                # Fallback: telegram_verification table
                cur.execute("""
                    SELECT wallet_address 
                    FROM telegram_verification 
                    WHERE telegram_user_id = %s 
                      AND verified = TRUE
                    LIMIT 1
                """, (telegram_user_id,))
                result = cur.fetchone()
                if result:
                    return result[0]
                
                # Last resort: any row in users with this telegram_user_id
                cur.execute("""
                    SELECT wallet_address 
                    FROM users 
                    WHERE telegram_user_id = %s
                    ORDER BY credits_usd DESC, updated_at DESC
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
    
    Finds the user's linked wallet first (via telegram_verification or
    direct telegram_user_id in users), then reads the balance by wallet_address.
    This ensures we always read the correct wallet — the one the user linked.
    """
    if not DATABASE_URL:
        return {"credits_usd": 0.0, "tokens": 0, "total_usd_equivalent": 0.0}
    
    try:
        with get_pg_connection() as conn:
            with conn.cursor() as cur:
                # Step 1: Find the user's linked wallet address
                # Try direct telegram_user_id in users first
                cur.execute("""
                    SELECT wallet_address FROM users 
                    WHERE telegram_user_id = %s AND telegram_verified = TRUE
                    LIMIT 1
                """, (telegram_user_id,))
                result = cur.fetchone()
                
                if result:
                    wallet_address = result[0]
                    print(f"✅ Found linked wallet via users.telegram_user_id={telegram_user_id}: {wallet_address[:10]}...")
                else:
                    # Fallback: find wallet via telegram_verification table
                    cur.execute("""
                        SELECT wallet_address FROM telegram_verification
                        WHERE telegram_user_id = %s AND verified = TRUE
                        LIMIT 1
                    """, (telegram_user_id,))
                    result = cur.fetchone()
                    if result:
                        wallet_address = result[0]
                        print(f"✅ Found linked wallet via telegram_verification for telegram_user_id={telegram_user_id}: {wallet_address[:10]}...")
                    else:
                        # Last resort: any row with this telegram_user_id (even unverified)
                        cur.execute("""
                            SELECT wallet_address FROM users 
                            WHERE telegram_user_id = %s
                            ORDER BY credits_usd DESC, updated_at DESC
                            LIMIT 1
                        """, (telegram_user_id,))
                        result = cur.fetchone()
                        if result:
                            wallet_address = result[0]
                            print(f"⚠️ Found wallet via fallback (unverified) for telegram_user_id={telegram_user_id}: {wallet_address[:10]}...")
                        else:
                            print(f"⚠️ No user found for telegram_user_id={telegram_user_id}")
                            return {"credits_usd": 0.0, "tokens": 0, "total_usd_equivalent": 0.0}
                
                # Step 2: Read the balance by wallet_address
                cur.execute("""
                    SELECT COALESCE(credits_usd, 0.0), COALESCE(tokens, 0)
                    FROM users 
                    WHERE wallet_address = %s
                    LIMIT 1
                """, (wallet_address,))
                result = cur.fetchone()
                
                if result:
                    credits_usd, tokens = float(result[0]), int(result[1])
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


def get_credits_usd_by_wallet(wallet_address: str) -> dict:
    """Get USD credits balance by wallet_address directly. No ambiguity."""
    if not DATABASE_URL or not wallet_address:
        return {"credits_usd": 0.0, "tokens": 0, "total_usd_equivalent": 0.0}
    try:
        with get_pg_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT COALESCE(credits_usd, 0.0), COALESCE(tokens, 0) "
                    "FROM users WHERE wallet_address = %s LIMIT 1",
                    (wallet_address.lower().strip(),)
                )
                result = cur.fetchone()
                if result:
                    credits_usd, tokens = float(result[0]), int(result[1])
                    return {"credits_usd": credits_usd, "tokens": tokens,
                            "total_usd_equivalent": credits_usd + tokens * 0.01}
                return {"credits_usd": 0.0, "tokens": 0, "total_usd_equivalent": 0.0}
    except Exception as e:
        print(f"⚠️ Failed to get USD credits by wallet: {e}")
        return {"credits_usd": 0.0, "tokens": 0, "total_usd_equivalent": 0.0}


def consume_credits_usd_by_wallet(wallet_address: str, amount_usd: float, admin_username: str = "") -> dict:
    """Consume USD credits by wallet_address directly. No ambiguity."""
    if not DATABASE_URL or not wallet_address:
        return {"success": False, "message": "No wallet", "credits_usd_remaining": 0.0,
                "tokens_remaining": 0, "cost_breakdown": {"usd_consumed": 0.0, "tokens_consumed": 0}}
    wallet = wallet_address.lower().strip()
    try:
        with get_pg_connection() as conn:
            with conn.cursor() as cur:
                # Admin bypass
                if admin_username:
                    clean_admin = admin_username.lstrip("@").lower()
                    cur.execute("SELECT telegram_username FROM users WHERE wallet_address = %s", (wallet,))
                    row = cur.fetchone()
                    if row and row[0] and row[0].lower() == clean_admin:
                        print(f"👑 Admin @{clean_admin} bypass")
                        return {"success": True, "message": "Admin bypass", "credits_usd_remaining": 0.0,
                                "tokens_remaining": 0, "cost_breakdown": {"usd_consumed": 0.0, "tokens_consumed": 0}}

                cur.execute(
                    "SELECT COALESCE(credits_usd, 0.0), COALESCE(tokens, 0) FROM users WHERE wallet_address = %s LIMIT 1",
                    (wallet,)
                )
                result = cur.fetchone()
                if not result:
                    return {"success": False, "message": "Wallet not found", "credits_usd_remaining": 0.0,
                            "tokens_remaining": 0, "cost_breakdown": {"usd_consumed": 0.0, "tokens_consumed": 0}}

                credits_usd, tokens = Decimal(str(result[0] or 0)), int(result[1] or 0)
                cost = Decimal(str(amount_usd))
                token_usd = Decimal("0.01")

                if credits_usd + Decimal(tokens) * token_usd < cost:
                    conn.commit()
                    return {"success": False, "message": "Insufficient balance",
                            "credits_usd_remaining": float(credits_usd), "tokens_remaining": int(tokens),
                            "cost_breakdown": {"usd_consumed": 0.0, "tokens_consumed": 0}}

                credits_to_use = min(cost, credits_usd)
                remaining = cost - credits_to_use
                tokens_consumed = 0
                refund = Decimal(0)
                if remaining > 0:
                    # Tokens are integers: round up, then give the excess back as credits
                    tokens_consumed = int((remaining / token_usd).to_integral_value(rounding=ROUND_CEILING))
                    refund = Decimal(tokens_consumed) * token_usd - remaining

                net_credits = credits_to_use - refund
                if net_credits != 0:
                    cur.execute("UPDATE users SET credits_usd = COALESCE(credits_usd, 0) - %s WHERE wallet_address = %s",
                                (net_credits, wallet))
                if tokens_consumed > 0:
                    cur.execute("UPDATE users SET tokens = tokens - %s WHERE wallet_address = %s",
                                (tokens_consumed, wallet))
                usd_consumed = float(credits_to_use)

                conn.commit()
                cur.execute("SELECT COALESCE(credits_usd, 0.0), COALESCE(tokens, 0) FROM users WHERE wallet_address = %s", (wallet,))
                updated = cur.fetchone()
                print(f"✅ Consumed ${usd_consumed:.3f} USD + {tokens_consumed} tokens from wallet {wallet[:10]}...")
                return {"success": True, "message": "Credit consumed",
                        "credits_usd_remaining": float(updated[0] if updated else 0.0),
                        "tokens_remaining": int(updated[1] if updated else 0),
                        "cost_breakdown": {"usd_consumed": usd_consumed, "tokens_consumed": tokens_consumed}}
    except Exception as e:
        print(f"⚠️ Failed to consume USD credits by wallet: {e}")
        return {"success": False, "message": str(e), "credits_usd_remaining": 0.0,
                "tokens_remaining": 0, "cost_breakdown": {"usd_consumed": 0.0, "tokens_consumed": 0}}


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
                
                # Step 1: Find the user's linked wallet address
                # Try direct telegram_user_id in users first (verified)
                cur.execute(
                    "SELECT wallet_address FROM users "
                    "WHERE telegram_user_id = %s AND telegram_verified = TRUE "
                    "LIMIT 1",
                    (telegram_user_id,)
                )
                row = cur.fetchone()
                
                if row:
                    wallet_address = row[0]
                else:
                    # Fallback: find wallet via telegram_verification table
                    cur.execute(
                        "SELECT wallet_address FROM telegram_verification "
                        "WHERE telegram_user_id = %s AND verified = TRUE "
                        "LIMIT 1",
                        (telegram_user_id,)
                    )
                    row = cur.fetchone()
                    if row:
                        wallet_address = row[0]
                    else:
                        # Last resort: any row with this telegram_user_id
                        cur.execute(
                            "SELECT wallet_address FROM users "
                            "WHERE telegram_user_id = %s "
                            "ORDER BY credits_usd DESC, updated_at DESC LIMIT 1",
                            (telegram_user_id,)
                        )
                        row = cur.fetchone()
                        if not row:
                            return {
                                "success": False,
                                "message": "User not found",
                                "credits_usd_remaining": 0.0,
                                "tokens_remaining": 0,
                                "cost_breakdown": {"usd_consumed": 0.0, "tokens_consumed": 0}
                            }
                        wallet_address = row[0]
                
                # Step 2: Read the balance by wallet_address
                cur.execute(
                    "SELECT COALESCE(credits_usd, 0.0), COALESCE(tokens, 0) "
                    "FROM users WHERE wallet_address = %s LIMIT 1",
                    (wallet_address,)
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
                
                credits_usd, tokens = Decimal(str(result[0] or 0)), int(result[1] or 0)
                cost = Decimal(str(amount_usd))
                tokens_as_usd = Decimal(tokens) * Decimal("0.01")

                if credits_usd + tokens_as_usd < cost:
                    conn.commit()
                    return {
                        "success": False,
                        "message": f"Insufficient balance: need ${amount_usd:.3f}, have ${float(credits_usd + tokens_as_usd):.3f}",
                        "credits_usd_remaining": float(credits_usd),
                        "tokens_remaining": int(tokens),
                        "cost_breakdown": {"usd_consumed": 0.0, "tokens_consumed": 0}
                    }

                credits_to_use = min(cost, credits_usd)
                remaining = cost - credits_to_use
                tokens_consumed = 0
                refund = Decimal(0)
                if remaining > 0:
                    # Tokens are integers: round up, then give the excess back as credits
                    tokens_consumed = int((remaining / Decimal("0.01")).to_integral_value(rounding=ROUND_CEILING))
                    refund = Decimal(tokens_consumed) * Decimal("0.01") - remaining

                net_credits = credits_to_use - refund
                if net_credits != 0:
                    cur.execute(
                        "UPDATE users SET credits_usd = COALESCE(credits_usd, 0) - %s WHERE wallet_address = %s",
                        (net_credits, wallet_address)
                    )
                if tokens_consumed > 0:
                    cur.execute(
                        "UPDATE users SET tokens = tokens - %s WHERE wallet_address = %s",
                        (tokens_consumed, wallet_address)
                    )
                usd_consumed = float(credits_to_use)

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


def get_llm_pref_pg(telegram_user_id: int) -> str | None:
    """Return the persisted /llm choice ('free' or 'trappy') for a Telegram user, if any."""
    if not DATABASE_URL:
        return None
    try:
        with get_pg_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("CREATE TABLE IF NOT EXISTS bot_prefs ("
                            "telegram_user_id BIGINT PRIMARY KEY, llm_agent TEXT NOT NULL)")
                cur.execute("SELECT llm_agent FROM bot_prefs WHERE telegram_user_id = %s", (telegram_user_id,))
                row = cur.fetchone()
                conn.commit()
                return row[0] if row else None
    except Exception as e:
        print(f"⚠️ Failed to read LLM preference: {e}")
        return None


def set_llm_pref_pg(telegram_user_id: int, llm_agent: str) -> None:
    """Persist the /llm choice so it survives bot restarts."""
    if not DATABASE_URL:
        return
    try:
        with get_pg_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("CREATE TABLE IF NOT EXISTS bot_prefs ("
                            "telegram_user_id BIGINT PRIMARY KEY, llm_agent TEXT NOT NULL)")
                cur.execute("INSERT INTO bot_prefs (telegram_user_id, llm_agent) VALUES (%s, %s) "
                            "ON CONFLICT (telegram_user_id) DO UPDATE SET llm_agent = EXCLUDED.llm_agent",
                            (telegram_user_id, llm_agent))
                conn.commit()
    except Exception as e:
        print(f"⚠️ Failed to save LLM preference: {e}")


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
