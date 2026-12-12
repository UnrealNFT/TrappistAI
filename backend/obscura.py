"""Obscura web search client for the x402 LLM agent.

Obscura is a headless browser engine (Rust) that exposes a Chrome DevTools Protocol (CDP) endpoint.
This module uses it to navigate to URLs and extract rendered text content (JavaScript included),
so the LLM can "search the web" like a real browser — not just fetch raw HTML.

When Obscura is running (default: http://localhost:9222), pages are rendered with full JS support.
When it's not running, the search falls back to a simple httpx GET + HTML text extraction.

Flow:
  1. DuckDuckGo HTML search → get top 3 result URLs
  2. For each URL: Obscura CDP (navigate + render) or httpx fallback
  3. Extract text content from the rendered page
  4. Return snippets + full content to the LLM
"""
import asyncio
import json
import logging
import os
import re
from typing import Optional
from urllib.parse import quote_plus, parse_qs, urlparse

import httpx

logger = logging.getLogger(__name__)

OBSCURA_URL = os.getenv("OBSCURA_URL", "http://localhost:9222")
MAX_PAGES = 3
MAX_CONTENT_CHARS = 4000
NAVIGATE_TIMEOUT = 20  # seconds to wait for page render

_TAG_RE = re.compile(r"<[^>]+>")
_SCRIPT_RE = re.compile(r"<script\b[^>]*>.*?</script\s*>", re.S | re.I)
_STYLE_RE = re.compile(r"<style\b[^>]*>.*?</style\s*>", re.S | re.I)
_WS_RE = re.compile(r"\s+")


def _strip_html(html: str) -> str:
    """Extract readable text from raw HTML (fallback when Obscura is not running)."""
    text = _SCRIPT_RE.sub("", html)
    text = _STYLE_RE.sub("", text)
    text = _TAG_RE.sub(" ", text)
    return _WS_RE.sub(" ", text).strip()[:MAX_CONTENT_CHARS]


async def _check_obscura(http: httpx.AsyncClient) -> bool:
    """Check if Obscura is running and reachable."""
    try:
        resp = await http.get(f"{OBSCURA_URL}/json/version", timeout=3)
        return resp.status_code == 200
    except Exception:
        return False


async def _obscura_fetch(url: str, http: httpx.AsyncClient) -> Optional[str]:
    """Fetch a URL through Obscura's CDP endpoint: create a tab, navigate, extract text.

    Uses the CDP HTTP endpoints (no WebSocket needed for the basic flow):
      1. PUT /json/new?url  → creates a tab navigating to the URL, returns tab info
      2. The tab's webSocketDebuggerUrl can be used for advanced CDP commands
      3. For text extraction, we use Runtime.evaluate via WebSocket

    If the simple HTTP approach fails, we fall back to httpx.
    """
    try:
        # Step 1: Create a new tab that navigates to the URL
        resp = await http.put(
            f"{OBSCURA_URL}/json/new?{url}",
            timeout=NAVIGATE_TIMEOUT,
        )
        if resp.status_code != 200:
            logger.debug("Obscura: could not create tab for %s (status %d)", url, resp.status_code)
            return None

        tab = resp.json()
        ws_url = tab.get("webSocketDebuggerUrl")
        tab_id = tab.get("id")

        if not ws_url:
            logger.debug("Obscura: no WebSocket URL for %s", url)
            return None

        # Step 2: Connect via WebSocket and extract the rendered text
        try:
            import websockets
        except ImportError:
            # websockets library not installed: fall back to HTTP
            logger.debug("Obscura: websockets library not installed, using HTTP fallback")
            return await _http_fetch(url, http)

        try:
            async with websockets.connect(ws_url, max_size=2 * 1024 * 1024) as ws:
                # Wait for the page to load (Obscura renders JS)
                await asyncio.sleep(3)

                # Execute JavaScript to get the rendered text content
                await ws.send(json.dumps({
                    "id": 1,
                    "method": "Runtime.evaluate",
                    "params": {
                        "expression": "document.body ? document.body.innerText : ''",
                        "returnByValue": True,
                    },
                }))

                # Read responses until we get our result
                for _ in range(10):
                    raw = await asyncio.wait_for(ws.recv(), timeout=10)
                    msg = json.loads(raw)
                    if msg.get("id") == 1:
                        result = msg.get("result", {}).get("result", {})
                        if result.get("type") == "string":
                            text = result.get("value", "")
                            return _WS_RE.sub(" ", text).strip()[:MAX_CONTENT_CHARS]
                        break

        except Exception as ws_exc:
            logger.debug("Obscura: WebSocket failed for %s: %s", url, ws_exc)
            return await _http_fetch(url, http)

        finally:
            # Close the tab to free resources
            try:
                await http.get(f"{OBSCURA_URL}/json/close/{tab_id}", timeout=5)
            except Exception:
                pass

        return None
    except Exception as exc:
        logger.debug("Obscura fetch failed for %s: %s", url, exc)
        return None


