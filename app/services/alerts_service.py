from __future__ import annotations

import hashlib
import hmac
import uuid
from datetime import datetime, timezone
import httpx

from app.models import AlertItem
from app.settings_store import load_alerts, load_settings, save_alerts


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def list_alerts(include_acknowledged: bool = False) -> list[AlertItem]:
    items = load_alerts()
    if include_acknowledged:
        return items
    return [a for a in items if not a.acknowledged]


def raise_alert(
    provider: str,
    title: str,
    message: str,
    severity: str = "warning",
) -> AlertItem:
    items = load_alerts()
    # Deduplicate active alerts with same provider + title
    for existing in items:
        if not existing.acknowledged and existing.provider == provider and existing.title == title:
            existing.message = message
            existing.severity = severity  # type: ignore[assignment]
            existing.created_at = _now_iso()
            save_alerts(items)
            return existing

    alert = AlertItem(
        id=f"al-{uuid.uuid4().hex[:8]}",
        provider=provider,  # type: ignore[arg-type]
        severity=severity,  # type: ignore[arg-type]
        title=title,
        message=message,
        created_at=_now_iso(),
        acknowledged=False,
    )
    items.insert(0, alert)
    save_alerts(items[:50])
    return alert


def clear_provider_alerts(provider: str) -> None:
    items = [a for a in load_alerts() if a.provider != provider or a.acknowledged]
    save_alerts(items)


def acknowledge_alert(alert_id: str) -> bool:
    items = load_alerts()
    changed = False
    for a in items:
        if a.id == alert_id:
            a.acknowledged = True
            changed = True
    if changed:
        save_alerts(items)
    return changed


async def check_openrouter_status(api_key: str | None = None) -> dict:
    settings = load_settings()
    key = (api_key if api_key is not None else settings.openrouter.api_key).strip()
    if not key:
        return {"configured": False, "status": "missing", "message": "OpenRouter API key not set"}

    headers = {"Authorization": f"Bearer {key}"}
    info: dict = {"configured": True, "status": "ok"}

    async with httpx.AsyncClient(timeout=15.0) as client:
        key_resp = await client.get("https://openrouter.ai/api/v1/key", headers=headers)
        if key_resp.status_code == 401:
            raise_alert(
                "openrouter",
                "OpenRouter API Key Invalid",
                "OpenRouter rejected your API key (HTTP 401). Update it in Settings.",
                severity="critical",
            )
            return {"configured": True, "status": "invalid", "message": "Invalid OpenRouter API key (401)"}

        if key_resp.status_code == 200:
            data = key_resp.json().get("data", {})
            info["label"] = data.get("label")
            info["is_free_tier"] = data.get("is_free_tier")
            info["usage"] = data.get("usage")
            info["limit"] = data.get("limit")
            info["limit_remaining"] = data.get("limit_remaining")

        cred_resp = await client.get("https://openrouter.ai/api/v1/credits", headers=headers)
        if cred_resp.status_code == 200:
            cdata = cred_resp.json().get("data", {})
            total_credits = float(cdata.get("total_credits") or 0.0)
            total_usage = float(cdata.get("total_usage") or 0.0)
            remaining_usd = round(max(0.0, total_credits - total_usage), 4)
            info["total_credits"] = total_credits
            info["total_usage"] = total_usage
            info["remaining_credits_usd"] = remaining_usd

            threshold = settings.openrouter.low_credit_threshold_usd
            limit_rem = info.get("limit_remaining")
            effective_rem = float(limit_rem) if limit_rem is not None else remaining_usd

            if total_credits > 0 and effective_rem <= threshold:
                raise_alert(
                    "openrouter",
                    "OpenRouter Low Credit Balance",
                    f"Only ${effective_rem:.2f} remaining on OpenRouter (threshold: ${threshold:.2f}).",
                    severity="warning" if effective_rem > 0 else "critical",
                )
                info["low_balance"] = True
            elif limit_rem is not None and float(limit_rem) <= threshold:
                raise_alert(
                    "openrouter",
                    "OpenRouter Key Limit Almost Reached",
                    f"Only ${float(limit_rem):.2f} remaining on this OpenRouter key limit.",
                    severity="warning" if float(limit_rem) > 0 else "critical",
                )
                info["low_balance"] = True
            else:
                clear_provider_alerts("openrouter")
                info["low_balance"] = False

    return info


