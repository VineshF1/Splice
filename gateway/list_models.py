"""Print the model ids your NVIDIA_API_KEY can use.

Run this once, then put the three ids you pick into .env as CHEAP_MODEL,
STRONG_MODEL and FALLBACK_MODEL. Nothing in the app hardcodes model names.

    python list_models.py
"""

from __future__ import annotations

import asyncio
import sys

import httpx

from app.config import load_settings


async def main() -> int:
    settings = load_settings()
    if not settings.nvidia_api_key:
        print("NVIDIA_API_KEY is empty. Set it in .env first.", file=sys.stderr)
        return 1

    url = f"{settings.nvidia_base_url.rstrip('/')}/models"
    headers = {"Authorization": f"Bearer {settings.nvidia_api_key}"}

    async with httpx.AsyncClient(timeout=httpx.Timeout(settings.request_timeout_s)) as client:
        try:
            response = await client.get(url, headers=headers)
        except httpx.HTTPError as exc:
            print(f"Request to {url} failed: {exc}", file=sys.stderr)
            return 1

    if response.status_code != 200:
        print(f"HTTP {response.status_code} from {url}: {response.text[:500]}", file=sys.stderr)
        return 1

    payload = response.json()
    models = payload.get("data", [])
    if not models:
        print("Provider returned no models.", file=sys.stderr)
        return 1

    print(f"{len(models)} models available at {settings.nvidia_base_url}\n")
    for item in models:
        print(f"  {item.get('id', '<no id>')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
