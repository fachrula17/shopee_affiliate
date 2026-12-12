
from uuid import UUID

from app.agents.task_helpers import (
    mark_task_done,
    mark_task_failed,
    mark_task_running,
)
from app.services.database import db


def run_publishing_agent(run_id: UUID) -> dict:
    """
    Publishing Agent:
    1. Memeriksa hasil Quality Agent.
    2. Mengambil caption dari Copywriter.
    3. Membuat antrean publikasi untuk tiga platform.
    4. Menunggu persetujuan manual.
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

        quality_task = next(
            (
                task for task in tasks
                if task["agent_name"] == "quality"
                and task["status"] == "done"
            ),
            None
        )

        if not quality_task:
            raise RuntimeError(
                "Quality Agent belum menyelesaikan pemeriksaan."
            )

        quality_data = quality_task["output_data"]

        if quality_data.get("decision") != "approved":
            raise RuntimeError(
                "Konten belum disetujui Quality Agent. "
                "Perbaiki konten sebelum menyiapkan publikasi."
            )

        copywriter_task = next(
            (
                task for task in tasks
                if task["agent_name"] == "copywriter"
                and task["status"] == "done"
            ),
            None
        )

        if not copywriter_task:
            raise RuntimeError(
                "Hasil Copywriter Agent belum tersedia."
            )

        copywriter_data = copywriter_task["output_data"]

        publishing_task = next(
            (
                task for task in tasks
                if task["agent_name"] == "publishing"
            ),
            None
        )

        if not publishing_task:
            raise RuntimeError(
                "Publishing task tidak ditemukan."
            )

        publishing_task_id = publishing_task["id"]
        mark_task_running(client, run_id, publishing_task_id, "publishing")

        
        # Mapping platform publishing ke image_assets
        platform_asset_mapping = {
            "facebook": "facebook",
            "instagram": "instagram_story",
            "threads": "threads"
        }

        # Ambil aset desain untuk run ini
        assets_response = (
            client.table("image_assets")
            .select("id, platform, image_path, status")
            .eq("run_id", str(run_id))
            .execute()
        )

        assets = assets_response.data or []

        # Buat lookup berdasarkan platform
        asset_lookup = {
            asset["platform"]: asset
            for asset in assets
        }

        platforms = [
            "facebook",
            "instagram",
            "threads"
        ]

        jobs = []

        for platform in platforms:
            content = copywriter_data.get(platform)
            if not content and platform == "instagram":
                content = (
                    copywriter_data.get("instagram_story")
                    or copywriter_data.get("instagram_reels")
                )

            if not content:
                raise RuntimeError(
                    f"Konten {platform} tidak tersedia."
                )

            caption = content.get("caption", "").strip()
            cta = content.get("cta", "").strip()

            if not caption:
                raise RuntimeError(
                    f"Caption {platform} masih kosong."
                )

            # Cari aset gambar yang sesuai platform
            asset_platform = platform_asset_mapping[platform]
            asset = asset_lookup.get(asset_platform)

            if not asset:
                raise RuntimeError(
                    f"Image asset {asset_platform} tidak ditemukan."
                )

            if asset.get("status") != "ready":
                raise RuntimeError(
                    f"Image asset {asset_platform} belum ready."
                )

            media_path = asset.get("image_path")

            if not media_path:
                raise RuntimeError(
                    f"Image path {asset_platform} masih kosong."
                )

            full_caption = caption

            if cta:
                full_caption += "\n\n" + cta

            jobs.append({
                "run_id": str(run_id),
                "platform": platform,
                "media_type": "image",
                "media_path": media_path,
                "caption": full_caption,
                "status": "pending_approval"
            })

        inserted = (
            client.table("publishing_jobs")
            .insert(jobs)
            .execute()
        )

        if not inserted.data:
            raise RuntimeError(
                "Gagal membuat antrean publikasi."
            )

        output_data = {
            "decision": "pending_approval",
            "message": "Paket publikasi menunggu persetujuan manual.",
            "jobs": inserted.data
        }

        mark_task_done(client, publishing_task_id, output_data)

        client.table("agent_runs").update({
            "status": "waiting_approval",
            "current_agent": "publishing"
        }).eq("id", str(run_id)).execute()

        return {
            "agent_name": "publishing",
            "status": "done",
            "output_data": output_data
        }

    except Exception as e:
        mark_task_failed(client, run_id, "publishing", str(e), task_id=publishing_task_id)
        raise RuntimeError(
            f"Publishing Agent gagal: {str(e)}"
        ) from e
