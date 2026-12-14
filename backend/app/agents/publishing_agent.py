
from uuid import UUID

from app.agents.task_helpers import (
    mark_task_done,
    mark_task_failed,
    mark_task_running,
)
from app.services.database import db
from app.services.image_storage import BUCKET_NAME


VIDEO_FORMATS = {
    "video",
    "video_design",
    "video_with_design",
    "reels",
}

IMAGE_FORMATS = {
    "image",
    "static_image",
}

CAROUSEL_FORMATS = {
    "carousel",
}

TEXT_FORMATS = {
    "text",
}

PLATFORM_ASSET_MAPPING = {
    "facebook": "facebook",
    "instagram": "instagram_story",
    "threads": "threads",
}


# ============================================================
# JSON HELPERS
# ============================================================

def _as_dict(value, field_name: str) -> dict:
    if isinstance(value, dict):
        return value

    if value is None:
        return {}

    raise RuntimeError(
        f"{field_name} harus berupa JSON object."
    )


def _as_list(value) -> list:
    return value if isinstance(value, list) else []


# ============================================================
# PLATFORM STRATEGY
# ============================================================

def _normalize_platform(value: str) -> str | None:
    value = str(value or "").strip().lower()

    aliases = {
        "fb": "facebook",
        "facebook_reels": "facebook",
        "ig": "instagram",
        "instagram_story": "instagram",
        "instagram_reels": "instagram",
    }

    value = aliases.get(value, value)

    if value in ("facebook", "instagram", "threads"):
        return value

    return None


def _normalize_content_format(value: str) -> str:
    value = str(value or "").strip().lower()

    aliases = {
        "static": "image",
        "photo": "image",
        "feed_image": "image",
        "static_image": "image",
        "video_reels": "video",
        "reel": "video",
        "reels": "video",
        "video_with_design": "video_design",
    }

    return aliases.get(value, value)


def _get_platform_strategy(client, run_id: UUID) -> dict:
    response = (
        client.table("agent_tasks")
        .select("status, output_data")
        .eq("run_id", str(run_id))
        .eq("agent_name", "content_analyze")
        .limit(1)
        .execute()
    )

    rows = response.data or []

    if not rows:
        raise RuntimeError(
            "Content Analyze task tidak ditemukan."
        )

    task = rows[0]

    if task.get("status") != "done":
        raise RuntimeError(
            "Content Analyze Agent belum selesai."
        )

    output_data = task.get("output_data") or {}

    if not isinstance(output_data, dict):
        raise RuntimeError(
            "Output Content Analyze harus berupa JSON object."
        )

    strategy = output_data.get("platform_strategy")

    if not isinstance(strategy, dict) or not strategy:
        raise RuntimeError(
            "platform_strategy dari Content Analyze tidak tersedia."
        )

    return strategy


def _get_required_platforms(strategy: dict) -> dict:
    result = {}

    supported_formats = (
        VIDEO_FORMATS
        | IMAGE_FORMATS
        | CAROUSEL_FORMATS
        | TEXT_FORMATS
    )

    for raw_platform, config in strategy.items():
        platform = _normalize_platform(raw_platform)

        if not platform or not isinstance(config, dict):
            continue

        content_format = _normalize_content_format(
            config.get("content_format")
            or config.get("format")
            or ""
        )

        if not content_format:
            raise RuntimeError(
                f"content_format untuk {platform} kosong."
            )

        if content_format not in supported_formats:
            raise RuntimeError(
                f"Format '{content_format}' untuk {platform} "
                "belum didukung Publishing Agent."
            )

        if content_format in CAROUSEL_FORMATS:
            raise RuntimeError(
                f"Format carousel untuk {platform} belum didukung."
            )

        result[platform] = {
            **config,
            "content_format": content_format,
        }

    if not result:
        raise RuntimeError(
            "Tidak ada platform publikasi yang valid."
        )

    return result


# ============================================================
# VIDEO HELPERS
# ============================================================

def _get_video_path(video_data: dict) -> str:
    if not isinstance(video_data, dict):
        raise RuntimeError(
            "Output Video Agent harus berupa JSON object."
        )

    if not video_data.get("video_rendered"):
        raise RuntimeError(
            "Video Agent belum berhasil menghasilkan video MP4."
        )

    video_path = (
        video_data.get("video_path")
        or video_data.get("video_storage_path")
        or video_data.get("storage_path")
    )

    if not video_path:
        raise RuntimeError(
            "Path video MP4 tidak ditemukan."
        )

    return str(video_path)


