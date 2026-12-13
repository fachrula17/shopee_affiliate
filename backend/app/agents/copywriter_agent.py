
import json
from uuid import UUID

from app.agents.task_helpers import (
    mark_task_done,
    mark_task_failed,
    mark_task_running,
)
from app.services.database import db
from app.services.gemini_service import generate_json


def _ensure_affiliate_link_in_content(
    content_data: dict,
    affiliate_url: str | None,
) -> dict:
    if not affiliate_url:
        return content_data

    platforms = ["threads", "instagram_reels", "instagram_story", "instagram", "facebook"]
    for plat in platforms:
        block = content_data.get(plat)
        if not isinstance(block, dict):
            continue

        caption = str(block.get("caption") or "").strip()
        cta = str(block.get("cta") or "").strip()
        combined = f"{caption}\n{cta}"

        if affiliate_url not in combined:
            if cta:
                block["cta"] = f"{cta}\n{affiliate_url}"
            else:
                block["cta"] = f"Kalau penasaran detailnya, cek di sini ya: {affiliate_url}"

    return content_data


def run_copywriter_agent(
    run_id: UUID,
    revision_context: dict | None = None,
) -> dict:
    """
    Copywriter Agent:
    1. Mengambil hasil Research Agent.
    2. Membuat caption untuk tiga platform.
    3. Menyimpan hasil ke agent_tasks.
    """

    client = db()
    task_id = None
    product_id = None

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

        # Ambil affiliate_url dan status produk; hanya proses produk status waiting/processing
        affiliate_url = None
        run_resp = (
            client.table("agent_runs")
            .select("product_id")
            .eq("id", str(run_id))
            .limit(1)
            .execute()
        )
        if run_resp.data and run_resp.data[0].get("product_id"):
            product_id = run_resp.data[0]["product_id"]
            prod_resp = (
                client.table("products")
                .select("affiliate_url, price, rating, sold_count, status")
                .eq("id", product_id)
                .limit(1)
                .execute()
            )
            if prod_resp.data:
                prod_row = prod_resp.data[0]
                affiliate_url = prod_row.get("affiliate_url")
                prod_status = prod_row.get("status")
                if prod_status == "done" and not revision_context:
                    raise RuntimeError(
                        "Produk sudah berstatus done. Copywriter hanya mengerjakan produk berstatus waiting."
                    )

        prompt = f"""
Kamu adalah Copywriter Agent spesialis storytelling nyata (real life story) & soft-selling untuk konten Shopee Affiliate.

Gunakan hasil riset produk berikut:

{json.dumps(research_data, ensure_ascii=False)}

LINK AFFILIATE RESMI PRODUK (WAJIB DICANTUMKAN PERSIS APA ADANYA DI SETIAP POSTINGAN):
{affiliate_url or "(gunakan link produk yang tersedia)"}

KONTEKS REVISI QUALITY AGENT:
{json.dumps(revision_context or {}, ensure_ascii=False, default=str)}

Tugas:
Buat konten storytelling yang TERLIHAT REAL seperti pengalaman nyata sehari-hari (bukan tulisan iklan/robot) dengan konsep SOFT SELLING MAKSIMAL agar calon customer penasaran terlebih dahulu.

Platform yang wajib dibuat:
1. Threads (`threads`) — terasa seperti curhatan/sharing santai di timeline, pendek & bikin penasaran, gabungan caption+cta+link maksimal 460 karakter.
2. Instagram Reels (`instagram_reels`) — caption storytelling realistis dengan hook masalah/kejadian nyata yang relate.
3. Instagram Story (`instagram_story`) — teks singkat 2-3 baris terasa personal untuk slide story + ajakan halus cek link.
4. Instagram Ringkas (`instagram`) — versi utama untuk publishing feed/story.
5. Facebook (`facebook`) — cerita ringan sehari-hari yang natural, seperti berbagi pengalaman ke teman.
6. Brief Video (`video_brief`) — panduan hook 3 detik pertama, sudut cerita real, dan soft CTA untuk Video Agent.

Aturan Persona & Sudut Pandang (WAJIB DIPATUHI):
- Posisikan dirimu sebagai penulis berjenis kelamin PRIA (suami/ayah).
- Jika produk ditujukan untuk WANITA DEWASA (misal gamis, dress wanita, mukena wanita dewasa, tas wanita/handbag, sandal wanita, dll): WAJIB gunakan sudut pandang cerita tentang "istriku" (contoh: "kemarin istriku sempat bingung...", "akhirnya istriku pakai..."). DILARANG memakai kata "saya"/"aku" sebagai pemakai produk wanita dewasa.
- Jika produk ditujukan untuk ANAK PEREMPUAN (misal baju anak perempuan, tas anak perempuan, aksesori anak perempuan): WAJIB gunakan sudut pandang cerita tentang "anakku" (contoh: "kemarin anakku seneng banget waktu..."). DILARANG memakai kata "saya"/"aku" sebagai pemakainya.
- Kata "saya" (atau "aku") HANYA boleh dipakai sebagai pemakai langsung apabila produk tersebut ditujukan untuk PRIA atau UNISEX (seperti jam tangan pria, kaos pria, tumbler, kipas genggam, jas hujan unisex, sajadah, dll).

Aturan Penulisan Wajib:
- Tulis dengan gaya orang Indonesia bercerita santai (contoh nuansa: cerita kejadian kecil sehari-hari, rasa kaget/lega setelah pakai, atau kebiasaan harian yang relatable).
- HINDARI bahasa iklan kaku seperti: "Hai guys!", "Wajib punya!", "Promo gila!", "Termurah!", "Checkout sekarang!".
- Buat calon customer penasaran dulu di awal cerita sebelum membahas produknya.
- WAJIB cantumkan link affiliate persis di dalam `cta` (atau `caption`) untuk SEMUA platform (`threads`, `instagram_reels`, `instagram_story`, `instagram`, `facebook`). Jangan ubah atau memendekkan URL-nya.
- Gunakan hanya fakta dari riset; jangan mengarang spesifikasi, manfaat, atau klaim kesehatan.
- Jika konteks revisi tersedia, prioritaskan bagian yang diminta Quality Agent.
- Pertahankan bagian lain yang sudah benar, kecuali perlu disesuaikan agar konsisten.

Keluarkan JSON valid dengan struktur:

{{
  "target_audience": "pria | wanita_dewasa | anak_perempuan | unisex",
  "threads": {{
    "title": "",
    "caption": "",
    "cta": ""
  }},
  "instagram_reels": {{
    "title": "",
    "caption": "",
    "cta": ""
  }},
  "instagram_story": {{
    "title": "",
    "caption": "",
    "cta": ""
  }},
  "instagram": {{
    "title": "",
    "caption": "",
    "cta": ""
  }},
  "facebook": {{
    "title": "",
    "caption": "",
    "cta": ""
  }},
  "video_brief": {{
    "hook_3s": "",
    "story_angle": "",
    "curiosity_gap": "",
    "soft_cta": "",
    "mood": ""
  }},
  "hashtags": []
}}
"""

        system_instruction = """
Kamu adalah penulis cerita sosial media berjenis kelamin pria yang natural, jujur, dan sangat halus dalam soft selling.
Jika produk untuk wanita dewasa gunakan sudut pandang "istriku"; jika untuk anak perempuan gunakan "anakku"; gunakan "saya" hanya untuk produk pria atau unisex.
Pembaca harus merasa membaca pengalaman nyata seseorang, bukan iklan.
Jangan lupa mencantumkan link affiliate resmi apa adanya.
Hasil harus berupa JSON valid tanpa markdown.
"""

        content_data = generate_json(
            prompt=prompt,
            system_instruction=system_instruction
        )

        if not isinstance(content_data, dict):
            raise RuntimeError("Output Copywriter Agent harus berupa objek JSON.")

        content_data = _ensure_affiliate_link_in_content(content_data, affiliate_url)

        # Simpan hasil Copywriter
        mark_task_done(client, task_id, content_data)

        # Tandai status produk menjadi 'done' setelah Copywriter selesai mengerjakan
        if product_id:
            client.table("products").update({"status": "done"}).eq("id", product_id).execute()

        return {
            "agent_name": "copywriter",
            "status": "done",
            "output_data": content_data
        }

    except Exception as e:
        mark_task_failed(client, run_id, "copywriter", str(e), task_id=task_id)
        if product_id:
            try:
                client.table("products").update({"status": "failed"}).eq("id", product_id).neq("status", "done").execute()
            except Exception:
                pass
        raise RuntimeError(
            f"Copywriter Agent gagal: {str(e)}"
        ) from e
