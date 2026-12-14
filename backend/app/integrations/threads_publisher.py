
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

    url_match = re.search(r"(https?://\S+)(?!.*https?://)", text)

    if url_match:
        url = url_match.group(1)
        without_url = (
            text[:url_match.start()] + text[url_match.end():]
        ).strip()

        reserve = len(url) + 6

        if reserve < MAX_THREADS_TEXT_LENGTH:
            body_limit = MAX_THREADS_TEXT_LENGTH - reserve
            trimmed_body = without_url[:body_limit].rstrip()
            return f"{trimmed_body}...\n\n{url}"

    return text[:MAX_THREADS_TEXT_LENGTH - 3].rstrip() + "..."


def _extract_threads_error(response: httpx.Response) -> str:
    try:
        payload = response.json()
        err = payload.get("error")

        if isinstance(err, dict):
            msg = err.get("message") or err.get("error_user_msg")
            code = err.get("code")
            subcode = err.get("error_subcode")
            trace = err.get("fbtrace_id")

            parts = []

            if code is not None:
                parts.append(f"code={code}")

            if subcode is not None:
                parts.append(f"subcode={subcode}")

            detail = f"Threads API error: {msg or 'Unknown error'}"

            if parts:
                detail += f" ({', '.join(parts)})"

            if trace:
                detail += f" | fbtrace_id={trace}"

            return detail

    except Exception:
        pass

    return f"Threads API HTTP {response.status_code}"


def _is_missing_resource_error(error: Exception | str) -> bool:
    """
    Code 24 berarti resource yang diminta tidak ditemukan.
    Untuk konteks publish, container dapat dibuat ulang satu kali.
    """
    message = str(error).lower()

    return bool(
        re.search(r"code\s*=\s*24(?:\D|$)", message)
        or "container_invalid:" in message
    )


def _is_definitive_api_error(error: Exception | str) -> bool:
    message = str(error)
    return (
        message.startswith("Threads API error:")
        or message.startswith("Threads API HTTP")
    )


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
        raise RuntimeError(
            "Gagal membuat Signed URL gambar untuk Threads."
        )

    return str(signed_url)


def _wait_for_container_ready(
    http_client: httpx.Client,
    container_id: str,
    access_token: str,
) -> None:
    last_status = None

    for attempt in range(CONTAINER_POLL_ATTEMPTS):
        response = http_client.get(
            f"{THREADS_GRAPH_BASE}/{container_id}",
            params={
                "fields": "status,error_message",
                "access_token": access_token,
            },
        )

        if response.is_error:
            error = _extract_threads_error(response)

            if _is_missing_resource_error(error):
                raise RuntimeError(
                    f"CONTAINER_INVALID: {error}"
                )

            raise RuntimeError(
                f"Gagal memeriksa status container {container_id}: "
                f"{error}"
            )

        data = response.json()
        last_status = data.get("status")

        if last_status in ("FINISHED", "PUBLISHED"):
            return

        if last_status in ("ERROR", "EXPIRED"):
            raise RuntimeError(
                "CONTAINER_INVALID: Container Threads tidak dapat "
                "digunakan. "
                f"Status: {last_status}. "
                f"Detail: {data.get('error_message') or 'Tidak tersedia'}"
            )

        if attempt < CONTAINER_POLL_ATTEMPTS - 1:
            time.sleep(CONTAINER_POLL_INTERVAL_SECONDS)

    raise RuntimeError(
        "Container Threads belum siap setelah polling. "
        f"ID: {container_id}. Status terakhir: {last_status}"
    )


def _save_publish_state(
    client,
    job_id: str,
    state: dict,
) -> None:
    response = (
        client.table("publishing_jobs")
        .update({"thread_publish_state": state})
        .eq("id", job_id)
        .execute()
    )

    if not response.data:
        raise RuntimeError(
            "Gagal menyimpan progres publikasi Threads."
        )


