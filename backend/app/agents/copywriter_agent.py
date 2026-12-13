import json
import re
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


def _normalize_hashtags(value, fallback: list[str] | None = None) -> list[str]:
    """Normalisasi hashtag, membuang duplikat dan karakter yang tidak diperlukan."""
    candidates = value if isinstance(value, list) else (fallback or [])
    tags = []
    seen = set()

    for item in candidates:
        raw = str(item or "").strip()
        if not raw:
            continue
        words = re.findall(r"[\w]+", raw.replace("#", ""), flags=re.UNICODE)
        if not words:
            continue
        tag = "#" + "".join(words)
        key = tag.casefold()
        if key not in seen:
            seen.add(key)
            tags.append(tag)
        if len(tags) >= 4:
            break

    return tags


def _finalize_threads_content(content_data: dict) -> dict:
    """Pastikan topik dan hashtag Threads tersedia dan hashtag berada di bagian akhir."""
    threads = content_data.get("threads")
    if not isinstance(threads, dict):
        return content_data

    topic = str(threads.get("topic") or "").strip()
    if not topic:
        topic = "Lifestyle"
    threads["topic"] = topic.lstrip("#")[:40]

    tags = _normalize_hashtags(
        threads.get("hashtags"),
        fallback=content_data.get("hashtags", []),
    )
    if not tags:
        topic_tag = re.sub(r"[^\w]", "", threads["topic"], flags=re.UNICODE)
        if topic_tag:
            tags = [f"#{topic_tag}"]

    threads["hashtags"] = tags
    hashtag_text = " ".join(tags)

    caption = str(threads.get("caption") or "").strip()
    cta = str(threads.get("cta") or "").strip()

    # Hilangkan hashtag yang mungkin sudah ditempel model agar tidak berulang.
    if hashtag_text:
        all_text = f"{caption}\n{cta}".strip()
        for tag in tags:
            all_text = re.sub(
                rf"(?<!\w){re.escape(tag)}(?!\w)",
                "",
                all_text,
                flags=re.IGNORECASE,
            )
        all_text = re.sub(r"[ \t]+", " ", all_text)
        all_text = re.sub(r"\n{3,}", "\n\n", all_text).strip()

        # Pertahankan pemisahan caption dan CTA sebisa mungkin.
        if caption and cta:
            caption = caption.strip()
            cta = cta.strip()
            # Rebuild dari field aslinya setelah menghapus tag duplikat.
            caption = re.sub(r"(?:\s+#\w+)+\s*$", "", caption).strip()
            cta = re.sub(r"(?:\s+#\w+)+\s*$", "", cta).strip()
        elif all_text:
            caption = all_text
            cta = ""

        # Hashtag selalu berada paling akhir, setelah CTA dan link affiliate.
        if cta:
            cta = f"{cta}\n\n{hashtag_text}"
        else:
            caption = f"{caption}\n\n{hashtag_text}".strip()

    threads["caption"] = caption
    threads["cta"] = cta
    return content_data


