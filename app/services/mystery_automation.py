from __future__ import annotations

import asyncio
import json
import random
import re
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

import httpx

from app.config import ASPECT_PRESETS, PROJECTS_DIR
from app.models import Project, RenderSettings, Scene, SubtitleCue
from app.services.image_gen import _normalize_image_aspect_sync, generate_cloudflare_image
from app.services.openrouter_service import _extract_json_object
from app.services.social_poster import upload_to_facebook, upload_to_youtube
from app.services.tts_service import generate_edge_tts
from app.services.video_editor import RENDER_JOBS, RenderJobStatus, _render_project_sync
from app.settings_store import load_settings
from app.storage import project_dir, save_project

AUTOMATION_STATE_PATH = PROJECTS_DIR / "automation_state.json"

DEFAULT_INTERVAL_HOURS = 24
HEARTBEAT_SECONDS = 10
STALE_RUN_SECONDS = 90
ERROR_RETRY_MINUTES = 10
class DailyFreeLimitError(RuntimeError):
    """OpenRouter free daily request limit is used up for this account."""

    def __init__(self, message: str, reset_at: datetime) -> None:
        super().__init__(message)
        self.reset_at = reset_at


def _openrouter_daily_reset(resp: httpx.Response) -> datetime:
    """Return the time when the OpenRouter free daily limit resets (UTC)."""
    now = datetime.now(timezone.utc)
    raw = resp.headers.get("x-ratelimit-reset")
    if raw:
        try:
            value = float(raw)
            if value > 1e12:
                value /= 1000.0
            reset = datetime.fromtimestamp(value, tz=timezone.utc)
            if reset > now:
                return reset
        except (ValueError, OverflowError, OSError):
            pass
    retry_after = resp.headers.get("retry-after")
    if retry_after:
        try:
            reset = now + timedelta(seconds=max(0, int(float(retry_after))))
            if reset > now:
                return reset
        except (ValueError, OverflowError):
            pass
    midnight = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return midnight


DEFAULT_VOICE = "en-AU-WilliamMultilingualNeural"
DEFAULT_ASPECT_RATIO = "16:9"
MIN_DOCUMENTARY_SCENES = 6
_AUTO_MOTIONS = ["zoom_in", "pan_left_right", "zoom_out", "pan_right_left", "pan_up_down"]

# Free OpenRouter models that accept reasoning disabled and return text.
# Tested: nemotron-3.5-lightning wrote an 8-scene script in about 20 seconds.
MYSTERY_FREE_MODEL_FALLBACKS = [
    "nvidia/nemotron-3.5-lightning:free",
    "nvidia/nemotron-3.5-super-vl:free",
    "particle-ai/particle-1:free",
    "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free",
    "openrouter/free",
]

MYSTERY_TOPICS = [
    "The Dyatlov Pass Incident (1959)",
    "The Mary Celeste Ghost Ship (1872)",
    "The Tunguska Event (1908)",
    "The Voynich Manuscript",
    "The Flannan Isles Lighthouse Disappearance (1900)",
    "The Somerton Man — Tamam Shud Case (1948)",
    "The Roanoke Colony Disappearance (1590)",
    "The Wow! Signal (1977)",
    "The Sodder Children Disappearance (1945)",
    "The D.B. Cooper Hijacking (1971)",
    "The Lead Masks Case (1966)",
    "The Ourang Medan Ghost Ship",
    "The Dancing Plague of 1518",
    "The SS Baychimo Ghost Ship",
    "The Yuba County Five (1978)",
    "The Hinterkaifeck Farm Murders (1922)",
    "The Vela Incident (1979)",
    "The Max Headroom Signal Hijacking (1987)",
    "The Shugborough Inscription",
    "The Bloop Ocean Sound (1997)",
    "The Green Children of Woolpit",
    "The Isdal Woman (1970)",
    "The Disappearance of Frederick Valentich (1978)",
    "The Kentucky Meat Shower (1876)",
    "The Lake Anjikuni Village Disappearance (1930)",
    "The Battle of Los Angeles (1942)",
    "The Solway Firth Spaceman Photograph (1964)",
    "The Disappearance of Flight 19 (1945)",
    "The Hessdalen Lights of Norway",
    "The Marfa Lights Mystery",
    "The Phaistos Disc",
    "The Antikythera Mechanism",
    "The Cicada 3301 Internet Mystery",
    "The Disappearance of Amelia Earhart (1937)",
    "The Oak Island Money Pit",
    "The SS Cotopaxi Disappearance (1925)",
    "The Pollock Twins Mystery",
    "The Rendlesham Forest Incident (1980)",
    "The Phoenix Lights (1997)",
    "The Disappearance of the Beaumont Children (1966)",
]