def _update_job(
    client,
    job_id: str,
    values: dict,
) -> dict:
    response = (
        client.table("publishing_jobs")
        .update(values)
        .eq("id", job_id)
        .execute()
    )

    if not response.data:
        raise RuntimeError(
            "Gagal memperbarui publishing job."
        )

    return response.data[0]


def _create_text_container(
    http_client: httpx.Client,
    user_id: str,
    access_token: str,
    text: str,
    reply_to_id: str | None = None,
) -> str:
    payload = {
        "media_type": "TEXT",
        "text": format_threads_caption(text),
        "access_token": access_token,
    }

    if reply_to_id:
        payload["reply_to_id"] = str(reply_to_id)

    response = http_client.post(
        f"{THREADS_GRAPH_BASE}/{user_id}/threads",
        data=payload,
    )

    if response.is_error:
        stage = (
            f"balasan untuk post {reply_to_id}"
            if reply_to_id
            else "Main Post"
        )

        raise RuntimeError(
            f"Gagal membuat container {stage}: "
            f"{_extract_threads_error(response)}"
        )

    container_id = response.json().get("id")

    if not container_id:
        raise RuntimeError(
            "Threads API tidak mengembalikan container ID."
        )

    return str(container_id)


def _create_main_container(
    client,
    http_client,
    job,
    user_id,
    access_token,
) -> str:
    caption = str(job.get("caption") or "").strip()

    if not caption:
        raise RuntimeError("Caption Threads kosong.")

    media_type = job.get("media_type")
    media_path = job.get("media_path")

    if media_type == "image" and media_path:
        image_url = _create_signed_image_url(
            client,
            media_path,
        )

        response = http_client.post(
            f"{THREADS_GRAPH_BASE}/{user_id}/threads",
            data={
                "media_type": "IMAGE",
                "image_url": image_url,
                "text": format_threads_caption(caption),
                "access_token": access_token,
            },
        )

        if response.is_error:
            raise RuntimeError(
                "Gagal membuat container gambar Main Post: "
                f"{_extract_threads_error(response)}"
            )

        container_id = response.json().get("id")

        if not container_id:
            raise RuntimeError(
                "Threads API tidak mengembalikan container gambar."
            )

        return str(container_id)

    return _create_text_container(
        http_client,
        user_id,
        access_token,
        caption,
    )


def _publish_container(
    http_client: httpx.Client,
    user_id: str,
    access_token: str,
    container_id: str,
) -> str:
    response = http_client.post(
        f"{THREADS_GRAPH_BASE}/{user_id}/threads_publish",
        data={
            "creation_id": container_id,
            "access_token": access_token,
        },
    )

    if response.is_error:
        raise RuntimeError(
            f"Gagal menerbitkan container {container_id}: "
            f"{_extract_threads_error(response)}"
        )

    post_id = response.json().get("id")

    if not post_id:
        raise RuntimeError(
            "Threads API tidak mengembalikan post ID."
        )

    return str(post_id)


def _get_permalink(
    http_client: httpx.Client,
    post_id: str,
    access_token: str,
) -> str | None:
    try:
        response = http_client.get(
            f"{THREADS_GRAPH_BASE}/{post_id}",
            params={
                "fields": "id,permalink",
                "access_token": access_token,
            },
        )

        if response.is_success:
            return response.json().get("permalink")

    except Exception as exc:
        print(f"Gagal mengambil permalink Threads: {exc}")

    return None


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

        if statuses & {
            "pending_approval",
            "approved",
            "publishing",
        }:
            return

        if "published" in statuses:
            client.table("agent_runs").update({
                "status": "completed",
                "completed_at": datetime.now(timezone.utc).isoformat(),
            }).eq("id", str(run_id)).execute()

    except Exception as exc:
        print(f"Gagal sinkronisasi agent run: {exc}")


