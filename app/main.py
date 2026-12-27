from __future__ import annotations

import asyncio
import base64
import os
import re
import secrets
import shutil
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles

from app.config import (
    ASPECT_PRESETS,
    KEN_BURNS_MOTIONS,
    PROJECTS_DIR,
    STATIC_DIR,
    resolve_binary,
)
from app.models import (
    AppSettings,
    CaptionGenerateRequest,
    CreateProjectRequest,
    ImageGenerateRequest,
    OneShotDocumentaryRequest,
    Project,
    PublishVideoRequest,
    RenderJobStatus,
    RenderSettings,
    Scene,
    ScheduleCreateRequest,
    ScheduleRule,
    ScriptGenerateRequest,
    SimpleGenerateRequest,
    SubtitleCue,
    TTSGenerateRequest,
)
from app.services.alerts_service import acknowledge_alert, check_all_tokens, list_alerts
from app.services.caption_gen import generate_captions_from_worker
from app.services.image_gen import (
    cloudflare_image_status,
    generate_cloudflare_image,
    save_uploaded_image,
)
from app.services.openrouter_service import (
    FREE_OPENROUTER_MODELS,
    fetch_live_free_models,
    generate_documentary_script,
)
from app.services.mystery_automation import (
    automation_loop,
    get_automation_status,
    start_automation,
    stop_automation,
)
from app.services.scheduler import execute_schedule_rule
from app.services.social_poster import upload_to_facebook, upload_to_youtube
from app.services.tts_service import generate_edge_tts, list_edge_voices
from app.services.video_editor import (
    RENDER_JOBS,
    _render_project_sync,
    run_render_sync_awaitable,
    start_render_job,
)
from app.settings_store import (
    load_schedules,
    load_settings,
    mask_secret,
    save_schedules,
    save_settings,
)
from app.storage import (
    create_default_project,
    delete_project,
    list_projects,
    load_project,
    project_dir,
    save_project,
)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    task = asyncio.create_task(automation_loop())
    try:
        yield
    finally:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