async def check_facebook_status(page_id: str | None = None, token: str | None = None) -> dict:
    settings = load_settings()
    pid = (page_id if page_id is not None else settings.facebook.page_id).strip()
    tok = (token if token is not None else settings.facebook.page_access_token).strip()
    app_id = settings.facebook.app_id.strip()
    app_secret = settings.facebook.app_secret.strip()
    if not pid or not tok:
        return {"configured": False, "status": "missing", "message": "Facebook Page ID or Access Token not set"}

    params: dict[str, str] = {"fields": "id,name", "access_token": tok}
    if app_secret:
        params["appsecret_proof"] = hmac.new(
            app_secret.encode("utf-8"), tok.encode("utf-8"), hashlib.sha256
        ).hexdigest()

    async with httpx.AsyncClient(timeout=15.0) as client:
        resp = await client.get(
            f"https://graph.facebook.com/v21.0/{pid}",
            params=params,
        )
        if resp.status_code != 200:
            err_msg = resp.text[:300]
            raise_alert(
                "facebook",
                "Facebook Token Invalid or Expired",
                f"Facebook Graph API returned {resp.status_code}: {err_msg}",
                severity="critical",
            )
            return {"configured": True, "status": "error", "message": err_msg}

        page_data = resp.json()
        result = {"configured": True, "status": "ok", "page_name": page_data.get("name"), "page_id": page_data.get("id")}

        debug_access_token = f"{app_id}|{app_secret}" if (app_id and app_secret) else tok
        dbg = await client.get(
            "https://graph.facebook.com/v21.0/debug_token",
            params={"input_token": tok, "access_token": debug_access_token},
        )
        if dbg.status_code == 200:
            ddata = dbg.json().get("data", {})
            exp = int(ddata.get("expires_at") or 0)
            if exp > 0:
                days_left = (exp - datetime.now(timezone.utc).timestamp()) / 86400.0
                result["expires_in_days"] = round(days_left, 1)
                if days_left <= 7:
                    raise_alert(
                        "facebook",
                        "Facebook Token Expiring Soon",
                        f"Your Facebook Page token expires in {days_left:.1f} days. Refresh it in Settings.",
                        severity="warning",
                    )
                    return result

        clear_provider_alerts("facebook")
        return result


async def check_youtube_status(
    client_id: str | None = None,
    client_secret: str | None = None,
    refresh_token: str | None = None,
) -> dict:
    settings = load_settings()
    cid = (client_id if client_id is not None else settings.youtube.client_id).strip()
    csec = (client_secret if client_secret is not None else settings.youtube.client_secret).strip()
    rtok = (refresh_token if refresh_token is not None else settings.youtube.refresh_token).strip()
    if not cid or not csec or not rtok:
        return {"configured": False, "status": "missing", "message": "YouTube OAuth credentials not set"}

    async with httpx.AsyncClient(timeout=15.0) as client:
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
            err_msg = resp.text[:300]
            raise_alert(
                "youtube",
                "YouTube OAuth Refresh Failed",
                f"Google OAuth returned {resp.status_code}: {err_msg}. Reconnect your refresh token.",
                severity="critical",
            )
            return {"configured": True, "status": "error", "message": err_msg}

        clear_provider_alerts("youtube")
        return {"configured": True, "status": "ok", "message": "YouTube OAuth refresh token is valid"}


async def check_all_tokens() -> dict:
    or_res = await check_openrouter_status()
    fb_res = await check_facebook_status()
    yt_res = await check_youtube_status()
    return {
        "openrouter": or_res,
        "facebook": fb_res,
        "youtube": yt_res,
        "alerts": [a.model_dump() for a in list_alerts()],
    }
