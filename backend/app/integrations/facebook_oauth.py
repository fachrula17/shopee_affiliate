import hashlib
import os
import secrets
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

import httpx
from dotenv import load_dotenv
from fastapi import HTTPException

load_dotenv()

from app.services.database import db
from app.services.social_account_service import (
    get_social_access_token,
    get_social_account_by_id,
    save_social_account,
    update_social_account_token,
)

FACEBOOK_GRAPH_VERSION = (os.getenv("FACEBOOK_GRAPH_VERSION") or "v22.0").strip()
FACEBOOK_AUTHORIZE_URL = f"https://www.facebook.com/{FACEBOOK_GRAPH_VERSION}/dialog/oauth"
FACEBOOK_GRAPH_BASE = f"https://graph.facebook.com/{FACEBOOK_GRAPH_VERSION}"
FACEBOOK_SCOPES = [
    "pages_show_list",
    "pages_read_engagement",
    "pages_manage_posts",
]


def _get_facebook_app_credentials() -> tuple[str, str]:
    """
    Mengambil App ID dari FACEBOOK_APP_ID di .env dan App Secret dari
    FACEBOOK_APP_SECRET (atau fallback ke THREADS_APP_SECRET).
    """
    app_id = (os.getenv("FACEBOOK_APP_ID") or "").strip()
    app_secret = (os.getenv("FACEBOOK_APP_SECRET") or os.getenv("THREADS_APP_SECRET") or "").strip()
    return app_id, app_secret


def _get_facebook_redirect_uri() -> str:
    explicit = (os.getenv("FACEBOOK_REDIRECT_URI") or "").strip()
    if explicit:
        return explicit

    threads_redirect = (os.getenv("THREADS_REDIRECT_URI") or "").strip()
    if threads_redirect and "/oauth/threads/callback" in threads_redirect:
        return threads_redirect.replace("/oauth/threads/callback", "/oauth/facebook/callback")

    return "http://localhost:8000/oauth/facebook/callback"


def _hash_facebook_state(state: str) -> str:
    # Prefix khusus agar tidak bertabrakan dengan state OAuth Threads di tabel threads_oauth_states
    return hashlib.sha256(f"facebook:{state}".encode("utf-8")).hexdigest()


def create_facebook_oauth_state() -> str:
    state = secrets.token_urlsafe(32)
    state_hash = _hash_facebook_state(state)
    expires_at = (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat()

    client = db()
    client.table("threads_oauth_states").insert({
        "state_hash": state_hash,
        "expires_at": expires_at,
    }).execute()
    return state


def verify_facebook_oauth_state(state: str | None) -> bool:
    if not state:
        raise HTTPException(
            status_code=400,
            detail="OAuth state Facebook wajib diisi.",
        )

    state_hash = _hash_facebook_state(state)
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
            detail="OAuth state Facebook tidak valid atau sudah digunakan.",
        )

    record = response.data[0]
    expires_at = datetime.fromisoformat(
        record["expires_at"].replace("Z", "+00:00")
    )

    client.table("threads_oauth_states").delete().eq(
        "state_hash", state_hash
    ).execute()

    if expires_at <= datetime.now(timezone.utc):
        raise HTTPException(
            status_code=400,
            detail="OAuth state Facebook sudah kedaluwarsa.",
        )

    return True


def _extract_graph_error(response: httpx.Response) -> str:
    try:
        payload = response.json()
        err = payload.get("error")
        if isinstance(err, dict):
            msg = err.get("message") or "Unknown Facebook Graph API error"
            code = err.get("code")
            return f"{msg} (code={code})" if code is not None else msg
    except Exception:
        pass
    return f"HTTP {response.status_code}"


def fetch_managed_facebook_pages(user_access_token: str) -> list[dict]:
    """Mengambil daftar Facebook Page yang dikelola beserta Page Access Token."""
    with httpx.Client(timeout=20.0) as client:
        response = client.get(
            f"{FACEBOOK_GRAPH_BASE}/me/accounts",
            params={
                "fields": "id,name,access_token,tasks",
                "access_token": user_access_token,
            },
        )
        if response.is_error:
            raise ValueError(_extract_graph_error(response))
        data = response.json()

    pages = data.get("data")
    return pages if isinstance(pages, list) else []


def fetch_facebook_page_profile(page_id: str, page_access_token: str) -> dict:
    with httpx.Client(timeout=20.0) as client:
        response = client.get(
            f"{FACEBOOK_GRAPH_BASE}/{page_id}",
            params={
                "fields": "id,name",
                "access_token": page_access_token,
            },
        )
        if response.is_error:
            raise ValueError(_extract_graph_error(response))
        return response.json()


def _select_preferred_page(pages: list[dict]) -> dict | None:
    if not pages:
        return None
    for page in pages:
        tasks = [str(t).upper() for t in (page.get("tasks") or [])]
        if page.get("access_token") and (
            not tasks or "CREATE_CONTENT" in tasks or "MANAGE" in tasks
        ):
            return page
    for page in pages:
        if page.get("access_token") and page.get("id"):
            return page
    return pages[0]