def _validate_thread_comments(raw_comments) -> list[dict]:
    if not isinstance(raw_comments, list) or len(raw_comments) != 5:
        raise RuntimeError(
            "Job Threads harus memiliki tepat lima komentar."
        )

    comments = []

    for index, item in enumerate(raw_comments, start=1):
        if not isinstance(item, dict):
            raise RuntimeError(
                f"Format komentar Threads nomor {index} tidak valid."
            )

        text = str(item.get("text") or "").strip()

        if not text:
            raise RuntimeError(
                f"Komentar Threads nomor {index} kosong."
            )

        if len(text) > MAX_THREADS_TEXT_LENGTH:
            raise RuntimeError(
                f"Komentar Threads nomor {index} melebihi "
                f"{MAX_THREADS_TEXT_LENGTH} karakter."
            )

        comments.append({
            "sequence": index,
            "text": text,
        })

    return comments


def _prepare_main_container(
    client,
    http_client,
    job,
    state,
    user_id,
    access_token,
) -> str:
    container_id = state.get("main_container_id")

    if container_id:
        try:
            _wait_for_container_ready(
                http_client,
                str(container_id),
                access_token,
            )
            return str(container_id)

        except RuntimeError as exc:
            if not _is_missing_resource_error(exc):
                raise

            print(
                "Main container lama tidak valid. "
                "Membuat container baru."
            )

            state.pop("main_container_id", None)
            _save_publish_state(client, job["id"], state)

    container_id = _create_main_container(
        client,
        http_client,
        job,
        user_id,
        access_token,
    )

    state["main_container_id"] = str(container_id)
    _save_publish_state(client, job["id"], state)

    _wait_for_container_ready(
        http_client,
        str(container_id),
        access_token,
    )

    return str(container_id)


def _publish_main_post(
    client,
    http_client,
    job,
    state,
    user_id,
    access_token,
) -> tuple[str, str | None]:
    main_post_id = state.get("main_post_id")

    if main_post_id:
        return str(main_post_id), state.get("main_permalink")

    if state.get("main_publish_started"):
        raise RuntimeError(
            "HASIL_PUBLIKASI_TIDAK_PASTI: permintaan publikasi "
            "Main Post sebelumnya mungkin sudah diterima Meta. "
            "Periksa akun Threads sebelum melakukan retry."
        )

    container_id = _prepare_main_container(
        client,
        http_client,
        job,
        state,
        user_id,
        access_token,
    )

    state["main_publish_started"] = True
    _save_publish_state(client, job["id"], state)

    try:
        post_id = _publish_container(
            http_client,
            user_id,
            access_token,
            container_id,
        )

    except RuntimeError as exc:
        if _is_missing_resource_error(exc):
            # Code 24 adalah respons definitif bahwa resource tidak
            # ditemukan. Buat container baru dan coba sekali lagi.
            print(
                "Threads menolak container Main Post dengan code 24. "
                "Membuat container pengganti."
            )

            state["main_publish_started"] = False
            state.pop("main_container_id", None)
            _save_publish_state(client, job["id"], state)

            new_container_id = _create_main_container(
                client,
                http_client,
                job,
                user_id,
                access_token,
            )

            state["main_container_id"] = str(new_container_id)
            _save_publish_state(client, job["id"], state)

            _wait_for_container_ready(
                http_client,
                str(new_container_id),
                access_token,
            )

            state["main_publish_started"] = True
            _save_publish_state(client, job["id"], state)

            try:
                post_id = _publish_container(
                    http_client,
                    user_id,
                    access_token,
                    str(new_container_id),
                )
            except RuntimeError as retry_exc:
                if _is_definitive_api_error(retry_exc):
                    state["main_publish_started"] = False
                    _save_publish_state(client, job["id"], state)
                raise

        else:
            if _is_definitive_api_error(exc):
                state["main_publish_started"] = False
                _save_publish_state(client, job["id"], state)

            raise

    state["main_post_id"] = post_id
    state["main_publish_started"] = False

    state["main_permalink"] = _get_permalink(
        http_client,
        post_id,
        access_token,
    )

    _save_publish_state(client, job["id"], state)

    _update_job(
        client,
        job["id"],
        {
            "platform_post_id": post_id,
            "published_at": datetime.now(timezone.utc).isoformat(),
        },
    )

    return post_id, state.get("main_permalink")


