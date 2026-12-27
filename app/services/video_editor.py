from __future__ import annotations

import asyncio
import math
import os
import subprocess
import uuid
from pathlib import Path

from app.config import ASPECT_PRESETS, ASPECT_PRESETS_LOW_MEM, resolve_binary
from app.models import Project, RenderJobStatus, Scene, SubtitleCue
from app.storage import project_dir, save_project

RENDER_JOBS: dict[str, RenderJobStatus] = {}


def _format_srt_ts(sec: float) -> str:
    ms = int(round(max(0.0, sec) * 1000))
    hrs, rem = divmod(ms, 3600000)
    mins, rem = divmod(rem, 60000)
    secs, ms = divmod(rem, 1000)
    return f"{hrs:02d}:{mins:02d}:{secs:02d},{ms:03d}"


def _format_ass_ts(sec: float) -> str:
    cs = int(round(max(0.0, sec) * 100))
    hrs, rem = divmod(cs, 360000)
    mins, rem = divmod(rem, 6000)
    secs, cs = divmod(rem, 100)
    return f"{hrs:d}:{mins:02d}:{secs:02d}.{cs:02d}"


def _escape_ass(text: str) -> str:
    return text.replace("\\", "\\\\").replace("{", "\\{").replace("}", "\\}").replace("\n", "\\N")


def _build_ken_burns_filter(
    motion: str,
    duration_sec: float,
    fps: int,
    width: int,
    height: int,
    scale_w: int,
    scale_h: int,
    film_grain: bool,
    vignette: bool,
    fade_transitions: bool,
) -> str:
    frames = max(2, int(math.ceil(duration_sec * fps)))
    step = round(0.28 / max(frames, 1), 6)
    step = max(step, 0.0005)

    prep = f"scale={scale_w}:{scale_h}:force_original_aspect_ratio=increase,crop={scale_w}:{scale_h}"

    if motion == "zoom_in":
        kb = (
            f"zoompan=z='min(zoom+{step},1.3)':"
            f"x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
            f"d={frames}:s={width}x{height}:fps={fps}"
        )
    elif motion == "zoom_out":
        kb = (
            f"zoompan=z='if(eq(on,0),1.3,max(zoom-{step},1.0))':"
            f"x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
            f"d={frames}:s={width}x{height}:fps={fps}"
        )
    elif motion == "pan_left_right":
        kb = (
            f"zoompan=z='1.18':"
            f"x='(iw-iw/zoom)*on/{frames}':y='ih/2-(ih/zoom/2)':"
            f"d={frames}:s={width}x{height}:fps={fps}"
        )
    elif motion == "pan_right_left":
        kb = (
            f"zoompan=z='1.18':"
            f"x='(iw-iw/zoom)*(1-on/{frames})':y='ih/2-(ih/zoom/2)':"
            f"d={frames}:s={width}x{height}:fps={fps}"
        )
    elif motion == "pan_up_down":
        kb = (
            f"zoompan=z='1.18':"
            f"x='iw/2-(iw/zoom/2)':y='(ih-ih/zoom)*on/{frames}':"
            f"d={frames}:s={width}x{height}:fps={fps}"
        )
    else:
        kb = (
            f"scale={width}:{height}:force_original_aspect_ratio=increase,"
            f"crop={width}:{height},fps={fps},trim=duration={duration_sec:.3f}"
        )
        prep = ""

    parts = [p for p in (prep, kb) if p]
    parts.append("setsar=1")
    if vignette:
        parts.append("vignette=PI/5")
    if film_grain:
        parts.append("noise=alls=7:allf=t+u")
    if fade_transitions and duration_sec >= 1.2:
        fade_out_start = max(0.1, duration_sec - 0.35)
        parts.append("fade=t=in:st=0:d=0.35")
        parts.append(f"fade=t=out:st={fade_out_start:.3f}:d=0.35")
    parts.append("format=yuv420p")
    return ",".join(parts)


def _scene_duration(scene: Scene, padding_sec: float) -> float:
    if scene.use_audio_duration and scene.audio_duration > 0.2:
        return round(scene.audio_duration + max(0.0, padding_sec), 3)
    return max(1.5, round(scene.duration_sec or 5.0, 3))


