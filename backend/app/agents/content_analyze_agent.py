
import json
from uuid import UUID

from app.agents.task_helpers import (
    mark_task_done,
    mark_task_failed,
    mark_task_running,
)
from app.services.database import db
from app.services.gemini_service import generate_json


SUPPORTED_PLATFORMS = [
    "threads",
    "instagram",
    "instagram_story",
    "instagram_reels",
    "facebook",
]

ALLOWED_FORMATS = {
    "text",
    "image",
    "carousel",
    "video",
    "video_design",
}


def _to_dict(value) -> dict:
    """Memastikan data yang diterima berbentuk dictionary."""
    if isinstance(value, dict):
        return value

    if isinstance(value, str):
        try:
            parsed = json.loads(value)
            if isinstance(parsed, dict):
                return parsed
        except (TypeError, ValueError):
            pass

    return {}


def _normalize_platform_strategy(data: dict) -> dict:
    """
    Memvalidasi struktur strategi untuk setiap platform.
    Jika format tidak valid, gunakan format text sebagai fallback.
    """

    strategies = data.get("platform_strategy")

    if not isinstance(strategies, dict):
        raise RuntimeError(
            "Content Analyze tidak menghasilkan platform_strategy."
        )

    normalized = {}

    for platform in SUPPORTED_PLATFORMS:
        plan = strategies.get(platform)

        if not isinstance(plan, dict):
            raise RuntimeError(
                f"Strategi untuk platform {platform} tidak tersedia."
            )

        content_format = str(
            plan.get("content_format") or "text"
        ).strip().lower()

        if content_format not in ALLOWED_FORMATS:
            content_format = "text"

        design_required = content_format in {
            "image",
            "carousel",
            "video_design",
        }

        video_required = content_format in {
            "video",
            "video_design",
        }

        normalized[platform] = {
            "content_format": content_format,
            "content_angle": str(
                plan.get("content_angle") or ""
            ).strip(),
            "target_audience": str(
                plan.get("target_audience") or ""
            ).strip(),
            "hook_direction": str(
                plan.get("hook_direction") or ""
            ).strip(),
            "story_structure": str(
                plan.get("story_structure") or ""
            ).strip(),
            "design_required": design_required,
            "video_required": video_required,
            "slide_count": (
                int(plan.get("slide_count") or 0)
                if content_format == "carousel"
                else 0
            ),
            "visual_direction": str(
                plan.get("visual_direction") or ""
            ).strip(),
            "reason": str(
                plan.get("reason") or ""
            ).strip(),
        }

        if normalized[platform]["slide_count"] < 0:
            normalized[platform]["slide_count"] = 0

        if normalized[platform]["slide_count"] > 10:
            normalized[platform]["slide_count"] = 10

    data["platform_strategy"] = normalized

    # Ringkasan kebutuhan produksi untuk agent berikutnya.
    data["production_requirements"] = {
        "design_platforms": [
            platform
            for platform, plan in normalized.items()
            if plan["design_required"]
        ],
        "video_platforms": [
            platform
            for platform, plan in normalized.items()
            if plan["video_required"]
        ],
        "text_only_platforms": [
            platform
            for platform, plan in normalized.items()
            if plan["content_format"] == "text"
        ],
    }

    return data


