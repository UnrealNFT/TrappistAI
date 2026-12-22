"""Trappy Credit — the Trappy agent loop running inside @TrappistAI_bot, paid with credits (not x402).

Phase 1: only free tools (web_search, browse_page, get_account_info, get_tweets, etc.)
Phase 2: paid tools (generate_image, music, etc.) will deduct credits instead of x402.
"""

import json
import logging
import os
import sys
from pathlib import Path

import httpx

logger = logging.getLogger(__name__)

# Add parent dir to path so we can import trappy modules
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

MAX_STEPS = 12
COST_PER_CALL = 0.005  # $0.005 per LLM call

# System prompt — can be overridden by TRAPPY_SYSTEM_PROMPT env var
_DEFAULT_SYSTEM_PROMPT = """You are Trappy, a friendly Telegram assistant developed by trappist.land. \
You can chat, search the web, create images, remove backgrounds, build websites, create Casper tokens, \
read blockchain data, check tweets, and more. \
You pay for everything with your trappist.land credits (no CSPR needed). \
Answer in the SAME language the user is currently using. Be short and friendly. \
Do NOT invent features, lore or capabilities. Stay factual and ask before adding anything the user did not request. \
You are smart about the Casper blockchain: use get_account_info for wallet balances, get_token_info for CEP-18 tokens, \
get_cspr_price for the current CSPR price, get_latest_block for network status. \
Use web_search for anything that may have changed recently. \
Use get_tweets to read tweets from any Twitter/X account. \
Use browse_page to read any URL. \
Use screenshot_page to capture a URL visually. \
For an image or a logo, call generate_image. The user then sees the result. \
remove_background is available but OPTIONAL. Only call it if the user EXPLICITLY asks. \
To make a website call write_website. After you built it, only call publish_website when the user asks. \
list_assets shows all assets already generated. CALL THIS before writing a website or generating a new asset. \
If a tool returns an error, explain it in plain words and say what to do next."""

SYSTEM_PROMPT = os.getenv("TRAPPY_SYSTEM_PROMPT") or _DEFAULT_SYSTEM_PROMPT

# Tool labels for status messages (same as Trappy x402)
_TOOL_LABELS = {
    "generate_image": "🎨 Generating image…",
    "edit_image": "✏️ Editing image…",
    "remove_background": "✂️ Removing background…",
    "generate_music": "🎵 Generating music…",
    "generate_3d": "🎲 Generating 3D model…",
    "generate_video": "🎬 Generating video…",
    "tts": "🎙 Generating voice…",
    "check_job": "📦 Checking job…",
    "list_assets": "📦 Listing assets…",
    "prepare_token": "🪙 Preparing token…",
    "web_search": "🔍 Searching the web…",
    "browse_page": "🌐 Reading page…",
    "screenshot_page": "📸 Taking screenshot…",
    "get_account_info": "📊 Reading on-chain…",
    "get_token_info": "🪙 Reading token info…",
    "get_latest_block": "📦 Reading latest block…",
    "get_cspr_price": "💰 Checking CSPR price…",
    "get_tweets": "🐦 Fetching tweets…",
    "wallet_info": "💰 Checking wallet…",
    "current_network": "🌐 Checking network…",
    "switch_network": "🌐 Switching network…",
    "find_token": "🔍 Finding token…",
    "track_deploy": "📡 Tracking deploy…",
    "write_website": "🌐 Writing website…",
    "publish_website": "🚀 Publishing website…",
}