_ACTIVE_TASK: asyncio.Task | None = None
_STATE_LOCK = asyncio.Lock()
_LAST_POLLINATIONS_TS: float = 0.0
_POLLINATIONS_MIN_INTERVAL = 48.0


def _image_suffix_or_none(data: bytes) -> str | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data.startswith(b"RIFF") and len(data) >= 12 and data[8:12] == b"WEBP":
        return ".webp"
    return None


async def _save_and_normalize_image(
    image_data: bytes,
    project_id: str,
    scene_id: str,
    aspect_ratio: str,
    provider: str,
) -> dict:
    suffix = _image_suffix_or_none(image_data)
    if not suffix or len(image_data) < 4096:
        raise RuntimeError(f"{provider} returned invalid or empty image data.")

    assets_dir = project_dir(project_id) / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)
    out_path = assets_dir / f"{scene_id}_{uuid.uuid4().hex[:8]}{suffix}"
    out_path.write_bytes(image_data)
    out_path = await asyncio.to_thread(_normalize_image_aspect_sync, out_path, aspect_ratio)
    preset = ASPECT_PRESETS.get(aspect_ratio, ASPECT_PRESETS["9:16"])
    return {
        "image_path": str(out_path),
        "image_url": f"/projects/{project_id}/assets/{out_path.name}",
        "model": provider,
        "aspect_ratio": aspect_ratio,
        "width": preset["width"],
        "height": preset["height"],
        "bytes": out_path.stat().st_size,
    }


async def _sleep_cancellable(seconds: float) -> None:
    remaining = max(0.0, seconds)
    while remaining > 0:
        if not load_automation_state().get("enabled"):
            raise asyncio.CancelledError()
        chunk = min(1.0, remaining)
        await asyncio.sleep(chunk)
        remaining -= chunk


async def _generate_pollinations_image(
    prompt: str,
    project_id: str,
    scene_id: str,
    aspect_ratio: str,
) -> dict:
    global _LAST_POLLINATIONS_TS
    full_prompt = (
        "Photorealistic cinematic documentary photograph, moody natural lighting, "
        f"sharp detail, atmospheric depth, no text, no watermark; {prompt.strip()}"
    )
    width, height = (720, 1280) if aspect_ratio == "9:16" else ((1280, 720) if aspect_ratio == "16:9" else (768, 768))
    seed = random.randint(1, 9999999)
    encoded = quote(full_prompt[:450], safe="")
    url = f"https://image.pollinations.ai/prompt/{encoded}?width={width}&height={height}&nologo=true&seed={seed}"

    elapsed = time.monotonic() - _LAST_POLLINATIONS_TS
    if _LAST_POLLINATIONS_TS > 0 and elapsed < _POLLINATIONS_MIN_INTERVAL:
        wait_s = _POLLINATIONS_MIN_INTERVAL - elapsed
        _update_state(current_step=f"Generating free image ({scene_id}) — waiting {int(wait_s)}s for rate limit...")
        await _sleep_cancellable(wait_s)

    async with httpx.AsyncClient(timeout=httpx.Timeout(120.0, connect=15.0), follow_redirects=True) as client:
        resp = await client.get(url)
        _LAST_POLLINATIONS_TS = time.monotonic()
        if resp.status_code != 200:
            raise RuntimeError(f"Pollinations HTTP {resp.status_code}: {resp.text[:200]}")
        content_type = resp.headers.get("content-type", "")
        if not content_type.startswith("image/") and _image_suffix_or_none(resp.content) is None:
            raise RuntimeError(f"Pollinations returned non-image content ({content_type})")
        return await _save_and_normalize_image(
            resp.content, project_id, scene_id, aspect_ratio, "pollinations-free"
        )