def _scene_cues(scene: Scene, duration_sec: float) -> list[SubtitleCue]:
    if scene.subtitle_cues:
        return scene.subtitle_cues
    text = (scene.narration or "").strip()
    if not text:
        return []
    words = text.split()
    chunk_size = 10
    chunks = [" ".join(words[i : i + chunk_size]) for i in range(0, len(words), chunk_size)]
    total_chars = sum(len(c) for c in chunks) or 1
    usable = max(1.0, duration_sec - 0.4)
    cursor = 0.15
    cues: list[SubtitleCue] = []
    for idx, chunk in enumerate(chunks):
        part = (len(chunk) / total_chars) * usable
        end = cursor + part if idx < len(chunks) - 1 else min(duration_sec - 0.1, cursor + part)
        cues.append(SubtitleCue(start=round(cursor, 3), end=round(end, 3), text=chunk))
        cursor = end
    return cues


def _write_subtitle_files(
    project: Project,
    scene_timings: list[tuple[Scene, float, float]],
    renders_dir: Path,
    width: int,
    height: int,
) -> tuple[Path, Path, bool]:
    srt_path = renders_dir / "documentary.srt"
    ass_path = renders_dir / "documentary.ass"

    srt_blocks: list[str] = []
    ass_events: list[str] = []
    srt_idx = 1
    has_overlays = False

    burn_subs = project.render_settings.burn_subtitles and project.render_settings.subtitle_style != "none"

    for scene, offset, dur in scene_timings:
        if burn_subs:
            for cue in _scene_cues(scene, dur):
                g_start = offset + cue.start
                g_end = min(offset + dur, offset + cue.end)
                if g_end <= g_start:
                    continue
                srt_blocks.append(
                    f"{srt_idx}\n{_format_srt_ts(g_start)} --> {_format_srt_ts(g_end)}\n{cue.text}\n"
                )
                srt_idx += 1
                ass_events.append(
                    f"Dialogue: 0,{_format_ass_ts(g_start)},{_format_ass_ts(g_end)},DocCaption,,0,0,0,,{_escape_ass(cue.text)}"
                )
                has_overlays = True

        lt = (scene.lower_third or "").strip()
        if lt:
            lt_start = offset + 0.35
            lt_end = min(offset + dur - 0.25, lt_start + 3.5)
            if lt_end > lt_start:
                ass_events.append(
                    f"Dialogue: 1,{_format_ass_ts(lt_start)},{_format_ass_ts(lt_end)},LowerThird,,0,0,0,,{_escape_ass(lt)}"
                )
                has_overlays = True

    srt_path.write_text("\n".join(srt_blocks), encoding="utf-8")

    style = project.render_settings.subtitle_style
    font_size = 48 if width >= 1920 else 44
    margin_v = 72 if height >= 1080 else 54
    if height > width:
        margin_v = 180
        font_size = 44

    if style == "cinematic_yellow":
        caption_style = (
            f"Style: DocCaption,Arial,{font_size},&H003CE0FF,&H000000FF,&H00101010,&H99000000,"
            f"-1,0,0,0,100,100,0,0,1,3,1.5,2,60,60,{margin_v},1"
        )
    elif style == "minimal_white":
        caption_style = (
            f"Style: DocCaption,Arial,{font_size},&H00FFFFFF,&H000000FF,&H00141414,&H88000000,"
            f"0,0,0,0,100,100,0,0,1,2.5,1,2,60,60,{margin_v},1"
        )
    else:
        # Documentary translucent dark box
        caption_style = (
            f"Style: DocCaption,Arial,{font_size},&H00F6F6F6,&H000000FF,&H990B0D12,&H990B0D12,"
            f"0,0,0,0,100,100,0,0,3,14,0,2,64,64,{margin_v},1"
        )

    lower_third_style = (
        f"Style: LowerThird,Arial,{max(28, font_size - 16)},&H003CE0FF,&H000000FF,&HBB0B0D12,&HBB0B0D12,"
        f"-1,0,0,0,100,100,2,0,3,12,0,1,68,68,{margin_v + 110},1"
    )

    ass_content = "\n".join(
        [
            "[Script Info]",
            "ScriptType: v4.00+",
            f"PlayResX: {width}",
            f"PlayResY: {height}",
            "WrapStyle: 0",
            "ScaledBorderAndShadow: yes",
            "",
            "[V4+ Styles]",
            "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
            caption_style,
            lower_third_style,
            "",
            "[Events]",
            "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
            *ass_events,
            "",
        ]
    )
    ass_path.write_text(ass_content, encoding="utf-8")
    return srt_path, ass_path, has_overlays


class FFmpegKilledError(RuntimeError):
    pass


