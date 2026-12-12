"""Obscura web search for the x402 LLM agent.

100% Obscura — no DuckDuckGo, no httpx fallback.
Uses `obscura fetch --dump markdown` to search via Bing and extract rendered content.

Flow:
  1. obscura fetch "https://www.bing.com/search?q=..." --dump markdown → rendered search results
  2. Parse the markdown to extract result URLs and titles
  3. For each result URL: obscura fetch <url> --dump text → page content
  4. Return everything to the LLM

Requires: OBSCURA_BIN env var pointing to the obscura binary (or obscura in PATH).
"""
import asyncio
import base64
import logging
import os
import re
import shutil
from typing import Optional
from urllib.parse import quote_plus

logger = logging.getLogger(__name__)

MAX_PAGES = 3
MAX_CONTENT_CHARS = 4000
FETCH_TIMEOUT = 30

_WS_RE = re.compile(r"\s+")


def _find_obscura_bin() -> str:
    """Find the obscura binary."""
    b = os.getenv("OBSCURA_BIN", "")
    if b and os.path.exists(b):
        return b
    b = shutil.which("obscura")
    if b:
        return b
    candidates = [
        os.path.join(os.getcwd(), "obscura.exe"),
        os.path.join(os.getcwd(), "obscura"),
        os.path.join(os.path.expanduser("~"), "azz", "obscura-main", "target", "release", "deps", "obscura.exe"),
        "/usr/local/bin/obscura",
        "/usr/bin/obscura",
    ]
    for c in candidates:
        if os.path.exists(c):
            return c
    return ""


async def _obscura_fetch_url(url: str, dump: str = "text", timeout: int = FETCH_TIMEOUT) -> Optional[str]:
    """Run `obscura fetch <url> --dump <dump> --quiet` and return stdout."""
    bin_path = _find_obscura_bin()
    if not bin_path:
        logger.error("Obscura binary not found. Set OBSCURA_BIN or add obscura to PATH.")
        return None
    try:
        proc = await asyncio.create_subprocess_exec(
            bin_path, "fetch", url, "--dump", dump, "--quiet",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        output = stdout.decode("utf-8", errors="replace")
        if not output or len(output) < 20:
            return None
        return output
    except asyncio.TimeoutError:
        logger.debug("Obscura timed out for %s", url)
        return None
    except Exception as exc:
        logger.debug("Obscura fetch failed for %s: %s", url, exc)
        return None


def _decode_bing_url(bing_url: str) -> str:
    """Extract the real URL from a Bing redirect (ck/a?...&u=a1<base64>)."""
    u_match = re.search(r'[?&]u=a1([A-Za-z0-9+/=_-]+)', bing_url)
    if u_match:
        try:
            encoded = u_match.group(1).replace("_", "/").replace("-", "+")
            padding = 4 - len(encoded) % 4
            if padding < 4:
                encoded += "=" * padding
            real_url = base64.b64decode(encoded).decode("utf-8", errors="replace")
            if real_url.startswith("http"):
                return real_url
        except Exception:
            pass
    return bing_url


def _parse_bing_markdown(md: str) -> list:
    """Extract search results from Bing's markdown output."""
    results = []
    link_pattern = re.compile(r'\[([^\]]{5,200})\]\((https?://[^\)]{10,500})\)', re.S)
    seen_urls = set()

    # Bing internal tabs to skip
    skip_titles = {"Images", "Videos", "Maps", "News", "Shopping", "Flights", "More", "Tools",
                   "All", "AI Mode", "About Search Results", "Rewards", "Français",
                   "About search results", "Results ranked by relevance"}

    for title, url in link_pattern.findall(md):
        if "javascript:" in url:
            continue
        clean_title = _WS_RE.sub(" ", title).strip()
        if len(clean_title) < 3:
            continue
        # Skip Bing navigation tabs
        if clean_title in skip_titles or clean_title.startswith("!["):
            continue

        if "bing.com/ck/a" in url:
            url = _decode_bing_url(url)
        # Skip Bing internal pages
        if "bing.com" in url:
            continue
        if url in seen_urls:
            continue
        seen_urls.add(url)
        results.append({"url": url, "title": clean_title, "snippet": ""})
        if len(results) >= MAX_PAGES:
            break

    return results


async def search_web(query: str, http=None) -> dict:
    """Search the web using Obscura (Bing + JS rendering). 100% Obscura, no fallback.

    Returns: {"query": str, "results": [{"url": str, "title": str, "snippet": str, "content": str}]}
    """
    bin_path = _find_obscura_bin()
    if not bin_path:
        return {"query": query, "results": [], "error": "Obscura binary not found. Set OBSCURA_BIN."}

    logger.info("Obscura found at %s", bin_path)

    # Step 1: Search via Bing (rendered by Obscura)
    search_url = f"https://www.bing.com/search?q={quote_plus(query)}&count={MAX_PAGES}"
    markdown = await _obscura_fetch_url(search_url, dump="markdown", timeout=FETCH_TIMEOUT)
    if not markdown:
        return {"query": query, "results": [], "error": "Obscura could not fetch the search page"}

    # Step 2: Parse results
    results = _parse_bing_markdown(markdown)
    if not results:
        return {"query": query, "results": [], "raw_content": markdown[:MAX_CONTENT_CHARS * 2],
                "error": "Could not parse results, raw content provided"}

    # Step 3: Fetch full content from top results (in parallel)
    fetch_tasks = [_obscura_fetch_url(r["url"], dump="text", timeout=FETCH_TIMEOUT) for r in results]
    contents = await asyncio.gather(*fetch_tasks, return_exceptions=True)
    for r, content in zip(results, contents):
        if isinstance(content, str) and content:
            text = _WS_RE.sub(" ", content).strip()
            r["content"] = text[:MAX_CONTENT_CHARS]
            if not r["snippet"]:
                r["snippet"] = text[:200]

    return {"query": query, "results": results}


WEB_SEARCH_TOOL = {
    "type": "function",
    "function": {
        "name": "web_search",
        "description": (
            "Search the web for current information using Obscura (headless browser with JS rendering). "
            "Use this when you need recent news, trends, prices, or any information that may have changed "
            "after your training data. Returns snippets and page content from the top results."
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