async def _generate_aihorde_image(
    prompt: str,
    project_id: str,
    scene_id: str,
    aspect_ratio: str,
) -> dict:
    # AI Horde free anonymous generation requires <= 576x576 pixel budget (multiples of 64)
    width, height = (384, 576) if aspect_ratio == "9:16" else ((576, 384) if aspect_ratio == "16:9" else (512, 512))
    headers = {
        "apikey": "0000000000",
        "Client-Agent": "Doczen:1.0:mystery-automation",
        "Content-Type": "application/json",
    }
    payload = {
        "prompt": (
            "Photorealistic cinematic documentary photograph, moody lighting, crisp detail, "
            f"no text, no watermark, {prompt.strip()}"
        ),
        "params": {
            "width": width,
            "height": height,
            "steps": 20,
            "cfg_scale": 7.0,
            "n": 1,
        },
        "nsfw": False,
        "censor_nsfw": True,
        "r2": True,
        "shared": False,
    }
    async with httpx.AsyncClient(timeout=httpx.Timeout(60.0, connect=15.0)) as client:
        sub = await client.post("https://aihorde.net/api/v2/generate/async", headers=headers, json=payload)
        if sub.status_code not in (200, 202):
            raise RuntimeError(f"AI Horde submit failed (HTTP {sub.status_code}): {sub.text[:200]}")
        job_id = sub.json().get("id")
        if not job_id:
            raise RuntimeError("AI Horde did not return a job id.")

        # Poll for up to 3 minutes
        for attempt in range(36):
            await _sleep_cancellable(5.0)
            chk = await client.get(f"https://aihorde.net/api/v2/generate/check/{job_id}", headers=headers)
            if chk.status_code != 200:
                continue
            data = chk.json()
            if data.get("faulted"):
                raise RuntimeError("AI Horde job faulted.")
            if data.get("done"):
                break
            wait_est = data.get("wait_time")
            if wait_est is not None and attempt % 2 == 0:
                _update_state(current_step=f"Generating free backup image ({scene_id}) — ~{wait_est}s left...")
        else:
            raise RuntimeError("AI Horde image generation timed out.")

        res = await client.get(f"https://aihorde.net/api/v2/generate/status/{job_id}", headers=headers)
        if res.status_code != 200:
            raise RuntimeError(f"AI Horde status failed (HTTP {res.status_code})")
        gens = res.json().get("generations") or []
        if not gens or not gens[0].get("img"):
            raise RuntimeError("AI Horde returned no image.")
        img_val = str(gens[0]["img"])
        if img_val.startswith("http"):
            img_resp = await client.get(img_val)
            if img_resp.status_code != 200:
                raise RuntimeError(f"AI Horde image download failed (HTTP {img_resp.status_code})")
            img_bytes = img_resp.content
        else:
            import base64
            img_bytes = base64.b64decode(img_val)
        return await _save_and_normalize_image(
            img_bytes, project_id, scene_id, aspect_ratio, "aihorde-free"
        )


