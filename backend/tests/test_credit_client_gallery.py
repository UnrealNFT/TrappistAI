import asyncio
import json
import sys
from pathlib import Path

import httpx

backend = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(backend))
sys.path.insert(0, str(backend / "bot"))

from credit_client import CreditClient  # noqa: E402

TEMP = "https://cdn.example/output/pic.png"
PERMANENT = "https://r2.example/pic.png"


def make_client(saved):
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/generate/image":
            return httpx.Response(200, json={"url": TEMP})
        if request.url.host == "cdn.example":
            return httpx.Response(200, content=b"x" * 200, headers={"content-type": "image/png"})
        if path == "/api/v1/agent/upload-asset":
            return httpx.Response(200, json={"url": PERMANENT})
        if path == "/api/v1/agent/save-generation":
            saved.append(json.loads(request.content))
            return httpx.Response(200, json={"success": True})
        return httpx.Response(404)

    return CreditClient("https://api.example", "02wallet", httpx.AsyncClient(transport=httpx.MockTransport(handler)))


def test_generated_image_reaches_the_gallery_once_with_its_prompt_even_when_approved_later():
    saved = []

    async def scenario():
        client = make_client(saved)
        image = await client.generate_image("a red rocket")
        await asyncio.gather(*client._background)
        # the logo approval re-uploads the same temporary url: no second upload, no second gallery entry
        assert await client.reupload_permanent(image.url) == PERMANENT

    asyncio.run(scenario())
    assert saved == [{"wallet": "02wallet", "asset_url": PERMANENT, "asset_type": "image", "prompt": "a red rocket"}]
