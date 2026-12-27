-- Migration: Add USD credits system alongside existing token system
-- Allows for gradual migration from tokens to USD credits
-- Date: 2026-12-04

-- Add credits_usd column to users table
ALTER TABLE users 
ADD COLUMN IF NOT EXISTS credits_usd NUMERIC(14, 6) DEFAULT 0;

-- Add index for balance queries
CREATE INDEX IF NOT EXISTS idx_users_credits ON users(credits_usd);

-- Add columns to payments table for USD tracking
ALTER TABLE payments 
ADD COLUMN IF NOT EXISTS amount_usd NUMERIC(14, 6) DEFAULT NULL;

ALTER TABLE payments 
ADD COLUMN IF NOT EXISTS credits_purchased NUMERIC(14, 6) DEFAULT NULL;

-- Add columns to generations table for USD cost tracking
ALTER TABLE generations 
ADD COLUMN IF NOT EXISTS cost_usd NUMERIC(14, 6) DEFAULT NULL;

-- Add index for cost queries
CREATE INDEX IF NOT EXISTS idx_generations_cost ON generations(cost_usd);

-- Add created_at index if not exists (may help with analytics)
CREATE INDEX IF NOT EXISTS idx_payments_created ON payments(created_at DESC);

-- Widen pre-existing columns (sub-cent debits like $0.005 were rounded away)
ALTER TABLE users ALTER COLUMN credits_usd TYPE NUMERIC(14, 6);
ALTER TABLE payments ALTER COLUMN amount_usd TYPE NUMERIC(14, 6);
ALTER TABLE payments ALTER COLUMN credits_purchased TYPE NUMERIC(14, 6);
ALTER TABLE generations ALTER COLUMN cost_usd TYPE NUMERIC(14, 6);
