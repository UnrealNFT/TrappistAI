-- Migration: Add telegram_user_id to telegram_verification table
-- This allows the bot to look up credits by telegram_user_id via the verification table

ALTER TABLE telegram_verification
ADD COLUMN IF NOT EXISTS telegram_user_id BIGINT;

-- Create index for faster lookups
CREATE INDEX IF NOT EXISTS idx_telegram_verification_user_id ON telegram_verification(telegram_user_id);