def run_copywriter_agent(run_id: UUID, revision_context: dict | None = None) -> dict:
    """
    Copywriter Agent:
    1. Mengambil hasil Research Agent.
    2. Membuat caption untuk berbagai platform.
    3. Menyimpan hasil ke agent_tasks.
    4. Mendukung revisi berdasarkan arahan Quality Agent.
    """

    client = db()
    task_id = None
    product_id = None

    try:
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
            raise RuntimeError("Hasil Research Agent belum tersedia.")

        research_data = research_response.data[0]["output_data"]

        copywriter_response = (
            client.table("agent_tasks")
            .select("*")
            .eq("run_id", str(run_id))
            .eq("agent_name", "copywriter")
            .limit(1)
            .execute()
        )

        if not copywriter_response.data:
            raise RuntimeError("Copywriter task tidak ditemukan.")

        task = copywriter_response.data[0]
        task_id = task["id"]
        mark_task_running(client, run_id, task_id, "copywriter")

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
                        "Produk sudah berstatus done. Copywriter hanya dapat mengulanginya jika ada instruksi revisi."
                    )

        revision_text = (
            json.dumps(revision_context, ensure_ascii=False)
            if revision_context
            else "Tidak ada instruksi revisi. Buat konten awal."
        )

        prompt = f"""
Kamu adalah Copywriter Agent spesialis storytelling dan soft-selling untuk konten Shopee Affiliate.

Gunakan hasil riset produk berikut sebagai satu-satunya sumber fakta:
{json.dumps(research_data, ensure_ascii=False)}

LINK AFFILIATE RESMI PRODUK (WAJIB dicantumkan persis di setiap postingan):
{affiliate_url or "(gunakan link produk yang tersedia)"}

KONTEKS REVISI QUALITY AGENT:
{revision_text}

Tugas:
Buat konten untuk semua platform. Setiap platform harus memiliki gaya berbeda, tetapi tetap natural, jujur, dan berdasarkan fakta riset.

KHUSUS THREADS — PRIORITAS UTAMA:
Buat satu postingan dengan konsep STORYTELLING DISCOVERY, bukan caption iklan.
Alur yang disarankan:
1. HOOK: pembuka yang membuat orang berhenti scroll, misalnya kejadian kecil, pertanyaan relatable, pengamatan, atau opini ringan.
2. PROBLEM/NEED: ceritakan kebutuhan atau situasi sehari-hari yang relevan dengan calon pembeli.
3. DISCOVERY: perkenalkan produk secara natural sebagai sesuatu yang ditemukan atau layak dipertimbangkan.
4. BENEFIT: sebutkan satu atau dua keunggulan yang benar-benar didukung data riset. Jangan mengarang pengalaman memakai produk.
5. SOFT CTA: ajak pembaca melihat detail produk dengan bahasa santai, tidak memaksa.

Gaya Threads:
- Bahasa Indonesia percakapan, hangat, ringan, terasa seperti berbagi cerita di timeline.
- Variasikan hook; jangan terus-menerus membuka dengan "Pernah nggak".
- Hindari pola promosi langsung, daftar spesifikasi panjang, dan kalimat seperti "wajib punya", "termurah", "buruan checkout", atau "promo gila".
- Jangan mengaku sudah membeli, mencoba, memakai, atau mengalami hasil produk jika hal itu tidak ada di data riset.
- Untuk produk wanita dewasa, boleh gunakan sudut pandang pengamatan suami tentang istrinya; untuk produk anak perempuan, gunakan konteks orang tua tentang anaknya. Jangan membuat pengalaman pribadi palsu.
- Gabungan caption + CTA + link + hashtag ditargetkan maksimal 460 karakter. Utamakan cerita ringkas dan tetap pertahankan link utuh.
- Hashtag harus berada paling akhir, setelah CTA dan link affiliate. Gunakan 2–4 hashtag yang spesifik dan relevan, bukan hashtag acak atau terlalu umum.

TOPIK THREADS:
- Isi field `topic` dengan satu topik/kategori yang paling relevan dan ringkas, misalnya Fashion, Beauty, Lifestyle, Home, Parenting, atau Technology.
- Pilih topik berdasarkan produk dan konteks cerita, bukan sekadar mengejar jangkauan.
- Jika ada data tren aktual yang secara eksplisit tersedia di hasil riset atau konteks, boleh kaitkan cerita dengan tren tersebut secara wajar.
- Jika tidak ada data tren aktual, jangan mengklaim topik sedang viral/trending dan jangan mengarang tren. Pilih topik relevan yang evergreen.
- Field `topic` adalah rekomendasi topik untuk dipilih/ditambahkan saat publikasi Threads; jangan memasukkannya sebagai kalimat promosi di caption.

ATURAN PERSONA UNTUK SELURUH PLATFORM:
- Gunakan persona penulis pria (suami/ayah) seperti pada format konten sebelumnya.
- Jika produk ditujukan untuk wanita dewasa, gunakan sudut pandang pengamatan tentang "istriku" bila memang sesuai konteks; jangan mengaku istrinya sudah memakai atau mencoba produk jika tidak ada faktanya.
- Jika produk ditujukan untuk anak perempuan, gunakan konteks "anakku" bila sesuai; jangan mengarang pengalaman atau reaksi anak.
- Gunakan sudut pandang "saya/aku" sebagai calon pemakai hanya untuk produk pria atau unisex.
- Aturan persona ini tidak boleh mengalahkan larangan membuat testimoni atau pengalaman pribadi palsu.

Platform lain:
1. Instagram Reels (`instagram_reels`) — caption storytelling dengan hook dan soft CTA.
2. Instagram Story (`instagram_story`) — teks singkat 2–3 baris untuk slide story.
3. Instagram (`instagram`) — caption feed yang natural dan informatif.
4. Facebook (`facebook`) — cerita ringan sehari-hari seperti berbagi dengan teman.
5. Brief Video (`video_brief`) — panduan hook 3 detik, sudut cerita, curiosity gap, soft CTA, dan mood.

ATURAN UMUM:
- Link affiliate wajib dicantumkan persis di dalam CTA atau caption setiap platform; jangan ubah atau pendekkan URL.
- Gunakan hanya fakta dari hasil riset. Jangan mengarang spesifikasi, manfaat, stok, harga, diskon, testimoni, atau klaim kesehatan.
- Hindari bahasa iklan kaku dan klaim berlebihan.
- Hashtag global di luar Threads tetap relevan dengan produk.

Keluarkan JSON valid tanpa markdown dengan struktur berikut:
{{
  "target_audience": "pria | wanita_dewasa | anak_perempuan | unisex",
  "threads": {{
    "title": "",
    "topic": "Fashion",
    "caption": "Storytelling Threads bagian hook sampai discovery",
    "cta": "Soft CTA dan link affiliate",
    "hashtags": ["#Fashion", "#OOTD"]
  }},
  "instagram_reels": {{"title": "", "caption": "", "cta": ""}},
  "instagram_story": {{"title": "", "caption": "", "cta": ""}},
  "instagram": {{"title": "", "caption": "", "cta": ""}},
  "facebook": {{"title": "", "caption": "", "cta": ""}},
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
Kamu adalah copywriter sosial media berbahasa Indonesia yang natural, jujur, dan mengutamakan storytelling.
Khusus Threads, tulis seperti percakapan atau cerita singkat di timeline: hook yang kuat, situasi relatable, penemuan produk, manfaat faktual, lalu soft CTA.
Sertakan topic Threads yang relevan dan 2–4 hashtag di bagian paling akhir setelah link affiliate.
Jangan mengarang pengalaman pribadi, testimoni, fakta produk, atau tren viral. Sebut tren hanya jika ada data aktual yang diberikan.
Pertahankan link affiliate persis apa adanya. Output wajib JSON valid tanpa markdown.
"""

        content_data = generate_json(
            prompt=prompt,
            system_instruction=system_instruction,
        )

        if not isinstance(content_data, dict):
            raise RuntimeError("Output Copywriter Agent harus berupa objek JSON.")

        content_data = _ensure_affiliate_link_in_content(content_data, affiliate_url)
        content_data = _finalize_threads_content(content_data)

        mark_task_done(client, task_id, content_data)

        if product_id:
            client.table("products").update({"status": "done"}).eq("id", product_id).execute()

        return {
            "agent_name": "copywriter",
            "status": "done",
            "output_data": content_data,
        }

    except Exception as e:
        mark_task_failed(client, run_id, "copywriter", str(e), task_id=task_id)
        if product_id:
            try:
                client.table("products").update({"status": "failed"}).eq("id", product_id).neq("status", "done").execute()
            except Exception:
                pass
        raise RuntimeError(f"Copywriter Agent gagal: {str(e)}") from e
