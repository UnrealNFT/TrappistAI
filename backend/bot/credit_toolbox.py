"""CreditToolbox — Toolbox for Trappy Credit (credits mode, no x402).

Subclasses trappy.tools.Toolbox to override the few methods that need a Casper
private key (wallet_info, prepare_token, get_account_info) and to remove
transfer_cspr (x402-only). Everything else is inherited unchanged from Toolbox.
"""

from __future__ import annotations

import json
import logging
import os
from decimal import Decimal
from pathlib import Path

import httpx

from trappy import casper, token_flow
from trappy.tools import Toolbox, TOOLS, _cspr

log = logging.getLogger(__name__)

# Credits mode: same tools as x402, minus transfer_cspr (x402-only), plus session tools
_SESSION_TOOLS = [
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

# Writing a website costs real LLM output (up to 16k tokens), so unlike x402 mode it is billed in credits.
WEBSITE_PRICE_USD = float(os.getenv("TRAPPY_WEBSITE_PRICE_USD", "0.02"))


def _credit_tool(tool: dict) -> dict:
    if tool.get("function", {}).get("name") != "write_website":
        return tool
    fn = dict(tool["function"])
    fn["description"] = fn["description"].replace(
        "It is free but NOT online yet",
        f"It costs ${WEBSITE_PRICE_USD:g} from the user's credits and is NOT online yet",
    )
    return {**tool, "function": fn}


CREDIT_TOOLS = [_credit_tool(t) for t in TOOLS if t.get("function", {}).get("name") != "transfer_cspr"] + _SESSION_TOOLS


class CreditToolbox(Toolbox):
    """Toolbox that pays with credits (tokens) instead of x402 (CSPR).

    key is None — we don't sign anything. The user's wallet address is passed
    separately and used for wallet_info and get_account_info fallbacks.
    """

    def __init__(self, settings, client, trust, network_of, llm=None,
                 network_setter=None, user_wallet: str = ""):
        # key=None: no Casper private key in credits mode
        super().__init__(settings, key=None, client=client, trust=trust,
                         network_of=network_of, llm=llm, network_setter=network_setter)
        self.user_wallet = user_wallet

    async def run(self, name: str, args: dict, *, chat_id: int, user_id: int, chat) -> dict:
        # Block transfer_cspr — it's x402-only
        if name == "transfer_cspr":
            return {"error": "transfer_cspr is not available in credits mode."}
        # Credits-only tools (not in Toolbox)
        if name == "save_session":
            return await self._save_session(args, chat_id, user_id, chat)
        if name == "load_session":
            return await self._load_session(args, chat_id, user_id, chat)
        if name == "list_sessions":
            return await self._list_sessions(args, chat_id, user_id, chat)
        return await super().run(name, args, chat_id=chat_id, user_id=user_id, chat=chat)

    async def _write_website(self, args, chat_id, user_id, chat) -> dict:
        """Bill WEBSITE_PRICE_USD up front, refund if the page could not be produced."""
        wallet = self.user_wallet
        if not wallet:
            return {"error": "No wallet linked. Go to trappist.land/profile to link your Telegram."}
        from db import consume_user_credits_usd, add_credits_usd
        instructions = str(args.get("instructions", ""))
        if not await consume_user_credits_usd(wallet, WEBSITE_PRICE_USD, "website", instructions[:50]):
            return {"error": f"Not enough credits: a website costs ${WEBSITE_PRICE_USD:g}. "
                             "Tell the user to top up at trappist.land."}
        try:
            result = await super()._write_website(args, chat_id, user_id, chat)
        except Exception:
            await add_credits_usd(wallet, WEBSITE_PRICE_USD)
            raise
        if "error" in result:
            await add_credits_usd(wallet, WEBSITE_PRICE_USD)
        else:
            result["paid_usd"] = WEBSITE_PRICE_USD
        return result

    async def _wallet_info(self, args, chat_id, user_id, chat) -> dict:
        """Read the user's wallet balance via cspr.cloud (no private key needed)."""
        wallet = self.user_wallet
        if not wallet:
            return {"error": "No wallet linked. Go to trappist.land/profile to link your Telegram."}
        cloud_key = self.settings.cspr_cloud_key
        if not cloud_key:
            return {"error": "CSPR_CLOUD_KEY not configured."}
        results = {}
        for net, base_url in [("mainnet", "https://api.cspr.cloud"), ("testnet", "https://api.testnet.cspr.cloud")]:
            try:
                async with httpx.AsyncClient(timeout=10) as http:
                    resp = await http.get(
                        f"{base_url}/accounts/{wallet}",
                        headers={"authorization": cloud_key}, timeout=10,
                    )
                    if resp.status_code == 200:
                        data = resp.json().get("data", {})
                        balance = int(data.get("balance", 0) or 0)
                        results[net] = {"balance_cspr": round(balance / 1_000_000_000, 2)}
            except Exception:
                pass
        if not results:
            return {"wallet": wallet, "error": "Could not fetch balance (cspr.cloud unavailable)"}
        return {"wallet": wallet, "networks": results}

    async def _prepare_token(self, args, chat_id, user_id, chat) -> dict:
        """Prepare a token for the Mini App. In credits mode, the user signs — we
        don't check the bot's CSPR balance (there is none). We skip token_flow.estimate
        and build the pending directly."""
        from dataclasses import replace
        from trappy.token_flow import TokenRequest, MIN_INITIAL_BUY_CSPR, DEFAULT_GRADUATION_CSPR
        from trappy.tools import Pending
        import uuid, time

        network = self.network_of(chat_id)
        try:
            buy = int(Decimal(str(args.get("initial_buy_cspr") or MIN_INITIAL_BUY_CSPR)))
        except Exception:
            return {"error": "initial_buy_cspr must be a whole number of CSPR"}
        logo_url, logo_prompt = str(args.get("logo_url") or "").strip(), str(args.get("logo_prompt") or "").strip()
        if not logo_url and not logo_prompt:
            return {"error": "Ask the user for a logo: describe it (logo_prompt) or give an https image URL (logo_url)"}

        project_url = str(args.get("project_url") or "").strip()
        if not project_url:
            site = self.sites.load(chat_id)
            if site is not None and site.url:
                project_url = site.url
        if not project_url:
            assets = self.get_assets(chat_id)
            if "website" in assets:
                project_url = assets["website"]
        if not project_url:
            return {"error": "No website link found. Either publish a website first (publish_website), "
                             "or provide a project_url (the website or Telegram link for the token)."}

        request = TokenRequest(
            name=str(args.get("name", "")), symbol=str(args.get("symbol", "")),
            description=str(args.get("description", "")), logo_url=logo_url or "https://logo.pending",
            initial_buy_cspr=buy, project_uri=project_url,
        ).normalized()
        request.check()

        if not logo_url:
            image = await self.client.generate_image(logo_prompt)
            await chat.photo(image.url, f"Logo (paid with credits)")
            request = replace(request, logo_url=image.url)

        # In credits mode, we don't check the bot's CSPR balance — the user pays
        # via the Mini App. Build a minimal cost estimate for the summary.
        cost = {"mint_fee_cspr": Decimal("0"), "initial_buy_cspr": Decimal(buy), "balance_cspr": Decimal("0")}
        summary = self._summary(network, request, cost)
        pending = Pending(uuid.uuid4().hex[:12], chat_id, user_id, network, request, summary, time.time())
        self.pending[pending.id] = pending
        await chat.ask_confirmation(pending)
        return {"status": "waiting_for_user_confirmation",
                "note": "The user must tap Sign & Create in the Mini App. Tell them briefly, do not call prepare_token again."}

    async def _get_account_info(self, args, chat_id, user_id, chat) -> dict:
        """Read on-chain account info. Fallback to user's wallet if no public_key given."""
        pk = str(args.get("public_key_hex") or "").strip()
        if not pk:
            pk = self.user_wallet
        if not pk:
            return {"error": "Give a public key (hex, starting with 01 or 02)."}
        if not (pk.startswith("01") or pk.startswith("02")) or len(pk) < 60:
            if self.user_wallet:
                pk = self.user_wallet
            else:
                return {"error": "Give a valid public key (hex, starting with 01 or 02)."}
        # Try cspr.cloud first, then RPC nodes (same as Toolbox)
        cloud_results = await self._cspr_cloud_account(pk)
        rpc_results = {}
        for net in ("mainnet", "testnet"):
            try:
                info = await casper.get_account_info(casper.NODES[net], pk)
                if info:
                    rpc_results[net] = info
            except Exception:
                pass
        return {"public_key": pk, "cspr_cloud": cloud_results, "rpc": rpc_results}

    # --- Sessions (credits-only: save/load/list conversations) ---

    async def _save_session(self, args, chat_id, user_id, chat) -> dict:
        """Save the current conversation + assets to a named session."""
        import json, time
        name = str(args.get("name", "")).strip() or f"session_{int(time.time())}"
        # Read the current memory for this chat
        messages = self._session_memory_load(chat_id)
        assets = self.get_assets(chat_id)
        site = self.sites.load(chat_id)
        site_data = {"html": site.html, "url": site.url} if site else {}
        sessions = self._session_load_all(chat_id)
        sessions[name] = {"messages": messages, "assets": assets, "site": site_data}
        self._session_save_all(chat_id, sessions)
        return {"saved": True, "name": name,
                "note": f"Session saved as '{name}'. Use load_session to restore it later."}

    async def _load_session(self, args, chat_id, user_id, chat) -> dict:
        """Load a saved session by name."""
        name = str(args.get("name", "")).strip()
        if not name:
            return {"error": "Give a session name to load"}
        sessions = self._session_load_all(chat_id)
        if name not in sessions:
            return {"error": f"No session named '{name}'. Use list_sessions to see saved sessions."}
        session = sessions[name]
        # Restore memory
        self._session_memory_save(chat_id, session.get("messages", []))
        # Restore assets
        self.assets[chat_id] = session.get("assets", {})
        self._save_assets()
        # Restore site
        site_data = session.get("site", {})
        if site_data and site_data.get("html"):
            from trappy.website import Site
            self.sites.save(chat_id, Site(site_data["html"], site_data.get("url", "")))
        return {"loaded": True, "name": name,
                "note": f"Session '{name}' loaded. Continue chatting."}

    async def _list_sessions(self, args, chat_id, user_id, chat) -> dict:
        """List all saved sessions for this chat."""
        sessions = self._session_load_all(chat_id)
        if not sessions:
            return {"sessions": [], "note": "No saved sessions yet. Use save_session to save one."}
        return {"sessions": list(sessions.keys()), "count": len(sessions)}

    def _session_path(self, chat_id: int) -> Path:
        return self.settings.data_dir / "sessions" / f"{chat_id}.json"

    def _session_load_all(self, chat_id: int) -> dict:
        try:
            return json.loads(self._session_path(chat_id).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _session_save_all(self, chat_id: int, sessions: dict) -> None:
        path = self._session_path(chat_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(sessions, ensure_ascii=False, indent=1), encoding="utf-8")

    def _session_memory_load(self, chat_id: int) -> list:
        """Load messages from the memory file (if a Memory is wired)."""
        # The Memory instance is managed by the agent, not the toolbox.
        # We read the file directly to snapshot the current conversation.
        try:
            from trappy.memory import Memory
            # The memory directory is set by the caller; we use the same data_dir
            mem_path = self.settings.data_dir / "memory" / f"{chat_id}.json"
            return json.loads(mem_path.read_text(encoding="utf-8")).get("messages", [])
        except (OSError, ValueError):
            return []

    def _session_memory_save(self, chat_id: int, messages: list) -> None:
        """Write messages to the memory file."""
        try:
            mem_path = self.settings.data_dir / "memory" / f"{chat_id}.json"
            mem_path.parent.mkdir(parents=True, exist_ok=True)
            mem_path.write_text(json.dumps({"messages": messages}, ensure_ascii=False, indent=1), encoding="utf-8")
        except OSError:
            pass