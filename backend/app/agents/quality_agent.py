
import json
from uuid import UUID

from app.services.database import db
from app.services.gemini_service import generate_text


def run_quality_agent(run_id: UUID) -> dict:
    """
    Quality Agent:
    1. Membaca hasil empat agent sebelumnya.
    2. Memeriksa konsistensi dan klaim.
    3. Memberikan keputusan review.
    4. Menyimpan hasil ke agent_tasks.
    """

    client = db()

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

        client.table("agent_tasks").update({
            "status": "running"
        }).eq("id", quality_task["id"]).execute()

        client.table("agent_runs").update({
            "status": "running",
            "current_agent": "quality"
        }).eq("id", str(run_id)).execute()

        prompt = f"""
Kamu adalah Quality Assurance Agent.

Periksa hasil pekerjaan berikut:

{json.dumps(agent_results, ensure_ascii=False)}

Lakukan pemeriksaan:

1. Apakah caption sesuai data riset?
2. Apakah ada spesifikasi atau manfaat fiktif?
3. Apakah ada klaim berlebihan?
4. Apakah desain konsisten dengan informasi produk?
5. Apakah storyboard mudah diproduksi?
6. Apakah konten Facebook, Instagram, dan Threads tersedia?
7. Apakah ada informasi penting yang belum tersedia?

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

        result = generate_text(
            prompt=prompt,
            system_instruction=system_instruction
        )

        quality_data = json.loads(result)

        if quality_data.get("decision") not in [
            "approved",
            "needs_revision"
        ]:
            raise RuntimeError(
                "Keputusan Quality Agent tidak valid."
            )

        client.table("agent_tasks").update({
            "status": "done",
            "output_data": quality_data
        }).eq("id", quality_task["id"]).execute()

        return {
            "agent_name": "quality",
            "status": "done",
            "output_data": quality_data
        }

    except Exception as e:
        raise RuntimeError(
            f"Quality Agent gagal: {str(e)}"
        ) from e
