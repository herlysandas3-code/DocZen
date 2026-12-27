from __future__ import annotations

import os
import shutil
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = BASE_DIR / "static"


def _resolve_projects_dir() -> Path:
    override = os.getenv("DOCZEN_PROJECTS_DIR", "").strip()
    if override:
        return Path(override)
    default_dir = BASE_DIR / "projects"
    try:
        if shutil.disk_usage(BASE_DIR).free >= 500 * 1024 * 1024:
            return default_dir
    except Exception:
        return default_dir
    return Path.home() / "DoczenProjects"


PROJECTS_DIR = _resolve_projects_dir()

PROJECTS_DIR.mkdir(parents=True, exist_ok=True)
STATIC_DIR.mkdir(parents=True, exist_ok=True)

DEFAULT_CLOUDFLARE_IMAGE_MODEL = "@cf/black-forest-labs/flux-2-klein-9b"
CAPTION_GEN_API_URL = os.getenv(
    "DOCZEN_CAPTION_API_URL", "https://freecaptiongen.freeimggen.workers.dev"
)

ASPECT_PRESETS = {
    "16:9": {"width": 1920, "height": 1080, "scale_w": 2304, "scale_h": 1296, "label": "16:9 Documentary HD"},
    "9:16": {"width": 1080, "height": 1920, "scale_w": 1296, "scale_h": 2304, "label": "9:16 Vertical Reels/Shorts"},
    "1:1": {"width": 1080, "height": 1080, "scale_w": 1440, "scale_h": 1440, "label": "1:1 Square Social"},
}

ASPECT_PRESETS_LOW_MEM = {
    "16:9": {"width": 1280, "height": 720, "scale_w": 1600, "scale_h": 900, "label": "16:9 HD 720p"},
    "9:16": {"width": 720, "height": 1280, "scale_w": 900, "scale_h": 1600, "label": "9:16 Vertical 720p"},
    "1:1": {"width": 720, "height": 720, "scale_w": 960, "scale_h": 960, "label": "1:1 Square 720p"},
}

KEN_BURNS_MOTIONS = {
    "zoom_in": "Slow Zoom In (1.0x -> 1.3x)",
    "zoom_out": "Slow Zoom Out (1.3x -> 1.0x)",
    "pan_left_right": "Pan Left to Right",
    "pan_right_left": "Pan Right to Left",
    "pan_up_down": "Tilt Top to Bottom",
    "static": "Still Frame",
}

CURATED_DOCUMENTARY_VOICES = [
    {"id": "en-AU-WilliamMultilingualNeural", "name": "Microsoft WilliamMultilingual Online (Natural) - English (Australia) (en-AU)", "gender": "Male", "locale": "en-AU"},
    {"id": "en-US-AndrewMultilingualNeural", "name": "Andrew (Warm Documentary Narrator)", "gender": "Male", "locale": "en-US"},
    {"id": "en-US-BrianNeural", "name": "Brian (Deep Cinematic)", "gender": "Male", "locale": "en-US"},
    {"id": "en-US-GuyNeural", "name": "Guy (Classic Broadcast)", "gender": "Male", "locale": "en-US"},
    {"id": "en-GB-RyanNeural", "name": "Ryan (British Documentary)", "gender": "Male", "locale": "en-GB"},
    {"id": "en-US-AriaNeural", "name": "Aria (Clear Editorial)", "gender": "Female", "locale": "en-US"},
    {"id": "en-US-JennyNeural", "name": "Jenny (Storyteller)", "gender": "Female", "locale": "en-US"},
    {"id": "en-GB-SoniaNeural", "name": "Sonia (British Narrator)", "gender": "Female", "locale": "en-GB"},
    {"id": "en-AU-WilliamNeural", "name": "William (Nature Doc)", "gender": "Male", "locale": "en-AU"},
]


def _find_winget_ffmpeg(binary_name: str) -> str | None:
    local_app_data = os.environ.get("LOCALAPPDATA", "")
    if not local_app_data:
        return None
    winget_pkgs = Path(local_app_data) / "Microsoft" / "WinGet" / "Packages"
    if not winget_pkgs.exists():
        return None
    for pattern in (
        f"Gyan.FFmpeg*/ffmpeg-*/bin/{binary_name}.exe",
        f"Gyan.FFmpeg*/*/bin/{binary_name}.exe",
        f"Gyan.FFmpeg*/bin/{binary_name}.exe",
    ):
        for candidate in winget_pkgs.glob(pattern):
            if candidate.is_file():
                return str(candidate)
    return None


def resolve_binary(name: str) -> str:
    env_override = os.getenv(f"DOCZEN_{name.upper()}_PATH")
    if env_override and Path(env_override).is_file():
        return env_override

    local_bin = BASE_DIR / "bin" / name
    if local_bin.is_file():
        return str(local_bin)

    home_bin = Path.home() / "bin" / name
    if home_bin.is_file():
        return str(home_bin)

    found = shutil.which(name)
    if found:
        return found

    winget_found = _find_winget_ffmpeg(name)
    if winget_found:
        return winget_found

    return name
