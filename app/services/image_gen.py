from __future__ import annotations

import asyncio
import base64
import binascii
import subprocess
import tempfile
import uuid
from pathlib import Path

import httpx

from app.config import ASPECT_PRESETS, resolve_binary
from app.settings_store import load_settings
from app.storage import project_dir

_CLOUDFLARE_API_URL = "https://api.cloudflare.com/client/v4"
_GENERATION_TIMEOUT_SECONDS = 300
_ASPECT_PROMPT_HINTS = {
    "16:9": "widescreen 16:9 cinematic composition",
    "9:16": "vertical 9:16 portrait framing",
    "1:1": "square 1:1 balanced framing",
}
_GENERATION_SIZES = {
    "16:9": (1536, 864),
    "9:16": (864, 1536),
    "1:1": (1024, 1024),
}


def _cloudflare_error(response: httpx.Response) -> str:
    try:
        payload = response.json()
    except ValueError:
        return response.text.strip()[:500] or "No error details returned."

    if not isinstance(payload, dict):
        return response.text.strip()[:500] or "No error details returned."
    errors = payload.get("errors", [])
    messages = [
        str(item.get("message") or "").strip()
        for item in errors
        if isinstance(item, dict) and item.get("message")
    ]
    return "; ".join(messages)[:500] or response.text.strip()[:500] or "No error details returned."


async def cloudflare_image_status() -> dict:
    image_settings = load_settings().image_generation
    account_id = image_settings.account_id.strip()
    api_token = image_settings.api_token.strip()
    if not account_id or not api_token:
        return {
            "configured": False,
            "token_valid": False,
            "model": image_settings.model,
            "message": "Add your Cloudflare Account ID and API token to enable image generation.",
        }

    try:
        async with httpx.AsyncClient(timeout=12.0) as client:
            response = await client.get(
                f"{_CLOUDFLARE_API_URL}/user/tokens/verify",
                headers={"Authorization": f"Bearer {api_token}"},
            )
            response.raise_for_status()
            payload = response.json()
    except httpx.HTTPStatusError as exc:
        return {
            "configured": True,
            "token_valid": False,
            "model": image_settings.model,
            "message": (
                f"Cloudflare token check failed (HTTP {exc.response.status_code}): "
                f"{_cloudflare_error(exc.response)}"
            ),
        }
    except (httpx.HTTPError, ValueError) as exc:
        return {
            "configured": True,
            "token_valid": False,
            "model": image_settings.model,
            "message": f"Could not verify the Cloudflare API token: {exc}",
        }

    if not isinstance(payload, dict):
        return {
            "configured": True,
            "token_valid": False,
            "model": image_settings.model,
            "message": "Cloudflare returned an invalid token-verification response.",
        }
    result = payload.get("result")
    token_valid = (
        payload.get("success") is True
        and isinstance(result, dict)
        and result.get("status") == "active"
    )
    return {
        "configured": True,
        "token_valid": token_valid,
        "model": image_settings.model,
        "message": (
            "Cloudflare token is active. Workers AI account permissions are checked when generating."
            if token_valid
            else "Cloudflare did not report an active API token."
        ),
    }


def _image_suffix(image_data: bytes) -> str:
    if image_data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if image_data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if image_data.startswith(b"RIFF") and image_data[8:12] == b"WEBP":
        return ".webp"
    raise RuntimeError("Cloudflare Workers AI returned an unsupported image format.")


