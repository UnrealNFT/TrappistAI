"""Client of the TrappistAI agent API — credits mode (no x402).

Same interface as trappy.trappist.TrappistClient, but every call is a plain POST
to /api/generate/* with walletAddress (the user's wallet). The backend deducts
tokens from the user's balance. No CSPR private key, no x402 payment — just credits.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass

import httpx

log = logging.getLogger(__name__)

_ASSET_TYPE_BY_EXT = {
    ".png": "image", ".jpg": "image", ".jpeg": "image", ".webp": "image",
    ".mp3": "music", ".wav": "music", ".mp4": "video", ".webm": "video", ".glb": "3d", ".gltf": "3d",
}
_MAX_TRACKED = 200


class CreditError(Exception):
    """The API refused or failed. The message is safe to show to the user."""


def _detail(response: httpx.Response) -> str:
    """The server's explanation of an error, whatever its format"""
    try:
        body = response.json()
        detail = body.get("detail", body) if isinstance(body, dict) else body
        return detail if isinstance(detail, str) else str(detail)
    except ValueError:
        return response.text.strip()[:300] or f"HTTP {response.status_code}"


@dataclass(frozen=True)
class Image:
    url: str
    cost_usd: float
    payment_tx: str


@dataclass(frozen=True)
class RemovedBackground:
    url: str
    cost_usd: float
    payment_tx: str


@dataclass(frozen=True)
class JobResult:
    job_id: str
    cost_usd: float
    payment_tx: str
    note: str


@dataclass(frozen=True)
class TTSResult:
    audio_b64: str
    voice: str
    cost_usd: float
    payment_tx: str


