
from datetime import datetime, timezone
from uuid import UUID

from fastapi import HTTPException

from app.schemas.agent_schema import AgentName


# Urutan kerja agent dalam virtual office
AGENT_WORKFLOW: list[AgentName] = [
    "research",
    "content_analyze",
    "copywriter",
    "design",
    "video",
    "quality",
    "publishing",
]


def create_agent_run(product_id: UUID) -> dict:
    """
    Membuat sesi pekerjaan baru dan daftar tugas
    agent secara berurutan.
    """

    from app.services.database import db

    client = db()

    try:
        # Pastikan produk tersedia
        product_response = (
            client.table("products")
            .select("id")
            .eq("id", str(product_id))
            .limit(1)
            .execute()
        )

        if not product_response.data:
            raise HTTPException(
                status_code=404,
                detail="Produk tidak ditemukan."
            )

        # Buat agent run
        run_response = (
            client.table("agent_runs")
            .insert({
                "product_id": str(product_id),
                "status": "queued",
                "current_agent": "research",
                "created_at": datetime.now(
                    timezone.utc
                ).isoformat(),
            })
            .execute()
        )

        if not run_response.data:
            raise RuntimeError(
                "Gagal membuat agent run."
            )

        run = run_response.data[0]
        run_id = run["id"]

        # Buat daftar tugas agent
        tasks = []

        for sequence, agent_name in enumerate(
            AGENT_WORKFLOW,
            start=1
        ):
            tasks.append({
                "run_id": run_id,
                "agent_name": agent_name,
                "sequence": sequence,
                "status": "queued",
                "input_data": {},
                "output_data": {},
            })

        task_response = (
            client.table("agent_tasks")
            .insert(tasks)
            .execute()
        )

        if not task_response.data:
            raise RuntimeError(
                "Gagal membuat daftar agent tasks."
            )

        return {
            "run": run,
            "tasks": task_response.data,
        }

    except HTTPException:
        raise

    except Exception as e:
        raise RuntimeError(
            f"Gagal membuat agent run: {str(e)}"
        ) from e
