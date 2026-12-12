import re
import time
from datetime import datetime, timezone
from uuid import UUID

import httpx
from fastapi import HTTPException

from app.integrations.threads_oauth import (
    THREADS_GRAPH_BASE,
    fetch_threads_profile,
)
from app.services.database import db
from app.services.image_storage import BUCKET_NAME
from app.services.social_account_service import get_connected_social_account


MAX_THREADS_TEXT_LENGTH = 500
CONTAINER_POLL_ATTEMPTS = 12
CONTAINER_POLL_INTERVAL_SECONDS = 2.5


def format_threads_caption(caption: str) -> str:
    text = (caption or "").strip()
    if len(text) <= MAX_THREADS_TEXT_LENGTH:
        return text

    # Pertahankan URL affiliate di bagian akhir agar tidak terpotong
    url_match = re.search(r"(https?://\S+)(?!.*https?://)", text)
    if url_match:
        url = url_match.group(1)
        without_url = (text[:url_match.start()] + text[url_match.end():]).strip()
        reserve = len(url) + 6  # "\n\n" + "...\n\n"
        if reserve < MAX_THREADS_TEXT_LENGTH:
            body_limit = MAX_THREADS_TEXT_LENGTH - reserve
            trimmed_body = without_url[:body_limit].rstrip()
            return f"{trimmed_body}...\n\n{url}"

    return text[: MAX_THREADS_TEXT_LENGTH - 3].rstrip() + "..."


def _extract_threads_error(response: httpx.Response) -> str:
    try:
        payload = response.json()
        err = payload.get("error")
        if isinstance(err, dict):
            msg = err.get("message") or err.get("error_user_msg")
            code = err.get("code")
            if msg and code:
                return f"Threads API error ({code}): {msg}"
            if msg:
                return f"Threads API error: {msg}"
    except Exception:
        pass
    return f"Threads API HTTP {response.status_code}"


def _create_signed_image_url(client, media_path: str) -> str:
    signed_result = client.storage.from_(BUCKET_NAME).create_signed_url(
        media_path,
        3600,
    )
    signed_url = (
        signed_result.get("signedURL")
        or signed_result.get("signed_url")
    )
    if not signed_url or not str(signed_url).startswith("http"):
        raise RuntimeError("Gagal membuat Signed URL gambar untuk Threads.")
    return str(signed_url)


def _wait_for_container_ready(
    http_client: httpx.Client,
    container_id: str,
    access_token: str,
) -> None:
    last_status = None

    for _ in range(CONTAINER_POLL_ATTEMPTS):
        status_resp = http_client.get(
            f"{THREADS_GRAPH_BASE}/{container_id}",
            params={
                "fields": "status,error_message",
                "access_token": access_token,
            },
        )
        if status_resp.is_error:
            raise RuntimeError(_extract_threads_error(status_resp))

        status_data = status_resp.json()
        last_status = status_data.get("status")

        if last_status in ("FINISHED", "PUBLISHED"):
            return

        if last_status in ("ERROR", "EXPIRED"):
            err_detail = status_data.get("error_message") or last_status
            raise RuntimeError(
                f"Container media Threads gagal diproses: {err_detail}"
            )

        time.sleep(CONTAINER_POLL_INTERVAL_SECONDS)

    raise RuntimeError(
        f"Container media Threads belum siap setelah polling (status terakhir: {last_status})."
    )


def _sync_agent_run_status(client, run_id: str | None) -> None:
    if not run_id:
        return

    try:
        jobs_resp = (
            client.table("publishing_jobs")
            .select("status")
            .eq("run_id", str(run_id))
            .execute()
        )
        jobs = jobs_resp.data or []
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
    except Exception:
        pass


