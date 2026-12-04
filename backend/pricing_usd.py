"""
Unified pricing configuration for TrappistAI
All prices in USD, dynamically converted to CSPR at request time
"""

from typing import Dict, Optional

# ============================================================================
# GENERATION PRICING (USD) - Used across all systems
# ============================================================================
# These prices are:
# 1. Used for x402 agent API (direct USD pricing)
# 2. Used as reference for bot (can be converted to tokens for display)
# 3. Used for dashboard/website charging
# 4. Covers WaveSpeed.ai costs + margin (~2-3x markup)

GENERATION_PRICES_USD: Dict[str, float] = {
    # Images
    "image": 0.01,           # FLUX Schnell - $0.003 cost, 2-3x margin
    "image_dev": 0.02,       # FLUX Dev - higher quality
    
    # Music
    "music": 0.35,           # HeartMuLa/MiniMax - $0.10-0.15 cost
    
    # 3D Models
    "3d_no_texture": 0.50,   # Hunyuan v3.1 - $0.10-0.27 cost
    "3d_with_texture": 0.75, # Tripo3D v2.5 - $0.36 cost
    
    # Video
    "video_5s": 0.50,        # Seedance v1.5 (base 5s block)
    "video_10s": 1.00,       # 2 blocks
    
    # Text-to-Speech
    "tts": 0.005,            # Edge-TTS - nearly free
    
    # Token creation (future, via ghostMinter)
    "token_cep18": 5.00,     # Estimated based on Pump.fun equivalents
}

# ============================================================================
# CREDIT PACKS (USD) - What users buy
# ============================================================================
# User pays $X for X USD credits
# Example: Starter pack $2.2 = $2.2 credits

CREDIT_PACKS_USD: Dict[str, float] = {
    "starter": 2.20,         # Entry level - 1 music or 220 images
    "small": 5.00,           # Popular
    "medium": 10.00,         # Good value
    "large": 20.00,          # Bulk discount equivalent
    "xl": 50.00,             # Heavy users
}

# ============================================================================
# HELPER FUNCTIONS
# ============================================================================

def get_generation_price(resource: str) -> Optional[float]:
    """Get USD price for a generation resource."""
    return GENERATION_PRICES_USD.get(resource)


def get_video_price_usd(duration_seconds: int) -> float:
    """
    Dynamic video pricing: $0.50 per 5-second block.
    - 1-5s: $0.50
    - 6-10s: $1.00
    - 11-15s: $1.50
    etc.
    """
    blocks = max(1, (duration_seconds + 4) // 5)  # Round up to nearest block
    return round(0.50 * blocks, 2)


def get_3d_price_usd(with_texture: bool) -> float:
    """Dynamic 3D pricing based on texture requirement."""
    return 0.75 if with_texture else 0.50


def token_to_usd(tokens: int) -> float:
    """Convert legacy tokens to USD (1 token = $0.01)."""
    return round(tokens * 0.01, 2)


def usd_to_tokens(usd: float) -> int:
    """Convert USD to legacy tokens (1 token = $0.01)."""
    return int(usd / 0.01)


if __name__ == "__main__":
    print("🎯 Pricing Configuration")
    print("\n💰 Generation Prices (USD):")
    for resource, price in GENERATION_PRICES_USD.items():
        print(f"  {resource}: ${price:.4f}")
    
    print("\n📦 Credit Packs:")
    for pack, price in CREDIT_PACKS_USD.items():
        print(f"  {pack}: ${price:.2f}")
    
    print("\n📊 Examples:")
    print(f"  10 tokens = ${token_to_usd(10):.2f}")
    print(f"  5.00 USD = {usd_to_tokens(5.00)} tokens")
    print(f"  5s video = ${get_video_price_usd(5):.2f}")
    print(f"  10s video = ${get_video_price_usd(10):.2f}")
