
import json
from datetime import datetime, timedelta, timezone
from uuid import UUID

from fastapi import HTTPException

from app.agents.task_helpers import (
    mark_task_done,
    mark_task_failed,
    mark_task_running,
)
from app.services.database import db
from app.services.gemini_service import generate_json


WIB_TZ = timezone(timedelta(hours=7))


def select_daily_recommended_products(
    limit: int = 3,
    min_rating: float = 5.0,
    min_sold_count: int = 101,
) -> list[dict]:
    """
    Memilih maksimal `limit` (default 3) produk rekomendasi harian dari tabel `products`
    dengan kriteria:
    - rating >= 5.0 (bintang 5)
    - sold_count > 100
    - commission > 0 (memiliki komisi ekstra/affiliate)
    - belum pernah dijalankan hari ini (Asia/Jakarta)
    """

    client = db()

    products_resp = (
        client.table("products")
        .select("*")
        .order("commission", desc=True)
        .execute()
    )
    all_products = products_resp.data or []

    now_wib = datetime.now(WIB_TZ)
    start_of_day_wib = now_wib.replace(hour=0, minute=0, second=0, microsecond=0)
    start_of_day_utc = start_of_day_wib.astimezone(timezone.utc).isoformat()

    runs_resp = (
        client.table("agent_runs")
        .select("product_id, created_at")
        .gte("created_at", start_of_day_utc)
        .execute()
    )
    already_run_ids = {
        r.get("product_id")
        for r in (runs_resp.data or [])
        if r.get("product_id")
    }

    qualifying = []
    for prod in all_products:
        if prod.get("id") in already_run_ids:
            continue

        # Produk harus memiliki gambar valid yang sudah tersimpan.
        if not prod.get("image_url"):
            continue

        try:
            rating = float(prod.get("rating")) if prod.get("rating") is not None else 0.0
            sold = int(prod.get("sold_count")) if prod.get("sold_count") is not None else 0
            commission = float(prod.get("commission")) if prod.get("commission") is not None else 0.0
        except (TypeError, ValueError):
            continue

        if rating >= min_rating and sold >= min_sold_count and commission > 0:
            qualifying.append(prod)

    qualifying.sort(
        key=lambda p: (
            float(p.get("commission") or 0),
            int(p.get("sold_count") or 0),
        ),
        reverse=True,
    )
    return qualifying[:limit]


def run_research_agent(
    product_id: UUID,
    revision_context: dict | None = None,
) -> dict:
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

KONTEKS REVISI QUALITY AGENT:
{json.dumps(revision_context or {}, ensure_ascii=False, default=str)}

Tugas:
1. Identifikasi nama dan kategori produk.
2. Ringkas informasi yang benar-benar tersedia.
3. Identifikasi manfaat berdasarkan data yang tersedia.
4. Catat informasi yang belum tersedia.
5. Jangan mengarang spesifikasi, harga, atau klaim.
6. Jangan membuat klaim kesehatan atau hasil yang tidak terbukti.
7. Tandai harga sebagai harga referensi yang dapat berubah.
8. Jika ada konteks revisi, perbaiki riset sesuai arahan Quality Agent.
   Jangan mengubah fakta yang sudah benar tanpa dasar dari data produk.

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

        research_data = generate_json(
            prompt=prompt,
            system_instruction=system_instruction
        )

        if not isinstance(research_data, dict):
            raise RuntimeError("Output Research Agent harus berupa objek JSON.")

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
    product_id: UUID,
    revision_context: dict | None = None,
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
        mark_task_running(client, run_id, task["id"], "research")

        try:
            # Jalankan Research Agent
            result = run_research_agent(product_id, revision_context=revision_context)

            # Simpan hasil
            mark_task_done(client, task["id"], result["output_data"])

            return result

        except Exception as e:
            mark_task_failed(client, run_id, "research", str(e), task_id=task["id"])
            raise

    except Exception as e:
        raise RuntimeError(
            f"Gagal menyimpan hasil Research Agent: {str(e)}"
        ) from e