async def _generate_scene_image(
    prompt: str,
    project_id: str,
    scene_id: str,
    aspect_ratio: str,
    skip_cloudflare: bool = False,
) -> tuple[dict, bool]:
    """Generate an image via Cloudflare first, automatically falling back to free no-key generators."""
    cf_quota_hit = skip_cloudflare
    errors: list[str] = []

    if not skip_cloudflare:
        try:
            res = await generate_cloudflare_image(
                prompt=prompt,
                project_id=project_id,
                scene_id=scene_id,
                aspect_ratio=aspect_ratio,
            )
            return res, False
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            err_msg = str(exc)
            errors.append(f"Cloudflare: {err_msg}")
            if "429" in err_msg or "neurons" in err_msg.lower() or "quota" in err_msg.lower():
                cf_quota_hit = True
            _update_state(current_step=f"Cloudflare limit reached — switching to free image generator ({scene_id})...")

    try:
        res = await _generate_pollinations_image(prompt, project_id, scene_id, aspect_ratio)
        return res, cf_quota_hit
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        errors.append(f"Pollinations: {exc}")
        _update_state(current_step=f"Trying free backup image generator ({scene_id})...")

    try:
        res = await _generate_aihorde_image(prompt, project_id, scene_id, aspect_ratio)
        return res, cf_quota_hit
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        errors.append(f"AI Horde: {exc}")

    raise RuntimeError("All image generators failed: " + " | ".join(errors))


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_iso(val: str | None) -> datetime | None:
    if not val:
        return None
    try:
        dt = datetime.fromisoformat(val.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except Exception:
        return None


def _default_state() -> dict:
    return {
        "enabled": False,
        "status": "stopped",
        "current_step": "Stopped",
        "current_topic": "",
        "current_title": "",
        "next_run_at": None,
        "last_run_at": None,
        "last_error": None,
        "last_video_url": None,
        "last_youtube_url": None,
        "last_facebook_url": None,
        "completed_count": 0,
        "interval_hours": DEFAULT_INTERVAL_HOURS,
        "used_topics": [],
        "history": [],
        "current_run_id": None,
        "current_project_id": None,
        "heartbeat_at": None,
    }


def load_automation_state() -> dict:
    state = _default_state()
    if not AUTOMATION_STATE_PATH.is_file():
        return state
    try:
        raw = json.loads(AUTOMATION_STATE_PATH.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            state.update(raw)
    except Exception:
        pass
    return state


def save_automation_state(state: dict) -> dict:
    AUTOMATION_STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    AUTOMATION_STATE_PATH.write_text(json.dumps(state, indent=2), encoding="utf-8")
    return state


def _update_state(**kwargs) -> dict:
    state = load_automation_state()
    state.update(kwargs)
    state["heartbeat_at"] = _now_iso()
    return save_automation_state(state)


async def _heartbeat_loop() -> None:
    """Refresh the state heartbeat while a cycle runs, so a killed process is detected."""
    while True:
        await asyncio.sleep(HEARTBEAT_SECONDS)
        try:
            _update_state(heartbeat_at=_now_iso())
        except Exception:
            pass


def _is_task_active() -> bool:
    return _ACTIVE_TASK is not None and not _ACTIVE_TASK.done()


def _recover_stale_run(state: dict | None = None) -> dict:
    """Release a 'running' state left behind when the app process was stopped mid-run."""
    state = state if state is not None else load_automation_state()
    if state.get("status") != "running" or _is_task_active():
        return state
    last_sign = _parse_iso(state.get("heartbeat_at") or state.get("last_run_at"))
    if last_sign is not None and (datetime.now(timezone.utc) - last_sign).total_seconds() < STALE_RUN_SECONDS:
        return state

    enabled = bool(state.get("enabled"))
    run_id = state.get("current_run_id") or ""
    error_msg = "Previous run stopped unexpectedly (server restart or idle timeout)."
    history = list(state.get("history", []))
    if not any(run_id and item.get("run_id") == run_id and item.get("status") == "failed" for item in history):
        history.insert(
            0,
            {
                "project_id": state.get("current_project_id") or "",
                "topic": state.get("current_topic") or "Auto-selected mystery",
                "title": state.get("current_title") or "Interrupted run",
                "status": "failed",
                "video_url": None,
                "youtube_url": None,
                "facebook_url": None,
                "error": error_msg,
                "created_at": _now_iso(),
                "run_id": run_id,
            },
        )
    now = datetime.now(timezone.utc)
    state.update(
        {
            "status": "error" if enabled else "stopped",
            "current_step": "Previous run was interrupted — retrying automatically..." if enabled else "Stopped",
            "last_error": error_msg,
            "next_run_at": now.isoformat() if enabled else None,
            "history": history[:20],
            "heartbeat_at": _now_iso(),
            "current_run_id": None,
            "current_project_id": None,
        }
    )
    return save_automation_state(state)


def _pick_fallback_topic(used_topics: list[str]) -> str:
    used_norm = {t.strip().casefold() for t in used_topics}
    candidates = [t for t in MYSTERY_TOPICS if t.strip().casefold() not in used_norm]
    if not candidates:
        candidates = MYSTERY_TOPICS
    return random.choice(candidates)


async def generate_mystery_script(used_topics: list[str] | None = None) -> dict:
    """Ask OpenRouter to pick a random real mysterious incident and write a documentary script."""
    settings = load_settings()
    api_key = settings.openrouter.api_key.strip()
    if not api_key:
        raise ValueError("OpenRouter API key is missing in data/settings.json.")

    used = used_topics or []
    avoid_list = ", ".join(used[-25:]) if used else "none"
    seed_suggestion = _pick_fallback_topic(used)

    primary_model = (settings.openrouter.model or "openrouter/free").strip()
    candidate_models: list[str] = []
    for mid in [primary_model, *MYSTERY_FREE_MODEL_FALLBACKS]:
        if mid and mid not in candidate_models:
            candidate_models.append(mid)

    system_prompt = (
        "You are an acclaimed documentary filmmaker and historical researcher. "
        "Pick ONE real, historically documented mysterious incident (unsolved disappearance, "
        "unexplained phenomenon, ghost ship, strange historical event, etc.). "
        "Write a complete, engaging documentary script covering the whole story "
        "from beginning to end, with a moderate number of scenes. "
        "Keep narration concise but informative. "
        "Return ONLY valid JSON with no markdown fences, no commentary, and no thinking tags.\n"
        "JSON schema:\n"
        "{\n"
        '  "topic": "Exact name and year of the real mysterious incident",\n'
        '  "title": "Compelling full documentary title (max 85 chars)",\n'
        '  "description": "3-5 engaging sentences summarizing the full documentary with 3-5 hashtags",\n'
        '  "tags": ["mystery", "documentary", "unsolved", "history", "true story", "unexplained"],\n'
        '  "scenes": [\n'
        "    {\n"
        '      "title": "Short chapter or scene heading",\n'
        '      "lower_third": "Optional concise on-screen chapter/date label (e.g. DECEMBER 1900 • EILEAN MOR) or empty string",\n'
        '      "narration": "Spoken documentary narration (35-60 words per scene, natural storytelling voice, no speaker labels)",\n'
        '      "image_prompt": "photorealistic widescreen 16:9 cinematic documentary shot with subject, setting, period detail, moody lighting, composition; no text, logos, or watermarks",\n'
        '      "motion": "zoom_in | pan_left_right | zoom_out | pan_right_left | pan_up_down"\n'
        "    }\n"
        "  ]\n"
        "}\n"
        "Rules:\n"
        "- Tell the COMPLETE real story thoroughly: opening hook, historical context & setting, "
        "the people involved, chronological timeline of events, discoveries & physical evidence, "
        "official investigations, witness accounts, leading scientific/historical theories, "
        "and a haunting reflective conclusion.\n"
"- Use 8 to 12 scenes for a full documentary (minimum 6).\n"
        "- Be factually grounded and respectful of the real event. Never invent fake statistics or add calls to action.\n"
        "- Every image_prompt must describe a DISTINCT widescreen 16:9 visual shot matching its narration, "
        "with NO readable text, signs, captions, or logos."
    )

    user_prompt = (
        f"Choose a random REAL historical mysterious incident and write a complete 16:9 documentary script.\n"
        f"Do NOT repeat any of these already-used topics: {avoid_list}.\n"
        f"You may pick any documented real mystery from world history (for example: {seed_suggestion}, or another compelling real mystery).\n"
        "Tell the incident clearly across 8 to 12 scenes. Keep narration concise.\n"
        "Return valid JSON only."
    )

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "HTTP-Referer": "http://localhost:8000",
        "X-Title": "Doczen Mystery Automation",
    }

    last_error = ""
    attempt_errors: list[str] = []
    max_attempts = min(6, len(candidate_models))
    request_timeout = httpx.Timeout(connect=30.0, read=90.0, write=60.0, pool=30.0)
    for attempt, chosen_model in enumerate(candidate_models[:max_attempts], start=1):
        _update_state(current_step=f"Writing documentary script with {chosen_model} (try {attempt}/{max_attempts})...")
        # Transient network errors get retries on the same model before moving on.
        resp = None
        net_error: Exception | None = None
        for net_try in range(2):
            try:
                async with httpx.AsyncClient(timeout=request_timeout) as client:
                    resp = await asyncio.wait_for(
                        client.post(
                            "https://openrouter.ai/api/v1/chat/completions",
                            headers=headers,
                            json={
                                "model": chosen_model,
                                "messages": [
                                    {"role": "system", "content": system_prompt},
                                    {"role": "user", "content": user_prompt},
                                ],
                                "temperature": 0.85,
                                "max_tokens": 4096,
                                "reasoning": {"enabled": False},
                            },
                        ),
                        timeout=90.0,
                    )
                net_error = None
                break
            except (httpx.TimeoutException, httpx.RemoteProtocolError, httpx.ConnectError, httpx.ReadError, httpx.WriteError, httpx.PoolTimeout, asyncio.TimeoutError) as exc:
                net_error = exc
                if net_try < 1:
                    await asyncio.sleep(5 * (net_try + 1))
                    continue
                break
        if net_error is not None:
            last_error = f"{chosen_model}: {type(net_error).__name__}: {net_error}"
            attempt_errors.append(last_error)
            await asyncio.sleep(3)
            continue
        try:
            if resp.status_code == 401:
                raise RuntimeError("OpenRouter API key is invalid (HTTP 401).")
            if resp.status_code == 402:
                raise RuntimeError("OpenRouter credits exhausted (HTTP 402).")
            if resp.status_code == 404:
                last_error = f"{chosen_model} -> HTTP 404: model unavailable"
                attempt_errors.append(last_error)
                await asyncio.sleep(1)
                continue
            if resp.status_code == 429:
                if "free-models-per-day" in resp.text:
                    reset_at = _openrouter_daily_reset(resp)
                    raise DailyFreeLimitError(
                        "OpenRouter free daily limit reached (50 requests per day on free accounts). "
                        f"Auto-pilot will continue automatically after the limit resets at "
                        f"{reset_at.strftime('%Y-%m-%d %H:%M UTC')}. "
                        "Add credits to the OpenRouter account to skip this wait.",
                        reset_at,
                    )
                last_error = f"{chosen_model} -> HTTP 429: {resp.text[:160]}"
                attempt_errors.append(last_error)
                await asyncio.sleep(5)
                continue
            if resp.status_code != 200:
                last_error = f"{chosen_model} -> HTTP {resp.status_code}: {resp.text[:180]}"
                attempt_errors.append(last_error)
                await asyncio.sleep(2)
                continue

            _msg = resp.json()["choices"][0]["message"]
            content = _msg.get("content") or _msg.get("reasoning") or ""
            if not content:
                last_error = f"{chosen_model} returned empty content"
                attempt_errors.append(last_error)
                await asyncio.sleep(2)
                continue

            parsed = _extract_json_object(content)
            raw_scenes = parsed.get("scenes") or []
            scenes: list[dict] = []
            for idx, sc in enumerate(raw_scenes):
                if not isinstance(sc, dict):
                    continue
                narration = re.sub(r"\s+", " ", str(sc.get("narration") or "")).strip()
                image_prompt = re.sub(r"\s+", " ", str(sc.get("image_prompt") or "")).strip()
                if not narration or not image_prompt:
                    continue
                motion = str(sc.get("motion") or "").strip()
                if motion not in _AUTO_MOTIONS:
                    motion = _AUTO_MOTIONS[idx % len(_AUTO_MOTIONS)]
                scenes.append(
                    {
                        "title": str(sc.get("title") or f"Chapter {idx + 1}").strip()[:80],
                        "lower_third": str(sc.get("lower_third") or "").strip()[:60],
                        "narration": narration,
                        "image_prompt": image_prompt,
                        "motion": motion,
                    }
                )

            if len(scenes) < MIN_DOCUMENTARY_SCENES:
                last_error = f"{chosen_model} returned only {len(scenes)} valid scenes (need at least {MIN_DOCUMENTARY_SCENES} for a full documentary)"
                attempt_errors.append(last_error)
                await asyncio.sleep(2)
                continue

            topic = str(parsed.get("topic") or seed_suggestion).strip()
            title = str(parsed.get("title") or topic).strip()[:100]
            description = str(parsed.get("description") or f"The unsolved mystery of {topic}. #mystery #documentary #unsolved").strip()
            raw_tags = parsed.get("tags") or ["mystery", "documentary", "unsolved", "history"]
            tags = [str(t).strip() for t in raw_tags if str(t).strip()][:12]

            return {
                "topic": topic,
                "title": title,
                "description": description,
                "tags": tags,
                "scenes": scenes,
                "model_used": chosen_model,
            }
        except RuntimeError:
            raise
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            last_error = f"{chosen_model}: {type(exc).__name__}: {exc}"
            attempt_errors.append(last_error)
            await asyncio.sleep(2)

    detail = " | ".join(attempt_errors) or last_error
    raise RuntimeError(f"Could not generate documentary script via OpenRouter: {detail}")


async def _run_one_cycle() -> None:
    """Execute one full end-to-end random mystery documentary pipeline."""
    state = load_automation_state()
    if not state.get("enabled"):
        return

    pid = f"mystery-{uuid.uuid4().hex[:8]}"
    job_id = f"job-{uuid.uuid4().hex[:8]}"
    run_id = uuid.uuid4().hex
    topic = ""
    title = ""
    video_url = None
    yt_url = None
    fb_url = None
    errors: list[str] = []

    _update_state(
        status="running",
        current_step="Picking random real mysterious incident & writing script...",
        current_topic="",
        current_title="",
        current_project_id=pid,
        current_run_id=run_id,
        last_run_at=_now_iso(),
        last_error=None,
        next_run_at=None,
    )
    heartbeat_task = asyncio.create_task(_heartbeat_loop())

    try:
        # 1. Auto-pick random real mysterious incident & auto-generate script
        script = await generate_mystery_script(used_topics=state.get("used_topics", []))
        topic = script["topic"]
        title = script["title"]
        scenes_data = script["scenes"]
        total = len(scenes_data)

        _update_state(
            current_topic=topic,
            current_title=title,
            current_step=f"Script ready: {title}",
        )

        # 2. Auto-generate images & narration for each scene
        built_scenes: list[Scene] = []
        skip_cloudflare = False
        for idx, item in enumerate(scenes_data):
            if not load_automation_state().get("enabled"):
                raise asyncio.CancelledError()

            sid = f"sc{idx + 1}"
            _update_state(current_step=f"Generating image {idx + 1}/{total}...")
            img_res, skip_cloudflare = await _generate_scene_image(
                prompt=item["image_prompt"],
                project_id=pid,
                scene_id=sid,
                aspect_ratio=DEFAULT_ASPECT_RATIO,
                skip_cloudflare=skip_cloudflare,
            )

            if not load_automation_state().get("enabled"):
                raise asyncio.CancelledError()

            _update_state(current_step=f"Generating narration {idx + 1}/{total}...")
            tts_res = await generate_edge_tts(
                text=item["narration"],
                voice=DEFAULT_VOICE,
                project_id=pid,
                scene_id=sid,
            )

            built_scenes.append(
                Scene(
                    id=sid,
                    title=item.get("title") or f"Scene {idx + 1}",
                    narration=item["narration"],
                    image_prompt=item["image_prompt"],
                    image_path=img_res["image_path"],
                    image_url=img_res["image_url"],
                    audio_path=tts_res["audio_path"],
                    audio_url=tts_res["audio_url"],
                    vtt_path=tts_res["vtt_path"],
                    audio_duration=tts_res["duration_sec"],
                    duration_sec=tts_res["duration_sec"] or 5.0,
                    use_audio_duration=True,
                    motion=item["motion"],  # type: ignore[arg-type]
                    lower_third=item.get("lower_third") or "",
                    subtitle_cues=[SubtitleCue.model_validate(c) for c in tts_res["subtitles"]],
                )
            )

        # 3. Auto-edit & render with Ken Burns effect + captions + transitions
        if not load_automation_state().get("enabled"):
            raise asyncio.CancelledError()

        proj = Project(
            id=pid,
            title=title,
            topic=topic,
            tone="mysterious documentary",
            voice=DEFAULT_VOICE,
            render_settings=RenderSettings(
                aspect_ratio=DEFAULT_ASPECT_RATIO,
                fps=25,
                burn_subtitles=True,
                subtitle_style="documentary_box",
                film_grain=False,
                vignette=True,
                fade_transitions=True,
                scene_padding_sec=0.8,
            ),
            scenes=built_scenes,
        )
        save_project(proj)

        RENDER_JOBS[job_id] = RenderJobStatus(
            job_id=job_id,
            project_id=pid,
            status="running",
            progress=5,
            message="Editing video with Ken Burns effect...",
        )
        _update_state(current_step="Auto-editing video with Ken Burns effect...")

        render_task = asyncio.create_task(
            asyncio.to_thread(_render_project_sync, job_id, proj, 0, 100)
        )
        last_msg = ""
        while not render_task.done():
            j = RENDER_JOBS[job_id]
            msg = f"{j.message} ({j.progress}%)"
            if msg != last_msg:
                _update_state(current_step=msg)
                last_msg = msg
            await asyncio.sleep(1)
        await render_task

        job = RENDER_JOBS[job_id]
        if job.status != "completed" or not job.video_url:
            raise RuntimeError(job.error or "Video render failed.")

        video_url = job.video_url
        video_file = project_dir(pid) / "renders" / Path(video_url).name

        # Remove intermediate render artifacts to keep disk usage small
        renders_dir = video_file.parent
        for tmp_file in (*renders_dir.glob("clip_*.mp4"), renders_dir / "merged_raw.mp4", renders_dir / "concat.txt"):
            try:
                tmp_file.unlink(missing_ok=True)
            except Exception:
                pass

        # 4. Auto-post to configured platforms (YouTube & Facebook)
        settings = load_settings()
        has_fb = bool(settings.facebook.page_id.strip() and settings.facebook.page_access_token.strip())
        has_yt = bool(
            settings.youtube.client_id.strip()
            and settings.youtube.client_secret.strip()
            and settings.youtube.refresh_token.strip()
        )

        if has_yt:
            if not load_automation_state().get("enabled"):
                raise asyncio.CancelledError()
            _update_state(current_step="Auto-posting to YouTube...")
            try:
                yt_res = await upload_to_youtube(
                    video_path=video_file,
                    title=title,
                    description=script["description"],
                    tags=script["tags"],
                    privacy_status=settings.youtube.default_privacy or "public",
                )
                yt_url = yt_res.get("watch_url")
            except Exception as exc:
                errors.append(f"YouTube: {exc}")

        if has_fb:
            if not load_automation_state().get("enabled"):
                raise asyncio.CancelledError()
            _update_state(current_step="Auto-posting to Facebook...")
            try:
                fb_res = await upload_to_facebook(
                    video_path=video_file,
                    title=title,
                    description=script["description"],
                )
                fb_url = fb_res.get("post_url")
            except Exception as exc:
                errors.append(f"Facebook: {exc}")

        posted_any = bool(yt_url or fb_url)
        entry_status = "posted" if posted_any else "completed"
        if errors and not posted_any:
            entry_status = "post_failed"

        fresh = load_automation_state()
        used_topics = list(fresh.get("used_topics", []))
        if topic and topic not in used_topics:
            used_topics.append(topic)

        history = list(fresh.get("history", []))
        history.insert(
            0,
            {
                "project_id": pid,
                "topic": topic,
                "title": title,
                "status": entry_status,
                "video_url": video_url,
                "youtube_url": yt_url,
                "facebook_url": fb_url,
                "error": "; ".join(errors) if errors else None,
                "created_at": _now_iso(),
                "run_id": run_id,
            },
        )

        next_run = (
            (datetime.now(timezone.utc) + timedelta(hours=fresh.get("interval_hours", DEFAULT_INTERVAL_HOURS))).isoformat()
            if fresh.get("enabled")
            else None
        )
        _update_state(
            status="waiting" if fresh.get("enabled") else "stopped",
            current_step=(
                f"Posted — next documentary scheduled automatically"
                if posted_any
                else (f"Video created (post error: {'; '.join(errors)})" if errors else "Video created — waiting for next run")
            ),
            last_error="; ".join(errors) if errors else None,
            last_video_url=video_url,
            last_youtube_url=yt_url or fresh.get("last_youtube_url"),
            last_facebook_url=fb_url or fresh.get("last_facebook_url"),
            completed_count=int(fresh.get("completed_count", 0)) + 1,
            next_run_at=next_run,
            used_topics=used_topics[-200:],
            history=history[:20],
            current_run_id=None,
            current_project_id=None,
        )

    except asyncio.CancelledError:
        _update_state(
            status="stopped",
            current_step="Stopped",
            next_run_at=None,
            current_run_id=None,
            current_project_id=None,
        )
        raise
    except Exception as exc:
        fresh = load_automation_state()
        history = list(fresh.get("history", []))
        history.insert(
            0,
            {
                "project_id": pid,
                "topic": topic or "Auto-selected mystery",
                "title": title or "Failed run",
                "status": "failed",
                "video_url": video_url,
                "youtube_url": yt_url,
                "facebook_url": fb_url,
                "error": str(exc),
                "created_at": _now_iso(),
                "run_id": run_id,
            },
        )
        enabled = bool(fresh.get("enabled"))
        if isinstance(exc, DailyFreeLimitError) and enabled:
            # Do not retry every 10 minutes while the daily free limit is used up.
            next_run = (exc.reset_at + timedelta(seconds=60)).isoformat()
            _update_state(
                status="waiting",
                current_step=(
                    f"Daily free limit reached — auto-pilot will resume automatically at "
                    f"{exc.reset_at.strftime('%Y-%m-%d %H:%M UTC')}."
                ),
                last_error=str(exc),
                next_run_at=next_run,
                history=history[:20],
                current_run_id=None,
                current_project_id=None,
            )
            return
        next_run = (
            (datetime.now(timezone.utc) + timedelta(minutes=ERROR_RETRY_MINUTES)).isoformat()
            if enabled
            else None
        )
        _update_state(
            status="error" if enabled else "stopped",
            current_step=(
                f"Error on last run — retrying in {ERROR_RETRY_MINUTES} minutes."
                if enabled
                else "Stopped due to error"
            ),
            last_error=str(exc),
            next_run_at=next_run,
            history=history[:20],
            current_run_id=None,
            current_project_id=None,
        )
    finally:
        heartbeat_task.cancel()
        try:
            await heartbeat_task
        except (asyncio.CancelledError, Exception):
            pass


def _trigger_cycle_if_idle() -> None:
    global _ACTIVE_TASK
    if _is_task_active():
        return
    _ACTIVE_TASK = asyncio.create_task(_run_one_cycle())


def _trigger_due_cycle_if_possible(state: dict) -> None:
    """Start the due cycle when an event loop is running (API request or background loop)."""
    if _is_task_active() or not state.get("enabled"):
        return
    due = _parse_iso(state.get("next_run_at"))
    if due is None or due > datetime.now(timezone.utc):
        return
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return
    _trigger_cycle_if_idle()


async def start_automation() -> dict:
    async with _STATE_LOCK:
        state = _update_state(
            enabled=True,
            status="running",
            current_step="Starting automation...",
            last_error=None,
            next_run_at=None,
        )
        _trigger_cycle_if_idle()
        return state


async def stop_automation() -> dict:
    global _ACTIVE_TASK
    async with _STATE_LOCK:
        _update_state(
            enabled=False,
            status="stopped",
            current_step="Stopped",
            next_run_at=None,
        )
        if _ACTIVE_TASK is not None and not _ACTIVE_TASK.done():
            _ACTIVE_TASK.cancel()
            try:
                await _ACTIVE_TASK
            except asyncio.CancelledError:
                pass
        _ACTIVE_TASK = None
        return load_automation_state()


def get_automation_status() -> dict:
    state = _recover_stale_run()
    active = _is_task_active()
    state["is_running_now"] = active
    if not active:
        _trigger_due_cycle_if_possible(state)
    return state


async def automation_loop() -> None:
    """Background loop that triggers the next mystery documentary when enabled & due."""
    while True:
        try:
            state = _recover_stale_run()
            _trigger_due_cycle_if_possible(state)
        except Exception:
            pass
        await asyncio.sleep(15)