def _create_reply_container(
    http_client,
    user_id,
    access_token,
    comment_text,
    parent_id,
) -> str:
    container_id = _create_text_container(
        http_client,
        user_id,
        access_token,
        comment_text,
        reply_to_id=parent_id,
    )

    _wait_for_container_ready(
        http_client,
        container_id,
        access_token,
    )

    return container_id


def _publish_thread_replies(
    client,
    http_client,
    job,
    state,
    comments,
    user_id,
    access_token,
    main_post_id,
) -> list[str]:
    replies = state.get("replies")

    if not isinstance(replies, list):
        replies = []

    reply_ids = []

    for index, comment in enumerate(comments):
        sequence = index + 1

        parent_id = (
            main_post_id
            if index == 0
            else reply_ids[index - 1]
        )

        while len(replies) <= index:
            replies.append({
                "sequence": len(replies) + 1,
                "container_id": None,
                "post_id": None,
                "publish_started": False,
            })

        item = replies[index]

        if item.get("post_id"):
            reply_ids.append(str(item["post_id"]))
            continue

        if item.get("publish_started"):
            raise RuntimeError(
                "HASIL_PUBLIKASI_TIDAK_PASTI: komentar "
                f"{sequence} mungkin sudah diterbitkan. "
                "Periksa percakapan Threads sebelum retry."
            )

        container_id = item.get("container_id")

        if container_id:
            try:
                _wait_for_container_ready(
                    http_client,
                    str(container_id),
                    access_token,
                )
            except RuntimeError as exc:
                if not _is_missing_resource_error(exc):
                    raise

                print(
                    f"Container komentar {sequence} tidak valid. "
                    "Membuat container baru."
                )

                container_id = None
                item["container_id"] = None

                state["replies"] = replies
                _save_publish_state(
                    client,
                    job["id"],
                    state,
                )

        if not container_id:
            container_id = _create_reply_container(
                http_client,
                user_id,
                access_token,
                comment["text"],
                parent_id,
            )

            item["container_id"] = str(container_id)
            state["replies"] = replies

            _save_publish_state(
                client,
                job["id"],
                state,
            )

        item["publish_started"] = True
        state["replies"] = replies

        _save_publish_state(
            client,
            job["id"],
            state,
        )

        try:
            reply_id = _publish_container(
                http_client,
                user_id,
                access_token,
                str(container_id),
            )

        except RuntimeError as exc:
            if _is_missing_resource_error(exc):
                print(
                    f"Threads menolak container komentar {sequence} "
                    "dengan code 24. Membuat container pengganti."
                )

                item["publish_started"] = False
                item["container_id"] = None

                state["replies"] = replies
                _save_publish_state(
                    client,
                    job["id"],
                    state,
                )

                new_container_id = _create_reply_container(
                    http_client,
                    user_id,
                    access_token,
                    comment["text"],
                    parent_id,
                )

                item["container_id"] = str(new_container_id)
                item["publish_started"] = True

                state["replies"] = replies
                _save_publish_state(
                    client,
                    job["id"],
                    state,
                )

                try:
                    reply_id = _publish_container(
                        http_client,
                        user_id,
                        access_token,
                        str(new_container_id),
                    )
                except RuntimeError as retry_exc:
                    if _is_definitive_api_error(retry_exc):
                        item["publish_started"] = False
                        state["replies"] = replies
                        _save_publish_state(
                            client,
                            job["id"],
                            state,
                        )
                    raise

            else:
                if _is_definitive_api_error(exc):
                    item["publish_started"] = False
                    state["replies"] = replies

                    _save_publish_state(
                        client,
                        job["id"],
                        state,
                    )

                raise

        item["post_id"] = reply_id
        item["publish_started"] = False

        state["replies"] = replies
        reply_ids.append(reply_id)
        state["reply_ids"] = reply_ids

        _save_publish_state(
            client,
            job["id"],
            state,
        )

        _update_job(
            client,
            job["id"],
            {
                "thread_reply_ids": reply_ids,
            },
        )

        print(
            f"Threads reply {sequence}/5 berhasil: {reply_id}"
        )

    return reply_ids


