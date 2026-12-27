import asyncio
import json
from pathlib import Path

import httpx

async def test():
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
        "Write a 4-scene cinematic documentary script about the Dyatlov Pass incident. "
        "Return ONLY valid JSON with title, description, tags, and scenes array. "
        "Each scene has narration, image_prompt, and motion. Return JSON only."
    )

    async with httpx.AsyncClient(timeout=60.0) as client:
        resp = await client.post(
            "https://openrouter.ai/api/v1/chat/completions",
            headers=headers,
            json={
                "model": "openrouter/free",
                "messages": [
                    {"role": "user", "content": user_prompt},
                ],
                "temperature": 0.7,
            },
        )
        print(f"Status: {resp.status_code}")
        if resp.status_code == 200:
            content = resp.json()["choices"][0]["message"]["content"]
            print(f"Content length: {len(content)}")
            print(f"Content preview:\n{content[:2000]}")
        else:
            print(f"Error: {resp.text[:500]}")

if __name__ == "__main__":
    asyncio.run(test())