def _get_video_data(
    task_by_agent: dict,
    required_platforms: dict,
) -> dict | None:

    needs_video = any(
        config.get("content_format") in VIDEO_FORMATS
        for config in required_platforms.values()
    )

    if not needs_video:
        return None

    video_task = task_by_agent.get("video")

    if not video_task or video_task.get("status") != "done":
        raise RuntimeError(
            "Video Agent belum menyelesaikan pembuatan video."
        )

    video_data = _as_dict(
        video_task.get("output_data"),
        "Output Video Agent",
    )

    video_path = _get_video_path(video_data)

    video_bucket = (
        video_data.get("video_bucket")
        or BUCKET_NAME
    )

    video_mime_type = (
        video_data.get("video_mime_type")
        or "video/mp4"
    )

    if video_mime_type != "video/mp4":
        raise RuntimeError(
            "Format video harus MP4."
        )

    return {
        "path": video_path,
        "bucket": video_bucket,
        "mime_type": video_mime_type,
    }


# ============================================================
# COPYWRITER HELPERS
# ============================================================

def _find_platform_content(
    copywriter_data: dict,
    platform: str,
) -> dict:

    aliases = {
        "facebook": ("facebook", "fb"),
        "instagram": (
            "instagram",
            "instagram_reels",
            "instagram_story",
        ),
        "threads": ("threads",),
    }

    platform_aliases = aliases.get(
        platform,
        (platform,),
    )

    for key in platform_aliases:
        value = copywriter_data.get(key)

        if isinstance(value, dict):
            return value

    for container_key in (
        "platforms",
        "content",
        "contents",
        "platform_content",
    ):
        container = copywriter_data.get(container_key)

        if not isinstance(container, dict):
            continue

        for key in platform_aliases:
            value = container.get(key)

            if isinstance(value, dict):
                return value

    return {}


def _get_content_caption(
    copywriter_data: dict,
    platform: str,
) -> str:

    content = _find_platform_content(
        copywriter_data,
        platform,
    )

    if not content:
        raise RuntimeError(
            f"Konten Copywriter untuk {platform} tidak tersedia."
        )

    caption = str(
        content.get("caption")
        or content.get("text")
        or content.get("main_post")
        or ""
    ).strip()

    cta = str(
        content.get("cta") or ""
    ).strip()

    if not caption:
        raise RuntimeError(
            f"Caption {platform} masih kosong."
        )

    if cta and cta not in caption:
        caption += "\n\n" + cta

    return caption


# ============================================================
# THREADS COMMENTS
# ============================================================

def _get_threads_comments(content: dict) -> list[dict]:
    """
    Mengambil lima komentar hasil Copywriter.

    Format penyimpanan:
    [
        {"sequence": 1, "text": "..."},
        {"sequence": 2, "text": "..."},
        {"sequence": 3, "text": "..."},
        {"sequence": 4, "text": "..."},
        {"sequence": 5, "text": "..."}
    ]
    """

    raw_comments = content.get("comments")

    if not isinstance(raw_comments, list):
        raise RuntimeError(
            "Copywriter Threads belum menghasilkan daftar comments."
        )

    if len(raw_comments) != 5:
        raise RuntimeError(
            "Threads harus memiliki tepat lima komentar. "
            f"Ditemukan: {len(raw_comments)}."
        )

    comments = []

    for index, item in enumerate(
        raw_comments,
        start=1,
    ):
        if isinstance(item, dict):
            text = str(
                item.get("text")
                or item.get("content")
                or ""
            ).strip()
        else:
            text = str(item or "").strip()

        if not text:
            raise RuntimeError(
                f"Komentar Threads nomor {index} kosong."
            )

        comments.append({
            "sequence": index,
            "text": text,
        })

    return comments


# ============================================================
# IMAGE ASSET HELPERS
# ============================================================

def _get_ready_image_asset(
    assets: list[dict],
    platform: str,
) -> dict:

    asset_platform = PLATFORM_ASSET_MAPPING.get(platform)

    if not asset_platform:
        raise RuntimeError(
            f"Mapping image asset untuk {platform} tidak tersedia."
        )

    for asset in assets:
        if asset.get("platform") != asset_platform:
            continue

        if asset.get("status") != "ready":
            continue

        if not asset.get("image_path"):
            continue

        return asset

    raise RuntimeError(
        f"Image asset {platform} tidak ditemukan atau belum ready."
    )


# ============================================================
# PUBLISHING JOB HELPERS
# ============================================================

def _existing_job_map(
    client,
    run_id: UUID,
) -> dict[str, dict]:

    response = (
        client.table("publishing_jobs")
        .select("*")
        .eq("run_id", str(run_id))
        .execute()
    )

    result = {}

    for job in response.data or []:
        platform = job.get("platform")

        if platform:
            result[platform] = job

    return result