class CreditClient:
    """Drop-in replacement for TrappistClient that pays with credits (tokens), not x402.

    Every method has the same signature and return type as TrappistClient so the
    Toolbox can use it without knowing which mode it's in.
    """

    def __init__(self, base_url: str, wallet: str, http: httpx.AsyncClient | None = None):
        self.base_url = base_url.rstrip("/")
        self.wallet = wallet
        self.http = http or httpx.AsyncClient(timeout=180)
        # temporary url -> prompt, job id -> prompt: lets a permanent upload land in the gallery with its prompt
        self._prompts: dict[str, str] = {}
        self._job_prompts: dict[str, str] = {}
        # temporary url -> upload task, so approving an image never uploads (or saves) it twice
        self._permanent: dict[str, asyncio.Future] = {}
        self._background: set[asyncio.Task] = set()

    @staticmethod
    def _remember(store: dict, key: str, value: str) -> None:
        if key:
            if len(store) >= _MAX_TRACKED:
                store.pop(next(iter(store)))
            store[key] = value

    def _spawn(self, coro) -> None:
        task = asyncio.ensure_future(coro)
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    async def _post(self, path: str, payload: dict) -> dict:
        try:
            response = await self.http.post(f"{self.base_url}{path}", json=payload, timeout=60)
        except httpx.HTTPError as exc:
            raise CreditError(f"The API is unreachable ({type(exc).__name__})") from exc
        if response.status_code != 200:
            raise CreditError(_detail(response))
        return response.json()

    async def generate_image(self, prompt: str) -> Image:
        body = await self._post("/api/generate/image", {"walletAddress": self.wallet, "prompt": prompt})
        self._remember(self._prompts, body["url"], prompt)
        # Every paid image goes to the private gallery, not only the approved ones (the temporary link expires)
        self._spawn(self.reupload_permanent(body["url"]))
        return Image(url=body["url"], cost_usd=0.01, payment_tx="credits")

    async def edit_image(self, image_url: str, prompt: str) -> Image:
        body = await self._post(
            "/api/generate/edit-image",
            {"walletAddress": self.wallet, "imageUrl": image_url, "prompt": prompt},
        )
        self._remember(self._prompts, body["url"], f"Edit: {prompt}")
        return Image(url=body["url"], cost_usd=0.03, payment_tx="credits")

    async def remove_background(self, image_url: str) -> RemovedBackground:
        body = await self._post(
            "/api/generate/remove-background",
            {"walletAddress": self.wallet, "imageUrl": image_url},
        )
        self._remember(self._prompts, body["url"], "Background removed")
        return RemovedBackground(url=body["url"], cost_usd=0.015, payment_tx="credits")

    async def generate_music(self, lyrics: str = "", tags: str = "electronic, dark, cinematic",
                              quality: str = "hm") -> JobResult:
        body = await self._post(
            "/api/generate/music",
            {"walletAddress": self.wallet, "lyrics": lyrics, "tags": tags, "quality": quality},
        )
        self._remember(self._job_prompts, body.get("job_id", ""), (lyrics or tags)[:300])
        return JobResult(
            job_id=body.get("job_id", ""), cost_usd=0.35, payment_tx="credits",
            note=body.get("note", "Music generation started. Poll the job_id."),
        )

    async def generate_3d(self, image_url: str, with_texture: bool = False) -> JobResult:
        body = await self._post(
            "/api/generate/3d",
            {"walletAddress": self.wallet, "imageUrl": image_url, "withTexture": with_texture},
        )
        self._remember(self._job_prompts, body.get("job_id", ""), "3D model")
        return JobResult(
            job_id=body.get("job_id", ""), cost_usd=0.75 if with_texture else 0.50, payment_tx="credits",
            note=body.get("note", "3D generation started. Poll the job_id."),
        )

    async def generate_video(self, prompt: str, image_url: str = "", duration: int = 5,
                             aspect_ratio: str = "16:9", audio: bool = True) -> JobResult:
        payload = {"walletAddress": self.wallet, "prompt": prompt, "duration": duration,
                   "aspectRatio": aspect_ratio, "audio": audio}
        if image_url:
            payload["imageUrl"] = image_url
        body = await self._post("/api/generate/video", payload)
        self._remember(self._job_prompts, body.get("job_id", ""), prompt)
        return JobResult(
            job_id=body.get("job_id", ""), cost_usd=1.0 if duration >= 10 else 0.50, payment_tx="credits",
            note=body.get("note", "Video generation started. Poll the job_id."),
        )

    async def tts(self, text: str, voice: str = "") -> TTSResult:
        payload = {"walletAddress": self.wallet, "text": text}
        if voice:
            payload["voice"] = voice
        body = await self._post("/api/tts", payload)
        return TTSResult(
            audio_b64=body.get("audioBase64", ""), voice=body.get("voice", ""),
            cost_usd=0.005, payment_tx="credits",
        )

    async def poll_job(self, job_id: str) -> dict:
        try:
            response = await self.http.get(f"{self.base_url}/api/jobs/{job_id}", timeout=30)
            if response.status_code == 200:
                job = response.json()
                result_url = (job.get("result") or {}).get("url", "") if isinstance(job, dict) else ""
                if job.get("status") == "completed" and result_url and job_id in self._job_prompts:
                    self._remember(self._prompts, result_url, self._job_prompts[job_id])
                return job
            return {"status": "error", "error": f"HTTP {response.status_code}"}
        except httpx.HTTPError as exc:
            return {"status": "error", "error": str(exc)}

    async def upload_image(self, image_base64: str) -> str:
        """Upload an image (base64) to get an https URL. Tries the backend, then free hosts."""
        import base64 as _b64
        image_bytes = _b64.b64decode(image_base64)
        # Try the backend upload endpoint first
        try:
            response = await self.http.post(
                f"{self.base_url}/api/v1/agent/upload-image",
                json={"wallet": self.wallet, "image_base64": image_base64},
                timeout=60,
            )
            if response.status_code == 200:
                return response.json()["url"]
        except Exception:
            pass
        # Fallback: 0x0.st
        try:
            import tempfile, os
            with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as tmp:
                tmp.write(image_bytes)
                tmp_path = tmp.name
            with open(tmp_path, "rb") as f:
                response = await self.http.post(
                    "https://0x0.st", files={"file": ("photo.jpg", f, "image/jpeg")}, timeout=60,
                )
            os.unlink(tmp_path)
            if response.status_code == 200 and response.text.strip().startswith("https://"):
                return response.text.strip()
        except Exception:
            pass
        # Last fallback: catbox.moe
        try:
            response = await self.http.post(
                "https://catbox.moe/user/api.php",
                data={"reqtype": "fileupload", "fileToUpload": image_bytes},
                timeout=60,
            )
            if response.status_code == 200 and response.text.strip().startswith("https://"):
                return response.text.strip()
        except Exception:
            pass
        raise CreditError("Could not upload the image (all hosts failed)")

    async def reupload_permanent(self, url: str) -> str:
        """Download a file from a temporary URL, re-upload it for a permanent URL and add it to the private gallery."""
        task = self._permanent.get(url)
        if task is None:
            task = asyncio.ensure_future(self._reupload_and_save(url))
            self._permanent[url] = task
        result = await task
        if result == url:
            self._permanent.pop(url, None)  # failed: allow a retry
        return result

    async def _reupload_and_save(self, url: str) -> str:
        try:
            resp = await self.http.get(url, timeout=120)
            if resp.status_code != 200:
                return url
            content = resp.content
            path = url.split("?")[0].lower()
            ext = next((e for e in (".mp4", ".webm", ".mp3", ".wav", ".glb", ".gltf", ".png", ".webp", ".jpg", ".jpeg")
                        if path.endswith(e)), None)
            if ext is None:
                ctype = resp.headers.get("content-type", "")
                ext = (".mp4" if "video" in ctype else ".mp3" if "audio" in ctype else
                       ".glb" if "gltf" in ctype else ".png" if "png" in ctype else ".jpg")
            permanent = await self._upload_to_backend(content, ext)
        except Exception as exc:
            log.warning("reupload_permanent failed for %s: %s", url, exc)
            return url
        await self.save_generation(permanent, _ASSET_TYPE_BY_EXT.get(ext, ""), self._prompts.get(url, ""))
        return permanent

    async def save_generation(self, asset_url: str, asset_type: str, prompt: str = "") -> None:
        """Best effort: show a permanent asset in the user's private gallery on the website."""
        if not asset_type:
            return
        try:
            response = await self.http.post(
                f"{self.base_url}/api/v1/agent/save-generation",
                json={"wallet": self.wallet, "asset_url": asset_url, "asset_type": asset_type, "prompt": prompt},
                timeout=30,
            )
            if response.status_code != 200:
                log.warning("gallery save refused (%s): %s", response.status_code, response.text[:200])
        except Exception as exc:
            log.warning("gallery save failed: %s", exc)

    async def push_session(self, name: str, title: str, message_count: int, site_url: str, assets: dict) -> None:
        """Best effort: publish a summary of a saved session so it shows on the website profile."""
        try:
            response = await self.http.post(
                f"{self.base_url}/api/v1/agent/save-session",
                json={"wallet": self.wallet, "name": name, "title": title, "message_count": message_count,
                      "site_url": site_url, "assets": assets},
                timeout=30,
            )
            if response.status_code != 200:
                log.warning("session sync refused (%s): %s", response.status_code, response.text[:200])
        except Exception as exc:
            log.warning("session sync failed: %s", exc)

    async def drop_session(self, name: str) -> None:
        try:
            await self.http.post(f"{self.base_url}/api/v1/agent/delete-session",
                                 json={"wallet": self.wallet, "name": name}, timeout=30)
        except Exception as exc:
            log.warning("session delete sync failed: %s", exc)

    async def reupload_permanent_bytes(self, data: bytes, ext: str = ".mp3") -> str:
        """Upload raw bytes for a permanent URL."""
        return await self._upload_to_backend(data, ext)

    async def _upload_to_backend(self, data: bytes, ext: str) -> str:
        """Upload bytes to the backend (R2/CloudFront). Falls back to catbox.moe."""
        try:
            import base64 as _b64
            b64 = _b64.b64encode(data).decode()
            response = await self.http.post(
                f"{self.base_url}/api/v1/agent/upload-asset",
                json={"wallet": self.wallet, "image_base64": b64, "ext": ext},
                timeout=120,
            )
            if response.status_code == 200:
                result = response.json()
                if "url" in result:
                    return result["url"]
        except Exception as exc:
            log.warning("backend upload failed: %s", exc)
        try:
            upload_resp = await self.http.post(
                "https://catbox.moe/user/api.php",
                data={"reqtype": "fileupload"},
                files={"fileToUpload": (f"asset{ext}", data)},
                timeout=120,
            )
            if upload_resp.status_code == 200:
                catbox_url = upload_resp.text.strip()
                if catbox_url.startswith("https://"):
                    return catbox_url
        except Exception as exc:
            log.warning("catbox upload error: %s", exc)
        raise CreditError("Could not upload asset (backend and catbox both failed)")