def publish_threads_job(
    job_id: str,
    account_id: str | None = None,
    allow_retry: bool = False,
) -> dict:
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

    if job.get("platform") != "threads":
        raise HTTPException(
            status_code=400,
            detail="Endpoint ini hanya untuk publishing job platform Threads.",
        )

    current_status = job.get("status")
    if current_status == "published":
        raise HTTPException(
            status_code=409,
            detail="Job ini sudah pernah dipublikasikan.",
        )

    allowed_statuses = ["approved", "failed"] if allow_retry else ["approved"]
    if current_status not in allowed_statuses:
        raise HTTPException(
            status_code=400,
            detail=f"Job belum siap dipublish (status saat ini: {current_status}).",
        )

    connection = get_connected_social_account(
        platform="threads",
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
            detail="Job sedang diproses oleh permintaan lain.",
        )

    try:
        profile = fetch_threads_profile(access_token)
        threads_user_id = str(profile["id"])

        caption_text = format_threads_caption(job.get("caption") or "")
        media_type = job.get("media_type")
        media_path = job.get("media_path")

        container_payload = {
            "access_token": access_token,
            "text": caption_text,
        }

        if media_type == "image" and media_path:
            container_payload["media_type"] = "IMAGE"
            container_payload["image_url"] = _create_signed_image_url(
                client,
                media_path,
            )
        else:
            container_payload["media_type"] = "TEXT"

        with httpx.Client(timeout=30.0) as http_client:
            create_resp = http_client.post(
                f"{THREADS_GRAPH_BASE}/{threads_user_id}/threads",
                data=container_payload,
            )
            if create_resp.is_error:
                raise RuntimeError(_extract_threads_error(create_resp))

            container_id = create_resp.json().get("id")
            if not container_id:
                raise RuntimeError("Threads API tidak mengembalikan container ID.")

            if container_payload["media_type"] == "IMAGE":
                _wait_for_container_ready(
                    http_client=http_client,
                    container_id=str(container_id),
                    access_token=access_token,
                )

            publish_resp = http_client.post(
                f"{THREADS_GRAPH_BASE}/{threads_user_id}/threads_publish",
                data={
                    "creation_id": str(container_id),
                    "access_token": access_token,
                },
            )
            if publish_resp.is_error:
                raise RuntimeError(_extract_threads_error(publish_resp))

            platform_post_id = publish_resp.json().get("id")
            if not platform_post_id:
                raise RuntimeError("Threads API tidak mengembalikan post ID.")

            permalink = None
            try:
                post_resp = http_client.get(
                    f"{THREADS_GRAPH_BASE}/{platform_post_id}",
                    params={
                        "fields": "id,permalink",
                        "access_token": access_token,
                    },
                )
                if post_resp.is_success:
                    permalink = post_resp.json().get("permalink")
            except Exception:
                permalink = None

        published_at = datetime.now(timezone.utc).isoformat()

        updated_resp = (
            client.table("publishing_jobs")
            .update({
                "status": "published",
                "platform_post_id": str(platform_post_id),
                "published_at": published_at,
                "error_message": None,
            })
            .eq("id", normalized_job_id)
            .execute()
        )

        updated_job = updated_resp.data[0] if updated_resp.data else {
            **job,
            "status": "published",
            "platform_post_id": str(platform_post_id),
            "published_at": published_at,
        }

        try:
            client.table("published_posts").insert({
                "platform": "threads",
                "platform_post_id": str(platform_post_id),
                "permalink": permalink,
                "published_at": published_at,
            }).execute()
        except Exception:
            pass

        _sync_agent_run_status(client, job.get("run_id"))

        return {
            "success": True,
            "message": "Konten berhasil dipublikasikan ke Threads.",
            "account_label": account.get("account_label"),
            "platform_post_id": str(platform_post_id),
            "permalink": permalink,
            "job": updated_job,
        }

    except HTTPException as exc:
        client.table("publishing_jobs").update({
            "status": "failed",
            "error_message": str(exc.detail)[:1000],
        }).eq("id", normalized_job_id).execute()
        raise

    except Exception as exc:
        message = str(exc) or "Gagal mempublikasikan konten ke Threads."
        client.table("publishing_jobs").update({
            "status": "failed",
            "error_message": message[:1000],
        }).eq("id", normalized_job_id).execute()
        raise HTTPException(status_code=502, detail=message)


def publish_approved_threads_jobs(
    limit: int = 10,
    account_id: str | None = None,
) -> dict:
    client = db()

    jobs_resp = (
        client.table("publishing_jobs")
        .select("id")
        .eq("platform", "threads")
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
            result = publish_threads_job(
                job_id=job["id"],
                account_id=account_id,
            )
            published.append({
                "job_id": job["id"],
                "platform_post_id": result["platform_post_id"],
                "permalink": result.get("permalink"),
            })
        except HTTPException as exc:
            failed.append({
                "job_id": job["id"],
                "error": exc.detail,
            })
        except Exception as exc:
            failed.append({
                "job_id": job["id"],
                "error": str(exc),
            })

    return {
        "success": len(failed) == 0,
        "processed": len(jobs),
        "published_count": len(published),
        "failed_count": len(failed),
        "published": published,
        "failed": failed,
    }