def _build_publishing_job(
    run_id: UUID,
    platform: str,
    config: dict,
    caption: str,
    video_data: dict | None,
    assets: list[dict],
    thread_comments: list[dict] | None = None,
) -> dict:

    content_format = config.get("content_format")

    # Semua kolom JSONB wajib memiliki nilai.
    # Jangan mengirim None untuk kolom NOT NULL.
    base_job = {
        "run_id": str(run_id),
        "platform": platform,
        "caption": caption,
        "status": "pending_approval",
        "thread_comments": [],
        "thread_reply_ids": [],
        "thread_publish_state": {},
    }

    if platform == "threads":
        comments = thread_comments or []

        if len(comments) != 5:
            raise RuntimeError(
                "Threads harus memiliki lima komentar sebelum "
                "publishing job dibuat."
            )

        base_job["thread_comments"] = comments

    # VIDEO
    if content_format in VIDEO_FORMATS:
        if not video_data:
            raise RuntimeError(
                f"Video untuk {platform} tidak tersedia."
            )

        placement = str(
            config.get("placement") or ""
        ).strip().lower()

        if not placement and platform in (
            "instagram",
            "facebook",
        ):
            placement = "reels"

        return {
            **base_job,
            "media_type": "video",
            "placement": placement or None,
            "media_path": video_data["path"],
            "media_bucket": video_data["bucket"],
        }

    # IMAGE
    if content_format in IMAGE_FORMATS:
        asset = _get_ready_image_asset(
            assets,
            platform,
        )

        placement = str(
            config.get("placement") or ""
        ).strip().lower()

        if not placement and platform != "threads":
            placement = "feed"

        return {
            **base_job,
            "media_type": "image",
            "placement": placement or None,
            "media_path": asset["image_path"],
            "media_bucket": BUCKET_NAME,
        }

    # TEXT
    if content_format in TEXT_FORMATS:
        if platform != "threads":
            raise RuntimeError(
                f"Format text tanpa media belum diaktifkan untuk {platform}."
            )

        return {
            **base_job,
            "media_type": None,
            "placement": None,
            "media_path": None,
            "media_bucket": None,
        }

    raise RuntimeError(
        f"Format publikasi tidak dikenali: {content_format}"
    )


def _update_legacy_threads_job(
    client,
    existing_job: dict,
    desired_job: dict,
) -> dict:
    """
    Mengisi komentar pada job Threads lama yang belum memiliki komentar.

    Tidak mengubah job yang sudah mulai dipublikasikan.
    """

    if existing_job.get("platform") != "threads":
        return existing_job

    existing_comments = _as_list(
        existing_job.get("thread_comments")
    )

    if len(existing_comments) == 5:
        return existing_job

    if existing_job.get("platform_post_id"):
        return existing_job

    if existing_job.get("status") not in (
        "pending_approval",
        "approved",
    ):
        return existing_job

    comments = desired_job.get("thread_comments") or []

    if len(comments) != 5:
        raise RuntimeError(
            "Job Threads lama belum memiliki lima komentar yang valid."
        )

    update_data = {
        "thread_comments": comments,
        "thread_reply_ids": _as_list(
            existing_job.get("thread_reply_ids")
        ),
        "thread_publish_state": _as_dict(
            existing_job.get("thread_publish_state"),
            "thread_publish_state",
        ),
    }

    response = (
        client.table("publishing_jobs")
        .update(update_data)
        .eq("id", existing_job["id"])
        .execute()
    )

    if response.data:
        return response.data[0]

    raise RuntimeError(
        "Gagal memperbarui komentar pada publishing job Threads lama."
    )


# ============================================================
# PUBLISHING AGENT
# ============================================================

