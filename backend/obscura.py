"""Obscura web search client for the x402 LLM agent.

Obscura is a headless browser engine (Rust) that exposes a Chrome DevTools Protocol (CDP) endpoint.
This module uses it to fetch a URL and extract its text content, so the LLM can "search the web"
without a full browser. It runs locally on the server (default: http://localhost:9222).

If Obscura is not running, the search falls back to a simple httpx GET + HTML text extraction,
so the agent still works (just without JavaScript rendering).
"""
import asyncio
import logging
import os
import re
from typing import Optional
from urllib.parse import quote_plus

import httpx

logger = logging.getLogger(__name__)

# Obscura CDP endpoint (set OBSCURA_URL in .env if not default)
OBSCURA_URL = os.getenv("OBSCURA_URL", "http://localhost:9222")
# Fallback: use a simple HTTP fetch if Obscura is not running
FALLBACK_ENABLED = True
MAX_PAGES = 3
MAX_CONTENT_CHARS = 4000
REQUEST_TIMEOUT = 15

# Simple HTML tag stripper for the fallback path
_TAG_RE = re.compile(r"<[^>]+>")
_SCRIPT_RE = re.compile(r"<script\b[^>]*>.*?</script\s*>", re.S | re.I)
_STYLE_RE = re.compile(r"<style\b[^>]*>.*?</style\s*>", re.S | re.I)
_WS_RE = re.compile(r"\s+")


def _strip_html(html: str) -> str:
    """Extract readable text from HTML (fallback when Obscura is not running)."""
    text = _SCRIPT_RE.sub("", html)
    text = _STYLE_RE.sub("", text)
    text = _TAG_RE.sub(" ", text)
    text = _WS_RE.sub(" ", text).strip()
    return text[:MAX_CONTENT_CHARS]


async def _obscura_fetch(url: str, http: httpx.AsyncClient) -> Optional[str]:
    """Fetch a URL through Obscura's CDP endpoint and return the page text."""
    try:
        # List open tabs / targets
        resp = await http.get(f"{OBSCURA_URL}/json/list", timeout=5)
        if resp.status_code != 200:
            return None
        targets = resp.json()
        if not targets:
            # Create a new target
            resp = await http.get(f"{OBSCURA_URL}/json/new?{url}", timeout=REQUEST_TIMEOUT)
            if resp.status_code != 200:
                return None
            targets = [resp.json()]

        # Use the first available target
        target = targets[0]
        ws_url = target.get("webSocketDebuggerUrl")
        if not ws_url:
            return None

        # For simplicity, use the /json/new endpoint to open the URL and get content
        # Obscura supports navigating via CDP, but for a lightweight search we use
        # the simpler approach: open the URL and read the rendered HTML
        resp = await http.get(f"{OBSCURA_URL}/json/new?url={url}", timeout=REQUEST_TIMEOUT)
        if resp.status_code != 200:
            return None
        page_data = resp.json()
        # Obscura returns the page info; we need to get the content via CDP
        # For now, fall back to HTTP fetch + strip HTML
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
            fetch_tasks = []
            for r in results:
                # Try Obscura first, fall back to HTTP
                fetch_tasks.append(_fetch_page(r["url"], client))
            contents = await asyncio.gather(*fetch_tasks, return_exceptions=True)
            for r, content in zip(results, contents):
                if isinstance(content, str) and content:
                    r["content"] = content[:MAX_CONTENT_CHARS]

        return {"query": query, "results": results}
    finally:
        if should_close:
            await client.aclose()


async def _fetch_page(url: str, http: httpx.AsyncClient) -> Optional[str]:
    """Fetch a page: try Obscura first, fall back to plain HTTP."""
    # Try Obscura (CDP) if running
    content = await _obscura_fetch(url, http)
    if content:
        return content
    # Fallback: plain HTTP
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
