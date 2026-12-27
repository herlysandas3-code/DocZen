from __future__ import annotations

from typing import Literal
from pydantic import BaseModel, Field


MotionType = Literal[
    "zoom_in",
    "zoom_out",
    "pan_left_right",
    "pan_right_left",
    "pan_up_down",
    "static",
]

AspectRatio = Literal["16:9", "9:16", "1:1"]
SubtitleStyle = Literal["documentary_box", "cinematic_yellow", "minimal_white", "none"]


class SubtitleCue(BaseModel):
    start: float
    end: float
    text: str


class Scene(BaseModel):
    id: str
    title: str = "Untitled Scene"
    narration: str = ""
    image_prompt: str = ""
    image_path: str | None = None
    image_url: str | None = None
    audio_path: str | None = None
    audio_url: str | None = None
    vtt_path: str | None = None
    audio_duration: float = 0.0
    duration_sec: float = 5.0
    use_audio_duration: bool = True
    motion: MotionType = "zoom_in"
    lower_third: str = ""
    subtitle_cues: list[SubtitleCue] = Field(default_factory=list)
    character_ids: list[str] = Field(default_factory=list)
    speaker_id: str | None = None
    speaker_name: str | None = None
    speaker_voice: str | None = None


class SeriesCharacter(BaseModel):
    id: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,31}$")
    name: str = Field(min_length=1, max_length=60)
    appearance: str = Field(min_length=1, max_length=500)
    voice: str = "en-AU-WilliamMultilingualNeural"


DEFAULT_SERIES_ENVIRONMENT = (
    "Modern Manhattan corporate world centered on Meridian Tower: a distinctive "
    "glass-and-steel skyscraper with dark charcoal marble, warm brass details, "
    "rain-streaked windows, cool teal city light, and restrained cinematic gold highlights."
)


def default_secret_billionaire_characters() -> list[SeriesCharacter]:
    return [
        SeriesCharacter(
            id="elias",
            name="Elias Vale",
            appearance=(
                "The secretly billionaire founder, living undercover as a building "
                "maintenance worker; 38, warm brown skin, angular face, deep brown eyes, "
                "short dark hair with a silver streak at the right temple, charcoal work "
                "jacket and a small brass key pin."
            ),
            voice="en-AU-WilliamMultilingualNeural",
        ),
        SeriesCharacter(
            id="mara",
            name="Mara Chen",
            appearance=(
                "An investigative journalist, 31, East Asian, focused dark eyes, "
                "shoulder-length straight black hair, amber glasses, jade-green scarf "
                "over a navy coat, carrying a worn reporter's notebook."
            ),
            voice="en-US-AriaNeural",
        ),
        SeriesCharacter(
            id="victor",
            name="Victor Crane",
            appearance=(
                "The ambitious Meridian Tower CEO, 52, pale complexion, sharp features, "
                "neatly combed silver hair, black three-piece suit, and a dark burgundy tie."
            ),
            voice="en-US-BrianNeural",
        ),
    ]


class RenderSettings(BaseModel):
    aspect_ratio: AspectRatio = "9:16"
    fps: int = 25
    burn_subtitles: bool = True
    subtitle_style: SubtitleStyle = "documentary_box"
    film_grain: bool = False
    vignette: bool = True
    fade_transitions: bool = True
    scene_padding_sec: float = 0.6


class Project(BaseModel):
    id: str
    title: str = "Untitled Documentary"
    topic: str = ""
    tone: str = "cinematic"
    voice: str = "en-AU-WilliamMultilingualNeural"
    tts_rate: str = "+0%"
    tts_pitch: str = "+0Hz"
    render_settings: RenderSettings = Field(default_factory=RenderSettings)
    scenes: list[Scene] = Field(default_factory=list)
    generated_captions: list[str] = Field(default_factory=list)
    output_video_url: str | None = None
    output_srt_url: str | None = None
    created_at: str = ""
    updated_at: str = ""


class CreateProjectRequest(BaseModel):
    title: str = "Untitled Documentary"
    topic: str = ""
    tone: str = "cinematic"
    voice: str = "en-AU-WilliamMultilingualNeural"


class ImageGenerateRequest(BaseModel):
    prompt: str = Field(..., min_length=1)
    aspect_ratio: AspectRatio = "9:16"
    project_id: str | None = None
    scene_id: str | None = None


class TTSGenerateRequest(BaseModel):
    text: str = Field(..., min_length=1)
    voice: str = "en-AU-WilliamMultilingualNeural"
    rate: str = "+0%"
    pitch: str = "+0Hz"
    project_id: str | None = None
    scene_id: str | None = None


class CaptionGenerateRequest(BaseModel):
    topic: str = Field(..., min_length=1)
    platform: str = "YouTube"
    tone: str = "cinematic"
    count: int = Field(default=5, ge=1, le=15)


class OneShotSceneInput(BaseModel):
    title: str = ""
    narration: str = Field(..., min_length=1)
    image_prompt: str = Field(..., min_length=1)
    motion: MotionType = "zoom_in"
    duration_sec: float | None = None
    lower_third: str = ""


class OneShotDocumentaryRequest(BaseModel):
    title: str = "AI Documentary"
    topic: str = ""
    voice: str = "en-AU-WilliamMultilingualNeural"
    tts_rate: str = "+0%"
    tts_pitch: str = "+0Hz"
    render_settings: RenderSettings = Field(default_factory=RenderSettings)
    scenes: list[OneShotSceneInput] = Field(..., min_length=1)
    generate_social_captions: bool = False
    caption_platform: str = "YouTube"
    caption_tone: str = "cinematic"