def run_content_analyze_agent(
    run_id: UUID,
    revision_context: dict | None = None,
) -> dict:
    """
    Content Analyze Agent:
    1. Membaca hasil Research Agent.
    2. Menganalisis target audiens dan peluang konten.
    3. Menentukan strategi masing-masing platform.
    4. Menentukan format teks, gambar, carousel, video,
       atau kombinasi video dan desain.
    5. Menyimpan hasil ke agent_tasks.
    6. Mendukung revisi berdasarkan Quality Agent.
    """

    client = db()
    task_id = None

    try:
        # Ambil data agent run dan produk.
        run_response = (
            client.table("agent_runs")
            .select("id, product_id")
            .eq("id", str(run_id))
            .limit(1)
            .execute()
        )

        if not run_response.data:
            raise RuntimeError(
                "Agent run tidak ditemukan."
            )

        run_data = run_response.data[0]
        product_id = run_data.get("product_id")

        if not product_id:
            raise RuntimeError(
                "Product ID tidak ditemukan pada agent run."
            )

        # Ambil hasil Research Agent.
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
                "Research Agent belum menyelesaikan pekerjaannya."
            )

        research_data = _to_dict(
            research_response.data[0].get("output_data")
        )

        if not research_data:
            raise RuntimeError(
                "Hasil Research Agent kosong atau tidak valid."
            )

        # Ambil informasi produk.
        product_response = (
            client.table("products")
            .select("*")
            .eq("id", str(product_id))
            .limit(1)
            .execute()
        )

        if not product_response.data:
            raise RuntimeError(
                "Data produk tidak ditemukan."
            )

        product_data = product_response.data[0]

        # Ambil task Content Analyze.
        task_response = (
            client.table("agent_tasks")
            .select("*")
            .eq("run_id", str(run_id))
            .eq("agent_name", "content_analyze")
            .limit(1)
            .execute()
        )

        if not task_response.data:
            raise RuntimeError(
                "Content Analyze task tidak ditemukan. "
                "Pastikan manager_agent.py sudah diperbarui."
            )

        task = task_response.data[0]
        task_id = task["id"]

        mark_task_running(
            client,
            run_id,
            task_id,
            "content_analyze",
        )

        revision_text = (
            json.dumps(
                revision_context,
                ensure_ascii=False,
            )
            if revision_context
            else "Tidak ada instruksi revisi. "
                 "Buat analisis strategi konten awal."
        )

        prompt = f"""
Kamu adalah Content Analyze Agent profesional
yang bertugas menentukan strategi konten Shopee Affiliate
untuk setiap platform media sosial.

DATA PRODUK:
{json.dumps(product_data, ensure_ascii=False, default=str)}

HASIL RESEARCH AGENT:
{json.dumps(research_data, ensure_ascii=False, default=str)}

INSTRUKSI REVISI QUALITY AGENT:
{revision_text}

TUJUAN UTAMA:
Analisis produk dan hasil riset, lalu tentukan strategi konten
yang paling sesuai untuk SETIAP platform secara independen.

Jangan menyamakan strategi semua platform.

PLATFORM YANG HARUS DIANALISIS:

1. Threads
2. Instagram Feed
3. Instagram Story
4. Instagram Reels
5. Facebook

PILIHAN FORMAT KONTEN:

- text:
  Konten berbasis tulisan tanpa membutuhkan gambar atau video.

- image:
  Konten dengan satu desain visual.

- carousel:
  Konten beberapa slide dengan alur cerita atau informasi.

- video:
  Konten video tanpa kebutuhan desain visual terpisah.

- video_design:
  Konten video yang juga membutuhkan desain visual pendukung,
  misalnya cover atau materi visual tambahan.

ATURAN PEMILIHAN FORMAT:

1. Pilih format berdasarkan karakter produk, target audiens,
   kompleksitas informasi, dan kecocokan platform.

2. Threads dapat memilih text sebagai format utama.
   Utamakan storytelling percakapan yang terasa natural.

3. Instagram Feed dapat memilih image, carousel, atau video_design.

4. Instagram Story dapat memilih image atau video_design.
   Pertimbangkan kebutuhan beberapa slide pendek.

5. Instagram Reels dapat memilih video atau video_design.

6. Facebook dapat memilih text, image, carousel, video,
   atau video_design.

7. Jangan memilih video jika produk tidak membutuhkan
   demonstrasi visual atau tidak ada bahan yang cukup.

8. Jangan memilih carousel hanya untuk memperbanyak slide.
   Setiap slide harus memiliki fungsi dalam alur konten.

9. Jangan memilih desain atau video jika format teks
   sudah cukup efektif.

10. Jangan mengarang fitur, manfaat, spesifikasi,
    harga, diskon, stok, atau pengalaman penggunaan produk.

ANALISIS TREN:

- Identifikasi tren hanya jika terdapat bukti atau sinyal
  aktual dalam data Research Agent.
- Jika tidak tersedia, tulis bahwa data tren aktual
  belum tersedia.
- Jangan menyatakan produk sedang viral atau trending
  tanpa bukti.
- Boleh memberikan rekomendasi sudut konten evergreen.
- Pisahkan fakta tren dari ide kreatif.

STRATEGI THREADS:

Threads harus menggunakan storytelling berantai dengan:
- Satu status utama.
- Lima komentar lanjutan.
- Komentar kelima berisi CTA dan link affiliate.
- Cerita harus saling terhubung, tidak terasa seperti
  enam iklan terpisah.
- Copywriter akan menulis keseluruhan rangkaian tersebut.

STRATEGI COPYWRITER:

Berikan arahan spesifik kepada Copywriter untuk setiap platform:
- target audiens,
- sudut cerita,
- hook,
- alur konten,
- gaya bahasa,
- CTA,
- fakta produk yang boleh digunakan,
- hal yang harus dihindari.

STRATEGI DESIGN:

Jika design_required bernilai true, berikan:
- visual direction,
- konsep desain,
- mood,
- komposisi,
- jumlah slide jika carousel,
- pesan utama visual.

STRATEGI VIDEO:

Jika video_required bernilai true, berikan:
- konsep video,
- hook tiga detik,
- urutan adegan,
- arahan visual,
- durasi rekomendasi,
- soft CTA.

OUTPUT HARUS BERUPA JSON VALID TANPA MARKDOWN.

Gunakan struktur berikut:

{{
  "product_analysis": {{
    "product_name": "",
    "product_category": "",
    "main_value": "",
    "target_audience": "",
    "buyer_problem": "",
    "content_opportunity": ""
  }},
  "trend_analysis": {{
    "trend_data_available": false,
    "trend_signals": [],
    "evergreen_topics": [],
    "trend_limitations": ""
  }},
  "overall_recommendation": {{
    "main_content_angle": "",
    "campaign_theme": "",
    "primary_message": ""
  }},
  "platform_strategy": {{
    "threads": {{
      "content_format": "text",
      "content_angle": "",
      "target_audience": "",
      "hook_direction": "",
      "story_structure": "",
      "slide_count": 0,
      "visual_direction": "",
      "reason": ""
    }},
    "instagram": {{
      "content_format": "carousel",
      "content_angle": "",
      "target_audience": "",
      "hook_direction": "",
      "story_structure": "",
      "slide_count": 5,
      "visual_direction": "",
      "reason": ""
    }},
    "instagram_story": {{
      "content_format": "image",
      "content_angle": "",
      "target_audience": "",
      "hook_direction": "",
      "story_structure": "",
      "slide_count": 0,
      "visual_direction": "",
      "reason": ""
    }},
    "instagram_reels": {{
      "content_format": "video",
      "content_angle": "",
      "target_audience": "",
      "hook_direction": "",
      "story_structure": "",
      "slide_count": 0,
      "visual_direction": "",
      "reason": ""
    }},
    "facebook": {{
      "content_format": "image",
      "content_angle": "",
      "target_audience": "",
      "hook_direction": "",
      "story_structure": "",
      "slide_count": 0,
      "visual_direction": "",
      "reason": ""
    }}
  }},
  "copywriter_instructions": {{
    "tone": "",
    "persona": "",
    "factual_claims_allowed": [],
    "claims_to_avoid": [],
    "platform_notes": {{}}
  }},
  "design_brief": {{
    "creative_direction": "",
    "visual_style": "",
    "color_mood": "",
    "composition": "",
    "platform_requirements": {{}}
  }},
  "video_brief": {{
    "main_concept": "",
    "hook_3s": "",
    "scene_sequence": [],
    "recommended_duration_seconds": 0,
    "visual_direction": "",
    "soft_cta": ""
  }}
}}

PENTING:
- Nilai content_format harus salah satu:
  text, image, carousel, video, video_design.
- Setiap platform harus mempunyai strategi sendiri.
- Jika format bukan carousel, slide_count harus 0.
- Jangan mengisi brief video sebagai kewajiban jika tidak ada
  platform yang membutuhkan video.
- Semua rekomendasi harus sesuai fakta hasil riset.
"""

        system_instruction = """
Kamu adalah analis strategi konten media sosial.
Kamu harus berpikir berdasarkan data produk dan hasil riset,
bukan asumsi tren atau klaim pemasaran.

Tentukan strategi setiap platform secara independen.
Jangan memaksakan gambar, carousel, atau video.
Utamakan kecocokan format, kualitas storytelling,
dan kejujuran informasi produk.

Output hanya JSON valid tanpa markdown.
"""

        content_data = generate_json(
            prompt=prompt,
            system_instruction=system_instruction,
        )

        if not isinstance(content_data, dict):
            raise RuntimeError(
                "Output Content Analyze harus berupa objek JSON."
            )

        content_data = _normalize_platform_strategy(
            content_data
        )

        # Simpan hasil analisis.
        mark_task_done(
            client,
            task_id,
            content_data,
        )

        return {
            "agent_name": "content_analyze",
            "status": "done",
            "output_data": content_data,
        }

    except Exception as e:
        mark_task_failed(
            client,
            run_id,
            "content_analyze",
            str(e),
            task_id=task_id,
        )

        raise RuntimeError(
            f"Content Analyze Agent gagal: {str(e)}"
        ) from e
