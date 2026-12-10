
import json
from uuid import UUID

from app.services.database import db
from app.services.gemini_service import generate_text


def run_video_agent(run_id: UUID) -> dict:
    """
    Video Agent:
    1. Membaca hasil Research.
    2. Membaca hasil Copywriter.
    3. Membaca hasil Design.
    4. Membuat storyboard video.
    5. Menyimpan hasil ke agent_tasks.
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

        required_agents = ["research", "copywriter", "design"]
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

        video_task = next(
            (
                item for item in tasks
                if item["agent_name"] == "video"
            ),
            None
        )

        if not video_task:
            raise RuntimeError("Video task tidak ditemukan.")

        client.table("agent_tasks").update({
            "status": "running"
        }).eq("id", video_task["id"]).execute()

        client.table("agent_runs").update({
            "status": "running",
            "current_agent": "video"
        }).eq("id", str(run_id)).execute()

        prompt = f"""
Kamu adalah Video Agent untuk sistem
Shopee Affiliate Content Assistant.

HASIL RESEARCH:
{json.dumps(agent_results["research"], ensure_ascii=False)}

HASIL COPYWRITER:
{json.dumps(agent_results["copywriter"], ensure_ascii=False)}

HASIL DESIGN:
{json.dumps(agent_results["design"], ensure_ascii=False)}

Buat storyboard video promosi produk berdurasi
20 sampai 30 detik.

Buat 4 sampai 6 scene.

Ketentuan:
- Gunakan bahasa Indonesia.
- Gunakan hanya fakta yang tersedia.
- Jangan membuat klaim produk yang tidak terbukti.
- Jangan membuat harga atau diskon fiktif.
- Jangan mengarang testimoni.
- Setiap scene memiliki teks singkat.
- Video harus dapat dibuat menggunakan gambar,
  teks, transisi, dan template lokal.
- Jangan memerlukan AI video berbayar.

Keluarkan JSON valid:

{{
  "video_title": "",
  "duration_seconds": 25,
  "aspect_ratio": "9:16",
  "scenes": [
    {{
      "scene_number": 1,
      "duration_seconds": 5,
      "visual_description": "",
      "text_overlay": "",
      "transition": ""
    }}
  ],
  "background_music": {{
    "required": false,
    "note": "Gunakan audio yang memiliki izin penggunaan."
  }},
  "closing_cta": ""
}}
"""

        system_instruction = """
Kamu adalah video producer profesional.
Buat storyboard yang realistis untuk diproses
dengan FFmpeg dan template lokal.
Jangan mengarang informasi produk.
Keluarkan JSON valid tanpa markdown.
"""

        result = generate_text(
            prompt=prompt,
            system_instruction=system_instruction
        )

        video_data = json.loads(result)

        client.table("agent_tasks").update({
            "status": "done",
            "output_data": video_data
        }).eq("id", video_task["id"]).execute()

        return {
            "agent_name": "video",
            "status": "done",
            "output_data": video_data
        }

    except Exception as e:
        raise RuntimeError(
            f"Video Agent gagal: {str(e)}"
        ) from e
