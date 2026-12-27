from __future__ import annotations

import json
import re
import httpx

from app.config import CAPTION_GEN_API_URL


def _extract_captions_from_payload(payload: object) -> list[str]:
    if isinstance(payload, list):
        return [str(item).strip() for item in payload if str(item).strip()]
    if isinstance(payload, dict):
        for key in ("captions", "results", "data", "items", "lines", "output"):
            if key in payload:
                val = payload[key]
                if isinstance(val, list):
                    return [str(item).strip() for item in val if str(item).strip()]
                if isinstance(val, str):
                    return _split_caption_text(val)
        if "caption" in payload and isinstance(payload["caption"], str):
            return [payload["caption"].strip()]
        if "text" in payload and isinstance(payload["text"], str):
            return _split_caption_text(payload["text"])
    if isinstance(payload, str):
        return _split_caption_text(payload)
    return []


def _split_caption_text(text: str) -> list[str]:
    lines = [re.sub(r"^\s*\d+[\.\)]\s*", "", line).strip() for line in text.splitlines()]
    return [line for line in lines if line]


def _local_documentary_fallback(topic: str, tone: str, count: int) -> list[str]:
    templates = [
        f"In the quiet margins of {topic}, a hidden story begins to unfold.",
        f"What appears ordinary at first glance reveals an extraordinary chapter of {topic}.",
        f"For generations, forces unseen have shaped the world around {topic}.",
        f"Step closer, and every detail of {topic} speaks with unmistakable clarity.",
        f"In the end, {topic} reminds us how fragile—and resilient—our world truly is.",
        f"Shot by shot, {topic} captures a fleeting moment frozen in time.",
        f"Beyond the horizon of {topic} lies a truth waiting to be witnessed.",
    ]
    return templates[:count]


async def generate_captions_from_worker(
    topic: str,
    platform: str = "YouTube",
    tone: str = "cinematic",
    count: int = 5,
) -> dict:
    """Call freecaptiongen worker with graceful fallback when the worker times out."""
    body = {
        "topic": topic,
        "platform": platform,
        "tone": tone,
        "count": count,
    }
    last_error: str | None = None
    async with httpx.AsyncClient(timeout=35.0) as client:
        for _ in range(2):
            try:
                resp = await client.post(
                    CAPTION_GEN_API_URL,
                    headers={"content-type": "application/json"},
                    json=body,
                )
                if resp.status_code == 200:
                    try:
                        parsed = resp.json()
                    except json.JSONDecodeError:
                        parsed = resp.text
                    captions = _extract_captions_from_payload(parsed)
                    if captions:
                        return {
                            "captions": captions[:count],
                            "source": "freecaptiongen.freeimggen.workers.dev",
                            "raw": parsed,
                            "fallback_used": False,
                        }
                last_error = f"HTTP {resp.status_code}: {resp.text[:300]}"
            except Exception as exc:
                last_error = str(exc)

    fallback = _local_documentary_fallback(topic, tone, count)
    return {
        "captions": fallback,
        "source": "doczen-local-fallback",
        "warning": f"Remote caption worker unavailable ({last_error}); generated local documentary lines instead.",
        "fallback_used": True,
    }