def publish_threads_job(
    job_id: str,
    account_id: str | None = None,
    allow_retry: bool = False,
) -> dict:
    try:
        normalized_job_id = str(UUID(job_id))
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail="Job ID tidak valid.",
        )

    client = db()

    job_resp = (
        client.table("publishing_jobs")
        .select("*")
        .eq("id", normalized_job_id)
        .limit(1)
        .execute()
    )

    if not job_resp.data:
        raise HTTPException(
            status_code=404,
            detail="Publishing job tidak ditemukan.",
        )

    job = job_resp.data[0]

    if job.get("platform") != "threads":
        raise HTTPException(
            status_code=400,
            detail="Endpoint ini hanya untuk publishing job Threads.",
        )

    current_status = job.get("status")

    if current_status == "published":
        raise HTTPException(
            status_code=409,
            detail="Job ini sudah pernah dipublikasikan.",
        )

    allowed_statuses = (
        ["approved", "failed"]
        if allow_retry
        else ["approved"]
    )

    if current_status not in allowed_statuses:
        raise HTTPException(
            status_code=400,
            detail=(
                "Job belum siap dipublish "
                f"(status: {current_status})."
            ),
        )

    comments = _validate_thread_comments(
        job.get("thread_comments")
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

    state = job.get("thread_publish_state") or {}

    if not isinstance(state, dict):
        state = {}

    try:
        profile = fetch_threads_profile(access_token)
        threads_user_id = str(profile["id"])

        with httpx.Client(timeout=30.0) as http_client:
            main_post_id, permalink = _publish_main_post(
                client=client,
                http_client=http_client,
                job=job,
                state=state,
                user_id=threads_user_id,
                access_token=access_token,
            )

            reply_ids = _publish_thread_replies(
                client=client,
                http_client=http_client,
                job=job,
                state=state,
                comments=comments,
                user_id=threads_user_id,
                access_token=access_token,
                main_post_id=main_post_id,
            )

        published_at = datetime.now(timezone.utc).isoformat()

        state["completed"] = True
        state["completed_at"] = published_at

        _save_publish_state(
            client,
            normalized_job_id,
            state,
        )

        updated_job = _update_job(
            client,
            normalized_job_id,
            {
                "status": "published",
                "platform_post_id": main_post_id,
                "thread_reply_ids": reply_ids,
                "thread_publish_state": state,
                "published_at": published_at,
                "error_message": None,
            },
        )

        try:
            client.table("published_posts").insert({
                "platform": "threads",
                "platform_post_id": main_post_id,
                "permalink": permalink,
                "published_at": published_at,
            }).execute()
        except Exception as exc:
            print(f"Gagal menyimpan published_posts: {exc}")

        _sync_agent_run_status(
            client,
            job.get("run_id"),
        )

        return {
            "success": True,
            "message": (
                "Postingan utama dan lima balasan berhasil "
                "dipublikasikan ke Threads."
            ),
            "account_label": account.get("account_label"),
            "platform_post_id": main_post_id,
            "reply_ids": reply_ids,
            "permalink": permalink,
            "job": updated_job,
        }

    except HTTPException as exc:
        try:
            _update_job(
                client,
                normalized_job_id,
                {
                    "status": "failed",
                    "error_message": str(exc.detail)[:1000],
                    "thread_publish_state": state,
                },
            )
        except Exception as update_error:
            print(f"Gagal menyimpan status job: {update_error}")

        raise

    except Exception as exc:
        message = str(exc) or "Gagal mempublikasikan konten Threads."

        try:
            _update_job(
                client,
                normalized_job_id,
                {
                    "status": "failed",
                    "error_message": message[:1000],
                    "thread_publish_state": state,
                },
            )
        except Exception as update_error:
            print(f"Gagal menyimpan status job: {update_error}")

        raise HTTPException(
            status_code=502,
            detail=message,
        )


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
                "reply_ids": result["reply_ids"],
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
