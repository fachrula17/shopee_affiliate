
import json
from uuid import UUID

from fastapi import HTTPException

from app.services.database import db
from app.services.gemini_service import generate_text


def run_research_agent(product_id: UUID) -> dict:
    """
    Research Agent:
    1. Mengambil data produk dari Supabase.
    2. Menganalisis informasi produk dengan Gemini.
    3. Menghasilkan ringkasan untuk Copywriter Agent.
    """

    client = db()

    try:
        response = (
            client.table("products")
            .select("*")
            .eq("id", str(product_id))
            .limit(1)
            .execute()
        )

        if not response.data:
            raise HTTPException(
                status_code=404,
                detail="Produk tidak ditemukan."
            )

        product = response.data[0]

        prompt = f"""
Kamu adalah Research Agent untuk sistem
Shopee Affiliate Content Assistant.

Analisis informasi produk berikut:

{json.dumps(product, ensure_ascii=False, default=str)}

Tugas:
1. Identifikasi nama dan kategori produk.
2. Ringkas informasi yang benar-benar tersedia.
3. Identifikasi manfaat berdasarkan data yang tersedia.
4. Catat informasi yang belum tersedia.
5. Jangan mengarang spesifikasi, harga, atau klaim.
6. Jangan membuat klaim kesehatan atau hasil yang tidak terbukti.
7. Tandai harga sebagai harga referensi yang dapat berubah.

Berikan hasil dalam format JSON:

{{
  "product_name": "",
  "category": "",
  "product_summary": "",
  "verified_information": [],
  "potential_benefits": [],
  "missing_information": [],
  "claim_warnings": []
}}
"""

        system_instruction = """
Kamu adalah analis produk yang teliti.
Gunakan hanya informasi yang tersedia.
Jangan mengarang fakta atau spesifikasi.
Keluarkan JSON yang valid tanpa markdown.
"""

        result = generate_text(
            prompt=prompt,
            system_instruction=system_instruction
        )

        try:
            research_data = json.loads(result)
        except json.JSONDecodeError as e:
            raise RuntimeError(
                "Gemini menghasilkan format JSON yang tidak valid."
            ) from e

        return {
            "agent_name": "research",
            "status": "done",
            "product_id": str(product_id),
            "output_data": research_data
        }

    except HTTPException:
        raise

    except Exception as e:
        raise RuntimeError(
            f"Research Agent gagal: {str(e)}"
        ) from e


def save_research_result(
    run_id: UUID,
    product_id: UUID
) -> dict:
    """
    Menjalankan Research Agent dan menyimpan
    hasilnya ke agent_tasks.
    """

    client = db()

    try:
        # Cari task Research berdasarkan run_id
        task_response = (
            client.table("agent_tasks")
            .select("*")
            .eq("run_id", str(run_id))
            .eq("agent_name", "research")
            .limit(1)
            .execute()
        )

        if not task_response.data:
            raise HTTPException(
                status_code=404,
                detail="Research task tidak ditemukan."
            )

        task = task_response.data[0]

        # Tandai task sedang berjalan
        client.table("agent_tasks").update({
            "status": "running"
        }).eq("id", task["id"]).execute()

        client.table("agent_runs").update({
            "status": "running",
            "current_agent": "research"
        }).eq("id", str(run_id)).execute()

        try:
            # Jalankan Research Agent
            result = run_research_agent(product_id)

            # Simpan hasil
            client.table("agent_tasks").update({
                "status": "done",
                "output_data": result["output_data"]
            }).eq("id", task["id"]).execute()

            return result

        except Exception as e:
            client.table("agent_tasks").update({
                "status": "failed",
                "error_message": str(e)
            }).eq("id", task["id"]).execute()

            raise

    except Exception as e:
        raise RuntimeError(
            f"Gagal menyimpan hasil Research Agent: {str(e)}"
        ) from e