async def _http_fetch(url: str, http: httpx.AsyncClient) -> Optional[str]:
    """Simple HTTP GET + HTML text extraction (fallback)."""
    try:
        resp = await http.get(url, timeout=REQUEST_TIMEOUT, follow_redirects=True,
                              headers={"User-Agent": "Mozilla/5.0 (compatible; TrappistAI/1.0)"})
        if resp.status_code != 200:
            return None
        content_type = resp.headers.get("content-type", "")
        if "html" in content_type or "text" in content_type:
            return _strip_html(resp.text)
        return resp.text[:MAX_CONTENT_CHARS]
    except Exception as exc:
        logger.debug("HTTP fetch failed for %s: %s", url, exc)
        return None


async def search_web(query: str, http: Optional[httpx.AsyncClient] = None) -> dict:
    """Search the web and return text snippets from the top results.

    Uses DuckDuckGo's HTML endpoint (no API key needed) to find URLs, then fetches
    each page (via Obscura if running, or plain HTTP as fallback) and extracts text.

    Returns: {"query": str, "results": [{"url": str, "title": str, "snippet": str}]}
    """
    client = http or httpx.AsyncClient(timeout=REQUEST_TIMEOUT)
    should_close = http is None

    try:
        # Step 1: Search via DuckDuckGo HTML (no API key, no rate limit issues)
        search_url = f"https://html.duckduckgo.com/html/?q={quote_plus(query)}"
        try:
            resp = await client.get(search_url, timeout=REQUEST_TIMEOUT,
                                    headers={"User-Agent": "Mozilla/5.0 (compatible; TrappistAI/1.0)"})
            if resp.status_code != 200:
                return {"query": query, "results": [], "error": f"Search returned {resp.status_code}"}
            html = resp.text
        except Exception as exc:
            return {"query": query, "results": [], "error": f"Search failed: {exc}"}

        # Step 2: Extract result URLs and titles from DuckDuckGo HTML
        results = []
        # DuckDuckGo HTML results look like: <a class="result__a" href="...">Title</a>
        # and snippets in <a class="result__snippet" ...>
        link_pattern = re.compile(
            r'<a[^>]+class="result__a"[^>]+href="([^"]+)"[^>]*>(.*?)</a>',
            re.S | re.I
        )
        snippet_pattern = re.compile(
            r'<a[^>]+class="result__snippet"[^>]*>(.*?)</a>',
            re.S | re.I
        )

        links = link_pattern.findall(html)[:MAX_PAGES]
        snippets = snippet_pattern.findall(html)[:MAX_PAGES]

        for i, (url, title) in enumerate(links):
            # Clean the URL (DuckDuckGo wraps URLs in a redirect)
            if "uddg=" in url:
                from urllib.parse import parse_qs, urlparse
                parsed = urlparse(url)
                qs = parse_qs(parsed.query)
                url = qs.get("uddg", [url])[0]

            # Clean title (strip HTML tags)
            clean_title = _WS_RE.sub(" ", _TAG_RE.sub("", title)).strip()

            # Get snippet
            snippet = ""
            if i < len(snippets):
                snippet = _WS_RE.sub(" ", _TAG_RE.sub("", snippets[i])).strip()

            results.append({"url": url, "title": clean_title, "snippet": snippet[:300]})

        # Step 3: Fetch full content from top results (in parallel)
        if results:
            # Check once if Obscura is running (avoids 3 separate checks)
            obscura_available = await _check_obscura(client)
            if obscura_available:
                logger.info("Obscura detected at %s — using JS rendering", OBSCURA_URL)

            fetch_tasks = [_fetch_page(r["url"], client, use_obscura=obscura_available) for r in results]
            contents = await asyncio.gather(*fetch_tasks, return_exceptions=True)
            for r, content in zip(results, contents):
                if isinstance(content, str) and content:
                    r["content"] = content[:MAX_CONTENT_CHARS]

        return {"query": query, "results": results}
    finally:
        if should_close:
            await client.aclose()


async def _fetch_page(url: str, http: httpx.AsyncClient, use_obscura: bool = False) -> Optional[str]:
    """Fetch a page: use Obscura (CDP + JS rendering) if available, fall back to plain HTTP."""
    if use_obscura:
        content = await _obscura_fetch(url, http)
        if content:
            return content
    return await _http_fetch(url, http)


# Tool definition for the LLM (OpenAI function-calling format)
WEB_SEARCH_TOOL = {
    "type": "function",
    "function": {
        "name": "web_search",
        "description": (
            "Search the web for current information. Use this when you need recent news, trends, "
            "prices, or any information that may have changed after your training data. "
            "Returns snippets and page content from the top results."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "The search query (in English for best results)"},
            },
            "required": ["query"],
        },
    },
}