def _run_ffmpeg_sync(cmd: list[str], cwd: Path | None = None) -> None:
    proc = subprocess.run(
        cmd,
        cwd=str(cwd) if cwd else None,
        capture_output=True,
        text=True,
        timeout=1800,
    )
    if proc.returncode != 0:
        err_tail = (proc.stderr or proc.stdout or "")[-1200:]
        if proc.returncode in (-9, 137):
            raise FFmpegKilledError(f"FFmpeg killed by OS memory limit (code {proc.returncode}): {err_tail}")
        raise RuntimeError(f"FFmpeg error (code {proc.returncode}): {err_tail}")


def _render_project_sync(
    job_id: str,
    project: Project,
    progress_base: int = 0,
    progress_span: int = 100,
    low_mem: bool = False,
) -> None:
    if not low_mem and os.getenv("DOCZEN_LOW_MEM", "").strip() == "1":
        low_mem = True

    try:
        _render_project_pass(job_id, project, progress_base, progress_span, low_mem=low_mem)
    except FFmpegKilledError:
        if low_mem:
            raise
        job = RENDER_JOBS[job_id]
        job.message = "Host RAM limit hit — retrying in Low-Memory 720p mode..."
        _render_project_pass(job_id, project, progress_base, progress_span, low_mem=True)


