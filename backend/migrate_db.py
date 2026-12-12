"""
Database migration script for Render deployment.
Creates crypto_news table if it doesn't exist.
Called automatically by Procfile 'release' command.
"""
import psycopg2
import os
import sys

def migrate_database():
    """Run database migrations."""
    DATABASE_URL = os.environ.get("DATABASE_URL")
    
    if not DATABASE_URL:
        print("❌ DATABASE_URL environment variable not set")
        sys.exit(1)
    
    try:
        print("🔌 Connecting to database...")
        conn = psycopg2.connect(DATABASE_URL)
        conn.autocommit = True
        cur = conn.cursor()
        
        # Check if crypto_news table exists
        cur.execute("""
            SELECT EXISTS (
                SELECT FROM information_schema.tables 
                WHERE table_name = 'crypto_news'
            )
        """)
        table_exists = cur.fetchone()[0]
        
        if table_exists:
            print("✅ crypto_news table already exists - skipping migration")
        else:
            print("📊 Creating crypto_news table...")
            
            # Read and execute schema (Render-compatible version without vector extension)
            schema_file = "news-schema-render.sql" if os.path.exists("news-schema-render.sql") else "news-schema.sql"
            with open(schema_file, "r", encoding="utf-8") as f:
                sql_schema = f.read()
            
            cur.execute(sql_schema)
            
            # Verify creation
            cur.execute("""
                SELECT COUNT(*) FROM information_schema.columns 
                WHERE table_name = 'crypto_news'
            """)
            column_count = cur.fetchone()[0]
            
            print(f"✅ crypto_news table created with {column_count} columns")
        
        # Migration: Add USD credits system
        print("📊 Checking USD credits schema...")
        
        # Check if credits_usd column exists
        cur.execute("""
            SELECT EXISTS (
                SELECT FROM information_schema.columns 
                WHERE table_name = 'users' AND column_name = 'credits_usd'
            )
        """)
        credits_col_exists = cur.fetchone()[0]
        
        if not credits_col_exists:
            print("📊 Adding USD credits columns to users table...")
            cur.execute("""
                ALTER TABLE users 
                ADD COLUMN credits_usd NUMERIC(10, 2) DEFAULT 0
            """)
            cur.execute("""
                CREATE INDEX IF NOT EXISTS idx_users_credits ON users(credits_usd)
            """)
            print("✅ Added credits_usd to users table")
        else:
            print("✅ credits_usd column already exists")
        
        # Add USD columns to payments table
        cur.execute("""
            SELECT EXISTS (
                SELECT FROM information_schema.columns 
                WHERE table_name = 'payments' AND column_name = 'amount_usd'
            )
        """)
        payment_usd_exists = cur.fetchone()[0]
        
        if not payment_usd_exists:
            print("📊 Adding USD columns to payments table...")
            cur.execute("""
                ALTER TABLE payments 
                ADD COLUMN amount_usd NUMERIC(10, 2) DEFAULT NULL
            """)
            cur.execute("""
                ALTER TABLE payments 
                ADD COLUMN credits_purchased NUMERIC(10, 2) DEFAULT NULL
            """)
            print("✅ Added USD columns to payments table")
        else:
            print("✅ payments table already has USD columns")
        
        # Add cost_usd to generations table
        cur.execute("""
            SELECT EXISTS (
                SELECT FROM information_schema.columns 
                WHERE table_name = 'generations' AND column_name = 'cost_usd'
            )
        """)
        gen_usd_exists = cur.fetchone()[0]
        
        if not gen_usd_exists:
            print("📊 Adding cost_usd column to generations table...")
            cur.execute("""
                ALTER TABLE generations 
                ADD COLUMN cost_usd NUMERIC(10, 2) DEFAULT NULL
            """)
            print("✅ Added cost_usd to generations table")
        else:
            print("✅ generations table already has cost_usd column")
        
        cur.close()
        conn.close()
        
        print("✅ Database migration complete!")
        return 0
        
    except Exception as e:
        print(f"❌ Migration error: {e}")
        import traceback
        traceback.print_exc()
        return 1

if __name__ == "__main__":
    sys.exit(migrate_database())
