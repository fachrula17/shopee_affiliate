
import json
import re
import time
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

ALLOWED_AUDIENCES = {
    "wanita_dewasa",
    "anak_perempuan",
    "anak_laki_laki",
    "pria_dewasa",
    "unisex",
}


def _to_dict(value) -> dict:
    if isinstance(value, dict):
        return value

    if isinstance(value, str):
        try:
            result = json.loads(value)
            if isinstance(result, dict):
                return result
        except (TypeError, ValueError):
            pass

    return {}


def _normalize_target_audience(value) -> str:
    """
    Memastikan target_audience menggunakan salah satu
    kategori yang diperbolehkan.
    """

    audience = str(value or "").strip().lower()

    aliases = {
        "wanita": "wanita_dewasa",
        "perempuan": "wanita_dewasa",
        "wanita dewasa": "wanita_dewasa",
        "adult_women": "wanita_dewasa",
        "adult_female": "wanita_dewasa",

        "anak perempuan": "anak_perempuan",
        "perempuan anak": "anak_perempuan",
        "girl": "anak_perempuan",
        "girls": "anak_perempuan",

        "anak laki-laki": "anak_laki_laki",
        "laki-laki anak": "anak_laki_laki",
        "boy": "anak_laki_laki",
        "boys": "anak_laki_laki",

        "pria": "pria_dewasa",
        "laki-laki": "pria_dewasa",
        "pria dewasa": "pria_dewasa",
        "adult_men": "pria_dewasa",
        "adult_male": "pria_dewasa",

        "umum": "unisex",
        "semua gender": "unisex",
        "all gender": "unisex",
        "general": "unisex",
    }

    audience = aliases.get(audience, audience)

    if audience not in ALLOWED_AUDIENCES:
        return "unisex"

    return audience


def _get_persona_instruction(target_audience: str) -> str:
    """
    Mengembalikan instruksi POV berdasarkan target produk.
    """

    audience = _normalize_target_audience(target_audience)

    instructions = {
        "wanita_dewasa": (
            'Gunakan "istriku". '
            "Narator adalah seorang suami."
        ),
        "anak_perempuan": (
            'Gunakan "anakku". '
            "Narator adalah seorang ayah."
        ),
        "anak_laki_laki": (
            'Gunakan "anakku". '
            "Narator adalah seorang ayah."
        ),
        "pria_dewasa": (
            'Gunakan "aku". '
            "Narator pria adalah pengguna produk."
        ),
        "unisex": (
            'Gunakan "aku". '
            "Narator pria menceritakan produk umum."
        ),
    }

    return instructions[audience]


def _normalize_hashtags(
    value,
    fallback: list[str] | None = None,
    limit: int = 4,
) -> list[str]:
    candidates = (
        value
        if isinstance(value, list)
        else (fallback or [])
    )

    tags = []
    seen = set()

    for item in candidates:
        raw = str(item or "").strip()

        if not raw:
            continue

        words = re.findall(
            r"[\w]+",
            raw.replace("#", ""),
            flags=re.UNICODE,
        )

        if not words:
            continue

        tag = "#" + "".join(words)
        key = tag.casefold()

        if key in seen:
            continue

        seen.add(key)
        tags.append(tag)

        if len(tags) >= limit:
            break

    return tags


def _ensure_affiliate_link(
    content_data: dict,
    affiliate_url: str | None,
) -> dict:
    """
    Memastikan link affiliate tersedia pada setiap konten
    yang benar-benar dipublikasikan.
    """

    if not affiliate_url:
        return content_data

    for platform in SUPPORTED_PLATFORMS:
        block = content_data.get(platform)

        if not isinstance(block, dict):
            continue

        if platform == "threads":
            comments = block.get("comments")

            if isinstance(comments, list) and comments:
                last_comment = comments[-1]

                if isinstance(last_comment, dict):
                    text = str(
                        last_comment.get("text") or ""
                    )

                    if affiliate_url not in text:
                        last_comment["text"] = (
                            f"{text.strip()}\n\n"
                            "Kalau ingin melihat detailnya, "
                            f"bisa cek di sini: {affiliate_url}"
                        )

                    block["comments"] = comments

                else:
                    raise RuntimeError(
                        "Format komentar Threads tidak valid."
                    )
            else:
                raise RuntimeError(
                    "Threads harus memiliki lima komentar."
                )

        else:
            caption = str(block.get("caption") or "")
            cta = str(block.get("cta") or "")

            if affiliate_url not in f"{caption}\n{cta}":
                block["cta"] = (
                    f"{cta.strip()}\n\n"
                    "Detail produk bisa dilihat di sini: "
                    f"{affiliate_url}"
                ).strip()

    return content_data


