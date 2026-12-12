
import json
from uuid import UUID

from app.agents.task_helpers import (
    mark_task_done,
    mark_task_failed,
    mark_task_running,
)
from app.services.database import db
from app.services.gemini_service import generate_json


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
    video_task_id = None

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

        video_task_id = video_task["id"]
        mark_task_running(client, run_id, video_task_id, "video")

        prompt = f"""
Kamu adalah Video Agent untuk sistem Shopee Affiliate Content Assistant.

HASIL RESEARCH:
{json.dumps(agent_results["research"], ensure_ascii=False)}

HASIL COPYWRITER (termasuk video_brief soft-selling):
{json.dumps(agent_results["copywriter"], ensure_ascii=False)}

HASIL DESIGN:
{json.dumps(agent_results["design"], ensure_ascii=False)}

Buat 1 storyboard video promosi vertikal (9:16) berdurasi TEPAT 30 detik yang memancing rasa penasaran calon customer terlebih dahulu (storytelling & soft-selling, bukan langsung jualan).

Buat tepat 5 sampai 6 scene dengan total durasi tepat 30 detik:
- Scene 1 (3-4 detik): Hook penasaran / masalah relatable tanpa langsung menyebut jualan.
- Scene 2-4: Storytelling ringan dan detail visual produk berdasarkan fakta terverifikasi.
- Scene 5-6: Soft CTA yang mengajak penonton cek detail produk jika penasaran.

Ketentuan:
- duration_seconds wajib 30 dan jumlah durasi seluruh scenes wajib 30.
- Gunakan bahasa Indonesia yang natural dan ikuti sudut pandang persona pria dari Copywriter ("istriku" untuk produk wanita dewasa, "anakku" untuk produk anak perempuan, dan "saya" untuk produk pria/unisex).
- Gunakan hanya fakta yang tersedia; jangan mengarang spesifikasi, harga, diskon, atau testimoni.
- Video harus dapat diproduksi dengan gambar, teks, transisi, dan template lokal.

Keluarkan JSON valid:

{{
  "video_title": "",
  "duration_seconds": 30,
  "aspect_ratio": "9:16",
  "hook_opening": "",
  "scenes": [
    {{
      "scene_number": 1,
      "duration_seconds": 5,
      "visual_description": "",
      "text_overlay": "",
      "voiceover_or_subtitle": "",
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

        video_data = generate_json(
            prompt=prompt,
            system_instruction=system_instruction
        )

        if not isinstance(video_data, dict):
            raise RuntimeError("Output Video Agent harus berupa objek JSON.")

        mark_task_done(client, video_task_id, video_data)

        return {
            "agent_name": "video",
            "status": "done",
            "output_data": video_data
        }

    except Exception as e:
        mark_task_failed(client, run_id, "video", str(e), task_id=video_task_id)
        raise RuntimeError(
            f"Video Agent gagal: {str(e)}"
        ) from e
