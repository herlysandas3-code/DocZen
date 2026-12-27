from __future__ import annotations

import hashlib
import hmac
from pathlib import Path
import httpx

from app.services.alerts_service import raise_alert
from app.settings_store import load_settings


async def upload_to_facebook(
    video_path: Path,
    title: str,
    description: str = "",
) -> dict:
    settings = load_settings()
    page_id = settings.facebook.page_id.strip()
    token = settings.facebook.page_access_token.strip()
    app_secret = settings.facebook.app_secret.strip()
    if not page_id or not token:
        raise ValueError("Facebook Page ID and Page Access Token must be configured in Settings.")
    if not video_path.is_file():
        raise FileNotFoundError(f"Video file not found: {video_path}")

    url = f"https://graph-video.facebook.com/v21.0/{page_id}/videos"
    video_bytes = video_path.read_bytes()
    form_data = {
        "title": title[:255],
        "description": description[:5000],
        "access_token": token,
    }
    if app_secret:
        form_data["appsecret_proof"] = hmac.new(
            app_secret.encode("utf-8"), token.encode("utf-8"), hashlib.sha256
        ).hexdigest()

    async with httpx.AsyncClient(timeout=900.0) as client:
        resp = await client.post(
            url,
            data=form_data,
            files={"source": (video_path.name, video_bytes, "video/mp4")},
        )

    if resp.status_code != 200:
        err_text = resp.text[:400]
        if resp.status_code in (400, 401, 403) and ("190" in err_text or "token" in err_text.lower()):
            raise_alert(
                "facebook",
                "Facebook Token Rejected During Upload",
                f"Facebook upload failed ({resp.status_code}): {err_text}",
                severity="critical",
            )
        raise RuntimeError(f"Facebook upload failed (HTTP {resp.status_code}): {err_text}")

    data = resp.json()
    return {
        "platform": "facebook",
        "video_id": data.get("id"),
        "post_url": f"https://www.facebook.com/{page_id}/videos/{data.get('id')}" if data.get("id") else None,
    }


async def _refresh_youtube_access_token() -> str:
    settings = load_settings()
    cid = settings.youtube.client_id.strip()
    csec = settings.youtube.client_secret.strip()
    rtok = settings.youtube.refresh_token.strip()
    if not cid or not csec or not rtok:
        raise ValueError("YouTube Client ID, Client Secret, and Refresh Token must be configured in Settings.")

    async with httpx.AsyncClient(timeout=30.0) as client:
        resp = await client.post(
            "https://oauth2.googleapis.com/token",
            data={
                "client_id": cid,
                "client_secret": csec,
                "refresh_token": rtok,
                "grant_type": "refresh_token",
            },
        )
    if resp.status_code != 200:
        err = resp.text[:350]
        raise_alert(
            "youtube",
            "YouTube Token Refresh Failed",
            f"Google OAuth returned {resp.status_code}: {err}",
            severity="critical",
        )
        raise RuntimeError(f"YouTube OAuth failed (HTTP {resp.status_code}): {err}")

    token = resp.json().get("access_token")
    if not token:
        raise RuntimeError("Google OAuth did not return an access_token")
    return token


async def upload_to_youtube(
    video_path: Path,
    title: str,
    description: str = "",
    tags: list[str] | None = None,
    privacy_status: str | None = None,
) -> dict:
    if not video_path.is_file():
        raise FileNotFoundError(f"Video file not found: {video_path}")

    settings = load_settings()
    privacy = privacy_status or settings.youtube.default_privacy or "public"
    access_token = await _refresh_youtube_access_token()
    video_bytes = video_path.read_bytes()

    metadata = {
        "snippet": {
            "title": title[:100],
            "description": description[:5000],
            "tags": (tags or [])[:15],
            "categoryId": settings.youtube.category_id or "27",
        },
        "status": {
            "privacyStatus": privacy,
            "selfDeclaredMadeForKids": False,
        },
    }

    async with httpx.AsyncClient(timeout=900.0) as client:
        init_resp = await client.post(
            "https://www.googleapis.com/upload/youtube/v3/videos?uploadType=resumable&part=snippet,status",
            headers={
                "Authorization": f"Bearer {access_token}",
                "Content-Type": "application/json; charset=UTF-8",
                "X-Upload-Content-Length": str(len(video_bytes)),
                "X-Upload-Content-Type": "video/mp4",
            },
            json=metadata,
        )

        if init_resp.status_code not in (200, 201):
            err = init_resp.text[:400]
            if "quota" in err.lower():
                raise_alert(
                    "youtube",
                    "YouTube Daily Quota Exhausted",
                    f"YouTube upload quota exceeded: {err}",
                    severity="critical",
                )
            raise RuntimeError(f"YouTube upload init failed (HTTP {init_resp.status_code}): {err}")

        upload_url = init_resp.headers.get("Location")
        if not upload_url:
            raise RuntimeError("YouTube resumable upload did not return a Location header")

        put_resp = await client.put(
            upload_url,
            headers={
                "Content-Type": "video/mp4",
                "Content-Length": str(len(video_bytes)),
            },
            content=video_bytes,
        )

        if put_resp.status_code not in (200, 201):
            raise RuntimeError(f"YouTube video upload failed (HTTP {put_resp.status_code}): {put_resp.text[:400]}")

        yt_data = put_resp.json()
        vid_id = yt_data.get("id")
        return {
            "platform": "youtube",
            "video_id": vid_id,
            "watch_url": f"https://www.youtube.com/watch?v={vid_id}" if vid_id else None,
            "privacy": privacy,
        }
