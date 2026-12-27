from __future__ import annotations

import asyncio
import json
import re
import subprocess
import time
import uuid
from pathlib import Path

import aiohttp
import edge_tts
from edge_tts.exceptions import ConnectionClosedBeforeAudio, IncompleteAudio

from app.config import CURATED_DOCUMENTARY_VOICES, resolve_binary
from app.models import SubtitleCue
from app.storage import project_dir

_TTS_GENERATION_LOCK = asyncio.Lock()
_TTS_TRANSIENT_RETRY_DELAY_SECONDS = 10.0


def probe_audio_duration(audio_path: Path) -> float:
    ffprobe = resolve_binary("ffprobe")
    try:
        res = subprocess.run(
            [
                ffprobe,
                "-v",
                "quiet",
                "-print_format",
                "json",
                "-show_format",
                str(audio_path),
            ],
            capture_output=True,
            text=True,
            check=True,
            timeout=15,
        )
        info = json.loads(res.stdout or "{}")
        dur = float(info.get("format", {}).get("duration", 0.0))
        return round(dur, 3)
    except Exception:
        return 0.0


def _split_long_cue(start: float, end: float, text: str, max_words: int = 10) -> list[SubtitleCue]:
    words = text.strip().split()
    if not words:
        return []
    if len(words) <= max_words:
        return [SubtitleCue(start=round(start, 3), end=round(end, 3), text=text.strip())]

    chunks = [" ".join(words[i : i + max_words]) for i in range(0, len(words), max_words)]
    total_dur = max(0.4, end - start)
    total_chars = sum(len(c) for c in chunks) or 1
    cues: list[SubtitleCue] = []
    cursor = start
    for idx, chunk in enumerate(chunks):
        portion = (len(chunk) / total_chars) * total_dur
        next_cursor = end if idx == len(chunks) - 1 else min(end, cursor + portion)
        cues.append(SubtitleCue(start=round(cursor, 3), end=round(next_cursor, 3), text=chunk))
        cursor = next_cursor
    return cues


def _format_vtt_ts(sec: float) -> str:
    ms = int(round(max(0.0, sec) * 1000))
    hrs, rem = divmod(ms, 3600000)
    mins, rem = divmod(rem, 60000)
    secs, ms = divmod(rem, 1000)
    return f"{hrs:02d}:{mins:02d}:{secs:02d}.{ms:03d}"


_CACHED_VOICES: dict | None = None
_VOICES_CACHE_TS: float = 0.0


async def list_edge_voices() -> dict:
    global _CACHED_VOICES, _VOICES_CACHE_TS
    now = time.time()
    if _CACHED_VOICES is not None and (now - _VOICES_CACHE_TS) < 3600:
        return _CACHED_VOICES

    curated_ids = {v["id"] for v in CURATED_DOCUMENTARY_VOICES}
    try:
        all_voices = await asyncio.wait_for(edge_tts.list_voices(), timeout=6.0)
        en_voices = [
            {
                "id": v["ShortName"],
                "name": f"{v['FriendlyName']} ({v['Locale']})",
                "gender": v.get("Gender", ""),
                "locale": v.get("Locale", ""),
            }
            for v in all_voices
            if str(v.get("Locale", "")).startswith("en-") and v.get("ShortName") not in curated_ids
        ]
        other_voices = [
            {
                "id": v["ShortName"],
                "name": f"{v['FriendlyName']} ({v['Locale']})",
                "gender": v.get("Gender", ""),
                "locale": v.get("Locale", ""),
            }
            for v in all_voices
            if not str(v.get("Locale", "")).startswith("en-")
        ]
        _CACHED_VOICES = {
            "featured": CURATED_DOCUMENTARY_VOICES,
            "english": en_voices[:40],
            "other": other_voices[:40],
        }
        _VOICES_CACHE_TS = now
        return _CACHED_VOICES
    except Exception:
        return {
            "featured": CURATED_DOCUMENTARY_VOICES,
            "english": [],
            "other": [],
        }


