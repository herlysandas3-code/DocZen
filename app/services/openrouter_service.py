from __future__ import annotations

import asyncio
import json
import re
import time
import httpx

from app.models import (
    DEFAULT_SERIES_ENVIRONMENT,
    SeriesCharacter,
    default_secret_billionaire_characters,
)
from app.services.alerts_service import raise_alert
from app.settings_store import load_settings

FREE_OPENROUTER_MODELS = [
    {"id": "openrouter/free", "name": "OpenRouter Auto Free Router (Recommended)"},
    {"id": "nvidia/nemotron-3.5-lightning:free", "name": "NVIDIA Nemotron 3.5 Lightning (Free)"},
    {"id": "nvidia/nemotron-3.5-super-vl:free", "name": "NVIDIA Nemotron 3.5 Super VL (Free)"},
    {"id": "particle-ai/particle-1:free", "name": "Particle AI Particle 1 (Free)"},
    {"id": "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free", "name": "NVIDIA Nemotron 3 Nano Omni (Free)"},
]

_CACHED_FREE_MODELS: list[dict] = []
_CACHE_TS: float = 0.0


async def fetch_live_free_models() -> list[dict]:
    global _CACHED_FREE_MODELS, _CACHE_TS
    now = time.time()
    if _CACHED_FREE_MODELS and (now - _CACHE_TS) < 900:
        return _CACHED_FREE_MODELS

    for _attempt in range(3):
        try:
            async with httpx.AsyncClient(timeout=20.0) as client:
                resp = await client.get("https://openrouter.ai/api/v1/models")
                if resp.status_code == 200:
                    raw_models = resp.json().get("data", [])
                    live: list[dict] = [
                        {"id": "openrouter/free", "name": "OpenRouter Auto Free Router (Recommended)"}
                    ]
                    seen = {"openrouter/free"}
                    for m in raw_models:
                        mid = str(m.get("id", ""))
                        pricing = m.get("pricing") or {}
                        is_zero = str(pricing.get("prompt", "")) == "0" and str(pricing.get("completion", "")) == "0"
                        arch = m.get("architecture") or {}
                        out_mods = arch.get("output_modalities") or []
                        params = m.get("supported_parameters") or []
                        is_text_chat = out_mods == ["text"] and "temperature" in params
                        if mid and mid not in seen and is_text_chat and (mid.endswith(":free") or is_zero):
                            seen.add(mid)
                            live.append({"id": mid, "name": str(m.get("name") or mid)})
                    if len(live) > 1:
                        _CACHED_FREE_MODELS = live[:40]
                        _CACHE_TS = now
                        return _CACHED_FREE_MODELS
            break
        except (httpx.TimeoutException, httpx.RemoteProtocolError, httpx.ConnectError, httpx.ReadError, httpx.WriteError, httpx.PoolTimeout):
            if _attempt < 2:
                await asyncio.sleep(3 * (_attempt + 1))
                continue
            break
        except Exception:
            break

    return FREE_OPENROUTER_MODELS


def _extract_json_object(raw: str) -> dict:
    cleaned = re.sub(r"<think>.*?</think>", "", raw, flags=re.DOTALL).strip()
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.IGNORECASE | re.DOTALL).strip()
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
        if not match:
            raise ValueError(f"Model did not return valid JSON: {cleaned[:300]}")
        return json.loads(match.group(0))