# All tools (free + paid via credits)
ALL_TOOLS = [
    # --- Free tools ---
    {
        "type": "function",
        "function": {
            "name": "web_search",
            "description": "Search the web for current information. Use this when the user asks about news, prices, trends or anything that may have changed recently.",
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string", "description": "The search query"}},
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "browse_page",
            "description": "Read the content of any URL. For GitHub URLs, it automatically fetches the raw code. Use this to read articles, docs, source code, etc.",
            "parameters": {
                "type": "object",
                "properties": {"url": {"type": "string", "description": "The URL to read"}},
                "required": ["url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_account_info",
            "description": "Get on-chain info about a Casper account on BOTH mainnet and testnet: balance, nonce, named keys. Accepts both 01 (Ed25519) and 02 (secp256k1) public keys.",
            "parameters": {
                "type": "object",
                "properties": {"public_key_hex": {"type": "string", "description": "The account public key (01... or 02...)"}},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_token_info",
            "description": "Get on-chain info about a CEP-18 token from its contract hash on BOTH mainnet and testnet: name, symbol, total supply, decimals.",
            "parameters": {
                "type": "object",
                "properties": {"token_hash": {"type": "string", "description": "The token contract hash (hash-abc... or abc...)"}},
                "required": ["token_hash"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_latest_block",
            "description": "Get the latest block on the Casper blockchain: height, hash, timestamp, era. Use this to see the current state of the network.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_cspr_price",
            "description": "Get the current Casper (CSPR) price in USD. Use this when the user asks about CSPR price or market data.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_tweets",
            "description": "Get recent tweets from a Twitter/X account using the fxtwitter API (free, no API key needed). Returns tweet text, author, stats, and dates.",
            "parameters": {
                "type": "object",
                "properties": {
                    "username": {"type": "string", "description": "The Twitter/X username without @ (e.g. ScreenerLand)"},
                    "count": {"type": "integer", "description": "Number of tweets to fetch (default 5, max 20)"},
                },
                "required": ["username"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "screenshot_page",
            "description": "Take a PNG screenshot of any URL and send it to the user. Use it to show what a page LOOKS like.",
            "parameters": {
                "type": "object",
                "properties": {"url": {"type": "string", "description": "The URL to screenshot"}},
                "required": ["url"],
            },
        },
    },
    # --- Paid tools (credits) ---
    {
        "type": "function",
        "function": {
            "name": "find_token",
            "description": "Find a token on Ghostminter by its symbol (ticker). Returns the contract hash, Ghostminter URL, and market cap. Use this after a token is created to get its page URL.",
            "parameters": {
                "type": "object",
                "properties": {
                    "symbol": {"type": "string", "description": "The token symbol/ticker (e.g. MCP)"},
                    "network": {"type": "string", "enum": ["testnet", "mainnet"], "description": "Network to search on (default: mainnet)"},
                },
                "required": ["symbol"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "track_deploy",
            "description": "Check the status of a Casper deploy (transaction) by its deploy hash. Returns pending, executed, or failed, plus the cost in CSPR.",
            "parameters": {
                "type": "object",
                "properties": {
                    "deploy_hash": {"type": "string", "description": "The deploy hash (hex string, with or without 'hash-' prefix)"},
                    "network": {"type": "string", "enum": ["testnet", "mainnet"], "description": "Network to check on (default: mainnet)"},
                },
                "required": ["deploy_hash"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "wallet_info",
            "description": "Check the balance of the user's Casper wallet (the one linked to their trappist.land account). Shows balance on both mainnet and testnet.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "current_network",
            "description": "Check which Casper network is currently active (testnet or mainnet) for token creation.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "switch_network",
            "description": "Switch between testnet and mainnet for token creation. Mainnet uses REAL CSPR.",
            "parameters": {
                "type": "object",
                "properties": {"network": {"type": "string", "enum": ["testnet", "mainnet"], "description": "The network to switch to"}},
                "required": ["network"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "prepare_token",
            "description": "Prepare a Casper token creation on Ghostminter. Collects name, symbol, description, logo URL, and initial buy amount. Shows a Sign & Create button (Mini App) — the user signs with their wallet. No CSPR is spent until the user signs.",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Token name (min 3 characters)"},
                    "symbol": {"type": "string", "description": "Token ticker/symbol (3-8 letters)"},
                    "description": {"type": "string", "description": "Token description"},
                    "logo_url": {"type": "string", "description": "Logo image URL (https)"},
                    "project_url": {"type": "string", "description": "Optional: website URL linked to the token"},
                    "initial_buy_cspr": {"type": "integer", "description": "Initial buy in CSPR (min 1000, default 1000)"},
                    "network": {"type": "string", "enum": ["testnet", "mainnet"], "description": "Network (default: mainnet)"},
                },
                "required": ["name", "symbol", "description", "logo_url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "generate_image",
            "description": "Generate an image or a logo with AI and send it to the user. Costs about $0.01 in credits.",
            "parameters": {
                "type": "object",
                "properties": {"prompt": {"type": "string", "description": "What the image should show, in English for best results"}},
                "required": ["prompt"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "edit_image",
            "description": "Edit an existing image with AI. Costs about $0.03 in credits. Give the image URL and describe what to change.",
            "parameters": {
                "type": "object",
                "properties": {
                    "image_url": {"type": "string", "description": "The https URL of the image to edit"},
                    "prompt": {"type": "string", "description": "Describe what to change"},
                },
                "required": ["image_url", "prompt"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "remove_background",
            "description": "Remove the background of an image to make a transparent PNG. Costs about $0.015 in credits. Only use if the user EXPLICITLY asks.",
            "parameters": {
                "type": "object",
                "properties": {"image_url": {"type": "string", "description": "The https URL of the image"}},
                "required": ["image_url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "generate_music",
            "description": "Generate music with AI (HeartMuLa or MiniMax). Costs about $0.35 in credits. Starts in the background (2-10 min).",
            "parameters": {
                "type": "object",
                "properties": {
                    "lyrics": {"type": "string", "description": "The lyrics for the song"},
                    "tags": {"type": "string", "description": "Music style tags (e.g. 'trap, dark, energetic')"},
                    "quality": {"type": "string", "enum": ["hm", "minimax"], "description": "hm = HeartMuLa, minimax = MiniMax 2.5"},
                },
                "required": ["lyrics", "tags"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "generate_3d",
            "description": "Generate a 3D model from an image. Costs $0.50-$0.75 in credits. Starts in the background (2-10 min).",
            "parameters": {
                "type": "object",
                "properties": {
                    "image_url": {"type": "string", "description": "The https URL of the image to convert to 3D"},
                    "with_texture": {"type": "boolean", "description": "Include texture (more expensive)"},
                },
                "required": ["image_url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "generate_video",
            "description": "Generate a video with AI (Seedance 1.5 Pro). Costs $0.50-$1 in credits. Starts in the background (2-10 min).",
            "parameters": {
                "type": "object",
                "properties": {
                    "prompt": {"type": "string", "description": "What the video should show"},
                    "duration": {"type": "integer", "enum": [5, 10], "description": "Duration in seconds (5 or 10)"},
                    "image_url": {"type": "string", "description": "Optional: image URL for image-to-video"},
                },
                "required": ["prompt"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "tts",
            "description": "Generate a voice note from text (Edge TTS). Costs about $0.005 in credits.",
            "parameters": {
                "type": "object",
                "properties": {
                    "text": {"type": "string", "description": "The text to speak (1-2000 characters)"},
                    "voice": {"type": "string", "description": "Voice: fr-female, fr-male, en-female, en-male, or omit for auto"},
                },
                "required": ["text"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "check_job",
            "description": "Check the status of a background job (music, 3D, video). Returns pending, processing, completed, or failed.",
            "parameters": {
                "type": "object",
                "properties": {"job_id": {"type": "string", "description": "The job_id returned by generate_music/3d/video"}},
                "required": ["job_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_assets",
            "description": "List all assets (logo, video, music, 3D) already generated in this conversation. CALL THIS before generating a new asset to avoid duplicates.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "write_website",
            "description": "Write a static HTML website. Put in 'instructions' the theme, texts, colors and URLs to use.",
            "parameters": {
                "type": "object",
                "properties": {"instructions": {"type": "string", "description": "Describe the website: theme, sections, texts, colors"}},
                "required": ["instructions"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "publish_website",
            "description": "Publish the website online. Only call this when the user asks to put it online.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "save_session",
            "description": "Save the current conversation and assets to a named session for later restoration.",
            "parameters": {
                "type": "object",
                "properties": {"name": {"type": "string", "description": "A name for this session"}},
                "required": ["name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "load_session",
            "description": "Load a previously saved session by name. Restores the conversation and assets.",
            "parameters": {
                "type": "object",
                "properties": {"name": {"type": "string", "description": "The name of the session to load"}},
                "required": ["name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_sessions",
            "description": "List all saved sessions for this chat.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
]

# Conversation memory per user (simple in-memory, cleared on restart)
_conversations: dict[int, list] = {}
# Saved sessions per chat: {chat_id: {name: {messages, assets}}}
_saved_sessions: dict[int, dict] = {}


async def run_trappy_credit(user_id: int, prompt: str, bot, chat_id: int, wallet: str = "") -> str:
    """Run the Trappy agent loop with all tools (free + paid via credits). Returns the final answer."""
    import agent_llm

    # Load conversation history
    messages = _conversations.get(user_id, [])
    if not messages:
        messages = [{"role": "system", "content": SYSTEM_PROMPT}]
    messages.append({"role": "user", "content": prompt})

    answer = ""
    status_msg = None

    for step in range(MAX_STEPS):
        try:
            # Send status
            if step == 0:
                status_msg = await bot.send_message(chat_id, f"⏳ Trappy thinking… (step {step + 1}/{MAX_STEPS})")
            else:
                if status_msg:
                    try:
                        await status_msg.edit_text(f"⏳ Trappy thinking… (step {step + 1}/{MAX_STEPS})")
                    except Exception:
                        pass

            # Call GLM 5.3 Flash
            payload = agent_llm.build_payload(messages, tools=ALL_TOOLS, max_tokens=900)
            result = await agent_llm.complete(payload)
            msg = result.get("message", {})
            reply_content = msg.get("content", "")
            tool_calls = msg.get("tool_calls", [])

            if not tool_calls:
                # No tools to call — this is the final answer
                answer = reply_content or "I couldn't generate a response. Please try again."
                messages.append({"role": "assistant", "content": answer})
                break

            # Add assistant message with tool calls
            messages.append({"role": "assistant", "content": reply_content, "tool_calls": tool_calls})

            # Execute each tool call
            for call in tool_calls:
                fn_name = call["function"]["name"]
                fn_args = json.loads(call["function"]["arguments"]) if isinstance(call["function"]["arguments"], str) else call["function"]["arguments"]
                # Show what tool is running (like Trappy x402)
                tool_label = _TOOL_LABELS.get(fn_name, f"⚙️ {fn_name}…")
                if status_msg:
                    try:
                        await status_msg.edit_text(f"⏳ {tool_label}")
                    except Exception:
                        pass
                tool_result = await _execute_tool(fn_name, fn_args, bot, chat_id, user_id, wallet)
                messages.append({
                    "role": "tool",
                    "tool_call_id": call["id"],
                    "content": json.dumps(tool_result, ensure_ascii=False, default=str)[:8000],
                })

        except Exception as e:
            logger.error("Trappy Credit error at step %d: %s", step + 1, e)
            answer = f"❌ Error: {str(e)[:200]}"
            break
    else:
        answer = "I did too many steps. Tell me what you want next."

    # Save conversation (keep last 20 messages)
    _conversations[user_id] = messages[-20:]

    # Delete status message
    if status_msg:
        try:
            await status_msg.delete()
        except Exception:
            pass

    return answer


async def _execute_tool(name: str, args: dict, bot, chat_id: int, user_id: int = 0, wallet: str = "") -> dict:
    """Execute a tool (free or paid via credits) and return the result dict."""
    try:
        # --- Free tools ---
        if name == "web_search":
            return await _web_search(args.get("query", ""))
        elif name == "browse_page":
            return await _browse_page(args.get("url", ""))
        elif name == "get_account_info":
            return await _get_account_info(args.get("public_key_hex", ""))
        elif name == "get_token_info":
            return await _get_token_info(args.get("token_hash", ""))
        elif name == "get_latest_block":
            return await _get_latest_block()
        elif name == "get_cspr_price":
            return await _get_cspr_price()
        elif name == "get_tweets":
            return await _get_tweets(args.get("username", ""), args.get("count", 5))
        elif name == "screenshot_page":
            return await _screenshot_page(args.get("url", ""), bot, chat_id)
        # --- Casper tools (free, no private key needed) ---
        elif name == "find_token":
            return await _find_token(args.get("symbol", ""), args.get("network", "mainnet"))
        elif name == "track_deploy":
            return await _track_deploy(args.get("deploy_hash", ""), args.get("network", "mainnet"))
        elif name == "wallet_info":
            return await _wallet_info(wallet)
        elif name == "prepare_token":
            return await _prepare_token(args, bot, chat_id, wallet)
        elif name == "current_network":
            return _current_network(chat_id)
        elif name == "switch_network":
            return _switch_network(chat_id, args.get("network", "testnet"))
        # --- Paid tools (credits) ---
        elif name == "generate_image":
            return await _generate_image(args.get("prompt", ""), wallet, bot, chat_id)
        elif name == "edit_image":
            return await _edit_image(args.get("image_url", ""), args.get("prompt", ""), wallet, bot, chat_id)
        elif name == "remove_background":
            return await _remove_background(args.get("image_url", ""), wallet, bot, chat_id)
        elif name == "generate_music":
            return await _generate_music(args.get("lyrics", ""), args.get("tags", ""), args.get("quality", "hm"), wallet)
        elif name == "generate_3d":
            return await _generate_3d(args.get("image_url", ""), args.get("with_texture", False), wallet)
        elif name == "generate_video":
            return await _generate_video(args.get("prompt", ""), args.get("duration", 5), args.get("image_url", ""), wallet)
        elif name == "tts":
            return await _tts(args.get("text", ""), args.get("voice", ""), wallet, bot, chat_id)
        elif name == "check_job":
            return await _check_job(args.get("job_id", ""))
        elif name == "list_assets":
            return _list_assets(user_id)
        elif name == "write_website":
            return await _write_website(args.get("instructions", ""), bot, chat_id)
        elif name == "publish_website":
            return await _publish_website(bot, chat_id)
        elif name == "save_session":
            return _save_session(chat_id, args.get("name", "session"))
        elif name == "load_session":
            return _load_session(chat_id, args.get("name", ""))
        elif name == "list_sessions":
            return _list_sessions(chat_id)
        else:
            return {"error": f"Unknown tool {name}"}
    except Exception as e:
        return {"error": str(e)[:200]}


async def _web_search(query: str) -> dict:
    """Search the web using Brave Search API."""
    brave_key = os.getenv("BRAVE_SEARCH_API_KEY", "")
    if not brave_key:
        return {"error": "BRAVE_SEARCH_API_KEY not configured"}
    async with httpx.AsyncClient(timeout=15) as client:
        resp = await client.get(
            "https://api.search.brave.com/res/v1/web/search",
            headers={"X-Subscription-Token": brave_key, "Accept": "application/json"},
            params={"q": query, "count": 5},
            timeout=15,
        )
        if resp.status_code != 200:
            return {"error": f"Brave Search returned {resp.status_code}"}
        results = resp.json().get("web", {}).get("results", [])
        return {"query": query, "results": [{"title": r.get("title", ""), "url": r.get("url", ""), "description": r.get("description", "")[:200]} for r in results[:5]]}


async def _browse_page(url: str) -> dict:
    """Read a URL using httpx (with Jina Reader fallback)."""
    if not url.startswith("https://"):
        return {"error": "Give an https URL"}
    async with httpx.AsyncClient(timeout=20) as client:
        resp = await client.get(url, headers={"User-Agent": "Trappy/1.0"}, timeout=20, follow_redirects=True)
        if resp.status_code == 200:
            text = resp.text[:8000]
            return {"url": url, "content": text, "status": 200}
        # Fallback: Jina Reader
        jina_resp = await client.get(f"https://r.jina.ai/{url}", timeout=20)
        if jina_resp.status_code == 200:
            return {"url": url, "content": jina_resp.text[:8000], "source": "jina"}
        return {"error": f"Could not read {url} (status {resp.status_code})"}


async def _get_account_info(public_key: str) -> dict:
    """Get Casper account info from RPC nodes + cspr.cloud."""
    from trappy.casper import NODES, get_account_info, CasperError
    pk = public_key.strip()
    if not pk:
        return {"error": "Give a public key (01... or 02...)"}
    results = {}
    for net in ("mainnet", "testnet"):
        try:
            info = await get_account_info(NODES[net], pk)
            if info:
                results[net] = info
        except CasperError:
            pass
    # Try cspr.cloud for real balance
    cloud_key = os.getenv("CSPR_CLOUD_KEY", "")
    if cloud_key:
        for net, base_url in [("mainnet", "https://api.cspr.cloud"), ("testnet", "https://api.testnet.cspr.cloud")]:
            try:
                async with httpx.AsyncClient(timeout=10) as client:
                    resp = await client.get(f"{base_url}/accounts/{pk}", headers={"authorization": cloud_key}, timeout=10)
                    if resp.status_code == 200:
                        data = resp.json().get("data", {})
                        balance = int(data.get("balance", 0) or 0)
                        if net in results:
                            results[net]["balance_cspr"] = round(balance / 1_000_000_000, 2)
            except Exception:
                pass
    return {"public_key": pk, "networks": results} if results else {"error": "Account not found"}


async def _get_token_info(token_hash: str) -> dict:
    """Get CEP-18 token info from RPC nodes."""
    from trappy.casper import NODES, get_token_info
    if not token_hash:
        return {"error": "Give a token contract hash"}
    if not token_hash.startswith("hash-"):
        token_hash = f"hash-{token_hash}"
    results = {}
    for net in ("mainnet", "testnet"):
        try:
            info = await get_token_info(NODES[net], token_hash)
            if info and "error" not in info:
                results[net] = info
        except Exception:
            pass
    return {"token_hash": token_hash, "networks": results} if results else {"error": "Token not found"}


async def _get_latest_block() -> dict:
    """Get latest block from both networks."""
    from trappy.casper import NODES, get_latest_block, CasperError
    results = {}
    for net in ("mainnet", "testnet"):
        try:
            info = await get_latest_block(NODES[net])
            if info and "error" not in info:
                results[net] = info
        except CasperError:
            pass
    return results


async def _get_cspr_price() -> dict:
    """Get CSPR price from cspr.cloud."""
    cloud_key = os.getenv("CSPR_CLOUD_KEY", "")
    if not cloud_key:
        return {"error": "CSPR_CLOUD_KEY not configured"}
    async with httpx.AsyncClient(timeout=10) as client:
        resp = await client.get("https://api.cspr.cloud/currency-rates/latest", headers={"authorization": cloud_key}, timeout=10)
        if resp.status_code != 200:
            return {"error": f"cspr.cloud returned {resp.status_code}"}
        data = resp.json()
        rates = data.get("data", []) if isinstance(data, dict) else []
        for r in rates:
            if str(r.get("currency", "")).upper() == "USD":
                return {"price_usd": float(r.get("rate", 0)), "currency": "USD"}
        return {"error": "USD rate not found"}


async def _get_tweets(username: str, count: int = 5) -> dict:
    """Get tweets from fxtwitter API with Jina fallback."""
    username = username.strip().lstrip("@")
    if not username:
        return {"error": "Give a username"}
    count = min(int(count), 20)
    async with httpx.AsyncClient(timeout=15) as client:
        resp = await client.get(f"https://api.fxtwitter.com/2/profile/{username}/statuses", headers={"User-Agent": "Trappy/1.0"}, timeout=15)
        if resp.status_code == 200:
            data = resp.json()
            tweets_raw = data.get("tweets", []) if isinstance(data, dict) else []
            if tweets_raw:
                tweets = []
                for t in tweets_raw[:count]:
                    tweets.append({
                        "text": t.get("text", "")[:500],
                        "author": t.get("author", {}).get("screen_name", username),
                        "likes": t.get("favorite_count", 0),
                        "retweets": t.get("retweet_count", 0),
                        "url": t.get("url", ""),
                    })
                return {"username": username, "count": len(tweets), "tweets": tweets}
        # Fallback: Jina
        jina_resp = await client.get(f"https://r.jina.ai/https://x.com/{username}", timeout=20)
        if jina_resp.status_code == 200:
            return {"username": username, "raw_text": jina_resp.text[:8000], "source": "jina"}
        return {"error": f"Could not fetch tweets for @{username}"}


async def _screenshot_page(url: str, bot, chat_id: int) -> dict:
    """Take a screenshot using Obscura."""
    import asyncio
    import base64
    import tempfile
    obscura_bin = os.getenv("OBSCURA_BIN", "")
    if not obscura_bin:
        return {"error": "OBSCURA_BIN not configured"}
    out_path = tempfile.mktemp(suffix=".png")
    try:
        proc = await asyncio.create_subprocess_exec(
            obscura_bin, "fetch", url, "--screenshot", out_path, "--quiet",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        await asyncio.wait_for(proc.wait(), timeout=30)
        if proc.returncode == 0 and os.path.exists(out_path):
            with open(out_path, "rb") as f:
                await bot.send_photo(chat_id, photo=f, caption=f"📸 Screenshot of {url}")
            return {"sent_to_user": True, "url": url}
        return {"error": "Screenshot failed"}
    except Exception as e:
        return {"error": f"Screenshot error: {e}"}
    finally:
        try:
            os.unlink(out_path)
        except Exception:
            pass


def _save_session(chat_id: int, name: str) -> dict:
    """Save the current conversation + assets to a named session."""
    name = name.strip() or f"session_{int(__import__('time').time())}"
    conv = _conversations.get(chat_id, [])
    assets = _user_assets.get(chat_id, {})
    site = _user_sites.get(chat_id, "")
    if chat_id not in _saved_sessions:
        _saved_sessions[chat_id] = {}
    _saved_sessions[chat_id][name] = {"messages": conv, "assets": assets, "site": site}
    return {"saved": True, "name": name, "note": f"Session saved as '{name}'. Use load_session to restore it later."}


def _load_session(chat_id: int, name: str) -> dict:
    """Load a saved session by name."""
    name = name.strip()
    if not name:
        return {"error": "Give a session name to load"}
    sessions = _saved_sessions.get(chat_id, {})
    if name not in sessions:
        return {"error": f"No session named '{name}'. Use list_sessions to see saved sessions."}
    session = sessions[name]
    _conversations[chat_id] = session.get("messages", [])
    _user_assets[chat_id] = session.get("assets", {})
    _user_sites[chat_id] = session.get("site", "")
    return {"loaded": True, "name": name, "note": f"Session '{name}' loaded. Continue chatting."}


def _list_sessions(chat_id: int) -> dict:
    """List all saved sessions for this chat."""
    sessions = _saved_sessions.get(chat_id, {})
    if not sessions:
        return {"sessions": [], "note": "No saved sessions yet. Use save_session to save one."}
    return {"sessions": list(sessions.keys()), "count": len(sessions)}


def reset_conversation(user_id: int):
    """Clear conversation memory for a user."""
    _conversations.pop(user_id, None)


def _get_llm():
    """Get a Trappy LLM instance (uses OPENROUTER_API_KEY + LLM_MODEL)."""
    from trappy.brain import LLM
    from trappy.config import Settings
    settings = Settings(
        telegram_token="", allowed_user_ids=frozenset(),
        casper_private_key="", casper_key_algorithm=None,
        llm_api_key=os.getenv("OPENROUTER_API_KEY", ""),
        llm_base_url=os.getenv("LLM_BASE_URL", "https://openrouter.ai/api/v1"),
        llm_model=os.getenv("LLM_MODEL", ""),
        trappist_api=os.getenv("TRAPPIST_API", "https://trappistai-backend.onrender.com"),
        network="mainnet", auto_pay_usd=0.05, max_x402_usd=1.0,
        data_dir=Path("/tmp/trappy_credit"), netlify_token="",
        cspr_cloud_key=os.getenv("CSPR_CLOUD_KEY", ""),
    )
    return LLM(settings)


# ---------------------------------------------------------------------------
# Paid tools (credits mode — call /api/generate/* with walletAddress)
# ---------------------------------------------------------------------------

# In-memory assets per user (simple, cleared on restart)
_user_assets: dict[int, dict] = {}
# In-memory websites per chat
_user_sites: dict[int, str] = {}  # chat_id -> html
# In-memory network per chat (default: mainnet)
_chat_network: dict[int, str] = {}

BACKEND_API = os.getenv("BACKEND_API_URL", "https://trappistai-backend.onrender.com")


async def _generate_image(prompt: str, wallet: str, bot, chat_id: int) -> dict:
    """Generate image via /api/generate/image (credits) with Approve/Regenerate buttons."""
    if not wallet:
        return {"error": "No wallet linked. Go to trappist.land/profile to link your Telegram."}
    async with httpx.AsyncClient(timeout=60) as client:
        resp = await client.post(f"{BACKEND_API}/api/generate/image",
                                 json={"walletAddress": wallet, "prompt": prompt}, timeout=60)
        if resp.status_code != 200:
            return {"error": f"Image generation failed: {resp.json().get('detail', resp.status_code)}"}
        data = resp.json()
        url = data.get("url", "")
        # Store asset
        _user_assets.setdefault(chat_id, {})["logo"] = url
        _user_assets[chat_id]["logo_prompt"] = prompt
        # Send with Approve/Regenerate buttons (like Trappy x402)
        from telegram import InlineKeyboardButton, InlineKeyboardMarkup
        await bot.send_photo(chat_id, photo=url, caption=f"🎨 Image (paid with credits)\nDoes it look good?")
        keyboard = InlineKeyboardMarkup([[
            InlineKeyboardButton("✅ Approve", callback_data=f"lite_img_ok:{chat_id}"),
            InlineKeyboardButton("🔄 Regenerate", callback_data=f"lite_img_regen:{chat_id}"),
        ]])
        await bot.send_message(chat_id, "Choose:", reply_markup=keyboard)
        return {"sent_to_user": True, "url": url, "cost_usd": 0.01,
                "note": "Image sent with Approve/Regenerate buttons. Wait for the user's choice."}


async def _edit_image(image_url: str, prompt: str, wallet: str, bot, chat_id: int) -> dict:
    """Edit image via /api/generate/edit-image (credits)."""
    if not wallet:
        return {"error": "No wallet linked."}
    async with httpx.AsyncClient(timeout=60) as client:
        resp = await client.post(f"{BACKEND_API}/api/generate/edit-image",
                                 json={"walletAddress": wallet, "imageUrl": image_url, "prompt": prompt}, timeout=60)
        if resp.status_code != 200:
            return {"error": f"Edit failed: {resp.json().get('detail', resp.status_code)}"}
        data = resp.json()
        url = data.get("url", "")
        await bot.send_photo(chat_id, photo=url, caption=f"✏️ Edited image (paid with credits)")
        _user_assets.setdefault(chat_id, {})["edited_image"] = url
        return {"sent_to_user": True, "url": url, "cost_usd": 0.03}


async def _remove_background(image_url: str, wallet: str, bot, chat_id: int) -> dict:
    """Remove background via /api/generate/remove-background (credits)."""
    if not wallet:
        return {"error": "No wallet linked."}
    async with httpx.AsyncClient(timeout=60) as client:
        resp = await client.post(f"{BACKEND_API}/api/generate/remove-background",
                                 json={"walletAddress": wallet, "imageUrl": image_url}, timeout=60)
        if resp.status_code != 200:
            return {"error": f"Remove background failed: {resp.json().get('detail', resp.status_code)}"}
        data = resp.json()
        url = data.get("url", "")
        await bot.send_photo(chat_id, photo=url, caption=f"✂️ Background removed (paid with credits)")
        _user_assets.setdefault(chat_id, {})["no_bg_image"] = url
        return {"sent_to_user": True, "url": url, "cost_usd": 0.015}


async def _generate_music(lyrics: str, tags: str, quality: str, wallet: str) -> dict:
    """Generate music via /api/generate/music (credits). Returns job_id."""
    if not wallet:
        return {"error": "No wallet linked."}
    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.post(f"{BACKEND_API}/api/generate/music",
                                 json={"walletAddress": wallet, "lyrics": lyrics, "tags": tags, "quality": quality}, timeout=30)
        if resp.status_code != 200:
            return {"error": f"Music generation failed: {resp.json().get('detail', resp.status_code)}"}
        data = resp.json()
        return {"status": "started", "job_id": data.get("job_id", ""),
                "note": "Music is generating in the background (2-10 min). Use check_job to get the result."}


async def _generate_3d(image_url: str, with_texture: bool, wallet: str) -> dict:
    """Generate 3D model via /api/generate/3d (credits). Returns job_id."""
    if not wallet:
        return {"error": "No wallet linked."}
    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.post(f"{BACKEND_API}/api/generate/3d",
                                 json={"walletAddress": wallet, "imageUrl": image_url, "withTexture": with_texture}, timeout=30)
        if resp.status_code != 200:
            return {"error": f"3D generation failed: {resp.json().get('detail', resp.status_code)}"}
        data = resp.json()
        return {"status": "started", "job_id": data.get("job_id", ""),
                "note": "3D model is generating in the background (2-10 min). Use check_job to get the result."}


async def _generate_video(prompt: str, duration: int, image_url: str, wallet: str) -> dict:
    """Generate video via /api/generate/video (credits). Returns job_id."""
    if not wallet:
        return {"error": "No wallet linked."}
    payload = {"walletAddress": wallet, "prompt": prompt, "duration": duration}
    if image_url:
        payload["imageUrl"] = image_url
    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.post(f"{BACKEND_API}/api/generate/video", json=payload, timeout=30)
        if resp.status_code != 200:
            return {"error": f"Video generation failed: {resp.json().get('detail', resp.status_code)}"}
        data = resp.json()
        return {"status": "started", "job_id": data.get("job_id", ""),
                "note": "Video is generating in the background (2-10 min). Use check_job to get the result."}


async def _tts(text: str, voice: str, wallet: str, bot, chat_id: int) -> dict:
    """Generate TTS via /api/generate/tts (credits)."""
    if not wallet:
        return {"error": "No wallet linked."}
    if not text or len(text) > 2000:
        return {"error": "Give text (1-2000 characters)"}
    async with httpx.AsyncClient(timeout=60) as client:
        resp = await client.post(f"{BACKEND_API}/api/generate/tts",
                                 json={"walletAddress": wallet, "text": text, "voice": voice}, timeout=60)
        if resp.status_code != 200:
            return {"error": f"TTS failed: {resp.json().get('detail', resp.status_code)}"
                    if resp.headers.get("content-type", "").startswith("application/json") else f"TTS failed: {resp.status_code}"}
        # TTS returns audio directly — send as voice note
        import tempfile
        audio_path = tempfile.mktemp(suffix=".mp3")
        with open(audio_path, "wb") as f:
            f.write(resp.content)
        with open(audio_path, "rb") as f:
            await bot.send_voice(chat_id, voice=f, caption=f"🎙 Voice note (paid with credits)")
        try:
            os.unlink(audio_path)
        except Exception:
            pass
        return {"sent_to_user": True, "cost_usd": 0.005}


async def _check_job(job_id: str) -> dict:
    """Check job status via /api/jobs/{job_id}."""
    if not job_id:
        return {"error": "Give a job_id"}
    async with httpx.AsyncClient(timeout=15) as client:
        resp = await client.get(f"{BACKEND_API}/api/jobs/{job_id}", timeout=15)
        if resp.status_code != 200:
            return {"error": f"Job check failed: {resp.status_code}"}
        return resp.json()


async def _find_token(symbol: str, network: str = "mainnet") -> dict:
    """Find a token on Ghostminter by symbol (public API, no key needed)."""
    symbol = symbol.strip().upper()
    if not symbol:
        return {"error": "Give a token symbol (e.g. MCP)"}
    if network not in ("mainnet", "testnet"):
        network = "mainnet"
    gm_api = "https://api.ghostminter.com" if network == "mainnet" else "https://ghostminter-api.dev.make.services"
    gm_ui = "https://ghostminter.com" if network == "mainnet" else "https://ghostminter.dev.make.services"
    async with httpx.AsyncClient(timeout=15) as client:
        resp = await client.get(f"{gm_api}/tokens?cache=false", timeout=15)
        if resp.status_code != 200:
            return {"error": f"Ghostminter API returned {resp.status_code}"}
        tokens = resp.json().get("data", [])
        matches = [t for t in tokens if str(t.get("symbol", "")).upper() == symbol]
        if not matches:
            return {"error": f"Token ${symbol} not found on Ghostminter {network}."}
        token = matches[0]
        token_addr = token.get("token_address", "")
        contract_hash = str(token.get("contract_hash", ""))
        market_cap = token.get("market_cap", 0)
        gm_url = f"{gm_ui}/tokens/{token_addr}" if token_addr else ""
        return {
            "symbol": symbol, "network": network, "contract_hash": contract_hash,
            "token_address": token_addr, "ghostminter_url": gm_url, "market_cap": market_cap,
            "note": f"Token found! URL: {gm_url}",
        }


async def _track_deploy(deploy_hash: str, network: str = "mainnet") -> dict:
    """Check deploy status on Casper via RPC (no key needed)."""
    deploy_hash = deploy_hash.strip()
    if not deploy_hash:
        return {"error": "Give a deploy hash"}
    if deploy_hash.startswith("hash-"):
        deploy_hash = deploy_hash[5:]
    if network not in ("mainnet", "testnet"):
        network = "mainnet"
    node_url = "https://node.mainnet.casper.network/rpc" if network == "mainnet" else "https://node.testnet.casper.network/rpc"
    async with httpx.AsyncClient(timeout=15) as client:
        resp = await client.post(node_url, json={
            "jsonrpc": "2.0", "id": 1, "method": "info_get_deploy",
            "params": {"deploy_hash": deploy_hash}
        }, timeout=15)
        if resp.status_code != 200:
            return {"deploy_hash": deploy_hash, "network": network, "status": "pending",
                    "note": "Deploy not found yet. Wait 10-30 seconds and check again."}
        data = resp.json().get("result", {})
        execution_results = data.get("execution_results", [])
        if not execution_results:
            return {"deploy_hash": deploy_hash, "network": network, "status": "pending",
                    "note": "Deploy not yet processed."}
        exec_result = execution_results[0]
        result_type = exec_result.get("result", {})
        is_success = "Success" in result_type
        cost = result_type.get("Success", {}).get("cost", "0") if is_success else result_type.get("Failure", {}).get("cost", "0")
        info = {
            "deploy_hash": deploy_hash, "network": network,
            "status": "executed" if is_success else "failed",
            "cost_cspr": round(int(cost) / 1_000_000_000, 4) if cost else 0,
        }
        if not is_success:
            info["error"] = result_type.get("Failure", {}).get("effect", {}).get("errorMessage", "Unknown error")
        return info


def _current_network(chat_id: int) -> dict:
    """Get the current network for this chat."""
    net = _chat_network.get(chat_id, "mainnet")
    return {"network": net, "note": f"Current network is {net}. Use switch_network to change."}


def _switch_network(chat_id: int, network: str) -> dict:
    """Switch the network for this chat."""
    network = network.strip().lower()
    if network not in ("testnet", "mainnet"):
        return {"error": "Network must be 'testnet' or 'mainnet'"}
    _chat_network[chat_id] = network
    warning = " ⚠️ REAL CSPR will be spent." if network == "mainnet" else ""
    return {"network": network, "note": f"Switched to {network}.{warning}"}


async def _wallet_info(wallet: str) -> dict:
    """Check the user's wallet balance via cspr.cloud (no private key needed)."""
    if not wallet:
        return {"error": "No wallet linked. Go to trappist.land/profile to link your Telegram account."}
    cloud_key = os.getenv("CSPR_CLOUD_KEY", "")
    results = {}
    for net, base_url in [("mainnet", "https://api.cspr.cloud"), ("testnet", "https://api.testnet.cspr.cloud")]:
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                if cloud_key:
                    resp = await client.get(f"{base_url}/accounts/{wallet}", headers={"authorization": cloud_key}, timeout=10)
                    if resp.status_code == 200:
                        data = resp.json().get("data", {})
                        balance = int(data.get("balance", 0) or 0)
                        results[net] = {"balance_cspr": round(balance / 1_000_000_000, 2)}
        except Exception:
            pass
    if not results:
        return {"wallet": wallet, "error": "Could not fetch balance (cspr.cloud unavailable)"}
    return {"wallet": wallet, "networks": results}


async def _prepare_token(args: dict, bot, chat_id: int, wallet: str) -> dict:
    """Prepare a token creation on Ghostminter — shows Mini App Sign & Create button."""
    import urllib.parse
    import time
    from telegram import InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo

    name = str(args.get("name", "")).strip()
    symbol = str(args.get("symbol", "")).strip().upper()
    description = str(args.get("description", "")).strip()
    logo_url = str(args.get("logo_url", "")).strip()
    project_url = str(args.get("project_url", "")).strip() or "https://trappist.land"
    initial_buy = int(args.get("initial_buy_cspr", 1000))
    network = str(args.get("network", "")).strip().lower()
    if not network:
        network = _chat_network.get(chat_id, "mainnet")
    if network not in ("mainnet", "testnet"):
        network = "mainnet"

    if len(name) < 3:
        return {"error": "Token name must be at least 3 characters"}
    if len(symbol) < 3 or len(symbol) > 8:
        return {"error": "Symbol must be 3-8 letters"}
    if not logo_url.startswith("https://"):
        return {"error": "Give a logo URL (https)"}
    if initial_buy < 1000:
        initial_buy = 1000

    # Upload logo to Ghostminter
    gm_api = "https://api.ghostminter.com/api" if network == "mainnet" else "https://ghostminter-api.dev.make.services/api"
    try:
        async with httpx.AsyncClient(timeout=60) as client:
            logo_resp = await client.get(logo_url, timeout=60)
            if logo_resp.status_code == 200:
                upload_resp = await client.post(
                    f"{gm_api}/create/upload-icon",
                    files={"file": ("logo.jpg", logo_resp.content, "image/jpeg")},
                    timeout=60,
                )
                if upload_resp.status_code == 200:
                    uploaded = upload_resp.json().get("location")
                    if uploaded:
                        logo_url = uploaded
    except Exception:
        pass  # keep original URL

    # Build tx_data for the Mini App
    threshold = 100000
    tx_data = json.dumps({
        "name": name,
        "symbol": symbol,
        "description": description,
        "projectUri": project_url,
        "iconUri": logo_url,
        "graduationThreshold": str(threshold * 1_000_000_000),
        "initialCreatorPurchase": str(initial_buy * 1_000_000_000),
    }, separators=(",", ":"))

    webapp_url = os.getenv("WEBAPP_URL", "https://appbot.netlify.app")
    webapp_url = f"{webapp_url.rstrip('/')}/t{time.time_ns()}?tx_data={urllib.parse.quote(tx_data)}&net={network}"

    # Send review message with Sign & Create button
    review = (
        f"🪙 <b>Create token on {network.upper()}</b>\n\n"
        f"• <b>Name:</b> {name}\n"
        f"• <b>Symbol:</b> ${symbol}\n"
        f"• <b>Description:</b> {description}\n"
        f"• <b>Link:</b> {project_url}\n"
        f"• <b>Logo:</b> {logo_url[:60]}...\n"
        f"• <b>Initial buy:</b> {initial_buy:,} CSPR\n\n"
    )
    if network == "mainnet":
        review += "⚠️ <b>This spends REAL CSPR.</b>\n\n"
    review += "Tap 🚀 Sign & Create to open the Mini App and sign with your wallet."

    keyboard = InlineKeyboardMarkup([[
        InlineKeyboardButton("🚀 Sign & Create", web_app=WebAppInfo(url=webapp_url)),
        InlineKeyboardButton("❌ Cancel", callback_data="token_cancel"),
    ]])
    await bot.send_message(chat_id, review, reply_markup=keyboard, parse_mode="HTML")

    return {"sent_to_user": True, "name": name, "symbol": symbol, "network": network,
            "note": "Token prepared. The user must tap Sign & Create to sign with their wallet. Do NOT say the token is created until the user confirms."}


def _list_assets(user_id: int) -> dict:
    """List assets for this user."""
    assets = _user_assets.get(user_id, {})
    return {"assets": assets, "count": len(assets)} if assets else {"assets": {}, "note": "No assets yet."}


async def _write_website(instructions: str, bot, chat_id: int) -> dict:
    """Write a website using the real Trappy write_page (same as Trappy x402)."""
    if len(instructions) < 10:
        return {"error": "Describe the website: theme, sections and texts"}
    from trappy.website import write_page, clean_html, WebsiteError
    try:
        html = await write_page(_get_llm(), instructions)
        if not html or len(html.strip()) < 200:
            return {"error": "Website generation failed (too short or empty)"}
    except WebsiteError as e:
        return {"error": str(e)}
    # Save and send
    import tempfile
    html_path = tempfile.mktemp(suffix=".html")
    with open(html_path, "w", encoding="utf-8") as f:
        f.write(html)
    _user_sites[chat_id] = html
    await bot.send_document(chat_id, document=html_path, caption="🌐 Your website (open in browser). Say 'publie' to put it online.")
    try:
        os.unlink(html_path)
    except Exception:
        pass
    return {"sent_to_user": True, "bytes": len(html.encode()),
            "note": "Website sent. Only publish if the user asks."}


async def _publish_website(bot, chat_id: int) -> dict:
    """Publish website on ship.page."""
    html = _user_sites.get(chat_id, "")
    if not html:
        return {"error": "No website yet. Write one first."}
    async with httpx.AsyncClient(timeout=60) as client:
        resp = await client.post("https://ship.page/deploy", content=html,
                                 headers={"Content-Type": "text/html"}, timeout=60)
        if resp.status_code >= 400:
            return {"error": f"ship.page error: {resp.status_code}"}
        data = resp.json()
        url = data.get("url", "")
        if url:
            await bot.send_message(chat_id, f"🚀 Your website is online: {url}")
            return {"url": url, "sent_to_user": True}
        return {"error": "ship.page did not return a URL"}