class SimpleGenerateRequest(BaseModel):
    title: str = "Doczen Documentary"
    scenes_text: str = Field(..., min_length=1)
    narration_text: str = Field(..., min_length=1)
    aspect_ratio: AspectRatio = "9:16"
    voice: str = "en-AU-WilliamMultilingualNeural"
    tts_rate: str = "+0%"
    motion_mode: Literal[
        "auto",
        "zoom_in",
        "zoom_out",
        "pan_left_right",
        "pan_right_left",
        "pan_up_down",
        "static",
    ] = "auto"
    burn_subtitles: bool = True
    subtitle_style: SubtitleStyle = "documentary_box"
    fade_transitions: bool = True


class RenderJobStatus(BaseModel):
    job_id: str
    project_id: str
    status: Literal["queued", "running", "completed", "failed"] = "queued"
    progress: int = 0
    message: str = ""
    video_url: str | None = None
    srt_url: str | None = None
    duration_sec: float = 0.0
    scenes: list[dict] = Field(default_factory=list)
    error: str | None = None


class OpenRouterSettings(BaseModel):
    api_key: str = ""
    model: str = "openrouter/free"
    low_credit_threshold_usd: float = 1.0
    low_rate_limit_threshold: int = 5


class FacebookSettings(BaseModel):
    app_id: str = ""
    app_secret: str = ""
    page_id: str = ""
    page_access_token: str = ""
    default_privacy: str = "EVERYONE"


class YouTubeSettings(BaseModel):
    client_id: str = ""
    client_secret: str = ""
    refresh_token: str = ""
    default_privacy: Literal["public", "unlisted", "private"] = "public"
    category_id: str = "27"


class ImageGenerationSettings(BaseModel):
    account_id: str = Field(default="", pattern=r"^(?:[0-9a-fA-F]{32})?$")
    api_token: str = ""
    model: Literal[
        "@cf/black-forest-labs/flux-2-klein-9b",
        "@cf/black-forest-labs/flux-2-klein-4b",
    ] = "@cf/black-forest-labs/flux-2-klein-9b"


class AppSettings(BaseModel):
    openrouter: OpenRouterSettings = Field(default_factory=OpenRouterSettings)
    facebook: FacebookSettings = Field(default_factory=FacebookSettings)
    youtube: YouTubeSettings = Field(default_factory=YouTubeSettings)
    image_generation: ImageGenerationSettings = Field(default_factory=ImageGenerationSettings)


class AlertItem(BaseModel):
    id: str
    provider: Literal["openrouter", "facebook", "youtube", "system"]
    severity: Literal["warning", "critical", "info"] = "warning"
    title: str
    message: str
    created_at: str = ""
    acknowledged: bool = False


class ScriptGenerateRequest(BaseModel):
    topic: str = Field(..., min_length=1)
    scene_count: int | None = Field(default=None, ge=1)
    tone: str = "cinematic suspense drama"
    language: str = "English"
    model: str | None = None
    episode_number: int | None = Field(default=None, ge=1)


class ScheduleRule(BaseModel):
    id: str
    series_topic: str = "Secret Billionaire"
    episode_number: int = Field(default=1, ge=1)
    environment: str = Field(default=DEFAULT_SERIES_ENVIRONMENT, min_length=1, max_length=1200)
    characters: list[SeriesCharacter] = Field(
        default_factory=default_secret_billionaire_characters,
        min_length=2,
        max_length=6,
    )
    continuity_summary: str = Field(default="", max_length=2000)
    reference_fingerprint: str = ""
    reference_image_filename: str = ""
    tone: str = "cinematic suspense drama"
    aspect_ratio: AspectRatio = "9:16"
    voice: str = "en-AU-WilliamMultilingualNeural"
    motion_mode: Literal[
        "auto",
        "zoom_in",
        "zoom_out",
        "pan_left_right",
        "pan_right_left",
        "pan_up_down",
        "static",
    ] = "auto"
    burn_subtitles: bool = True
    post_to_facebook: bool = True
    post_to_youtube: bool = True
    youtube_privacy: Literal["public", "unlisted", "private"] = "public"
    schedule_type: Literal["once", "interval"] = "interval"
    interval_hours: int = 24
    next_run_at: str = ""
    enabled: bool = True
    last_run_at: str | None = None
    last_status: str | None = None
    last_progress: str | None = None
    last_error: str | None = None
    last_video_url: str | None = None
    last_facebook_id: str | None = None
    last_youtube_id: str | None = None


class ScheduleCreateRequest(BaseModel):
    aspect_ratio: AspectRatio = "9:16"
    voice: str = "en-AU-WilliamMultilingualNeural"
    environment: str = Field(default=DEFAULT_SERIES_ENVIRONMENT, min_length=1, max_length=1200)
    characters: list[SeriesCharacter] = Field(
        default_factory=default_secret_billionaire_characters,
        min_length=2,
        max_length=6,
    )
    motion_mode: Literal[
        "auto",
        "zoom_in",
        "zoom_out",
        "pan_left_right",
        "pan_right_left",
        "pan_up_down",
        "static",
    ] = "auto"
    burn_subtitles: bool = True
    post_to_facebook: bool = True
    post_to_youtube: bool = True
    youtube_privacy: Literal["public", "unlisted", "private"] = "public"
    schedule_type: Literal["once", "interval"] = "interval"
    interval_hours: int = Field(default=24, ge=1, le=720)
    run_at_iso: str = ""
    enabled: bool = True


class PublishVideoRequest(BaseModel):
    project_id: str
    title: str
    description: str = ""
    tags: list[str] = Field(default_factory=list)
    post_to_facebook: bool = False
    post_to_youtube: bool = False
    youtube_privacy: Literal["public", "unlisted", "private"] = "public"