def build_facebook_authorization_url() -> dict:
    app_id, _ = _get_facebook_app_credentials()
    redirect_uri = _get_facebook_redirect_uri()

    if not app_id or not redirect_uri:
        raise HTTPException(
            status_code=503,
            detail="Konfigurasi OAuth Facebook (FACEBOOK_APP_ID / redirect URI) belum lengkap.",
        )

    state = create_facebook_oauth_state()
    params = {
        "client_id": app_id,
        "redirect_uri": redirect_uri,
        "scope": ",".join(FACEBOOK_SCOPES),
        "response_type": "code",
        "state": state,
    }

    return {
        "authorization_url": f"{FACEBOOK_AUTHORIZE_URL}?{urlencode(params)}",
        "state": state,
    }


def exchange_facebook_code(code: str) -> dict:
    app_id, app_secret = _get_facebook_app_credentials()
    redirect_uri = _get_facebook_redirect_uri()

    if not app_id or not app_secret or not redirect_uri:
        raise HTTPException(
            status_code=503,
            detail="Konfigurasi OAuth Facebook belum lengkap.",
        )

    try:
        with httpx.Client(timeout=20.0) as client:
            short_resp = client.get(
                f"{FACEBOOK_GRAPH_BASE}/oauth/access_token",
                params={
                    "client_id": app_id,
                    "client_secret": app_secret,
                    "redirect_uri": redirect_uri,
                    "code": code,
                },
            )
            if short_resp.is_error:
                raise ValueError(_extract_graph_error(short_resp))
            short_data = short_resp.json()
            short_token = short_data.get("access_token")
            if not short_token:
                raise ValueError("Respons short-lived token Facebook tidak lengkap.")

            long_resp = client.get(
                f"{FACEBOOK_GRAPH_BASE}/oauth/access_token",
                params={
                    "grant_type": "fb_exchange_token",
                    "client_id": app_id,
                    "client_secret": app_secret,
                    "fb_exchange_token": short_token,
                },
            )
            if long_resp.is_error:
                raise ValueError(_extract_graph_error(long_resp))
            long_data = long_resp.json()
            long_user_token = long_data.get("access_token") or short_token
            expires_in = long_data.get("expires_in")

        pages = fetch_managed_facebook_pages(long_user_token)
        selected_page = _select_preferred_page(pages)

        if not selected_page or not selected_page.get("id") or not selected_page.get("access_token"):
            raise HTTPException(
                status_code=400,
                detail=(
                    "Akun Facebook berhasil masuk, tetapi belum ada Facebook Page yang terpilih/terkelola. "
                    "Pastikan Anda memiliki Facebook Page dan mencentang izin Page saat otorisasi."
                ),
            )

        page_id = str(selected_page["id"])
        page_name = str(selected_page.get("name") or f"Facebook Page {page_id}").strip()
        page_token = str(selected_page["access_token"])

        # Page Access Token yang diturunkan dari long-lived User Token bersifat permanen;
        # jika expires_in tidak relevan, simpan token Page agar tidak ditolak karena expiry pendek.
        expires_at = (
            datetime.now(timezone.utc) + timedelta(days=365)
            if expires_in
            else None
        )
        account_label = f"{page_name} ({page_id})"

        account = save_social_account(
            platform="facebook",
            access_token=page_token,
            account_label=account_label,
            expires_at=expires_at,
            external_user_id=page_id,
        )

        return {
            "success": True,
            "account": account,
            "page_id": page_id,
            "page_name": page_name,
            "total_pages_found": len(pages),
        }

    except HTTPException:
        raise
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Komunikasi dengan Facebook Graph API gagal: {str(exc)}",
        )
    except (ValueError, TypeError) as exc:
        msg = str(exc)
        if "client secret" in msg.lower():
            msg = (
                f"{msg} — Pastikan FACEBOOK_APP_SECRET di .env/Vercel diisi dengan "
                "App Secret dari Meta App Settings > Basic (bukan Threads App Secret)."
            )
        raise HTTPException(
            status_code=502,
            detail=f"Autentikasi Facebook tidak valid: {msg}",
        )


def refresh_facebook_account_token(account_id: str) -> dict:
    """
    Memverifikasi dan memperpanjang masa aktif status token Facebook Page yang tersimpan.
    """
    account = get_social_account_by_id(account_id)
    if account["platform"] != "facebook":
        raise HTTPException(
            status_code=400,
            detail="Endpoint ini hanya mendukung platform Facebook.",
        )

    current_token = get_social_access_token(account_id)

    try:
        with httpx.Client(timeout=20.0) as client:
            resp = client.get(
                f"{FACEBOOK_GRAPH_BASE}/me",
                params={
                    "fields": "id,name",
                    "access_token": current_token,
                },
            )
            if resp.is_error:
                raise ValueError(_extract_graph_error(resp))
            profile = resp.json()

        page_id = str(profile.get("id") or "")
        page_name = str(profile.get("name") or "").strip()
        new_label = f"{page_name} ({page_id})" if page_name and page_id else account.get("account_label")
        expires_at = datetime.now(timezone.utc) + timedelta(days=365)

        updated = update_social_account_token(
            account_id=account_id,
            access_token=current_token,
            expires_at=expires_at,
            account_label=new_label,
        )

        return {
            "success": True,
            "account": updated,
        }

    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Gagal memverifikasi token Facebook: {str(exc)}",
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Token Facebook tidak valid: {str(exc)}. Silakan hubungkan ulang.",
        )