async def generate_edge_tts(
    text: str,
    voice: str = "en-AU-WilliamMultilingualNeural",
    rate: str = "+0%",
    pitch: str = "+0Hz",
    project_id: str | None = None,
    scene_id: str | None = None,
) -> dict:
    clean_text = re.sub(r"\s+", " ", text).strip()
    if not clean_text:
        raise ValueError("Narration text cannot be empty")

    pid = project_id or "standalone"
    assets_dir = project_dir(pid) / "assets"
    base_name = f"{scene_id or 'tts'}_{uuid.uuid4().hex[:8]}"
    audio_path = assets_dir / f"{base_name}.mp3"
    vtt_path = assets_dir / f"{base_name}.vtt"
    partial_audio_path = assets_dir / f"{base_name}.part.mp3"

    async with _TTS_GENERATION_LOCK:
        # Transient network/service errors (closed websocket, reset transport,
        # timeouts) are retried a few times before giving up. If one voice keeps
        # failing, try a few other curated voices as a fallback.
        _TRANSIENT_TTS_ERRORS = (
            ConnectionClosedBeforeAudio,
            IncompleteAudio,
            aiohttp.ClientError,
            asyncio.TimeoutError,
            OSError,
        )
        fallback_voices = [v["id"] for v in CURATED_DOCUMENTARY_VOICES if v["id"] != voice]
        voices_to_try = [voice] + fallback_voices[:3]
        last_exc: Exception | None = None
        succeeded = False
        for v in voices_to_try:
            for attempt in range(3):
                communicate = edge_tts.Communicate(
                    clean_text,
                    voice=v,
                    rate=rate,
                    pitch=pitch,
                    boundary="SentenceBoundary",
                    max_retries=5,
                    retry_delay=2.0,
                    connect_timeout=30,
                    receive_timeout=180,
                )
                submaker = edge_tts.SubMaker()
                try:
                    with partial_audio_path.open("wb") as audio_file:
                        async for chunk in communicate.stream():
                            if chunk["type"] == "audio":
                                audio_file.write(chunk["data"])
                            elif chunk["type"] in ("WordBoundary", "SentenceBoundary"):
                                submaker.feed(chunk)
                    partial_audio_path.replace(audio_path)
                    succeeded = True
                    break
                except _TRANSIENT_TTS_ERRORS as exc:
                    last_exc = exc
                    if attempt < 2:
                        await asyncio.sleep(_TTS_TRANSIENT_RETRY_DELAY_SECONDS)
                finally:
                    if partial_audio_path.exists():
                        partial_audio_path.unlink()
            if succeeded:
                break

        if not succeeded:
            raise RuntimeError(
                f"Edge TTS repeatedly closed the connection before audio for "
                f"voice '{voice}'. Try again later or select another voice "
                f"or network. Details: {last_exc}"
            ) from last_exc

    duration = await asyncio.to_thread(probe_audio_duration, audio_path)
    if duration <= 0.0:
        word_count = max(1, len(clean_text.split()))
        duration = round(max(2.0, word_count / 2.4), 2)

    cues: list[SubtitleCue] = []
    for raw_cue in submaker.cues:
        start_s = raw_cue.start.total_seconds()
        end_s = raw_cue.end.total_seconds()
        cues.extend(_split_long_cue(start_s, end_s, raw_cue.content, max_words=10))

    if not cues:
        cues = _split_long_cue(0.0, duration, clean_text, max_words=10)

    vtt_lines = ["WEBVTT", ""]
    for cue in cues:
        vtt_lines.append(f"{_format_vtt_ts(cue.start)} --> {_format_vtt_ts(cue.end)}")
        vtt_lines.append(cue.text)
        vtt_lines.append("")
    vtt_path.write_text("\n".join(vtt_lines), encoding="utf-8")

    return {
        "audio_path": str(audio_path),
        "audio_url": f"/projects/{pid}/assets/{base_name}.mp3",
        "vtt_path": str(vtt_path),
        "vtt_url": f"/projects/{pid}/assets/{base_name}.vtt",
        "duration_sec": duration,
        "subtitles": [c.model_dump() for c in cues],
        "voice": voice,
    }
