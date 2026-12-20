import re
from datetime import datetime, timezone
from uuid import UUID

import httpx
from fastapi import HTTPException

from app.integrations.facebook_oauth import (
    FACEBOOK_GRAPH_BASE,
    _select_preferred_page,
    fetch_managed_facebook_pages,
)
from app.services.database import db
from app.services.image_storage import BUCKET_NAME
from app.services.social_account_service import get_connected_social_account


def format_facebook_caption(caption: str) -> str:
    """Merapikan caption storytelling soft-selling Facebook tanpa memotong isi atau link affiliate."""
    text = str(caption or "").strip()
    if not text:
        return ""
    lines = [line.rstrip() for line in text.splitlines()]
    normalized = "\n".join(lines)
    return re.sub(r"\n{3,}", "\n\n", normalized).strip()


def _extract_fb_error(response: httpx.Response) -> str:
    try:
        payload = response.json()
        err = payload.get("error")
        if isinstance(err, dict):
            msg = err.get("message") or err.get("error_user_msg") or "Unknown error"
            code = err.get("code")
            subcode = err.get("error_subcode")
            trace = err.get("fbtrace_id")
            parts = []
            if code is not None:
                parts.append(f"code={code}")
            if subcode is not None:
                parts.append(f"subcode={subcode}")
            detail = f"Facebook API error: {msg}"
            if parts:
                detail += f" ({', '.join(parts)})"
            if trace:
                detail += f" | fbtrace_id={trace}"
            return detail
    except Exception:
        pass
    return f"Facebook API HTTP {response.status_code}"


def _create_signed_media_url(client, bucket_name: str, media_path: str) -> str:
    signed_result = client.storage.from_(bucket_name or BUCKET_NAME).create_signed_url(
        media_path,
        3600,
    )
    signed_url = (
        signed_result.get("signedURL")
        or signed_result.get("signed_url")
    )
    if not signed_url or not str(signed_url).startswith("http"):
        raise RuntimeError("Gagal membuat Signed URL media untuk Facebook.")
    return str(signed_url)


def _extract_page_id_from_label(account_label: str | None) -> str | None:
    if not account_label:
        return None
    match = re.search(r"\((\d+)\)\s*$", str(account_label).strip())
    return match.group(1) if match else None


def _resolve_page_target(
    http_client: httpx.Client,
    access_token: str,
    account: dict,
) -> tuple[str, str]:
    """
    Memastikan target publikasi adalah Facebook Page ID dan Page Access Token yang valid.
    Mendukung baik Page Access Token langsung maupun User Access Token (via /me/accounts).
    """
    labeled_page_id = _extract_page_id_from_label(account.get("account_label"))

    me_resp = http_client.get(
        f"{FACEBOOK_GRAPH_BASE}/me",
        params={"fields": "id,name", "access_token": access_token},
    )
    if me_resp.is_error:
        raise RuntimeError(
            f"Gagal memverifikasi akun Facebook: {_extract_fb_error(me_resp)}"
        )
    me_data = me_resp.json()
    me_id = str(me_data.get("id") or "").strip()

    # Jika token sudah berupa Page Access Token untuk Page tersebut, /me.id == labeled_page_id
    if labeled_page_id and me_id == labeled_page_id:
        return labeled_page_id, access_token

    # Cek apakah ini User Token yang mengelola Pages di /me/accounts
    try:
        pages = fetch_managed_facebook_pages(access_token)
    except Exception:
        pages = []

    if pages:
        if labeled_page_id:
            matching = next((p for p in pages if str(p.get("id")) == labeled_page_id), None)
            if matching and matching.get("access_token"):
                return str(matching["id"]), str(matching["access_token"])
        preferred = _select_preferred_page(pages)
        if preferred and preferred.get("id") and preferred.get("access_token"):
            return str(preferred["id"]), str(preferred["access_token"])

    if labeled_page_id:
        return labeled_page_id, access_token
    if me_id:
        return me_id, access_token

    raise RuntimeError("Facebook Page ID tidak ditemukan untuk akun terhubung.")


