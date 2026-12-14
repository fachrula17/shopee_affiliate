
from uuid import UUID

from app.agents.task_helpers import (
    mark_task_done,
    mark_task_failed,
    mark_task_running,
)
from app.services.database import db
from app.services.image_storage import BUCKET_NAME


def _get_video_path(video_data: dict) -> str:
    """Mengambil path MP4 dari output Video Agent."""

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
            "Path video MP4 tidak ditemukan pada output Video Agent."
        )

    return str(video_path)


def run_publishing_agent(run_id: UUID) -> dict:
    """
    Publishing Agent:
    1. Memeriksa hasil Quality Agent.
    2. Mengambil caption Copywriter.
    3. Mengambil video MP4 hasil Video Agent.
    4. Membuat antrean Instagram Reels.
    5. Membuat antrean Facebook Reels.
    6. Membuat antrean gambar Threads.
    7. Menunggu persetujuan manual melalui Telegram.
    """

    client = db()
    publishing_task_id = None

    try:
        response = (
            client.table("agent_tasks")
            .select("*")
            .eq("run_id", str(run_id))
            .execute()
        )

        tasks = response.data or []

        # ==========================================
        # 1. VALIDASI QUALITY AGENT
        # ==========================================

        quality_task = next(
            (
                task for task in tasks
                if task["agent_name"] == "quality"
                and task["status"] == "done"
            ),
            None,
        )

        if not quality_task:
            raise RuntimeError(
                "Quality Agent belum menyelesaikan pemeriksaan."
            )

        quality_data = quality_task.get("output_data") or {}

        if quality_data.get("decision") != "approved":
            raise RuntimeError(
                "Konten belum disetujui Quality Agent."
            )

        # ==========================================
        # 2. VALIDASI COPYWRITER
        # ==========================================

        copywriter_task = next(
            (
                task for task in tasks
                if task["agent_name"] == "copywriter"
                and task["status"] == "done"
            ),
            None,
        )

        if not copywriter_task:
            raise RuntimeError(
                "Hasil Copywriter Agent belum tersedia."
            )

        copywriter_data = (
            copywriter_task.get("output_data") or {}
        )

        # ==========================================
        # 3. VALIDASI VIDEO AGENT
        # ==========================================

        video_task = next(
            (
                task for task in tasks
                if task["agent_name"] == "video"
                and task["status"] == "done"
            ),
            None,
        )

        if not video_task:
            raise RuntimeError(
                "Video Agent belum menyelesaikan pembuatan video."
            )

        video_data = video_task.get("output_data") or {}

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

        # ==========================================
        # 4. VALIDASI PUBLISHING TASK
        # ==========================================

        publishing_task = next(
            (
                task for task in tasks
                if task["agent_name"] == "publishing"
            ),
            None,
        )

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

        # ==========================================
        # 5. AMBIL IMAGE ASSETS THREADS
        # ==========================================

        assets_response = (
            client.table("image_assets")
            .select("id, platform, image_path, status")
            .eq("run_id", str(run_id))
            .execute()
        )

        assets = assets_response.data or []

        asset_lookup = {
            asset["platform"]: asset
            for asset in assets
        }

        threads_asset = asset_lookup.get("threads")

        if not threads_asset:
            raise RuntimeError(
                "Image asset Threads tidak ditemukan."
            )

        if threads_asset.get("status") != "ready":
            raise RuntimeError(
                "Image asset Threads belum ready."
            )

        threads_image_path = threads_asset.get("image_path")

        if not threads_image_path:
            raise RuntimeError(
                "Image path Threads masih kosong."
            )

        # ==========================================
        # 6. SIAPKAN CAPTION INSTAGRAM
        # ==========================================

        instagram_content = (
            copywriter_data.get("instagram_reels")
            or copywriter_data.get("instagram")
            or copywriter_data.get("instagram_story")
        )

        if not instagram_content:
            raise RuntimeError(
                "Konten Instagram Reels tidak tersedia."
            )

        instagram_caption = str(
            instagram_content.get("caption") or ""
        ).strip()

        instagram_cta = str(
            instagram_content.get("cta") or ""
        ).strip()

        if not instagram_caption:
            raise RuntimeError(
                "Caption Instagram masih kosong."
            )

        if instagram_cta:
            instagram_caption += "\n\n" + instagram_cta

        # ==========================================
        # 7. SIAPKAN CAPTION FACEBOOK
        # ==========================================

        facebook_content = copywriter_data.get("facebook")

        if not facebook_content:
            raise RuntimeError(
                "Konten Facebook Reels tidak tersedia."
            )

        facebook_caption = str(
            facebook_content.get("caption") or ""
        ).strip()

        facebook_cta = str(
            facebook_content.get("cta") or ""
        ).strip()

        if not facebook_caption:
            raise RuntimeError(
                "Caption Facebook masih kosong."
            )

        if facebook_cta:
            facebook_caption += "\n\n" + facebook_cta

        # ==========================================
        # 8. SIAPKAN CAPTION THREADS
        # ==========================================

        threads_content = (
            copywriter_data.get("threads")
        )

        if not threads_content:
            raise RuntimeError(
                "Konten Threads tidak tersedia."
            )

        threads_caption = str(
            threads_content.get("caption") or ""
        ).strip()

        threads_cta = str(
            threads_content.get("cta") or ""
        ).strip()

        if not threads_caption:
            raise RuntimeError(
                "Caption Threads masih kosong."
            )

        if threads_cta:
            threads_caption += "\n\n" + threads_cta

        # ==========================================
        # 9. BUAT PUBLISHING JOBS
        # ==========================================

        jobs = [
            {
                "run_id": str(run_id),
                "platform": "instagram",
                "media_type": "video",
                "placement": "reels",
                "media_path": video_path,
                "media_bucket": video_bucket,
                "caption": instagram_caption,
                "status": "pending_approval",
            },
            {
                "run_id": str(run_id),
                "platform": "facebook",
                "media_type": "video",
                "placement": "reels",
                "media_path": video_path,
                "media_bucket": video_bucket,
                "caption": facebook_caption,
                "status": "pending_approval",
            },
            {
                "run_id": str(run_id),
                "platform": "threads",
                "media_type": "image",
                "media_path": threads_image_path,
                "media_bucket": BUCKET_NAME,
                "caption": threads_caption,
                "status": "pending_approval",
            },
        ]

        inserted = (
            client.table("publishing_jobs")
            .insert(jobs)
            .execute()
        )

        if not inserted.data:
            raise RuntimeError(
                "Gagal membuat antrean publikasi."
            )

        # ==========================================
        # 10. SIMPAN OUTPUT PUBLISHING AGENT
        # ==========================================

        output_data = {
            "decision": "pending_approval",
            "message": (
                "Paket publikasi menunggu persetujuan manual."
            ),
            "video": {
                "path": video_path,
                "bucket": video_bucket,
                "mime_type": video_mime_type,
            },
            "jobs": inserted.data,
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

        return {
            "agent_name": "publishing",
            "status": "done",
            "output_data": output_data,
        }

    except Exception as e:

        mark_task_failed(
            client,
            run_id,
            "publishing",
            str(e),
            task_id=publishing_task_id,
        )

        raise RuntimeError(
            f"Publishing Agent gagal: {str(e)}"
        ) from e
