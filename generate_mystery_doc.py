"""
Doczen - Auto-generate a documentary about a REAL mysterious incident.

Pipeline:
  1. OpenRouter -> generate script (title, description, tags, scenes with narration + image prompts)
  2. /api/v1/generate-documentary -> images (Cloudflare) + TTS (Edge) + Ken Burns FFmpeg render
  3. /api/publish -> auto-post to YouTube & Facebook

Run:  python generate_mystery_doc.py
"""
from __future__ import annotations

import asyncio
import json
import uuid
import httpx

BASE = "http://localhost:8000"

# ---------------------------------------------------------------------------
# Step 1: Generate a script about a real mysterious incident via OpenRouter
# ---------------------------------------------------------------------------
MYSTERY_TOPIC = (
    "The Dyatlov Pass incident of 1959 — nine experienced hikers died under "
    "mysterious circumstances in the northern Ural Mountains. Their tent was "
    "found ripped open from the inside, bodies scattered in the snow with "
    "unexplained injuries, radiation traces, and no clear cause of death."
)

OPENROUTER_SYSTEM = """You are a documentary scriptwriter. Return ONLY valid JSON, no markdown fences, no prose.

Schema:
{
  "title": "short compelling documentary title",
  "description": "2-3 sentence social video description with 2-3 hashtags",
  "tags": ["tag1", "tag2", "tag3"],
  "scenes": [
    {
      "narration": "short spoken line (6-10 words, cinematic, no speaker label)",
      "image_prompt": "photorealistic cinematic shot prompt, subject, setting, composition, lighting, no text",
      "motion": "zoom_in | zoom_out | pan_left_right | pan_right_left | pan_up_down"
    }
  ]
}

Rules:
- Exactly 4 scenes.
- Total narration across all scenes: 45-55 spoken words (roughly 30-second video).
- Scene 1: hook immediately with the mystery.
- Scene 4: end on an unresolved cliffhanger / unanswered question.
- Never add a call to action. Keep it mysterious, cinematic, respectful of the real event.
- Every image_prompt must describe a distinct visual shot, no readable text, logos, or signs.
- Each scene gets a different Ken Burns motion, cycling: zoom_in, pan_left_right, zoom_out, pan_right_left.
"""

async def generate_script_via_openrouter() -> dict:
    import os
    from pathlib import Path
    settings_path = Path("data/settings.json")
    if not settings_path.is_file():
        settings_path = Path(__file__).resolve().parent.parent / "data" / "settings.json"
    with open(settings_path, encoding="utf-8") as f:
        disk_settings = json.load(f)
    real_key = disk_settings["openrouter"]["api_key"]

    headers = {
        "Authorization": f"Bearer {real_key}",
        "Content-Type": "application/json",
        "HTTP-Referer": "http://localhost:8000",
        "X-Title": "Doczen Mystery Documentary",
    }
    user_prompt = (
        f"Write a 4-scene cinematic documentary script about this REAL mysterious incident:\n"
        f"{MYSTERY_TOPIC}\n\n"
        f"Target ~50 total narration words. Return JSON only."
    )

    async with httpx.AsyncClient(timeout=90.0) as client:
        for model in ["openrouter/free", "meta-llama/llama-3.3-70b-instruct:free"]:
            try:
                resp = await client.post(
                    "https://openrouter.ai/api/v1/chat/completions",
                    headers=headers,
                    json={
                        "model": model,
                        "messages": [
                            {"role": "system", "content": OPENROUTER_SYSTEM},
                            {"role": "user", "content": user_prompt},
                        ],
                        "temperature": 0.7,
                    },
                )
                if resp.status_code != 200:
                    continue
                content = resp.json()["choices"][0]["message"]["content"]
                cleaned = content.replace("```json", "").replace("```", "").strip()
                parsed = json.loads(cleaned)
                return {
                    "title": parsed.get("title", "Mystery Documentary"),
                    "description": parsed.get("description", ""),
                    "tags": parsed.get("tags", []),
                    "scenes": parsed.get("scenes", []),
                    "model_used": model,
                }
            except Exception as exc:
                print(f"  OpenRouter model {model} failed: {exc}")
                continue

    raise RuntimeError("All OpenRouter models failed to generate a script.")