async def generate_documentary_script(
    topic: str,
    scene_count: int | None = None,
    tone: str = "cinematic suspense drama",
    language: str = "English",
    model: str | None = None,
    episode_number: int | None = None,
    environment: str = DEFAULT_SERIES_ENVIRONMENT,
    characters: list[SeriesCharacter] | None = None,
    continuity_summary: str = "",
    reference_image_available: bool = False,
) -> dict:
    settings = load_settings()
    api_key = settings.openrouter.api_key.strip()
    if not api_key:
        raise ValueError("OpenRouter API key is not configured. Add it in the API & Alerts tab.")

    live_models = await fetch_live_free_models()
    primary_model = (model or settings.openrouter.model or "openrouter/free").strip()

    candidate_models: list[str] = []
    curated_ids = [m["id"] for m in FREE_OPENROUTER_MODELS]
    for mid in [primary_model, *curated_ids, *[m["id"] for m in live_models]]:
        if mid and mid not in candidate_models:
            candidate_models.append(mid)

    target_scene_count = scene_count or 4
    series_characters = characters or default_secret_billionaire_characters()
    if len(series_characters) < 2:
        raise ValueError("A continuing series requires at least two recurring characters.")
    characters_by_id = {character.id: character for character in series_characters}
    if len(characters_by_id) != len(series_characters):
        raise ValueError("Recurring character ids must be unique.")
    character_aliases = {}
    for character in series_characters:
        character_aliases[character.id.casefold()] = character.id
        character_aliases[character.name.casefold()] = character.id
        character_aliases[character.name.split()[0].casefold()] = character.id
    character_guide = "\n".join(
        f"- id={character.id}; name={character.name}; fixed appearance: {character.appearance}; "
        f"assigned voice id: {character.voice}"
        for character in series_characters
    )
    system_prompt = (
        "You are the continuity writer for one serialized, fictional Secret Billionaire short-video story. "
        "Never replace, rename, redesign, or reset an established character, relationship, secret, or location. "
        "Return ONLY valid JSON with no markdown fences or extra prose. "
        "JSON schema: "
        '{"title": "short, irresistible episode title", '
        '"description": "brief social-video description with 3 hashtags", '
        '"tags": ["tag1", "tag2", "tag3"], '
        '"continuity_summary": "compact canon update, including changed relationships/secrets and the exact unresolved cliffhanger", '
        '"scenes": [{"image_prompt": "photorealistic cinematic shot prompt with subject, setting, composition, and lighting; no text", '
        '"character_ids": ["ids of recurring characters visible in the shot"], '
        '"speaker_id": "id of the recurring character speaking this line", '
        '"narration": "short in-character spoken line for this scene"}]}. '
        f"Create exactly {target_scene_count} scenes and target a 30-second finished video: "
        "the complete narration must contain 64-68 spoken words total, split naturally across scenes. "
        "Use only the supplied character ids as speakers and visible people. Every scene's narration is spoken "
        "by its speaker_id; do not add speaker labels to the spoken line. Include the speaker in character_ids. "
        "The continuity_summary must be under 1200 characters and retain canon facts needed by the next episode. "
        "The first spoken line must hook immediately; the final spoken line must end on an unresolved cliffhanger. "
        "Never resolve the series mystery or add a call to action. Keep every character and event fictional."
    )
    episode_label = f"Episode number: {episode_number}. Include it in the title." if episode_number is not None else (
        "No episode number was supplied; write the opening of this same serialized story, not a standalone story."
    )
    continuity_instruction = (
        f"Authoritative story continuity from completed episodes:\n{continuity_summary.strip()}"
        if continuity_summary.strip()
        else "This is episode one. Introduce the supplied recurring cast and environment; establish an ongoing mystery."
    )
    user_prompt = (
        f"Write episode {episode_number or 1} of the {tone} Secret Billionaire story in {language}. "
        f"Series premise: {topic}. {episode_label}\n"
        f"Fixed environment and visual world:\n{environment.strip()}\n"
        f"Recurring cast (these exact ids, names, and appearances are canon):\n{character_guide}\n"
        f"{continuity_instruction}\n"
        f"Create exactly {target_scene_count} scenes. Continue directly from the latest unresolved event when prior "
        "continuity exists. Keep the same character identities, appearances, relationships, and setting. "
        "Make scene 1's first spoken words an instantly catchy hook; escalate the story and end scene 4 with a "
        "new unresolved cliffhanger. Target 64-68 words across all narration. Assign each scene to a supplied "
        "character as speaker_id and list the visible recurring characters in character_ids. "
        "Image prompts must be distinct cinematic shots in the same visual world, matching the fixed cast designs; "
        "no captions, logos, signs, or readable text."
    )

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "HTTP-Referer": "http://localhost:8000",
        "X-Title": "Doczen",
    }

    last_error = ""
    request_timeout = httpx.Timeout(connect=30.0, read=120.0, write=60.0, pool=30.0)
    async with httpx.AsyncClient(timeout=request_timeout) as client:
        for chosen_model in candidate_models[:6]:
            try:
                resp = None
                net_error = None
                for net_try in range(4):
                    try:
                        resp = await client.post(
                            "https://openrouter.ai/api/v1/chat/completions",
                            headers=headers,
                            json={
                                "model": chosen_model,
                                "messages": [
                                    {"role": "system", "content": system_prompt},
                                    {"role": "user", "content": user_prompt},
                                ],
                                "temperature": 0.7,
                                "reasoning": {"enabled": False},
                            },
                        )
                        net_error = None
                        break
                    except (httpx.TimeoutException, httpx.RemoteProtocolError, httpx.ConnectError, httpx.ReadError, httpx.WriteError, httpx.PoolTimeout) as exc:
                        net_error = exc
                        if net_try < 3:
                            await asyncio.sleep(4 * (net_try + 1))
                            continue
                        break
                if net_error is not None:
                    last_error = f"{chosen_model}: {type(net_error).__name__}: {net_error}"
                    continue

                rem_hdr = resp.headers.get("x-ratelimit-remaining")
                if rem_hdr is not None:
                    try:
                        rem_val = int(rem_hdr)
                        if rem_val <= settings.openrouter.low_rate_limit_threshold:
                            raise_alert(
                                "openrouter",
                                "OpenRouter Free Rate Limit Low",
                                f"Only {rem_val} OpenRouter requests remaining in the current window.",
                                severity="warning",
                            )
                    except ValueError:
                        pass

                if resp.status_code == 401:
                    raise_alert(
                        "openrouter",
                        "OpenRouter API Key Invalid",
                        "OpenRouter returned HTTP 401 Unauthorized. Check your API key in Settings.",
                        severity="critical",
                    )
                    raise RuntimeError("OpenRouter HTTP 401 Unauthorized")

                if resp.status_code == 402:
                    raise_alert(
                        "openrouter",
                        "OpenRouter Credits Exhausted",
                        "OpenRouter returned HTTP 402 Payment Required. Your API credits are depleted.",
                        severity="critical",
                    )
                    raise RuntimeError("OpenRouter HTTP 402: Credits exhausted")

                if resp.status_code == 429:
                    raise_alert(
                        "openrouter",
                        "OpenRouter Rate Limit Reached",
                        f"Model {chosen_model} returned HTTP 429 rate limit.",
                        severity="warning",
                    )
                    last_error = f"{chosen_model} -> HTTP 429"
                    continue

                if resp.status_code != 200:
                    last_error = f"{chosen_model} -> HTTP {resp.status_code}: {resp.text[:250]}"
                    continue

                _msg = resp.json()["choices"][0]["message"]
                content = _msg.get("content") or _msg.get("reasoning") or ""
                parsed = _extract_json_object(content)
                raw_scenes = parsed.get("scenes") or []
                scenes = []
                invalid_character = None
                for scene in raw_scenes:
                    if not isinstance(scene, dict) or not scene.get("image_prompt") or not scene.get("narration"):
                        continue
                    raw_speaker_id = str(scene.get("speaker_id") or "").strip()
                    speaker_id = character_aliases.get(raw_speaker_id.casefold(), "")
                    if not speaker_id:
                        invalid_character = raw_speaker_id or "(missing speaker_id)"
                        break
                    visible_ids = scene.get("character_ids")
                    if not isinstance(visible_ids, list):
                        visible_ids = [speaker_id]
                    visible_ids = list(dict.fromkeys(
                        character_aliases[str(character_id).strip().casefold()]
                        for character_id in visible_ids
                        if str(character_id).strip().casefold() in character_aliases
                    ))
                    if speaker_id not in visible_ids:
                        visible_ids.append(speaker_id)
                    visible_guide = "; ".join(
                        f"{characters_by_id[character_id].name}: "
                        f"{characters_by_id[character_id].appearance}"
                        for character_id in visible_ids
                    )
                    image_prompt = str(scene["image_prompt"]).strip()
                    reference_instruction = (
                        "Use reference image 0 as the identity and visual-style guide; "
                        if reference_image_available
                        else "Treat the fixed textual designs as the identity and visual-style guide; "
                    )
                    image_prompt = (
                        f"{image_prompt}. Shared series environment: {environment.strip()}. "
                        f"Canonical visible character designs: {visible_guide}. "
                        f"{reference_instruction}preserve each "
                        "visible character's exact face, hair, age, build, and signature clothing."
                    )
                    speaker = characters_by_id[speaker_id]
                    scenes.append(
                        {
                            "image_prompt": image_prompt,
                            "narration": str(scene["narration"]).strip(),
                            "character_ids": visible_ids,
                            "speaker_id": speaker_id,
                            "speaker_name": speaker.name,
                            "speaker_voice": speaker.voice,
                        }
                    )
                if invalid_character is not None:
                    last_error = (
                        f"{chosen_model} assigned an unknown or missing speaker id: {invalid_character}"
                    )
                    continue
                if not scenes or len(scenes) != target_scene_count:
                    last_error = (
                        f"{chosen_model} returned {len(scenes)} complete scenes"
                        f"; expected {target_scene_count}"
                    )
                    continue

                narration_text = " ".join(
                    scene["narration"] for scene in scenes
                )
                narration_word_count = len(
                    re.findall(r"\b[\w’'-]+\b", narration_text)
                )
                if not 58 <= narration_word_count <= 72:
                    last_error = (
                        f"{chosen_model} returned {narration_word_count} narration words; "
                        "expected 58-72 for a roughly 30-second video"
                    )
                    continue
                updated_continuity = str(parsed.get("continuity_summary") or "").strip()
                if not updated_continuity or len(updated_continuity) > 1200:
                    last_error = (
                        f"{chosen_model} omitted the continuity summary or returned more than 1200 characters"
                    )
                    continue

                scenes_text = "\n\n".join(
                    scene["image_prompt"] for scene in scenes
                )
                narration_text = "\n\n".join(
                    scene["narration"] for scene in scenes
                )
                return {
                    "title": str(parsed.get("title") or topic).strip(),
                    "description": str(parsed.get("description") or topic).strip(),
                    "tags": [str(t) for t in (parsed.get("tags") or [])][:10],
                    "scenes": scenes,
                    "scenes_text": scenes_text,
                    "narration_text": narration_text,
                    "continuity_summary": updated_continuity,
                    "model_used": chosen_model,
                }
            except RuntimeError:
                raise
            except Exception as exc:
                last_error = f"{chosen_model}: {exc}"

    raise RuntimeError(f"OpenRouter script generation failed: {last_error}")