def _fetch_post_permalink(
    http_client: httpx.Client,
    target_id: str,
    access_token: str,
) -> str | None:
    try:
        resp = http_client.get(
            f"{FACEBOOK_GRAPH_BASE}/{target_id}",
            params={
                "fields": "permalink_url",
                "access_token": access_token,
            },
        )
        if resp.is_success:
            link = resp.json().get("permalink_url")
            if link:
                return str(link)
    except Exception:
        pass
    return f"https://www.facebook.com/{target_id}"


def _update_fb_job(client, job_id: str, values: dict) -> dict:
    response = (
        client.table("publishing_jobs")
        .update(values)
        .eq("id", job_id)
        .execute()
    )
    if not response.data:
        raise RuntimeError("Gagal memperbarui publishing job Facebook.")
    return response.data[0]


def _sync_agent_run_status(client, run_id: str | None) -> None:
    if not run_id:
        return
    try:
        response = (
            client.table("publishing_jobs")
            .select("status")
            .eq("run_id", str(run_id))
            .execute()
        )
        jobs = response.data or []
        if not jobs:
            return
        statuses = {job.get("status") for job in jobs}
        if statuses & {"pending_approval", "approved", "publishing"}:
            return
        if "published" in statuses:
            client.table("agent_runs").update({
                "status": "completed",
                "completed_at": datetime.now(timezone.utc).isoformat(),
            }).eq("id", str(run_id)).execute()
    except Exception as exc:
        print(f"Gagal sinkronisasi agent run (Facebook): {exc}")


