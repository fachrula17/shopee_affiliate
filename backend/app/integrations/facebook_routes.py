import os
from typing import Optional
from urllib.parse import urlencode

from fastapi import APIRouter, Body, HTTPException
from fastapi.responses import RedirectResponse
from pydantic import BaseModel

from app.integrations.facebook_oauth import (
    build_facebook_authorization_url,
    exchange_facebook_code,
    refresh_facebook_account_token,
    verify_facebook_oauth_state,
)
from app.integrations.facebook_publisher import (
    publish_approved_facebook_jobs,
    publish_facebook_job,
)

router = APIRouter()


class FacebookPublishJobIn(BaseModel):
    account_id: Optional[str] = None
    allow_retry: bool = False


class ProcessFacebookApprovedIn(BaseModel):
    limit: int = 10
    account_id: Optional[str] = None


@router.get("/oauth/facebook/start")
def facebook_oauth_start():
    try:
        result = build_facebook_authorization_url()
        return {
            "success": True,
            "authorization_url": result["authorization_url"],
        }
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail=f"Gagal membuat URL otorisasi Facebook: {str(exc)}",
        )


@router.get("/oauth/facebook/callback")
def facebook_oauth_callback(
    code: Optional[str] = None,
    state: Optional[str] = None,
    error: Optional[str] = None,
    error_description: Optional[str] = None,
    response_mode: Optional[str] = None,
):
    frontend_url = os.getenv("FRONTEND_URL", "http://localhost:5173").rstrip("/")
    redirect_base = f"{frontend_url}/social-accounts"

    def error_response(status_code: int, message: str):
        if response_mode == "json":
            raise HTTPException(status_code=status_code, detail=message)
        query = urlencode({
            "facebook_oauth": "error",
            "message": message,
        })
        return RedirectResponse(url=f"{redirect_base}?{query}", status_code=302)

    if error:
        return error_response(
            400,
            error_description or "Otorisasi Facebook dibatalkan atau ditolak.",
        )

    try:
        verify_facebook_oauth_state(state)
    except HTTPException as exc:
        return error_response(exc.status_code, str(exc.detail))

    if not code:
        return error_response(400, "Authorization code Facebook tidak tersedia.")

    try:
        result = exchange_facebook_code(code)
    except HTTPException as exc:
        return error_response(exc.status_code, str(exc.detail))
    except Exception as exc:
        return error_response(500, f"Gagal menyelesaikan otorisasi Facebook: {str(exc)}")

    if response_mode == "json":
        return result

    account_label = (result.get("account") or {}).get("account_label") or "Facebook"
    query = urlencode({
        "facebook_oauth": "success",
        "account": account_label,
    })
    return RedirectResponse(url=f"{redirect_base}?{query}", status_code=302)


@router.post("/publishing/facebook/jobs/{job_id}/publish")
def publish_single_facebook_job(
    job_id: str,
    payload: Optional[FacebookPublishJobIn] = Body(default=None),
):
    account_id = payload.account_id if payload else None
    allow_retry = payload.allow_retry if payload else False

    return publish_facebook_job(
        job_id=job_id,
        account_id=account_id,
        allow_retry=allow_retry,
    )


@router.post("/publishing/facebook/process-approved")
def process_approved_facebook(
    payload: Optional[ProcessFacebookApprovedIn] = Body(default=None),
):
    limit = payload.limit if payload else 10
    account_id = payload.account_id if payload else None

    return publish_approved_facebook_jobs(
        limit=max(1, min(limit, 50)),
        account_id=account_id,
    )


@router.post("/facebook-accounts/{account_id}/refresh")
def refresh_facebook_account(account_id: str):
    return refresh_facebook_account_token(account_id)