def _normalize_image_aspect_sync(image_path: Path, aspect_ratio: str) -> Path:
    preset = ASPECT_PRESETS.get(aspect_ratio, ASPECT_PRESETS["16:9"])
    width = preset["width"]
    height = preset["height"]
    ffmpeg = resolve_binary("ffmpeg")
    tmp_path = image_path.with_name(f"{image_path.stem}.normalized.png")
    vf = (
        f"scale={width}:{height}:force_original_aspect_ratio=increase,"
        f"crop={width}:{height}"
    )
    proc = subprocess.run(
        [
            ffmpeg,
            "-y",
            "-i",
            str(image_path),
            "-vf",
            vf,
            "-frames:v",
            "1",
            str(tmp_path),
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    if proc.returncode == 0 and tmp_path.is_file() and tmp_path.stat().st_size > 0:
        normalized_path = image_path.with_suffix(".png")
        tmp_path.replace(normalized_path)
        if normalized_path != image_path:
            image_path.unlink(missing_ok=True)
        return normalized_path
    if tmp_path.exists():
        tmp_path.unlink(missing_ok=True)
    return image_path


def _prepare_reference_image_sync(image_path: Path) -> Path:
    if not image_path.is_file():
        raise ValueError(f"Reference image does not exist: {image_path}")

    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as temp_file:
        resized_path = Path(temp_file.name)
    proc = subprocess.run(
        [
            resolve_binary("ffmpeg"),
            "-y",
            "-i",
            str(image_path),
            "-vf",
            "scale=511:511:force_original_aspect_ratio=decrease",
            "-frames:v",
            "1",
            str(resized_path),
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    if proc.returncode != 0 or not resized_path.is_file() or resized_path.stat().st_size == 0:
        resized_path.unlink(missing_ok=True)
        raise RuntimeError(
            f"Could not prepare Cloudflare reference image: {proc.stderr.strip()[:300]}"
        )
    return resized_path


async def generate_cloudflare_image(
    prompt: str,
    project_id: str | None = None,
    scene_id: str | None = None,
    aspect_ratio: str = "9:16",
    reference_images: list[str | Path] | None = None,
) -> dict:
    image_settings = load_settings().image_generation
    account_id = image_settings.account_id.strip()
    api_token = image_settings.api_token.strip()
    if not account_id or not api_token:
        raise ValueError(
            "Configure your Cloudflare Account ID and API token in API & Alerts."
        )

    model = image_settings.model
    width, height = _GENERATION_SIZES.get(aspect_ratio, _GENERATION_SIZES["16:9"])
    aspect_hint = _ASPECT_PROMPT_HINTS.get(aspect_ratio, "")
    image_prompt = (
        "Photorealistic professional documentary photograph, crisp realistic detail, "
        "natural cinematic lighting, atmospheric depth, coherent composition, "
        f"subject clearly in focus; {prompt.strip()}"
    )
    if aspect_hint:
        image_prompt = f"{image_prompt}; {aspect_hint}"

    endpoint = (
        f"{_CLOUDFLARE_API_URL}/accounts/{account_id}/ai/run/{model}"
    )
    headers = {"Authorization": f"Bearer {api_token}"}
    form_fields = {"prompt": image_prompt, "width": str(width), "height": str(height)}
    files = {name: (None, value) for name, value in form_fields.items()}
    prepared_references: list[Path] = []
    if len(reference_images or []) > 4:
        raise ValueError("Cloudflare FLUX.2 accepts at most four reference images.")
    try:
        for index, reference_image in enumerate(reference_images or []):
            prepared_path = await asyncio.to_thread(
                _prepare_reference_image_sync,
                Path(reference_image),
            )
            prepared_references.append(prepared_path)
            files[f"input_image_{index}"] = (
                prepared_path.name,
                prepared_path.read_bytes(),
                "image/png",
            )

        async with httpx.AsyncClient(
            timeout=httpx.Timeout(_GENERATION_TIMEOUT_SECONDS, connect=15.0)
        ) as client:
            response = await client.post(
                endpoint,
                headers=headers,
                files=files,
            )
            response.raise_for_status()
            try:
                payload = response.json()
            except ValueError as exc:
                raise RuntimeError(
                    "Cloudflare Workers AI returned an invalid JSON response."
                ) from exc
    except httpx.HTTPStatusError as exc:
        raise RuntimeError(
            f"Cloudflare Workers AI image generation failed "
            f"(HTTP {exc.response.status_code}): {_cloudflare_error(exc.response)}"
        ) from exc
    except httpx.HTTPError as exc:
        raise RuntimeError(f"Could not reach Cloudflare Workers AI: {exc}") from exc
    finally:
        for prepared_path in prepared_references:
            prepared_path.unlink(missing_ok=True)

    if not isinstance(payload, dict):
        raise RuntimeError("Cloudflare Workers AI returned an invalid JSON response.")
    cloudflare_result = payload.get("result")
    encoded_image = (
        cloudflare_result.get("image")
        if isinstance(cloudflare_result, dict)
        else None
    )
    if payload.get("success") is False:
        encoded_image = None
    if not isinstance(encoded_image, str) or not encoded_image:
        errors = payload.get("errors", [])
        messages = [
            str(item.get("message") or "").strip()
            for item in errors
            if isinstance(item, dict) and item.get("message")
        ]
        detail = "; ".join(messages) or "No image was included in the response."
        raise RuntimeError(f"Cloudflare Workers AI image generation failed: {detail}")
    if encoded_image.startswith("data:") and "," in encoded_image:
        encoded_image = encoded_image.split(",", 1)[1]
    try:
        image_data = base64.b64decode(encoded_image, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise RuntimeError(
            "Cloudflare Workers AI returned invalid base64 image data."
        ) from exc

    suffix = _image_suffix(image_data)
    project_key = project_id or "standalone"
    assets_dir = project_dir(project_key) / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)
    filename = f"{scene_id or 'img'}_{uuid.uuid4().hex[:8]}{suffix}"
    out_path = assets_dir / filename
    out_path.write_bytes(image_data)
    out_path = await asyncio.to_thread(
        _normalize_image_aspect_sync,
        out_path,
        aspect_ratio,
    )

    preset = ASPECT_PRESETS.get(aspect_ratio, ASPECT_PRESETS["16:9"])
    return {
        "image_path": str(out_path),
        "image_url": f"/projects/{project_key}/assets/{out_path.name}",
        "model": model,
        "aspect_ratio": aspect_ratio,
        "width": preset["width"],
        "height": preset["height"],
        "bytes": out_path.stat().st_size,
    }


def save_uploaded_image(
    data: bytes,
    original_filename: str,
    project_id: str | None = None,
    scene_id: str | None = None,
    aspect_ratio: str | None = None,
) -> dict:
    project_key = project_id or "standalone"
    assets_dir = project_dir(project_key) / "assets"
    suffix = Path(original_filename).suffix.lower()
    if suffix not in {".png", ".jpg", ".jpeg", ".webp"}:
        suffix = ".png"
    filename = f"{scene_id or 'upload'}_{uuid.uuid4().hex[:8]}{suffix}"
    out_path = assets_dir / filename
    out_path.write_bytes(data)
    if aspect_ratio:
        out_path = _normalize_image_aspect_sync(out_path, aspect_ratio)
    return {
        "image_path": str(out_path),
        "image_url": f"/projects/{project_key}/assets/{out_path.name}",
        "bytes": out_path.stat().st_size,
    }
