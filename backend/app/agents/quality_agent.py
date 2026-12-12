
import json
from uuid import UUID

from app.agents.task_helpers import (
    mark_task_done,
    mark_task_failed,
    mark_task_running,
)
from app.services.database import db
from app.services.gemini_service import generate_json


def run_quality_agent(run_id: UUID) -> dict:
    """
    Quality Agent:
    1. Membaca hasil empat agent sebelumnya.
    2. Memeriksa konsistensi dan klaim.
    3. Memberikan keputusan review.
    4. Menyimpan hasil ke agent_tasks.
    """

    client = db()
    quality_task_id = None

    try:
        response = (
            client.table("agent_tasks")
            .select("*")
            .eq("run_id", str(run_id))
            .execute()
        )

        tasks = response.data or []

        required_agents = [
            "research",
            "copywriter",
            "design",
            "video"
        ]

        agent_results = {}

        for agent_name in required_agents:
            task = next(
                (
                    item for item in tasks
                    if item["agent_name"] == agent_name
                    and item["status"] == "done"
                ),
                None
            )

            if not task:
                raise RuntimeError(
                    f"Hasil {agent_name} belum tersedia."
                )

            agent_results[agent_name] = task["output_data"]

        quality_task = next(
            (
                item for item in tasks
                if item["agent_name"] == "quality"
            ),
            None
        )

        if not quality_task:
            raise RuntimeError(
                "Quality task tidak ditemukan."
            )

        quality_task_id = quality_task["id"]
        mark_task_running(client, run_id, quality_task_id, "quality")

        prompt = f"""
Kamu adalah Quality Assurance Agent.

Periksa seluruh hasil pekerjaan terutama hasil Design Agent dan Video Agent serta kesesuaiannya dengan Research dan Copywriter:

{json.dumps(agent_results, ensure_ascii=False)}

Lakukan pemeriksaan ketat:

1. Design Agent: apakah seluruh desain (Facebook, Instagram, Threads) konsisten dengan fakta riset dan tidak memuat klaim/harga fiktif?
2. Video Agent: apakah storyboard berdurasi 30 detik, punya hook penasaran di awal, dan tidak hard-selling?
3. Copywriter Agent: apakah copy Threads, Instagram Reels/Story, dan Facebook sudah storytelling soft-selling tanpa memaksa jualan?
4. Apakah ada spesifikasi, rating, harga, atau manfaat fiktif?
5. Apakah konten Facebook, Instagram, dan Threads tersedia lengkap?

Jangan menganggap informasi yang tidak tersedia
sebagai fakta.

Berikan keputusan:
- approved: layak masuk tahap persiapan publikasi.
- needs_revision: perlu diperbaiki.

Keluarkan JSON valid:

{{
  "decision": "approved",
  "score": 0,
  "summary": "",
  "design_check": "",
  "video_check": "",
  "issues": [],
  "recommendations": [],
  "platform_checks": {{
    "facebook": "",
    "instagram": "",
    "threads": ""
  }}
}}
"""

        system_instruction = """
Kamu adalah Quality Assurance yang kritis
dan mengutamakan keakuratan informasi.
Jangan meloloskan klaim yang tidak didukung.
Keputusan harus berdasarkan data yang tersedia.
Keluarkan JSON valid tanpa markdown.
"""

        quality_data = generate_json(
            prompt=prompt,
            system_instruction=system_instruction
        )

        if not isinstance(quality_data, dict) or quality_data.get("decision") not in [
            "approved",
            "needs_revision"
        ]:
            raise RuntimeError(
                "Keputusan Quality Agent tidak valid."
            )

        mark_task_done(client, quality_task_id, quality_data)

        return {
            "agent_name": "quality",
            "status": "done",
            "output_data": quality_data
        }

    except Exception as e:
        mark_task_failed(client, run_id, "quality", str(e), task_id=quality_task_id)
        raise RuntimeError(
            f"Quality Agent gagal: {str(e)}"
        ) from e
