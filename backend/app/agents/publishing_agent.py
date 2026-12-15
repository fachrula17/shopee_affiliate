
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
    """
    Menggabungkan alias platform menjadi satu platform publikasi.

    Prioritas Instagram:
    1. instagram
    2. instagram_story
    3. instagram_reels
    4. ig

    Hanya satu job Instagram dibuat per run.
    """

    if not isinstance(strategy, dict):
        raise RuntimeError(
            "platform_strategy harus berupa JSON object."
        )

    supported_formats = (
        VIDEO_FORMATS
        | IMAGE_FORMATS
        | CAROUSEL_FORMATS
        | TEXT_FORMATS
    )

    platform_priority = {
        "facebook": [
            "facebook",
            "fb",
            "facebook_reels",
        ],
        "instagram": [
            "instagram",
            "instagram_story",
            "instagram_reels",
            "ig",
        ],
        "threads": [
            "threads",
        ],
    }

    # Simpan konfigurasi berdasarkan nama asli platform.
    grouped = {}

    for raw_platform, config in strategy.items():
        original_name = str(
            raw_platform or ""
        ).strip().lower()

        platform = _normalize_platform(original_name)

        if not platform:
            continue

        if not isinstance(config, dict):
            continue

        grouped.setdefault(platform, {})[
            original_name
        ] = config

    result = {}

    # Pilih satu konfigurasi berdasarkan prioritas.
    for platform, aliases in platform_priority.items():
        candidates = grouped.get(platform, {})

        selected_config = None
        selected_alias = None

        for alias in aliases:
            if alias in candidates:
                selected_config = candidates[alias]
                selected_alias = alias
                break

        if selected_config is None:
            continue

        content_format = _normalize_content_format(
            selected_config.get("content_format")
            or selected_config.get("format")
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
            **selected_config,
            "content_format": content_format,
            "source_platform": selected_alias,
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
    Mengambil dan menormalisasi tepat lima komentar Copywriter.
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

    for index, item in enumerate(raw_comments, start=1):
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


def _validate_stored_threads_comments(value) -> list[dict]:
    """
    Memvalidasi komentar yang sudah tersimpan di database.
    Tidak menganggap lima item otomatis valid.
    """

    if not isinstance(value, list) or len(value) != 5:
        raise RuntimeError(
            "Job Threads harus memiliki tepat lima komentar."
        )

    normalized = []

    for index, item in enumerate(value, start=1):
        if not isinstance(item, dict):
            raise RuntimeError(
                f"Format komentar Threads nomor {index} tidak valid."
            )

        text = str(
            item.get("text")
            or item.get("content")
            or ""
        ).strip()

        if not text:
            raise RuntimeError(
                f"Komentar Threads nomor {index} kosong."
            )

        normalized.append({
            "sequence": index,
            "text": text,
        })

    return normalized


def _has_valid_threads_comments(value) -> bool:
    try:
        _validate_stored_threads_comments(value)
        return True
    except RuntimeError:
        return False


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
            if platform in result:
                raise RuntimeError(
                    f"Ditemukan lebih dari satu publishing job "
                    f"untuk platform {platform}."
                )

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
        comments = _validate_stored_threads_comments(
            thread_comments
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


def _is_threads_job_safe_to_repair(existing_job: dict) -> bool:
    """
    Hanya memperbaiki job yang belum mulai dipublikasikan.
    """

    if existing_job.get("platform") != "threads":
        return False

    if existing_job.get("platform_post_id"):
        return False

    status = str(
        existing_job.get("status") or ""
    ).strip().lower()

    if status not in (
        "pending_approval",
        "approved",
    ):
        return False

    publish_state = _as_dict(
        existing_job.get("thread_publish_state"),
        "thread_publish_state",
    )

    if publish_state.get("main_publish_started"):
        return False

    if publish_state.get("main_post_id"):
        return False

    if publish_state.get("main_published"):
        return False

    if publish_state.get("published"):
        return False

    reply_ids = _as_list(
        existing_job.get("thread_reply_ids")
    )

    if any(reply_ids):
        return False

    return True


def _update_legacy_threads_job(
    client,
    existing_job: dict,
    desired_job: dict,
) -> dict:
    """
    Memperbaiki komentar job Threads lama yang belum mulai dipublikasikan.
    Status approval tetap dipertahankan.
    """

    if existing_job.get("platform") != "threads":
        return existing_job

    if _has_valid_threads_comments(
        existing_job.get("thread_comments")
    ):
        return existing_job

    if not _is_threads_job_safe_to_repair(existing_job):
        raise RuntimeError(
            "Job Threads memiliki komentar tidak valid, tetapi "
            "tidak aman diperbaiki karena publikasi mungkin sudah dimulai. "
            f"Job ID: {existing_job.get('id')}."
        )

    comments = _validate_stored_threads_comments(
        desired_job.get("thread_comments")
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
        updated_job = response.data[0]

        if not _has_valid_threads_comments(
            updated_job.get("thread_comments")
        ):
            raise RuntimeError(
                "Update komentar Threads berhasil dipanggil, "
                "tetapi hasil database belum memiliki lima komentar. "
                f"Job ID: {existing_job.get('id')}."
            )

        return updated_job

    raise RuntimeError(
        "Gagal memperbarui komentar pada publishing job Threads lama."
    )


def _verify_and_repair_final_jobs(
    client,
    final_jobs: dict[str, dict],
    desired_jobs: dict[str, dict],
) -> dict[str, dict]:
    """
    Verifikasi ulang data dari database setelah insert/update.
    Memperbaiki job Threads yang masih kosong jika aman.
    """

    for platform, desired_job in desired_jobs.items():
        job = final_jobs.get(platform)

        if not job:
            raise RuntimeError(
                f"Publishing job {platform} tidak ditemukan."
            )

        if platform != "threads":
            continue

        if not _has_valid_threads_comments(
            job.get("thread_comments")
        ):
            job = _update_legacy_threads_job(
                client,
                job,
                desired_job,
            )

            final_jobs[platform] = job

        _validate_stored_threads_comments(
            job.get("thread_comments")
        )

    return final_jobs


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

            if platform == "threads":
                _validate_stored_threads_comments(
                    job.get("thread_comments")
                )

            desired_jobs[platform] = job

        # 9. EXISTING JOBS
        existing_jobs = _existing_job_map(
            client,
            run_id,
        )

        for platform, desired_job in desired_jobs.items():
            existing_job = existing_jobs.get(platform)

            if not existing_job:
                continue

            if platform == "threads":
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

            for inserted_job in inserted_jobs:
                if inserted_job.get("platform") != "threads":
                    continue

                if not _has_valid_threads_comments(
                    inserted_job.get("thread_comments")
                ):
                    print(
                        "PERINGATAN: Komentar Threads tidak terlihat "
                        "pada hasil INSERT. Akan diverifikasi ulang "
                        "dari database."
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

        # 12. VERIFIKASI DAN REPAIR DARI DATABASE
        final_jobs = _verify_and_repair_final_jobs(
            client,
            final_jobs,
            desired_jobs,
        )

        selected_jobs = [
            final_jobs[platform]
            for platform in desired_jobs
        ]

        # 13. OUTPUT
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
            f"created_jobs={len(inserted_jobs)} | "
            "Threads comments validated"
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