def publish_facebook_job(
    job_id: str,
    account_id: str | None = None,
    allow_retry: bool = False,
) -> dict:
    """
    Mempublikasikan 1 job Facebook yang sudah berstatus 'approved' (atau 'failed' jika allow_retry=True)
    ke Facebook Page menggunakan Graph API (/photos untuk gambar 1:1 lifestyle, /videos untuk video, atau /feed untuk teks).
    """
    try:
        normalized_job_id = str(UUID(job_id))
    except ValueError:
        raise HTTPException(status_code=400, detail="Job ID tidak valid.")

    client = db()

    job_resp = (
        client.table("publishing_jobs")
        .select("*")
        .eq("id", normalized_job_id)
        .limit(1)
        .execute()
    )
    if not job_resp.data:
        raise HTTPException(status_code=404, detail="Publishing job tidak ditemukan.")

    job = job_resp.data[0]
    if job.get("platform") != "facebook":
        raise HTTPException(
            status_code=400,
            detail="Endpoint ini hanya untuk publishing job Facebook.",
        )

    current_status = job.get("status")
    if current_status == "published":
        raise HTTPException(
            status_code=409,
            detail="Job Facebook ini sudah pernah dipublikasikan.",
        )

    allowed_statuses = ["approved", "failed"] if allow_retry else ["approved"]
    if current_status not in allowed_statuses:
        raise HTTPException(
            status_code=400,
            detail=f"Job Facebook belum siap dipublish (status: {current_status}).",
        )

    caption = format_facebook_caption(job.get("caption") or "")
    if not caption:
        raise HTTPException(status_code=400, detail="Caption Facebook kosong.")

    connection = get_connected_social_account(
        platform="facebook",
        account_id=account_id,
    )
    access_token = connection["access_token"]
    account = connection["account"]

    claim_resp = (
        client.table("publishing_jobs")
        .update({
            "status": "publishing",
            "error_message": None,
        })
        .eq("id", normalized_job_id)
        .eq("status", current_status)
        .execute()
    )
    if not claim_resp.data:
        raise HTTPException(
            status_code=409,
            detail="Job Facebook sedang diproses oleh permintaan lain.",
        )

    try:
        media_type = str(job.get("media_type") or "").strip().lower()
        media_path = job.get("media_path")
        media_bucket = job.get("media_bucket") or BUCKET_NAME

        with httpx.Client(timeout=35.0) as http_client:
            page_id, page_token = _resolve_page_target(
                http_client=http_client,
                access_token=access_token,
                account=account,
            )

            if media_type == "image" and media_path:
                signed_url = _create_signed_media_url(client, media_bucket, media_path)
                resp = http_client.post(
                    f"{FACEBOOK_GRAPH_BASE}/{page_id}/photos",
                    data={
                        "url": signed_url,
                        "message": caption,
                        "published": "true",
                        "access_token": page_token,
                    },
                )
            elif media_type == "video" and media_path:
                signed_url = _create_signed_media_url(client, media_bucket, media_path)
                resp = http_client.post(
                    f"{FACEBOOK_GRAPH_BASE}/{page_id}/videos",
                    data={
                        "file_url": signed_url,
                        "description": caption,
                        "published": "true",
                        "access_token": page_token,
                    },
                )
            else:
                resp = http_client.post(
                    f"{FACEBOOK_GRAPH_BASE}/{page_id}/feed",
                    data={
                        "message": caption,
                        "access_token": page_token,
                    },
                )

            if resp.is_error:
                raise RuntimeError(_extract_fb_error(resp))

            pub_data = resp.json()
            post_id = str(pub_data.get("post_id") or pub_data.get("id") or "").strip()
            if not post_id:
                raise RuntimeError("Facebook Graph API tidak mengembalikan post ID.")

            permalink = _fetch_post_permalink(http_client, post_id, page_token)

        published_at = datetime.now(timezone.utc).isoformat()
        updated_job = _update_fb_job(
            client,
            normalized_job_id,
            {
                "status": "published",
                "platform_post_id": post_id,
                "published_at": published_at,
                "error_message": None,
            },
        )

        try:
            client.table("published_posts").insert({
                "platform": "facebook",
                "platform_post_id": post_id,
                "permalink": permalink,
                "published_at": published_at,
            }).execute()
        except Exception as exc:
            print(f"Gagal menyimpan published_posts (Facebook): {exc}")

        _sync_agent_run_status(client, job.get("run_id"))

        return {
            "success": True,
            "message": "Konten berhasil dipublikasikan ke Facebook Page.",
            "account_label": account.get("account_label"),
            "page_id": page_id,
            "platform_post_id": post_id,
            "permalink": permalink,
            "job": updated_job,
        }

    except HTTPException as exc:
        try:
            _update_fb_job(
                client,
                normalized_job_id,
                {
                    "status": "failed",
                    "error_message": str(exc.detail)[:1000],
                },
            )
        except Exception as update_err:
            print(f"Gagal menyimpan status job Facebook: {update_err}")
        raise

    except Exception as exc:
        message = str(exc) or "Gagal mempublikasikan konten ke Facebook."
        try:
            _update_fb_job(
                client,
                normalized_job_id,
                {
                    "status": "failed",
                    "error_message": message[:1000],
                },
            )
        except Exception as update_err:
            print(f"Gagal menyimpan status job Facebook: {update_err}")
        raise HTTPException(status_code=502, detail=message)


def publish_approved_facebook_jobs(
    limit: int = 10,
    account_id: str | None = None,
) -> dict:
    client = db()

    jobs_resp = (
        client.table("publishing_jobs")
        .select("id")
        .eq("platform", "facebook")
        .eq("status", "approved")
        .order("approved_at", desc=False)
        .limit(limit)
        .execute()
    )
    jobs = jobs_resp.data or []

    published = []
    failed = []

    for job in jobs:
        try:
            result = publish_facebook_job(
                job_id=job["id"],
                account_id=account_id,
            )
            published.append({
                "job_id": job["id"],
                "platform_post_id": result["platform_post_id"],
                "permalink": result.get("permalink"),
            })
        except HTTPException as exc:
            failed.append({"job_id": job["id"], "error": exc.detail})
        except Exception as exc:
            failed.append({"job_id": job["id"], "error": str(exc)})

    return {
        "success": len(failed) == 0,
        "processed": len(jobs),
        "published_count": len(published),
        "failed_count": len(failed),
        "published": published,
        "failed": failed,
    }
