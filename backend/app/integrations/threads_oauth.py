
import os
import hashlib
import secrets
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode
import httpx

from app.services.social_account_service import (
    get_social_access_token,
    get_social_account_by_id,
    save_social_account,
    update_social_account_token,
)

from fastapi import HTTPException

from app.services.database import db


THREADS_AUTHORIZE_URL = "https://threads.net/oauth/authorize"
THREADS_GRAPH_BASE = "https://graph.threads.net/v1.0"
THREADS_SCOPES = [
    "threads_basic",
    "threads_content_publish",
    "threads_manage_replies",
    "threads_read_replies",
    "threads_keyword_search",
]


def fetch_threads_profile(access_token: str) -> dict:
    with httpx.Client(timeout=20.0) as client:
        response = client.get(
            f"{THREADS_GRAPH_BASE}/me",
            params={
                "fields": "id,username,name",
                "access_token": access_token,
            },
        )
        response.raise_for_status()
        data = response.json()

    if not data.get("id"):
        raise ValueError("Profil Threads tidak mengembalikan user ID.")

    return data


def create_oauth_state():
    state = secrets.token_urlsafe(32)
    state_hash = hashlib.sha256(state.encode()).hexdigest()

    expires_at = (
        datetime.now(timezone.utc) + timedelta(minutes=10)
    ).isoformat()

    client = db()
    client.table("threads_oauth_states").insert({
        "state_hash": state_hash,
        "expires_at": expires_at,
    }).execute()

    return state


def verify_oauth_state(state: str):
    if not state:
        raise HTTPException(
            status_code=400,
            detail="OAuth state wajib diisi."
        )

    state_hash = hashlib.sha256(state.encode()).hexdigest()
    client = db()

    response = (
        client.table("threads_oauth_states")
        .select("state_hash, expires_at")
        .eq("state_hash", state_hash)
        .limit(1)
        .execute()
    )

    if not response.data:
        raise HTTPException(
            status_code=400,
            detail="OAuth state tidak valid atau sudah digunakan."
        )

    record = response.data[0]
    expires_at = datetime.fromisoformat(
        record["expires_at"].replace("Z", "+00:00")
    )

    # Hapus state sebelum melanjutkan agar tidak dapat digunakan ulang.
    client.table("threads_oauth_states").delete().eq(
        "state_hash", state_hash
    ).execute()

    if expires_at <= datetime.now(timezone.utc):
        raise HTTPException(
            status_code=400,
            detail="OAuth state sudah kedaluwarsa."
        )

    return True


def build_threads_authorization_url():
    app_id = os.getenv("THREADS_APP_ID")
    redirect_uri = os.getenv("THREADS_REDIRECT_URI")

    if not app_id or not redirect_uri:
        raise HTTPException(
            status_code=503,
            detail="Konfigurasi OAuth Threads belum lengkap."
        )

    state = create_oauth_state()

    params = {
        "client_id": app_id,
        "redirect_uri": redirect_uri,
        "scope": ",".join(THREADS_SCOPES),
        "response_type": "code",
        "state": state,
    }

    return {
        "authorization_url": (
            f"{THREADS_AUTHORIZE_URL}?{urlencode(params)}"
        ),
        "state": state,
    }


def exchange_threads_code(code: str):
    app_id = os.getenv("THREADS_APP_ID")
    app_secret = os.getenv("THREADS_APP_SECRET")
    redirect_uri = os.getenv("THREADS_REDIRECT_URI")

    if not app_id or not app_secret or not redirect_uri:
        raise HTTPException(
            status_code=503,
            detail="Konfigurasi OAuth Threads belum lengkap."
        )

    try:
        with httpx.Client(timeout=20.0) as client:
            token_response = client.post(
                "https://graph.threads.net/oauth/access_token",
                params={
                    "client_id": app_id,
                    "client_secret": app_secret,
                    "code": code,
                    "grant_type": "authorization_code",
                    "redirect_uri": redirect_uri,
                },
            )
            token_response.raise_for_status()
            token_data = token_response.json()

            short_token = token_data.get("access_token")
            user_id = token_data.get("user_id")

            if not short_token or not user_id:
                raise ValueError("Respons token Threads tidak lengkap.")

            long_response = client.get(
                "https://graph.threads.net/access_token",
                params={
                    "grant_type": "th_exchange_token",
                    "client_secret": app_secret,
                    "access_token": short_token,
                },
            )
            long_response.raise_for_status()
            long_data = long_response.json()

            access_token = long_data.get("access_token")
            expires_in = long_data.get("expires_in")

            if not access_token or not expires_in:
                raise ValueError("Respons token jangka panjang tidak lengkap.")

            expires_at = (
                datetime.now(timezone.utc)
                + timedelta(seconds=int(expires_in))
            )

            profile_id = str(user_id)
            account_label = f"Threads account {profile_id}"

            try:
                profile = fetch_threads_profile(access_token)
                profile_id = str(profile.get("id") or profile_id)
                username = profile.get("username")
                if username:
                    account_label = f"@{username} ({profile_id})"
            except Exception:
                pass

            account = save_social_account(
                platform="threads",
                access_token=access_token,
                account_label=account_label,
                expires_at=expires_at,
                external_user_id=profile_id,
            )

            return {
                "success": True,
                "account": account,
            }

    except httpx.HTTPError:
        raise HTTPException(
            status_code=502,
            detail="Komunikasi dengan Threads API gagal."
        )
    except (ValueError, TypeError):
        raise HTTPException(
            status_code=502,
            detail="Respons autentikasi Threads tidak valid."
        )


def refresh_threads_long_lived_token(account_id: str) -> dict:
    account = get_social_account_by_id(account_id)
    if account["platform"] != "threads":
        raise HTTPException(
            status_code=400,
            detail="Refresh token saat ini hanya mendukung platform Threads."
        )

    current_token = get_social_access_token(account_id)

    try:
        with httpx.Client(timeout=20.0) as client:
            response = client.get(
                "https://graph.threads.net/refresh_access_token",
                params={
                    "grant_type": "th_refresh_token",
                    "access_token": current_token,
                },
            )
            response.raise_for_status()
            data = response.json()

        new_token = data.get("access_token")
        expires_in = data.get("expires_in")

        if not new_token or not expires_in:
            raise ValueError("Respons refresh token Threads tidak lengkap.")

        expires_at = datetime.now(timezone.utc) + timedelta(seconds=int(expires_in))

        updated_account = update_social_account_token(
            account_id=account_id,
            access_token=new_token,
            expires_at=expires_at,
        )

        return {
            "success": True,
            "account": updated_account,
        }

    except httpx.HTTPError as e:
        raise HTTPException(
            status_code=502,
            detail=f"Gagal me-refresh token Threads: {str(e)}"
        )
    except (ValueError, TypeError) as e:
        raise HTTPException(
            status_code=502,
            detail=f"Respons refresh token Threads tidak valid: {str(e)}"
        )