# ---------------------------------------------------------------------------
# Step 2: Generate the documentary via the one-shot API
# ---------------------------------------------------------------------------
async def generate_documentary(script: dict) -> dict:
    scenes_input = []
    for idx, sc in enumerate(script["scenes"]):
        scenes_input.append({
            "title": f"Scene {idx + 1}",
            "narration": sc["narration"],
            "image_prompt": sc["image_prompt"],
            "motion": sc.get("motion", "zoom_in"),
        })

    req = {
        "title": script["title"],
        "topic": MYSTERY_TOPIC,
        "voice": "en-AU-WilliamMultilingualNeural",
        "tts_rate": "+0%",
        "tts_pitch": "+0Hz",
        "render_settings": {
            "aspect_ratio": "9:16",
            "fps": 25,
            "burn_subtitles": True,
            "subtitle_style": "documentary_box",
            "film_grain": False,
            "vignette": True,
            "fade_transitions": True,
            "scene_padding_sec": 0.6,
        },
        "scenes": scenes_input,
        "generate_social_captions": True,
        "caption_platform": "YouTube",
        "caption_tone": "cinematic",
    }

    async with httpx.AsyncClient(timeout=600.0) as client:
        resp = await client.post(f"{BASE}/api/v1/generate-documentary", json=req)
        if resp.status_code != 200:
            raise RuntimeError(f"Documentary generation failed: {resp.status_code} {resp.text[:500]}")
        return resp.json()


# ---------------------------------------------------------------------------
# Step 3: Auto-post to YouTube & Facebook
# ---------------------------------------------------------------------------
async def auto_post(project_id: str, script: dict) -> dict:
    req = {
        "project_id": project_id,
        "title": script["title"],
        "description": script["description"],
        "tags": script.get("tags", []),
        "post_to_facebook": True,
        "post_to_youtube": True,
        "youtube_privacy": "public",
    }
    async with httpx.AsyncClient(timeout=600.0) as client:
        resp = await client.post(f"{BASE}/api/publish", json=req)
        if resp.status_code != 200:
            raise RuntimeError(f"Auto-post failed: {resp.status_code} {resp.text[:500]}")
        return resp.json()


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
async def main():
    print("=" * 60)
    print("Doczen — Real Mystery Incident Documentary Generator")
    print("=" * 60)

    # Step 1: Script
    print("\n[1/3] Generating script via OpenRouter...")
    script = await generate_script_via_openrouter()
    print(f"  Title: {script['title']}")
    print(f"  Model: {script['model_used']}")
    print(f"  Scenes: {len(script['scenes'])}")
    for i, sc in enumerate(script["scenes"], 1):
        print(f"    Scene {i}: {sc['narration'][:80]}... ({sc.get('motion', 'zoom_in')})")
    total_words = sum(len(sc["narration"].split()) for sc in script["scenes"])
    print(f"  Total narration words: {total_words}")

    # Step 2: Render
    print("\n[2/3] Generating images + TTS + Ken Burns render (this may take a few minutes)...")
    result = await generate_documentary(script)
    print(f"  Status: {result['status']}")
    print(f"  Video URL: {result['video_url']}")
    print(f"  Duration: {result.get('duration_sec', 0)}s")
    print(f"  SRT URL: {result.get('srt_url')}")
    if result.get("social_captions"):
        print(f"  Social captions: {len(result['social_captions'])} generated")

    project_id = result["project_id"]

    # Step 3: Auto-post
    print("\n[3/3] Auto-posting to YouTube & Facebook...")
    post_result = await auto_post(project_id, script)
    for platform, res in post_result.items():
        if platform == "youtube":
            print(f"  YouTube: https://www.youtube.com/watch?v={res.get('video_id')}")
        elif platform == "facebook":
            print(f"  Facebook: {res.get('post_url')}")

    print("\n" + "=" * 60)
    print("DONE! Documentary generated and auto-posted.")
    print(f"  Watch: {BASE}{result['video_url']}")
    print("=" * 60)


if __name__ == "__main__":
    asyncio.run(main())