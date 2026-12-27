from __future__ import annotations

import asyncio
import hashlib
import json
import shutil
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.models import Project, RenderSettings, Scene, ScheduleRule, SubtitleCue
from app.services.alerts_service import check_all_tokens, raise_alert
from app.services.image_gen import generate_cloudflare_image
from app.services.openrouter_service import generate_documentary_script
from app.services.social_poster import upload_to_facebook, upload_to_youtube
from app.services.tts_service import generate_edge_tts
from app.services.video_editor import RENDER_JOBS, RenderJobStatus, _render_project_sync
from app.settings_store import DATA_DIR, load_schedules, save_schedules
from app.storage import project_dir, save_project

_RUNNING_RULE_IDS: set[str] = set()
_AUTO_MOTIONS = ["zoom_in", "pan_left_right", "zoom_out", "pan_right_left", "pan_up_down"]


def _parse_iso(val: str) -> datetime | None:
    if not val:
        return None
    try:
        dt = datetime.fromisoformat(val.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except Exception:
        return None


def _set_schedule_progress(rule: ScheduleRule, message: str) -> None:
    rule.last_progress = message
    schedules = load_schedules()
    for item in schedules:
        if item.id == rule.id:
            item.last_progress = message
            item.episode_number = rule.episode_number
            item.continuity_summary = rule.continuity_summary
            item.reference_fingerprint = rule.reference_fingerprint
            item.reference_image_filename = rule.reference_image_filename
            save_schedules(schedules)
            break


async def execute_schedule_rule(rule_id: str) -> dict:
    if rule_id in _RUNNING_RULE_IDS:
        return {"status": "already_running", "rule_id": rule_id}

    _RUNNING_RULE_IDS.add(rule_id)
    schedules = load_schedules()
    rule = next((s for s in schedules if s.id == rule_id), None)
    if not rule:
        _RUNNING_RULE_IDS.discard(rule_id)
        raise ValueError("Schedule not found")

    rule.last_run_at = datetime.now(timezone.utc).isoformat()
    episode_number = rule.episode_number
    rule.last_status = "running"
    rule.last_progress = "Writing script..."
    rule.last_error = None
    save_schedules(schedules)

    try:
        script = await generate_documentary_script(
            topic=rule.series_topic,
            tone=rule.tone,
            episode_number=episode_number,
            environment=rule.environment,
            characters=rule.characters,
            continuity_summary=rule.continuity_summary,
            reference_image_available=True,
        )
        reference_image = await _ensure_series_reference_image(rule)
        characters_by_id = {character.id: character for character in rule.characters}

        pid = f"auto-{uuid.uuid4().hex[:8]}"
        job_id = f"job-{uuid.uuid4().hex[:8]}"
        RENDER_JOBS[job_id] = RenderJobStatus(
            job_id=job_id,
            project_id=pid,
            status="running",
            progress=5,
            message=f"Auto-generating '{script['title']}'...",
        )

        built_scenes: list[Scene] = []
        total_scenes = len(script["scenes"])
        for idx, item in enumerate(script["scenes"]):
            sid = f"sc{idx + 1}"
            prompt = str(item.get("image_prompt", "")).strip()
            narration = str(item.get("narration", "")).strip()
            speaker_id = str(item.get("speaker_id") or "").strip()
            character = characters_by_id.get(speaker_id)
            if character is None:
                raise ValueError(f"Script assigned unknown recurring character: {speaker_id or '(missing)'}")
            motion = _AUTO_MOTIONS[idx % len(_AUTO_MOTIONS)] if rule.motion_mode == "auto" else rule.motion_mode

            _set_schedule_progress(rule, f"Generating image for scene {idx + 1}/{total_scenes}...")
            img_res = await generate_cloudflare_image(
                prompt=prompt,
                project_id=pid,
                scene_id=sid,
                aspect_ratio=rule.aspect_ratio,
                reference_images=[reference_image],
            )

            audio_path = None
            audio_url = None
            vtt_path = None
            audio_dur = 0.0
            cues: list[SubtitleCue] = []
            if narration:
                _set_schedule_progress(rule, f"Generating voiceover for scene {idx + 1}/{total_scenes}...")
                tts_res = await generate_edge_tts(
                    text=narration,
                    voice=character.voice,
                    project_id=pid,
                    scene_id=sid,
                )
                audio_path = tts_res["audio_path"]
                audio_url = tts_res["audio_url"]
                vtt_path = tts_res["vtt_path"]
                audio_dur = tts_res["duration_sec"]
                cues = [SubtitleCue.model_validate(c) for c in tts_res["subtitles"]]

            built_scenes.append(
                Scene(
                    id=sid,
                    title=f"{character.name} — Scene {idx + 1}",
                    narration=narration,
                    image_prompt=prompt,
                    image_path=img_res["image_path"],
                    image_url=img_res["image_url"],
                    audio_path=audio_path,
                    audio_url=audio_url,
                    vtt_path=vtt_path,
                    audio_duration=audio_dur,
                    duration_sec=audio_dur or 5.0,
                    use_audio_duration=bool(audio_dur > 0),
                    motion=motion,  # type: ignore[arg-type]
                    subtitle_cues=cues,
                    character_ids=item.get("character_ids", [speaker_id]),
                    speaker_id=speaker_id,
                    speaker_name=character.name,
                    speaker_voice=character.voice,
                )
            )

        _set_schedule_progress(rule, "Editing scene timeline...")
        proj = Project(
            id=pid,
            title=script["title"],
            topic=rule.series_topic,
            tone=rule.tone,
            voice=rule.voice,
            render_settings=RenderSettings(
                aspect_ratio=rule.aspect_ratio,
                fps=25,
                burn_subtitles=rule.burn_subtitles,
                subtitle_style="documentary_box",
                fade_transitions=True,
                vignette=True,
            ),
            scenes=built_scenes,
        )
        save_project(proj)

        _set_schedule_progress(rule, "Rendering and merging video...")
        render_task = asyncio.create_task(asyncio.to_thread(_render_project_sync, job_id, proj, 60, 40))
        last_render_progress = None
        while not render_task.done():
            job = RENDER_JOBS[job_id]
            render_progress = f"{job.message} ({job.progress}%)"
            if render_progress != last_render_progress:
                _set_schedule_progress(rule, render_progress)
                last_render_progress = render_progress
            await asyncio.sleep(1)
        await render_task

        job = RENDER_JOBS[job_id]
        if job.status != "completed" or not job.video_url:
            raise RuntimeError(job.error or "Video render failed")

        video_file = project_dir(pid) / "renders" / Path(job.video_url).name
        rule.last_video_url = job.video_url
        rule.continuity_summary = script["continuity_summary"]
        rule.episode_number += 1

        if rule.post_to_facebook:
            _set_schedule_progress(rule, "Posting to Facebook...")
            fb_res = await upload_to_facebook(
                video_path=video_file,
                title=script["title"],
                description=script["description"],
            )
            rule.last_facebook_id = fb_res.get("video_id")

        if rule.post_to_youtube:
            _set_schedule_progress(rule, "Posting to YouTube...")
            yt_res = await upload_to_youtube(
                video_path=video_file,
                title=script["title"],
                description=script["description"],
                tags=script.get("tags", []),
                privacy_status=rule.youtube_privacy,
            )
            rule.last_youtube_id = yt_res.get("video_id")

        rule.last_status = "posted" if (rule.post_to_facebook or rule.post_to_youtube) else "completed"
        rule.last_progress = "Posted" if rule.last_status == "posted" else "Completed"
        rule.last_error = None
    except Exception as exc:
        rule.last_status = "failed"
        rule.last_progress = "Failed"
        rule.last_error = str(exc)
        raise_alert(
            "system",
            f"Secret Billionaire Episode {episode_number} Failed",
            str(exc),
            severity="critical",
        )
    finally:
        now = datetime.now(timezone.utc)
        if rule.schedule_type == "once":
            rule.enabled = False
        else:
            rule.next_run_at = (now + timedelta(hours=max(1, rule.interval_hours))).isoformat()

        fresh = load_schedules()
        latest_rule = next((item for item in fresh if item.id == rule.id), None)
        if latest_rule and rule.schedule_type != "once":
            rule.enabled = latest_rule.enabled
        updated = [rule if item.id == rule.id else item for item in fresh]
        save_schedules(updated)
        _RUNNING_RULE_IDS.discard(rule_id)

    return rule.model_dump()


async def _ensure_series_reference_image(rule: ScheduleRule) -> Path:
    reference_project_id = f"series-{rule.id}"
    reference_filename = "series-reference.png"
    reference_path = project_dir(reference_project_id) / "assets" / reference_filename
    fingerprint_payload = {
        "environment": rule.environment,
        "characters": [
            {
                "id": character.id,
                "name": character.name,
                "appearance": character.appearance,
            }
            for character in rule.characters
        ],
    }
    fingerprint = hashlib.sha256(
        json.dumps(fingerprint_payload, sort_keys=True).encode("utf-8")
    ).hexdigest()
    if (
        rule.reference_fingerprint == fingerprint
        and rule.reference_image_filename == reference_filename
        and reference_path.is_file()
    ):
        return reference_path

    _set_schedule_progress(rule, "Generating recurring cast and environment reference...")
    cast_prompt = "\n".join(
        f"{position}. {character.name}: {character.appearance}"
        for position, character in enumerate(rule.characters, start=1)
    )
    reference = await generate_cloudflare_image(
        prompt=(
            "Create a clean, photorealistic visual continuity reference board for a serialized drama. "
            "Show each recurring fictional character exactly once in a clearly separated waist-up lineup, "
            "left to right in the listed order, with their full faces and signature clothing visible. "
            "Use the described recurring environment as the background. The reference must preserve "
            "distinct identities and be useful as a visual guide for future cinematic shots. "
            "No words, labels, panels, logos, or readable text. "
            f"Recurring environment: {rule.environment}\nRecurring cast:\n{cast_prompt}"
        ),
        project_id=reference_project_id,
        scene_id="series-reference",
        aspect_ratio="16:9",
    )
    generated_path = Path(reference["image_path"])
    reference_path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(generated_path, reference_path)
    if generated_path != reference_path:
        generated_path.unlink(missing_ok=True)
    rule.reference_image_filename = reference_filename
    rule.reference_fingerprint = fingerprint
    return reference_path


def _acquire_scheduler_lock():
    """Ensure only one worker process runs the background scheduler on multi-worker hosts."""
    lock_path = DATA_DIR / "scheduler.lock"
    try:
        import fcntl

        fh = lock_path.open("w", encoding="utf-8")
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fh
    except ImportError:
        return True
    except OSError:
        return None


async def scheduler_loop() -> None:
    lock_handle = _acquire_scheduler_lock()
    if lock_handle is None:
        return

    last_health_check = datetime.now(timezone.utc).timestamp()
    try:
        while True:
            try:
                now = datetime.now(timezone.utc)
                now_ts = now.timestamp()

                # Check API tokens / credits every 30 minutes
                if now_ts - last_health_check >= 1800:
                    last_health_check = now_ts
                    try:
                        await check_all_tokens()
                    except Exception:
                        pass

                schedules = load_schedules()
                for rule in schedules:
                    if not rule.enabled or rule.id in _RUNNING_RULE_IDS:
                        continue
                    due = _parse_iso(rule.next_run_at)
                    if due and due <= now:
                        asyncio.create_task(execute_schedule_rule(rule.id))
            except Exception:
                pass

            await asyncio.sleep(30)
    finally:
        if hasattr(lock_handle, "close"):
            try:
                lock_handle.close()
            except Exception:
                pass