def _normalize_threads(content_data: dict) -> dict:
    """
    Memvalidasi format storytelling Threads.
    Satu status utama dan tepat lima komentar.
    """

    threads = content_data.get("threads")

    if not isinstance(threads, dict):
        raise RuntimeError(
            "Konten Threads tidak tersedia."
        )

    main_post = str(
        threads.get("main_post") or ""
    ).strip()

    if not main_post:
        raise RuntimeError(
            "Threads main_post tidak boleh kosong."
        )

    comments = threads.get("comments")

    if not isinstance(comments, list):
        comments = []

    normalized_comments = []

    for index, comment in enumerate(comments[:5]):
        if isinstance(comment, dict):
            text = str(
                comment.get("text") or ""
            ).strip()
        else:
            text = str(comment or "").strip()

        normalized_comments.append({
            "sequence": index + 1,
            "text": text,
        })

    if len(normalized_comments) != 5:
        raise RuntimeError(
            "Threads harus menghasilkan tepat lima komentar."
        )

    for index, comment in enumerate(normalized_comments):
        if not comment["text"]:
            raise RuntimeError(
                f"Komentar Threads ke-{index + 1} kosong."
            )

    tags = _normalize_hashtags(
        threads.get("hashtags"),
        fallback=content_data.get("hashtags", []),
    )

    if not tags:
        topic = str(
            threads.get("topic") or "Lifestyle"
        )

        topic_tag = re.sub(
            r"[^\w]",
            "",
            topic,
            flags=re.UNICODE,
        )

        if topic_tag:
            tags = [f"#{topic_tag}"]

    if tags:
        final_comment = normalized_comments[-1]["text"]

        for tag in tags:
            final_comment = re.sub(
                rf"(?<!\w){re.escape(tag)}(?!\w)",
                "",
                final_comment,
                flags=re.IGNORECASE,
            )

        normalized_comments[-1]["text"] = (
            final_comment.strip()
            + "\n\n"
            + " ".join(tags)
        ).strip()

    threads["main_post"] = main_post
    threads["comments"] = normalized_comments
    threads["hashtags"] = tags

    threads["topic"] = str(
        threads.get("topic") or "Lifestyle"
    ).strip()[:40]

    threads["caption"] = main_post

    return content_data


def _validate_platform_content(
    content_data: dict,
    platform_strategy: dict,
) -> dict:
    """
    Memastikan hasil Copywriter sesuai strategi Content Analyze.

    Copywriter hanya menyiapkan bahan awal video.
    Video Agent membuat video_brief final.
    """

    for platform in SUPPORTED_PLATFORMS:
        strategy = platform_strategy.get(platform, {})
        block = content_data.get(platform)

        if not isinstance(block, dict):
            raise RuntimeError(
                f"Konten {platform} tidak tersedia."
            )

        selected_format = str(
            strategy.get("content_format") or "text"
        ).lower()

        if selected_format not in ALLOWED_FORMATS:
            raise RuntimeError(
                f"Format {platform} tidak valid."
            )

        block["content_format"] = selected_format

        block["content_angle"] = strategy.get(
            "content_angle", ""
        )

        block["design_required"] = selected_format in {
            "image",
            "carousel",
            "video_design",
        }

        block["video_required"] = selected_format in {
            "video",
            "video_design",
        }

        if selected_format == "carousel":
            slides = block.get("slides")

            if not isinstance(slides, list) or not slides:
                raise RuntimeError(
                    f"Carousel {platform} tidak memiliki slides."
                )

        if block["video_required"]:
            block["video_brief"] = None

            block["video_script"] = str(
                block.get("video_script")
                or block.get("script")
                or block.get("narration")
                or block.get("caption")
                or ""
            ).strip()

            block["video_hook"] = str(
                block.get("video_hook")
                or block.get("hook")
                or ""
            ).strip()

            block["video_concept"] = str(
                block.get("video_concept")
                or block.get("concept")
                or ""
            ).strip()

            block["video_overlay"] = str(
                block.get("video_overlay")
                or block.get("text_overlay")
                or ""
            ).strip()

            if (
                not block["video_script"]
                and not block["video_hook"]
            ):
                raise RuntimeError(
                    f"Bahan awal video {platform} kosong. "
                    "Copywriter harus menghasilkan hook "
                    "atau narasi untuk Video Agent."
                )

        else:
            block["video_brief"] = None

    return content_data