def _render_project_pass(
    job_id: str,
    project: Project,
    progress_base: int = 0,
    progress_span: int = 100,
    low_mem: bool = False,
) -> None:
    def _scaled(pct: float) -> int:
        return min(100, max(0, int(progress_base + (pct / 100.0) * progress_span)))

    job = RENDER_JOBS[job_id]
    ffmpeg = resolve_binary("ffmpeg")
    pdir = project_dir(project.id)
    renders_dir = pdir / "renders"

    valid_scenes = [s for s in project.scenes if s.image_path and Path(s.image_path).is_file()]
    if not valid_scenes:
        raise RuntimeError("At least one scene with a generated or uploaded image is required before rendering.")

    preset_map = ASPECT_PRESETS_LOW_MEM if low_mem else ASPECT_PRESETS
    preset = preset_map.get(project.render_settings.aspect_ratio, preset_map["16:9"])
    width = preset["width"]
    height = preset["height"]
    scale_w = preset["scale_w"]
    scale_h = preset["scale_h"]
    fps = max(15, min(60, project.render_settings.fps or 25))
    threads = "1" if low_mem else os.getenv("DOCZEN_FFMPEG_THREADS", "2")
    x264_preset = "ultrafast" if low_mem else "veryfast"

    clip_paths: list[Path] = []
    scene_timings: list[tuple[Scene, float, float]] = []
    offset = 0.0

    total_steps = len(valid_scenes) + 2

    for idx, scene in enumerate(valid_scenes):
        job.progress = _scaled(((idx) / total_steps) * 85 + 5)
        job.message = f"Rendering Ken Burns scene {idx + 1}/{len(valid_scenes)}: {scene.title or scene.id}"

        duration = _scene_duration(scene, project.render_settings.scene_padding_sec)
        vf = _build_ken_burns_filter(
            motion=scene.motion,
            duration_sec=duration,
            fps=fps,
            width=width,
            height=height,
            scale_w=scale_w,
            scale_h=scale_h,
            film_grain=project.render_settings.film_grain,
            vignette=project.render_settings.vignette,
            fade_transitions=project.render_settings.fade_transitions,
        )

        clip_path = renders_dir / f"clip_{idx:03d}_{scene.id}.mp4"
        has_audio = bool(scene.audio_path and Path(scene.audio_path).is_file())
        input_flags = ["-loop", "1", "-i", str(scene.image_path)] if scene.motion == "static" else ["-i", str(scene.image_path)]

        extra_x264 = (
            ["-x264-params", "threads=1:lookahead-threads=1:rc-lookahead=10"] if low_mem else []
        )
        encode_flags = [
            "-c:v",
            "libx264",
            "-preset",
            x264_preset,
            *extra_x264,
            "-crf",
            "21",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "160k",
            "-ar",
            "44100",
            "-ac",
            "2",
            str(clip_path),
        ]
        common_prefix = [
            ffmpeg,
            "-y",
            "-threads",
            threads,
            "-filter_threads",
            "1",
            "-filter_complex_threads",
            "1",
            *input_flags,
        ]

        if has_audio:
            af_parts = [f"apad=whole_dur={duration:.3f}", f"atrim=0:{duration:.3f}", "asetpts=PTS-STARTPTS"]
            if project.render_settings.fade_transitions and duration >= 1.0:
                af_parts.append("afade=t=in:st=0:d=0.15")
                af_parts.append(f"afade=t=out:st={max(0.1, duration - 0.2):.3f}:d=0.2")
            cmd = [
                *common_prefix,
                "-i",
                str(scene.audio_path),
                "-t",
                f"{duration:.3f}",
                "-vf",
                vf,
                "-af",
                ",".join(af_parts),
                *encode_flags,
            ]
        else:
            cmd = [
                *common_prefix,
                "-f",
                "lavfi",
                "-i",
                "anullsrc=channel_layout=stereo:sample_rate=44100",
                "-t",
                f"{duration:.3f}",
                "-vf",
                vf,
                "-shortest",
                *encode_flags,
            ]

        _run_ffmpeg_sync(cmd)
        clip_paths.append(clip_path)
        scene_timings.append((scene, offset, duration))
        offset += duration

    job.progress = _scaled(88)
    job.message = "Concatenating documentary timeline..."

    concat_list = renders_dir / "concat.txt"
    concat_list.write_text(
        "\n".join(f"file '{p.name}'" for p in clip_paths),
        encoding="utf-8",
    )

    merged_path = renders_dir / "merged_raw.mp4"
    _run_ffmpeg_sync(
        [
            ffmpeg,
            "-y",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            concat_list.name,
            "-c",
            "copy",
            str(merged_path),
        ],
        cwd=renders_dir,
    )

    srt_path, ass_path, has_overlays = _write_subtitle_files(
        project=project,
        scene_timings=scene_timings,
        renders_dir=renders_dir,
        width=width,
        height=height,
    )

    out_name = f"doczen_{project.id}_{uuid.uuid4().hex[:6]}.mp4"
    final_path = renders_dir / out_name

    job.progress = _scaled(94)
    if has_overlays:
        job.message = "Burning documentary captions & lower-thirds..."
        _run_ffmpeg_sync(
            [
                ffmpeg,
                "-y",
                "-threads",
                threads,
                "-filter_threads",
                "1",
                "-i",
                merged_path.name,
                "-vf",
                f"ass={ass_path.name}",
                "-c:v",
                "libx264",
                "-preset",
                x264_preset,
                "-crf",
                "20",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "copy",
                "-movflags",
                "+faststart",
                final_path.name,
            ],
            cwd=renders_dir,
        )
    else:
        job.message = "Finalizing MP4..."
        _run_ffmpeg_sync(
            [
                ffmpeg,
                "-y",
                "-i",
                merged_path.name,
                "-c",
                "copy",
                "-movflags",
                "+faststart",
                final_path.name,
            ],
            cwd=renders_dir,
        )

    video_url = f"/projects/{project.id}/renders/{out_name}"
    srt_url = f"/projects/{project.id}/renders/{srt_path.name}"
    project.output_video_url = video_url
    project.output_srt_url = srt_url
    save_project(project)

    job.status = "completed"
    job.progress = 100
    job.message = "Documentary render complete!"
    job.video_url = video_url
    job.srt_url = srt_url
    job.duration_sec = round(offset, 2)


async def start_render_job(project: Project) -> RenderJobStatus:
    job_id = f"job-{uuid.uuid4().hex[:8]}"
    job = RenderJobStatus(
        job_id=job_id,
        project_id=project.id,
        status="running",
        progress=2,
        message="Starting FFmpeg Ken Burns pipeline...",
    )
    RENDER_JOBS[job_id] = job

    async def _runner() -> None:
        try:
            await asyncio.to_thread(_render_project_sync, job_id, project)
        except Exception as exc:
            job.status = "failed"
            job.error = str(exc)
            job.message = f"Render failed: {exc}"

    asyncio.create_task(_runner())
    return job


async def run_render_sync_awaitable(project: Project) -> RenderJobStatus:
    job_id = f"job-{uuid.uuid4().hex[:8]}"
    job = RenderJobStatus(
        job_id=job_id,
        project_id=project.id,
        status="running",
        progress=2,
        message="Rendering documentary...",
    )
    RENDER_JOBS[job_id] = job
    try:
        await asyncio.to_thread(_render_project_sync, job_id, project)
    except Exception as exc:
        job.status = "failed"
        job.error = str(exc)
        job.message = f"Render failed: {exc}"
        raise
    return job
