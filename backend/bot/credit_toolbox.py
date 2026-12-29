"""CreditToolbox — Toolbox for Trappy Credit (credits mode, no x402).

Subclasses trappy.tools.Toolbox to override the few methods that need a Casper
private key (wallet_info, prepare_token, get_account_info) and to remove
transfer_cspr (x402-only). Everything else is inherited unchanged from Toolbox.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
from decimal import Decimal
from pathlib import Path

import httpx

from trappy import casper, token_flow, website
from trappy.brain import LLM, LLMError
from trappy.tools import Toolbox, TOOLS, _cspr

log = logging.getLogger(__name__)

# Credits mode: same tools as x402, minus transfer_cspr (x402-only), plus session tools
_SESSION_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "save_session",
            "description": "Save the current conversation, assets and website to a session for later restoration, even months later. Name it after the website, project or token being worked on (e.g. 'Kepler Discovery').",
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
    {
        "type": "function",
        "function": {
            "name": "send_website_files",
            "description": "Send the user the HTML file and the ZIP of the current website (the one restored from a loaded "
                           "session or just written). Free. Use it when the user asks for the html, the code or the zip.",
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
    ).replace(
        "one HTML page with CSS, no JavaScript",
        "one HTML page with CSS and, when useful, inline JavaScript (games and interactive pages work; "
        "the script must be self-contained, with no network calls or external files)",
    )
    return {**tool, "function": fn}


# Credits mode allows ONE inline <script>; the page gets a CSP that blocks network access and remote code.
CREDIT_WRITER_PROMPT = website.WRITER_PROMPT.replace(
    "NO JavaScript at all (no <script>, no inline on* handlers).",
    "JavaScript is allowed only when the page needs it (a game, a calculator, an interactive widget): "
    "put it in ONE inline <script> at the end of <body>, fully self-contained and complete. "
    "NO fetch/XMLHttpRequest/WebSocket, NO external script files, NO eval, NO redirects (location), "
    "NO window.open, NO cookies. A static page needs no script.",
).replace(
    "Do not load fonts, scripts or styles from other websites",
    "Do not load fonts, scripts or styles from other websites (the browser would block them anyway)",
)

WRITER_COMPACT_RULE = (
    "\n- Keep the page compact: one efficient stylesheet (well under 250 lines), short sections, no repetition. "
    "Keep any script short and working (under 250 lines). "
    "The whole document must stay under about 8000 tokens."
)


class CreditLLM(LLM):
    """Credits mode: the website writer (a call without tools) asks for low reasoning effort and a compact page.
    Reasoning ate the 16k output budget, truncating pages and costing ~$0.006 per attempt. The model cannot run
    without reasoning (HTTP 400), so if the provider refuses the hint we fall back to a plain call."""

    _reasoning_hint_refused = False

    async def chat(self, messages: list, tools: list, max_tokens: int = 3000, extra: dict | None = None) -> dict:
        if tools:
            return await super().chat(messages, tools, max_tokens, extra)
        messages = [dict(m) for m in messages]
        if messages and messages[0].get("role") == "system":
            messages[0]["content"] = messages[0]["content"] + WRITER_COMPACT_RULE
        if not CreditLLM._reasoning_hint_refused:
            try:
                return await super().chat(messages, tools, max_tokens, {"reasoning": {"effort": "low"}, **(extra or {})})
            except LLMError as exc:
                if "HTTP 400" not in str(exc):
                    raise
                CreditLLM._reasoning_hint_refused = True
                log.warning("provider refused the reasoning hint, using plain calls: %s", exc)
        return await super().chat(messages, tools, max_tokens, extra)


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
        self._site_tasks: set = set()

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
        if name == "send_website_files":
            return await self._send_website_files(chat_id, chat)
        return await super().run(name, args, chat_id=chat_id, user_id=user_id, chat=chat)

    async def _write_page(self, instructions: str, current: str | None) -> str:
        return await website.write_page(self.llm, instructions, current,
                                        prompt=CREDIT_WRITER_PROMPT, clean=website.clean_html_js)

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

    async def _linked_balance_cspr(self, network: str) -> Decimal | None:
        """Balance of the user's linked wallet, None when it can't be read."""
        wallet, cloud_key = self.user_wallet, self.settings.cspr_cloud_key
        if not wallet or not cloud_key:
            return None
        base_url = "https://api.cspr.cloud" if network == "mainnet" else "https://api.testnet.cspr.cloud"
        try:
            async with httpx.AsyncClient(timeout=10) as http:
                resp = await http.get(f"{base_url}/accounts/{wallet}", headers={"authorization": cloud_key})
            if resp.status_code != 200:
                return None
            return Decimal(int(resp.json().get("data", {}).get("balance", 0) or 0)) / casper.MOTES_PER_CSPR
        except Exception:
            return None

    async def _mint_fee_cspr(self, network: str) -> Decimal:
        try:
            config = await token_flow.ghostminter_config(network, self.client.http)
            return Decimal(config["fees"]["mint"]) / casper.MOTES_PER_CSPR
        except Exception:
            return Decimal("0")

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

        # The user pays via the Mini App with their own wallet: show the linked wallet's
        # real balance and the real Ghostminter fee instead of placeholders.
        mint_fee = await self._mint_fee_cspr(network)
        balance = await self._linked_balance_cspr(network)
        cost = {"mint_fee_cspr": mint_fee, "initial_buy_cspr": Decimal(buy),
                "balance_cspr": balance if balance is not None else Decimal("0")}
        summary = self._summary(network, request, cost)
        if balance is None:
            summary = summary.replace(f"Wallet balance: {_cspr(Decimal('0'))} CSPR\n", "")
        elif balance < cost["initial_buy_cspr"] + mint_fee:
            summary += (f"\n⚠️ Your linked wallet holds {_cspr(balance)} CSPR, less than the "
                        f"{_cspr(cost['initial_buy_cspr'] + mint_fee)} CSPR needed. Fund it before signing.")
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

    # --- Sessions (credits-only: save/load/list/delete conversations) ---
    # Everything lives on disk under <data_dir>/sessions/<chat_id>/<name>.json so it works after a restart
    # and one chat can never see another chat's sessions. Used by the LLM tools AND the /save /load /sessions commands.

    @staticmethod
    def safe_session_name(name: str) -> str:
        return "".join(c for c in str(name) if c.isalnum() or c in "-_ ")[:50].strip().replace(" ", "_")

    def _sessions_dir(self, chat_id: int) -> Path:
        return self.settings.data_dir / "sessions" / str(int(chat_id))

    def _memory_path(self, chat_id: int) -> Path:
        return self.settings.data_dir / "memory" / f"{int(chat_id)}.json"

    def _auto_session_name(self, chat_id: int, messages: list, site) -> str:
        """A readable name: the website title, else the first thing the user asked, else the date. Never overwrites."""
        import re
        import time
        base = ""
        if site is not None:
            title = re.search(r"<title[^>]*>(.*?)</title>", site.html or "", re.S | re.I)
            if title:
                base = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", title.group(1))).strip()
        if not base:
            first = next((m.get("content", "") for m in messages
                          if m.get("role") == "user" and isinstance(m.get("content"), str)
                          and len(m["content"].split()) >= 3 and not m["content"].startswith("/")), "")
            base = " ".join(first.split()[:5])
        safe = re.sub(r"_+", "_", self.safe_session_name(base))[:40].strip("_-") or time.strftime("session_%Y-%m-%d")
        taken = {n for n, _ in self.session_list(chat_id)}
        candidate, i = safe, 2
        while candidate in taken:
            candidate, i = f"{safe}_{i}", i + 1
        return candidate

    def session_save(self, chat_id: int, name: str = "") -> dict:
        """Snapshot conversation + assets + site. Returns {"name", "assets"} or {"error"}."""
        try:
            messages = json.loads(self._memory_path(chat_id).read_text(encoding="utf-8")).get("messages", [])
        except (OSError, ValueError):
            messages = []
        if not messages:
            return {"error": "Nothing to save: the conversation is empty."}
        assets = dict(self.get_assets(chat_id))
        site = self.sites.load(chat_id)
        if name:
            safe = self.safe_session_name(name)
            if not safe:
                return {"error": "Invalid name. Use letters, numbers, - or _"}
        else:
            safe = self._auto_session_name(chat_id, messages, site)
        data = {"messages": messages, "assets": assets,
                "site": {"html": site.html, "url": site.url} if site else {}}
        folder = self._sessions_dir(chat_id)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{safe}.json").write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        self._publish_session(safe, messages, assets, site)
        return {"name": safe, "assets": len(assets)}

    def _publish_to_site(self, coro_factory) -> None:
        """Fire and forget a call to the website backend; skipped outside an event loop (unit tests)."""
        import asyncio
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return
        task = asyncio.ensure_future(coro_factory())
        self._site_tasks.add(task)
        task.add_done_callback(self._site_tasks.discard)

    def _publish_session(self, name: str, messages: list, assets: dict, site) -> None:
        """Show a summary of the session (name, site, permanent links) on the user's website profile."""
        push = getattr(self.client, "push_session", None)
        if push is None:
            return
        import re
        title = name.replace("_", " ")
        if site is not None:
            found = re.search(r"<title[^>]*>(.*?)</title>", site.html or "", re.S | re.I)
            if found:
                title = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", found.group(1))).strip() or title
        self._publish_to_site(lambda: push(name, title, len(messages), site.url if site else "", assets))

    def session_load(self, chat_id: int, name: str) -> dict:
        safe = self.safe_session_name(name)
        path = self._sessions_dir(chat_id) / f"{safe}.json"
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"error": f"No session named '{safe or name}'. Use /sessions to see saved sessions."}
        mem = self._memory_path(chat_id)
        mem.parent.mkdir(parents=True, exist_ok=True)
        mem.write_text(json.dumps({"messages": data.get("messages", [])}, ensure_ascii=False, indent=1), encoding="utf-8")
        self.assets[chat_id] = dict(data.get("assets", {}))
        self._save_assets()
        shutil.rmtree(self.sites._dir(chat_id), ignore_errors=True)
        site = data.get("site") or {}
        if site.get("html"):
            from trappy.website import Site
            self.sites.save(chat_id, Site(site["html"], site.get("url", "")))
        self.active_jobs.pop(chat_id, None)
        return {"name": safe, "assets": len(self.assets[chat_id])}

    def session_list(self, chat_id: int) -> list[tuple[str, int]]:
        """[(name, size_bytes)], newest first."""
        folder = self._sessions_dir(chat_id)
        if not folder.exists():
            return []
        files = sorted(folder.glob("*.json"), key=lambda f: f.stat().st_mtime, reverse=True)
        return [(f.stem, f.stat().st_size) for f in files]

    def session_delete(self, chat_id: int, name: str) -> bool:
        path = self._sessions_dir(chat_id) / f"{self.safe_session_name(name)}.json"
        if path.exists():
            path.unlink()
            drop = getattr(self.client, "drop_session", None)
            if drop is not None:
                self._publish_to_site(lambda: drop(path.stem))
            return True
        return False

    def session_reset(self, chat_id: int) -> None:
        """Forget the conversation, the assets, the jobs and the site of this chat (saved sessions are kept)."""
        self._memory_path(chat_id).unlink(missing_ok=True)
        self.assets.pop(chat_id, None)
        self._save_assets()
        self.active_jobs.pop(chat_id, None)
        shutil.rmtree(self.sites._dir(chat_id), ignore_errors=True)

    async def _save_session(self, args, chat_id, user_id, chat) -> dict:
        result = self.session_save(chat_id, str(args.get("name", "")))
        if "error" in result:
            return result
        return {"saved": True, "name": result["name"],
                "note": f"Session saved as '{result['name']}'. Use load_session to restore it later."}

    async def _load_session(self, args, chat_id, user_id, chat) -> dict:
        name = str(args.get("name", "")).strip()
        if not name:
            return {"error": "Give a session name to load"}
        result = self.session_load(chat_id, name)
        if "error" in result:
            return result
        return {"loaded": True, "name": result["name"],
                "note": f"Session '{result['name']}' loaded. Continue chatting."}

    async def _send_website_files(self, chat_id, chat) -> dict:
        site = self.sites.load(chat_id)
        if site is None or not site.html.strip():
            return {"error": "There is no website in this conversation. Load a session that has one, or write a site."}
        import tempfile
        import zipfile
        html_path = self.sites._dir(chat_id) / "index.html"
        with tempfile.TemporaryDirectory() as tmp:
            zip_path = Path(tmp) / "website.zip"
            with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("website/index.html", site.html)
            await chat.document(html_path, "Your website (open it in a browser).")
            await chat.document(zip_path, "📦 ZIP (drag to Netlify Drop to publish).")
        return {"sent_to_user": True, "bytes": len(site.html.encode()), "url": site.url,
                "note": "HTML and ZIP were sent to the user."}

    async def _list_sessions(self, args, chat_id, user_id, chat) -> dict:
        names = [n for n, _ in self.session_list(chat_id)]
        if not names:
            return {"sessions": [], "note": "No saved sessions yet. Use save_session to save one."}
        return {"sessions": names, "count": len(names)}