def run_copywriter_agent(
    run_id: UUID,
    revision_context: dict | None = None,
) -> dict:
    """
    Copywriter Agent:
    1. Mengambil hasil Research Agent.
    2. Mengambil strategi Content Analyze Agent.
    3. Menentukan target audiens dan POV pria.
    4. Membuat konten sesuai strategi setiap platform.
    5. Membuat Threads storytelling berantai.
    6. Memastikan link affiliate tersedia.
    7. Menyimpan hasil ke agent_tasks.
    8. Mendukung revisi Quality Agent.

    Video brief final dibuat oleh Video Agent.
    """

    client = db()

    task_id = None
    product_id = None

    try:
        # ---------------------------------------------
        # 1. Ambil hasil Research
        # ---------------------------------------------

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

        research_data = _to_dict(
            research_response.data[0].get("output_data")
        )

        # ---------------------------------------------
        # 2. Ambil hasil Content Analyze
        # ---------------------------------------------

        analyze_response = (
            client.table("agent_tasks")
            .select("*")
            .eq("run_id", str(run_id))
            .eq("agent_name", "content_analyze")
            .eq("status", "done")
            .limit(1)
            .execute()
        )

        if not analyze_response.data:
            raise RuntimeError(
                "Content Analyze Agent belum selesai."
            )

        analyze_data = _to_dict(
            analyze_response.data[0].get("output_data")
        )

        platform_strategy = analyze_data.get(
            "platform_strategy"
        )

        if not isinstance(platform_strategy, dict):
            raise RuntimeError(
                "Strategi platform dari Content Analyze tidak valid."
            )

        # ---------------------------------------------
        # 3. Ambil task Copywriter
        # ---------------------------------------------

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

        mark_task_running(
            client,
            run_id,
            task_id,
            "copywriter",
        )

        # ---------------------------------------------
        # 4. Ambil produk dan affiliate URL
        # ---------------------------------------------

        run_response = (
            client.table("agent_runs")
            .select("product_id")
            .eq("id", str(run_id))
            .limit(1)
            .execute()
        )

        if run_response.data:
            product_id = run_response.data[0].get(
                "product_id"
            )

        affiliate_url = None

        if product_id:
            product_response = (
                client.table("products")
                .select(
                    "affiliate_url, price, rating, "
                    "sold_count, status"
                )
                .eq("id", str(product_id))
                .limit(1)
                .execute()
            )

            if product_response.data:
                product = product_response.data[0]

                affiliate_url = product.get(
                    "affiliate_url"
                )

                if (
                    product.get("status") == "done"
                    and not revision_context
                ):
                    raise RuntimeError(
                        "Produk sudah berstatus done. "
                        "Copywriter hanya dapat mengulanginya "
                        "jika ada instruksi revisi."
                    )

        if not affiliate_url:
            raise RuntimeError(
                "Affiliate URL produk tidak tersedia."
            )

        # ---------------------------------------------
        # 5. Siapkan instruksi revisi
        # ---------------------------------------------

        revision_text = (
            json.dumps(
                revision_context,
                ensure_ascii=False,
            )
            if revision_context
            else "Tidak ada revisi. Buat konten awal."
        )

        # ---------------------------------------------
        # 6. Siapkan data analisis
        # ---------------------------------------------

        copywriter_analysis = {
            "overall_recommendation": analyze_data.get(
                "overall_recommendation", {}
            ),
            "copywriter_instructions": analyze_data.get(
                "copywriter_instructions", {}
            ),
            "trend_analysis": analyze_data.get(
                "trend_analysis", {}
            ),
            "platform_strategy": platform_strategy,
        }

        # ---------------------------------------------
        # 7. Prompt Copywriter
        # ---------------------------------------------

        prompt = f"""
Kamu adalah Copywriter Agent profesional
untuk konten Shopee Affiliate berbahasa Indonesia.

HASIL RESEARCH:
{json.dumps(research_data, ensure_ascii=False, default=str)}

HASIL CONTENT ANALYZE:
{json.dumps(copywriter_analysis, ensure_ascii=False, separators=(",", ":"), default=str)}

LINK AFFILIATE RESMI:
{affiliate_url}

INSTRUKSI REVISI QUALITY:
{revision_text}

TUGAS UTAMA:

Buat konten untuk seluruh platform sesuai strategi
yang sudah diputuskan Content Analyze.

JANGAN mengubah format yang telah dipilih Content Analyze.

JANGAN membuat desain atau video jika strategi platform
tidak membutuhkan desain atau video.

==================================================
ATURAN UMUM
==================================================

1. Gunakan bahasa Indonesia yang natural.
2. Gunakan storytelling dan soft-selling.
3. Jangan mengarang pengalaman membeli atau memakai produk.
4. Jangan mengarang spesifikasi atau manfaat.
5. Gunakan fakta dari Research Agent.
6. Pertahankan link affiliate secara persis.
7. Jangan membuat klaim stok, diskon, atau harga yang tidak tersedia.
8. Hindari bahasa promosi agresif.
9. Setiap platform harus memiliki gaya dan pendekatan sendiri.

==================================================
PERSONA DAN POV NARATOR — WAJIB
==================================================

NARATOR SELALU PRIA.

Sebelum menulis konten, identifikasi target pengguna produk
berdasarkan nama produk, kategori, fungsi, dan hasil Research Agent.

Pilih SATU target_audience berikut:

- wanita_dewasa
- anak_perempuan
- anak_laki_laki
- pria_dewasa
- unisex

ATURAN POV:

1. WANITA DEWASA:
   - Wajib menggunakan kata "istriku".
   - Narator adalah seorang suami.
   - Gunakan konteks cerita seorang suami.
   - Jangan menggunakan "anakku" untuk produk wanita dewasa.
   - Jangan menggunakan POV perempuan.

2. ANAK PEREMPUAN:
   - Wajib menggunakan kata "anakku".
   - Narator adalah seorang ayah.
   - Jangan menggunakan "istriku" sebagai pengguna produk.

3. ANAK LAKI-LAKI:
   - Wajib menggunakan kata "anakku".
   - Narator adalah seorang ayah.
   - Jangan menggunakan "istriku" sebagai pengguna produk.

4. PRIA DEWASA:
   - Wajib menggunakan kata "aku".
   - Narator pria adalah pengguna produk.
   - Jangan menggunakan "saya".

5. UNISEX:
   - Wajib menggunakan kata "aku".
   - Gunakan konteks produk umum yang dapat dipakai pria
     maupun wanita.
   - Jangan memaksakan cerita tentang istri atau anak.

KLASIFIKASI TARGET:

- Produk khusus wanita dewasa:
  target_audience = "wanita_dewasa"

- Produk khusus anak perempuan:
  target_audience = "anak_perempuan"

- Produk khusus anak laki-laki:
  target_audience = "anak_laki_laki"

- Produk khusus pria dewasa:
  target_audience = "pria_dewasa"

- Produk yang dapat digunakan semua gender:
  target_audience = "unisex"

Jangan menentukan gender hanya berdasarkan warna produk.
Perhatikan fungsi, kategori, ukuran, dan target pengguna.

Jika target pengguna tidak dapat dipastikan dari informasi
produk, pilih "unisex".

KONSISTENSI:

- Gunakan POV yang sama di semua platform.
- Jangan berganti-ganti antara "istriku", "anakku", dan "aku".
- Jangan menggunakan "saya".
- Jangan menggunakan POV perempuan.
- Jangan membuat testimoni atau pengalaman pribadi palsu.
- Jangan mengklaim pernah membeli atau memakai produk
  jika tidak ada bukti pengalaman nyata.
- Jika tidak ada pengalaman nyata, gunakan pengamatan,
  kebutuhan sehari-hari, atau situasi yang relatable.

Nilai target_audience wajib menggunakan salah satu
dari lima kategori yang ditentukan di atas.

==================================================
PEMBAGIAN TUGAS VIDEO AGENT
==================================================

Copywriter hanya bertanggung jawab membuat bahan awal:

- Hook awal.
- Ide atau konsep cerita video.
- Narasi awal.
- Teks overlay awal.
- Soft CTA.

Jangan membuat video_brief final.
Jangan menganggap video_brief sudah tersedia.

Video Agent bertanggung jawab:

- Membuat video_brief lengkap.
- Menentukan adegan dan urutannya.
- Menentukan durasi setiap adegan.
- Menentukan visual dan gerakan kamera.
- Menentukan narasi dan teks overlay.
- Memvalidasi kelengkapan brief.
- Menyimpan brief sebelum generate video.

Generate video hanya boleh dilakukan setelah
video_brief berhasil dibuat dan lolos validasi.

==================================================
KHUSUS THREADS — TREND-LED STORYTELLING
==================================================

TUJUAN:

Buat percakapan yang terasa seperti pengguna Threads sungguhan,
bukan iklan yang disamarkan.

Topik yang sedang ramai harus menjadi fondasi cerita
dari Main Post sampai komentar kelima jika data tren tersedia.

PEMILIHAN TOPIK:

- Prioritaskan topik Indonesia yang aktual dari
  trend_analysis.indonesia_trends,
  trend_analysis.trending_topics, dan
  trend_analysis.news_trends bila tersedia.
- Pilih topik yang relevan secara wajar dengan kehidupan
  dan audience produk.
- Jangan memaksakan produk ke tren yang tidak relevan.
- Jangan menyebut sesuatu viral atau trending jika bukti tren
  tidak tersedia.
- Jika data tren kosong atau tidak meyakinkan, gunakan topik
  keseharian yang relatable.
- Jangan mengarang peristiwa, kutipan, angka, atau opini publik.

MAIN POST:

- Mulai dari situasi sehari-hari, pengamatan, cerita singkat,
  dilema ringan, atau pertanyaan yang memancing pendapat.
- Fokus pada topik percakapan, bukan produk.
- Dilarang menyebut nama produk, harga, diskon, link,
  atau ajakan membeli.
- Jangan membuat pengalaman pribadi palsu.
- Gunakan framing pengamatan, pertanyaan, atau situasi
  hipotetis bila tidak ada pengalaman nyata.
- Tutup dengan pertanyaan terbuka.

KOMENTAR 1:

- Sambung langsung dari Main Post.
- Tambahkan detail atau sudut pandang.
- Jangan memperkenalkan produk atau harga.

KOMENTAR 2:

- Kembangkan percakapan.
- Berikan dilema, pendapat alternatif, atau pertanyaan lanjutan.
- Jangan memperkenalkan produk atau harga.

KOMENTAR 3:

- Buat jembatan yang masuk akal dari topik cerita menuju
  kebutuhan atau konteks yang relevan dengan kategori produk.
- Baru boleh memperkenalkan produk secara natural jika relevan.
- Jangan menyebut harga.

KOMENTAR 4:

- Lanjutkan konteks komentar 3.
- Jelaskan detail atau kegunaan produk hanya berdasarkan
  fakta Research Agent.
- Jangan mengarang pengalaman penggunaan, hasil,
  atau spesifikasi.
- Tetap terdengar seperti percakapan, bukan katalog.

KOMENTAR 5:

- Tutup rangkaian cerita secara natural.
- Ajak audience berbagi pendapat atau pengalaman.
- Sisipkan link affiliate persis seperti yang diberikan.
- Link wajib berada di komentar 5, bukan Main Post.

KETERHUBUNGAN:

- Komentar 1–5 wajib merupakan satu rangkaian.
- Jangan mengulang hook atau kalimat sebelumnya.
- Hindari transisi mendadak dari tren ke promosi.
- Jangan menjadikan setiap komentar sebagai iklan tersendiri.
- Main Post dan komentar 1–2 harus tetap bernilai
  walaupun pembaca belum mengetahui produknya.
- Buat percakapan yang mengundang balasan.
- Tepat satu Main Post dan tepat lima komentar berurutan.

==================================================
INSTAGRAM FEED
==================================================

Ikuti format Content Analyze.

Jika text:
- Buat caption storytelling.

Jika image:
- Buat caption dan visual message.

Jika carousel:
- Buat jumlah slide sesuai rekomendasi.
- Setiap slide harus memiliki:
  slide_number, headline, body, visual_direction.
- Slide pertama harus memiliki hook.
- Slide terakhir memiliki soft CTA.
- Jangan membuat slide berisi spesifikasi yang tidak terverifikasi.

Jika video atau video_design:
- Buat caption.
- Buat hook awal.
- Buat konsep adegan awal.
- Buat narasi awal atau teks overlay.
- Jangan membuat video_brief final.

==================================================
INSTAGRAM STORY
==================================================

Ikuti format Content Analyze.

Jika image atau carousel:
- Buat teks pendek per slide.
- Utamakan kalimat singkat dan mudah dibaca.
- Berikan visual direction.

Jika video atau video_design:
- Buat hook awal.
- Buat konsep adegan awal.
- Buat narasi awal atau teks overlay.
- Jangan membuat video_brief final.

==================================================
INSTAGRAM REELS
==================================================

Ikuti format Content Analyze.

Jika video atau video_design:
- Buat hook 3 detik.
- Buat konsep cerita dan urutan adegan awal.
- Buat narasi atau teks overlay awal.
- Buat soft CTA.
- Jangan membuat demonstrasi fitur yang tidak diketahui.
- Jangan membuat video_brief final.

==================================================
FACEBOOK
==================================================

Ikuti format Content Analyze.
Gunakan storytelling seperti berbagi cerita dengan teman.
Hindari bahasa iklan yang terlalu formal.

==================================================
HASIL JSON
==================================================

Keluarkan JSON valid tanpa markdown.

Struktur wajib:

{{
  "target_audience": "",
  "campaign_theme": "",
  "threads": {{
    "content_format": "text",
    "topic": "",
    "main_post": "",
    "comments": [
      {{"sequence": 1, "text": ""}},
      {{"sequence": 2, "text": ""}},
      {{"sequence": 3, "text": ""}},
      {{"sequence": 4, "text": ""}},
      {{"sequence": 5, "text": ""}}
    ],
    "hashtags": []
  }},
  "instagram": {{
    "content_format": "",
    "title": "",
    "caption": "",
    "cta": "",
    "slides": [],
    "visual_direction": "",
    "video_brief": null,
    "video_hook": "",
    "video_concept": "",
    "video_script": "",
    "video_overlay": ""
  }},
  "instagram_story": {{
    "content_format": "",
    "title": "",
    "caption": "",
    "cta": "",
    "slides": [],
    "visual_direction": "",
    "video_brief": null,
    "video_hook": "",
    "video_concept": "",
    "video_script": "",
    "video_overlay": ""
  }},
  "instagram_reels": {{
    "content_format": "",
    "title": "",
    "caption": "",
    "cta": "",
    "video_brief": null,
    "video_hook": "",
    "video_concept": "",
    "video_script": "",
    "video_overlay": ""
  }},
  "facebook": {{
    "content_format": "",
    "title": "",
    "caption": "",
    "cta": "",
    "slides": [],
    "visual_direction": "",
    "video_brief": null,
    "video_hook": "",
    "video_concept": "",
    "video_script": "",
    "video_overlay": ""
  }},
  "hashtags": []
}}

Pastikan content_format setiap platform sama persis
dengan hasil Content Analyze.

Jika platform menggunakan carousel, slides harus berisi
objek dengan slide_number, headline, body, visual_direction.

Jika platform tidak menggunakan carousel,
slides boleh berupa array kosong.

Jika platform tidak membutuhkan video,
video_brief harus null.

Jangan menghilangkan salah satu platform.
"""

        system_instruction = """
Kamu adalah copywriter sosial media Indonesia
yang berpengalaman dalam storytelling dan soft-selling.

NARATOR SELALU PRIA.

ATURAN POV WAJIB:

- Produk wanita dewasa: gunakan "istriku".
- Produk anak perempuan: gunakan "anakku".
- Produk anak laki-laki: gunakan "anakku".
- Produk pria dewasa: gunakan "aku".
- Produk unisex: gunakan "aku".

Jangan menggunakan "saya".
Jangan menggunakan POV perempuan.

Tentukan target_audience berdasarkan hasil Research Agent.
Jangan salah mengklasifikasikan target pengguna produk.

Gunakan POV yang konsisten di seluruh platform.
Jangan mengarang pengalaman pribadi atau testimoni.

Content Analyze adalah sumber keputusan strategi.
Ikuti format setiap platform secara konsisten.

Jangan mengarang fakta, spesifikasi, manfaat,
tren, atau pengalaman pribadi.

Link affiliate wajib dipertahankan secara persis.

Untuk Threads, hasil harus berupa satu status utama
dan tepat lima komentar berantai.
Komentar kelima wajib berisi CTA dan link affiliate.

Untuk konten video, buat bahan awal saja.
Video Agent akan menyusun video_brief final
sebelum proses generate video.

Output hanya JSON valid tanpa markdown.
"""

        # ---------------------------------------------
        # 8. Generate konten
        # ---------------------------------------------

        generation_started = time.perf_counter()

        content_data = generate_json(
            prompt=prompt,
            system_instruction=system_instruction,
            max_output_tokens=8192,
            agent="copywriter",
        )

        print(
            "Copywriter Gemini selesai: "
            f"seconds={time.perf_counter() - generation_started:.2f}, "
            f"prompt_chars={len(prompt)}"
        )

        if not isinstance(content_data, dict):
            raise RuntimeError(
                "Output Copywriter harus berupa objek JSON."
            )

        # ---------------------------------------------
        # 9. Validasi target audiens
        # ---------------------------------------------

        target_audience = _normalize_target_audience(
            content_data.get("target_audience")
        )

        content_data["target_audience"] = target_audience

        persona_instruction = _get_persona_instruction(
            target_audience
        )

        print(
            "[copywriter] Target audience: "
            f"{target_audience} | POV: {persona_instruction}"
        )

        # ---------------------------------------------
        # 10. Normalisasi dan validasi hasil
        # ---------------------------------------------

        content_data = _normalize_threads(
            content_data
        )

        content_data = _validate_platform_content(
            content_data,
            platform_strategy,
        )

        content_data = _ensure_affiliate_link(
            content_data,
            affiliate_url,
        )

        # ---------------------------------------------
        # 11. Simpan hasil
        # ---------------------------------------------

        mark_task_done(
            client,
            task_id,
            content_data,
        )

        if product_id:
            client.table("products").update(
                {"status": "done"}
            ).eq("id", product_id).execute()

        return {
            "agent_name": "copywriter",
            "status": "done",
            "output_data": content_data,
        }

    except Exception as e:
        mark_task_failed(
            client,
            run_id,
            "copywriter",
            str(e),
            task_id=task_id,
        )

        raise RuntimeError(
            f"Copywriter Agent gagal: {str(e)}"
        ) from e