app = FastAPI(
    title="Doczen Documentary AI Video API",
    description="Free AI Documentary Video Studio, Scheduler & Personal REST API",
    version="1.2.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def optional_password_guard(request: Request, call_next):
    expected_pw = os.getenv("DOCZEN_PASSWORD", "").strip()
    path = request.url.path
    is_acme_challenge = path.startswith("/.well-known/acme-challenge/")
    if expected_pw and path != "/api/health" and not is_acme_challenge:
        auth = request.headers.get("authorization", "")
        authorized = False
        if auth.lower().startswith("basic "):
            try:
                decoded = base64.b64decode(auth.split(" ", 1)[1]).decode("utf-8")
                _user, supplied_pw = decoded.split(":", 1)
                authorized = secrets.compare_digest(supplied_pw, expected_pw)
            except Exception:
                authorized = False
        if not authorized:
            return Response(
                content="Authentication required",
                status_code=401,
                headers={"WWW-Authenticate": 'Basic realm="Doczen Studio"'},
            )
    return await call_next(request)


app.mount("/projects", StaticFiles(directory=str(PROJECTS_DIR)), name="projects")
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/.well-known/acme-challenge/{token}", include_in_schema=False)
async def serve_acme_challenge(token: str) -> Response:
    """Serve Let's Encrypt HTTP-01 challenge files for certificate renewal."""
    if not re.fullmatch(r"[A-Za-z0-9_-]+", token):
        raise HTTPException(status_code=404)
    challenge_file = Path(__file__).resolve().parent.parent / ".well-known" / "acme-challenge" / token
    if not challenge_file.is_file():
        raise HTTPException(status_code=404)
    return Response(content=challenge_file.read_text(encoding="utf-8"), media_type="text/plain")


@app.get("/", include_in_schema=False)
async def serve_index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/health")
async def health() -> dict:
    ffmpeg_bin = resolve_binary("ffmpeg")
    ffprobe_bin = resolve_binary("ffprobe")
    return {
        "status": "ok",
        "app": "Doczen",
        "ffmpeg": ffmpeg_bin,
        "ffprobe": ffprobe_bin,
        "ffmpeg_ready": bool(shutil.which(ffmpeg_bin) or Path(ffmpeg_bin).is_file()),
        "motions": KEN_BURNS_MOTIONS,
        "aspect_presets": ASPECT_PRESETS,
    }


@app.get("/api/automation/status")
async def api_automation_status(response: Response) -> dict:
    response.headers["Cache-Control"] = "no-store"
    return get_automation_status()


@app.post("/api/automation/start")
async def api_automation_start() -> dict:
    return await start_automation()


@app.post("/api/automation/stop")
async def api_automation_stop() -> dict:
    return await stop_automation()


@app.get("/api/bootstrap")
async def api_bootstrap() -> dict:
    """Single-request bootstrap payload to avoid parallel worker saturation on shared hosting."""
    h, voices, models, settings_data, alerts_data = await asyncio.gather(
        health(),
        list_edge_voices(),
        fetch_live_free_models(),
        api_get_settings(),
        api_list_alerts(),
    )
    return {
        "health": h,
        "voices": voices,
        "models": models,
        "settings": settings_data,
        "alerts": alerts_data.get("alerts", []),
    }


@app.get("/api/projects", response_model=list[Project])
async def api_list_projects() -> list[Project]:
    return list_projects()


@app.post("/api/projects", response_model=Project)
async def api_create_project(req: CreateProjectRequest) -> Project:
    return create_default_project(
        title=req.title,
        topic=req.topic,
        tone=req.tone,
        voice=req.voice,
    )


@app.get("/api/projects/{project_id}", response_model=Project)
async def api_get_project(project_id: str) -> Project:
    proj = load_project(project_id)
    if not proj:
        raise HTTPException(status_code=404, detail="Project not found")
    return proj


@app.put("/api/projects/{project_id}", response_model=Project)
async def api_save_project(project_id: str, project: Project) -> Project:
    if project.id != project_id:
        project.id = project_id
    return save_project(project)


@app.delete("/api/projects/{project_id}")
async def api_delete_project(project_id: str) -> dict:
    deleted = delete_project(project_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Project not found")
    return {"deleted": True, "project_id": project_id}


@app.post("/api/images/generate")
async def api_generate_image(req: ImageGenerateRequest) -> dict:
    try:
        result = await generate_cloudflare_image(
            prompt=req.prompt,
            project_id=req.project_id,
            scene_id=req.scene_id,
            aspect_ratio=req.aspect_ratio,
        )
        if req.project_id and req.scene_id:
            proj = load_project(req.project_id)
            if proj:
                for sc in proj.scenes:
                    if sc.id == req.scene_id:
                        sc.image_prompt = req.prompt
                        sc.image_path = result["image_path"]
                        sc.image_url = result["image_url"]
                        break
                save_project(proj)
        return result
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/api/images/cloudflare/status")
async def api_cloudflare_image_status() -> dict:
    return await cloudflare_image_status()


@app.post("/api/images/upload")
async def api_upload_image(
    file: UploadFile = File(...),
    project_id: str | None = Form(default=None),
    scene_id: str | None = Form(default=None),
) -> dict:
    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail="Empty file")
    result = save_uploaded_image(
        data=data,
        original_filename=file.filename or "image.png",
        project_id=project_id,
        scene_id=scene_id,
    )
    if project_id and scene_id:
        proj = load_project(project_id)
        if proj:
            for sc in proj.scenes:
                if sc.id == scene_id:
                    sc.image_path = result["image_path"]
                    sc.image_url = result["image_url"]
                    break
            save_project(proj)
    return result


@app.get("/api/tts/voices")
async def api_list_voices() -> dict:
    return await list_edge_voices()


@app.post("/api/tts/generate")
async def api_generate_tts(req: TTSGenerateRequest) -> dict:
    try:
        result = await generate_edge_tts(
            text=req.text,
            voice=req.voice,
            rate=req.rate,
            pitch=req.pitch,
            project_id=req.project_id,
            scene_id=req.scene_id,
        )
        if req.project_id and req.scene_id:
            proj = load_project(req.project_id)
            if proj:
                for sc in proj.scenes:
                    if sc.id == req.scene_id:
                        sc.narration = req.text
                        sc.audio_path = result["audio_path"]
                        sc.audio_url = result["audio_url"]
                        sc.vtt_path = result["vtt_path"]
                        sc.audio_duration = result["duration_sec"]
                        sc.subtitle_cues = [SubtitleCue.model_validate(c) for c in result["subtitles"]]
                        break
                save_project(proj)
        return result
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.post("/api/captions/generate")
async def api_generate_captions(req: CaptionGenerateRequest) -> dict:
    return await generate_captions_from_worker(
        topic=req.topic,
        platform=req.platform,
        tone=req.tone,
        count=req.count,
    )


@app.post("/api/projects/{project_id}/render")
async def api_render_project(project_id: str) -> dict:
    proj = load_project(project_id)
    if not proj:
        raise HTTPException(status_code=404, detail="Project not found")
    job = await start_render_job(proj)
    return job.model_dump()


@app.get("/api/jobs/{job_id}")
async def api_job_status(job_id: str) -> dict:
    job = RENDER_JOBS.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    return job.model_dump()


@app.post("/api/v1/generate-documentary")
async def api_one_shot_documentary(req: OneShotDocumentaryRequest) -> dict:
    """
    One-shot REST API: send scenes (narration + image_prompt + motion),
    generate all images + Edge TTS narration + Ken Burns FFmpeg MP4 in a single call.
    """
    pid = f"api-{uuid.uuid4().hex[:8]}"
    built_scenes: list[Scene] = []

    for idx, item in enumerate(req.scenes):
        sid = f"sc{idx + 1}"
        img_res = await generate_cloudflare_image(
            prompt=item.image_prompt,
            project_id=pid,
            scene_id=sid,
            aspect_ratio=req.render_settings.aspect_ratio,
        )
        tts_res = await generate_edge_tts(
            text=item.narration,
            voice=req.voice,
            rate=req.tts_rate,
            pitch=req.tts_pitch,
            project_id=pid,
            scene_id=sid,
        )
        built_scenes.append(
            Scene(
                id=sid,
                title=item.title or f"Scene {idx + 1}",
                narration=item.narration,
                image_prompt=item.image_prompt,
                image_path=img_res["image_path"],
                image_url=img_res["image_url"],
                audio_path=tts_res["audio_path"],
                audio_url=tts_res["audio_url"],
                vtt_path=tts_res["vtt_path"],
                audio_duration=tts_res["duration_sec"],
                duration_sec=item.duration_sec or tts_res["duration_sec"],
                use_audio_duration=item.duration_sec is None,
                motion=item.motion,
                lower_third=item.lower_third,
                subtitle_cues=[SubtitleCue.model_validate(c) for c in tts_res["subtitles"]],
            )
        )

    captions: list[str] = []
    if req.generate_social_captions:
        cap_res = await generate_captions_from_worker(
            topic=req.topic or req.title,
            platform=req.caption_platform,
            tone=req.caption_tone,
            count=5,
        )
        captions = cap_res.get("captions", [])

    proj = Project(
        id=pid,
        title=req.title,
        topic=req.topic,
        voice=req.voice,
        tts_rate=req.tts_rate,
        tts_pitch=req.tts_pitch,
        render_settings=req.render_settings,
        scenes=built_scenes,
        generated_captions=captions,
    )
    save_project(proj)

    job = await run_render_sync_awaitable(proj)
    return {
        "project_id": proj.id,
        "status": job.status,
        "video_url": job.video_url,
        "srt_url": job.srt_url,
        "duration_sec": job.duration_sec,
        "social_captions": captions,
        "scenes": [
            {
                "id": s.id,
                "title": s.title,
                "image_url": s.image_url,
                "audio_url": s.audio_url,
                "duration_sec": s.audio_duration,
                "motion": s.motion,
            }
            for s in built_scenes
        ],
    }


def _split_blank_line_blocks(text: str) -> list[str]:
    blocks = re.split(r"\r?\n\s*\r?\n+", text.strip())
    return [" ".join(b.splitlines()).strip() for b in blocks if b.strip()]


_AUTO_MOTIONS = ["zoom_in", "pan_left_right", "zoom_out", "pan_right_left", "pan_up_down"]


async def _run_simple_pipeline(job_id: str, req: SimpleGenerateRequest, pid: str) -> None:
    job = RENDER_JOBS[job_id]
    try:
        scene_prompts = _split_blank_line_blocks(req.scenes_text)
        narrations = _split_blank_line_blocks(req.narration_text)
        if not scene_prompts:
            raise ValueError("Please paste at least one scene prompt.")

        total = len(scene_prompts)
        built_scenes: list[Scene] = []

        for idx, prompt in enumerate(scene_prompts):
            sid = f"sc{idx + 1}"
            narration = narrations[idx] if idx < len(narrations) else ""
            motion = _AUTO_MOTIONS[idx % len(_AUTO_MOTIONS)] if req.motion_mode == "auto" else req.motion_mode

            job.progress = max(4, int((idx / total) * 60))
            job.message = f"Generating {req.aspect_ratio} image {idx + 1}/{total}..."
            img_res = await generate_cloudflare_image(
                prompt=prompt,
                project_id=pid,
                scene_id=sid,
                aspect_ratio=req.aspect_ratio,
            )

            audio_path = None
            audio_url = None
            vtt_path = None
            audio_dur = 0.0
            cues: list[SubtitleCue] = []

            if narration:
                job.progress = max(6, int(((idx + 0.5) / total) * 60))
                job.message = f"Generating narration voice {idx + 1}/{total}..."
                tts_res = await generate_edge_tts(
                    text=narration,
                    voice=req.voice,
                    rate=req.tts_rate,
                    project_id=pid,
                    scene_id=sid,
                )
                audio_path = tts_res["audio_path"]
                audio_url = tts_res["audio_url"]
                vtt_path = tts_res["vtt_path"]
                audio_dur = tts_res["duration_sec"]
                cues = [SubtitleCue.model_validate(c) for c in tts_res["subtitles"]]

            sc = Scene(
                id=sid,
                title=f"Scene {idx + 1}",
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
                motion=motion,
                subtitle_cues=cues,
            )
            built_scenes.append(sc)
            job.scenes = [
                {
                    "id": s.id,
                    "title": s.title,
                    "image_prompt": s.image_prompt,
                    "narration": s.narration,
                    "image_url": s.image_url,
                    "audio_url": s.audio_url,
                    "duration_sec": s.audio_duration or s.duration_sec,
                    "motion": s.motion,
                }
                for s in built_scenes
            ]

        proj = Project(
            id=pid,
            title=req.title,
            voice=req.voice,
            tts_rate=req.tts_rate,
            render_settings=RenderSettings(
                aspect_ratio=req.aspect_ratio,
                fps=25,
                burn_subtitles=req.burn_subtitles,
                subtitle_style=req.subtitle_style,
                fade_transitions=req.fade_transitions,
                vignette=True,
            ),
            scenes=built_scenes,
        )
        save_project(proj)

        job.progress = 65
        job.message = "Applying Ken Burns motion & merging MP4..."
        await asyncio.to_thread(_render_project_sync, job_id, proj, 65, 35)
    except Exception as exc:
        job.status = "failed"
        job.error = str(exc)
        job.message = f"Generation failed: {exc}"


@app.post("/api/simple/start")
async def api_simple_start(req: SimpleGenerateRequest) -> dict:
    scenes = _split_blank_line_blocks(req.scenes_text)
    if not scenes:
        raise HTTPException(status_code=400, detail="Please paste at least one scene prompt.")
    pid = f"doc-{uuid.uuid4().hex[:8]}"
    job_id = f"job-{uuid.uuid4().hex[:8]}"
    job = RenderJobStatus(
        job_id=job_id,
        project_id=pid,
        status="running",
        progress=2,
        message=f"Starting Doczen pipeline for {len(scenes)} scene(s)...",
    )
    RENDER_JOBS[job_id] = job
    asyncio.create_task(_run_simple_pipeline(job_id, req, pid))
    return job.model_dump()


@app.post("/api/v1/simple-generate")
async def api_simple_generate_sync(req: SimpleGenerateRequest) -> dict:
    """One-shot simple API accepting blank-line-separated scenes & narrations."""
    scenes = _split_blank_line_blocks(req.scenes_text)
    if not scenes:
        raise HTTPException(status_code=400, detail="Please provide at least one scene prompt.")
    pid = f"api-{uuid.uuid4().hex[:8]}"
    job_id = f"job-{uuid.uuid4().hex[:8]}"
    job = RenderJobStatus(
        job_id=job_id,
        project_id=pid,
        status="running",
        progress=2,
        message="Running simple documentary pipeline...",
    )
    RENDER_JOBS[job_id] = job
    await _run_simple_pipeline(job_id, req, pid)
    if job.status == "failed":
        raise HTTPException(status_code=500, detail=job.error or job.message)
    return job.model_dump()


# ---------------- OpenRouter Script & Narration ----------------
@app.get("/api/openrouter/models")
async def api_openrouter_models() -> dict:
    return {"models": await fetch_live_free_models()}


@app.post("/api/openrouter/generate-script")
async def api_openrouter_generate_script(req: ScriptGenerateRequest) -> dict:
    try:
        return await generate_documentary_script(
            topic=req.topic,
            scene_count=req.scene_count,
            tone=req.tone,
            language=req.language,
            model=req.model,
            episode_number=req.episode_number,
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# ---------------- Settings & Token Alerts ----------------
@app.get("/api/settings")
async def api_get_settings() -> dict:
    s = load_settings()
    return {
        "openrouter": {
            "has_key": bool(s.openrouter.api_key),
            "api_key_masked": mask_secret(s.openrouter.api_key),
            "model": s.openrouter.model,
            "low_credit_threshold_usd": s.openrouter.low_credit_threshold_usd,
            "low_rate_limit_threshold": s.openrouter.low_rate_limit_threshold,
        },
        "facebook": {
            "app_id": s.facebook.app_id,
            "has_app_secret": bool(s.facebook.app_secret),
            "app_secret_masked": mask_secret(s.facebook.app_secret),
            "page_id": s.facebook.page_id,
            "has_token": bool(s.facebook.page_access_token),
            "page_access_token_masked": mask_secret(s.facebook.page_access_token),
            "default_privacy": s.facebook.default_privacy,
        },
        "youtube": {
            "has_credentials": bool(s.youtube.client_id and s.youtube.client_secret and s.youtube.refresh_token),
            "client_id_masked": mask_secret(s.youtube.client_id),
            "client_secret_masked": mask_secret(s.youtube.client_secret),
            "refresh_token_masked": mask_secret(s.youtube.refresh_token),
            "default_privacy": s.youtube.default_privacy,
            "category_id": s.youtube.category_id,
        },
        "image_generation": {
            "account_id": s.image_generation.account_id,
            "has_api_token": bool(s.image_generation.api_token),
            "api_token_masked": mask_secret(s.image_generation.api_token),
            "model": s.image_generation.model,
        },
    }


@app.put("/api/settings")
async def api_save_settings(payload: AppSettings) -> dict:
    current = load_settings()
    if payload.openrouter.api_key == "__KEEP__":
        payload.openrouter.api_key = current.openrouter.api_key
    if payload.facebook.app_secret == "__KEEP__":
        payload.facebook.app_secret = current.facebook.app_secret
    if payload.facebook.page_access_token == "__KEEP__":
        payload.facebook.page_access_token = current.facebook.page_access_token
    if payload.youtube.client_id == "__KEEP__":
        payload.youtube.client_id = current.youtube.client_id
    if payload.youtube.client_secret == "__KEEP__":
        payload.youtube.client_secret = current.youtube.client_secret
    if payload.youtube.refresh_token == "__KEEP__":
        payload.youtube.refresh_token = current.youtube.refresh_token
    if payload.image_generation.api_token == "__KEEP__":
        payload.image_generation.api_token = current.image_generation.api_token
    save_settings(payload)
    return await api_get_settings()


@app.get("/api/alerts")
async def api_list_alerts() -> dict:
    return {"alerts": [a.model_dump() for a in list_alerts()]}


@app.post("/api/alerts/check")
async def api_check_alerts() -> dict:
    return await check_all_tokens()


@app.post("/api/alerts/{alert_id}/ack")
async def api_ack_alert(alert_id: str) -> dict:
    ok = acknowledge_alert(alert_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Alert not found")
    return {"acknowledged": True}


# ---------------- Publish Video Now ----------------
@app.post("/api/publish")
async def api_publish_video(req: PublishVideoRequest) -> dict:
    proj = load_project(req.project_id)
    if not proj or not proj.output_video_url:
        raise HTTPException(status_code=404, detail="Rendered video not found for this project")
    video_path = project_dir(proj.id) / "renders" / Path(proj.output_video_url).name
    if not video_path.is_file():
        raise HTTPException(status_code=404, detail="Video file missing on disk")

    results: dict = {}
    if req.post_to_facebook:
        results["facebook"] = await upload_to_facebook(
            video_path=video_path,
            title=req.title,
            description=req.description,
        )
    if req.post_to_youtube:
        results["youtube"] = await upload_to_youtube(
            video_path=video_path,
            title=req.title,
            description=req.description,
            tags=req.tags,
            privacy_status=req.youtube_privacy,
        )
    if not results:
        raise HTTPException(status_code=400, detail="Select at least one destination (Facebook or YouTube).")
    return results


# ---------------- Auto-Post Scheduler ----------------
@app.get("/api/schedules")
async def api_list_schedules() -> dict:
    return {"schedules": [s.model_dump() for s in load_schedules()]}


@app.post("/api/schedules")
async def api_create_schedule(req: ScheduleCreateRequest) -> dict:
    now = datetime.now(timezone.utc)
    next_run = now + timedelta(hours=req.interval_hours)
    if req.run_at_iso:
        try:
            parsed = datetime.fromisoformat(req.run_at_iso.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.astimezone(timezone.utc)
            next_run = parsed.astimezone(timezone.utc)
        except Exception:
            pass

    rule = ScheduleRule(
        id=f"sch-{uuid.uuid4().hex[:8]}",
        environment=req.environment,
        characters=req.characters,
        aspect_ratio=req.aspect_ratio,
        voice=req.voice,
        motion_mode=req.motion_mode,
        burn_subtitles=req.burn_subtitles,
        post_to_facebook=req.post_to_facebook,
        post_to_youtube=req.post_to_youtube,
        youtube_privacy=req.youtube_privacy,
        schedule_type=req.schedule_type,
        interval_hours=req.interval_hours,
        next_run_at=next_run.isoformat(),
        enabled=req.enabled,
    )
    items = load_schedules()
    items.insert(0, rule)
    save_schedules(items)
    return rule.model_dump()


@app.post("/api/schedules/{rule_id}/toggle")
async def api_toggle_schedule(rule_id: str) -> dict:
    items = load_schedules()
    for item in items:
        if item.id == rule_id:
            item.enabled = not item.enabled
            save_schedules(items)
            return item.model_dump()
    raise HTTPException(status_code=404, detail="Schedule not found")


@app.post("/api/schedules/{rule_id}/run-now")
async def api_run_schedule_now(rule_id: str) -> dict:
    items = load_schedules()
    if not any(s.id == rule_id for s in items):
        raise HTTPException(status_code=404, detail="Schedule not found")
    asyncio.create_task(execute_schedule_rule(rule_id))
    return {"started": True, "rule_id": rule_id}


@app.delete("/api/schedules/{rule_id}")
async def api_delete_schedule(rule_id: str) -> dict:
    items = load_schedules()
    filtered = [s for s in items if s.id != rule_id]
    if len(filtered) == len(items):
        raise HTTPException(status_code=404, detail="Schedule not found")
    save_schedules(filtered)
    return {"deleted": True, "rule_id": rule_id}