def run_publishing_agent(run_id: UUID) -> dict:
    client = db()
    publishing_task_id = None

    try:
        # 1. LOAD TASKS
        response = (
            client.table("agent_tasks")
            .select("*")
            .eq("run_id", str(run_id))
            .execute()
        )

        tasks = response.data or []

        task_by_agent = {
            task["agent_name"]: task
            for task in tasks
        }

        # 2. VALIDASI QUALITY
        quality_task = task_by_agent.get("quality")

        if (
            not quality_task
            or quality_task.get("status") != "done"
        ):
            raise RuntimeError(
                "Quality Agent belum menyelesaikan pemeriksaan."
            )

        quality_data = _as_dict(
            quality_task.get("output_data"),
            "Output Quality Agent",
        )

        if quality_data.get("decision") != "approved":
            raise RuntimeError(
                "Konten belum disetujui Quality Agent."
            )

        # 3. VALIDASI COPYWRITER
        copywriter_task = task_by_agent.get("copywriter")

        if (
            not copywriter_task
            or copywriter_task.get("status") != "done"
        ):
            raise RuntimeError(
                "Hasil Copywriter Agent belum tersedia."
            )

        copywriter_data = _as_dict(
            copywriter_task.get("output_data"),
            "Output Copywriter",
        )

        # 4. PRODUCTION REQUIREMENTS
        strategy = _get_platform_strategy(
            client,
            run_id,
        )

        required_platforms = _get_required_platforms(
            strategy,
        )

        print(
            f"Publishing requirements: {required_platforms}"
        )

        # 5. VIDEO
        video_data = _get_video_data(
            task_by_agent,
            required_platforms,
        )

        # 6. PUBLISHING TASK
        publishing_task = task_by_agent.get("publishing")

        if not publishing_task:
            raise RuntimeError(
                "Publishing task tidak ditemukan."
            )

        publishing_task_id = publishing_task["id"]

        # Jika task sudah done, jangan membuat job ulang.
        # Reuse hasil yang sudah tersimpan.
        if publishing_task.get("status") == "done":
            return {
                "agent_name": "publishing",
                "status": "done",
                "output_data": (
                    publishing_task.get("output_data") or {}
                ),
            }

        mark_task_running(
            client,
            run_id,
            publishing_task_id,
            "publishing",
        )

        # 7. IMAGE ASSETS
        assets_response = (
            client.table("image_assets")
            .select(
                "id, platform, image_path, status"
            )
            .eq("run_id", str(run_id))
            .execute()
        )

        assets = assets_response.data or []

        # 8. BUILD JOBS
        desired_jobs = {}

        for platform, config in required_platforms.items():
            content = _find_platform_content(
                copywriter_data,
                platform,
            )

            caption = _get_content_caption(
                copywriter_data,
                platform,
            )

            thread_comments = []

            if platform == "threads":
                thread_comments = _get_threads_comments(
                    content,
                )

            job = _build_publishing_job(
                run_id=run_id,
                platform=platform,
                config=config,
                caption=caption,
                video_data=video_data,
                assets=assets,
                thread_comments=thread_comments,
            )

            desired_jobs[platform] = job

        # 9. EXISTING JOBS
        existing_jobs = _existing_job_map(
            client,
            run_id,
        )

        # Perbaiki job Threads lama yang belum memiliki komentar.
        for platform, desired_job in desired_jobs.items():
            existing_job = existing_jobs.get(platform)

            if existing_job:
                existing_jobs[platform] = (
                    _update_legacy_threads_job(
                        client,
                        existing_job,
                        desired_job,
                    )
                )

        # 10. INSERT MISSING JOBS
        missing_jobs = [
            job
            for platform, job in desired_jobs.items()
            if platform not in existing_jobs
        ]

        inserted_jobs = []

        if missing_jobs:
            inserted = (
                client.table("publishing_jobs")
                .insert(missing_jobs)
                .execute()
            )

            inserted_jobs = inserted.data or []

            if len(inserted_jobs) != len(missing_jobs):
                raise RuntimeError(
                    "Tidak semua publishing jobs berhasil dibuat."
                )

        # 11. LOAD ULANG JOBS
        final_jobs = _existing_job_map(
            client,
            run_id,
        )

        missing_platform_jobs = [
            platform
            for platform in desired_jobs
            if platform not in final_jobs
        ]

        if missing_platform_jobs:
            raise RuntimeError(
                "Publishing jobs belum lengkap: "
                f"{missing_platform_jobs}"
            )

        selected_jobs = [
            final_jobs[platform]
            for platform in desired_jobs
        ]

        # 12. OUTPUT
        output_data = {
            "decision": "pending_approval",
            "message": (
                "Paket publikasi menunggu persetujuan manual."
            ),
            "production_requirements": required_platforms,
            "video": video_data,
            "jobs": selected_jobs,
            "created_job_count": len(inserted_jobs),
            "reused_existing_jobs": (
                len(selected_jobs) - len(inserted_jobs)
            ),
        }

        mark_task_done(
            client,
            publishing_task_id,
            output_data,
        )

        client.table("agent_runs").update({
            "status": "waiting_approval",
            "current_agent": "publishing",
        }).eq("id", str(run_id)).execute()

        print(
            "Publishing Agent selesai | "
            f"required_platforms={list(required_platforms.keys())} | "
            f"created_jobs={len(inserted_jobs)}"
        )

        return {
            "agent_name": "publishing",
            "status": "done",
            "output_data": output_data,
        }

    except Exception as exc:
        error_message = str(exc)

        print(
            f"Publishing Agent gagal: {error_message}"
        )

        if publishing_task_id:
            try:
                mark_task_failed(
                    client,
                    run_id,
                    "publishing",
                    error_message,
                    task_id=publishing_task_id,
                )
            except Exception as task_error:
                print(
                    "Gagal memperbarui Publishing task: "
                    f"{task_error}"
                )

        raise RuntimeError(
            f"Publishing Agent gagal: {error_message}"
        ) from exc
