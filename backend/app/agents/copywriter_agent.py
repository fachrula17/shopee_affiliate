
import json
from uuid import UUID

from app.agents.task_helpers import (
    mark_task_done,
    mark_task_failed,
    mark_task_running,
)
from app.services.database import db
from app.services.gemini_service import generate_json


def run_copywriter_agent(run_id: UUID) -> dict:
    """
    Copywriter Agent:
    1. Mengambil hasil Research Agent.
    2. Membuat caption untuk tiga platform.
    3. Menyimpan hasil ke agent_tasks.
    """

    client = db()
    task_id = None

    try:
        # Ambil hasil Research Agent
        research_response = (
            client.table("agent_tasks")
            .select("*")
            .eq("run_id", str(run_id))
            .eq("agent_name", "research")
            .eq("status", "done")
            .limit(1)
            .execute()
        )

        if not research_response.data:
            raise RuntimeError(
                "Hasil Research Agent belum tersedia."
            )

        research_data = (
            research_response.data[0]["output_data"]
        )

        # Ambil task Copywriter
        copywriter_response = (
            client.table("agent_tasks")
            .select("*")
            .eq("run_id", str(run_id))
            .eq("agent_name", "copywriter")
            .limit(1)
            .execute()
        )

        if not copywriter_response.data:
            raise RuntimeError(
                "Copywriter task tidak ditemukan."
            )

        task = copywriter_response.data[0]
        task_id = task["id"]

        # Tandai sedang berjalan
        mark_task_running(client, run_id, task_id, "copywriter")

        prompt = f"""
Kamu adalah Copywriter Agent untuk konten
Shopee Affiliate.

Gunakan hasil riset produk berikut:

{json.dumps(research_data, ensure_ascii=False)}

Buat konten untuk tiga platform:

1. Facebook
2. Instagram
3. Threads

Ketentuan:
- Gunakan bahasa Indonesia yang natural.
- Buat tulisan menarik tetapi tidak berlebihan.
- Gunakan hanya fakta yang tersedia dalam riset.
- Jangan mengarang spesifikasi atau manfaat.
- Jangan menjanjikan hasil tertentu.
- Jangan membuat klaim kesehatan.
- Jangan menyebut harga pasti jika tidak tersedia.
- Hindari klaim seperti termurah, terbaik, atau nomor satu
  tanpa bukti.
- Buat CTA yang sopan dan tidak memaksa.
- Jangan mengarang link affiliate.
- Khusus platform Threads, gabungkan caption dan CTA agar tetap ringkas (maksimal 480 karakter).

Keluarkan JSON valid dengan struktur:

{{
  "facebook": {{
    "title": "",
    "caption": "",
    "cta": ""
  }},
  "instagram": {{
    "title": "",
    "caption": "",
    "cta": ""
  }},
  "threads": {{
    "title": "",
    "caption": "",
    "cta": ""
  }},
  "hashtags": []
}}
"""

        system_instruction = """
Kamu adalah copywriter profesional yang jujur.
Jangan mengarang informasi produk.
Hasil harus berupa JSON valid tanpa markdown.
"""

        content_data = generate_json(
            prompt=prompt,
            system_instruction=system_instruction
        )

        if not isinstance(content_data, dict):
            raise RuntimeError("Output Copywriter Agent harus berupa objek JSON.")

        # Simpan hasil Copywriter
        mark_task_done(client, task_id, content_data)

        return {
            "agent_name": "copywriter",
            "status": "done",
            "output_data": content_data
        }

    except Exception as e:
        mark_task_failed(client, run_id, "copywriter", str(e), task_id=task_id)
        raise RuntimeError(
            f"Copywriter Agent gagal: {str(e)}"
        ) from e
