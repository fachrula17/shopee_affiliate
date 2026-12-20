import json
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from uuid import UUID

from app.agents.task_helpers import (
    mark_task_done,
    mark_task_failed,
    mark_task_running,
)
from app.services.database import db
from app.services.gemini_service import generate_image, generate_json
from app.services.image_renderer import render_design
from app.services.image_storage import upload_image
from app.services.product_image_finder import resolve_product_image_reference

MODEL_SEGMENT_FILES: dict[str, tuple[str, ...]] = {
    "wanita_dewasa": ("wanita_dewasa.jpg", "wanita_dewasa.png", "wanita_dewasa.jpeg"),
    "laki_laki_dewasa": ("laki_laki_dewasa.jpg", "laki_laki_dewasa.png", "laki_laki_dewasa.jpeg"),
    "remaja_wanita": ("remaja_wanita.jpg", "remaja_wanita.png", "remaja_wanita.jpeg"),
    "anak_laki_laki": ("anak_laki_laki.jpg", "anak_laki_laki.png", "anak_laki_laki.jpeg"),
}

PLATFORM_REFERENCE_CONCEPTS = {
    "facebook": (
        "Relatable Lifestyle Storytelling (1:1): setting keseharian hangat (meja kerja, dapur, ruang keluarga, "
        "atau teras rumah dengan cahaya alami pagi/sore), objek/model natural, sisakan ruang negatif bersih "
        "di area kiri-atas atau atas untuk 1 badge pill halus + headline singkat. Tanpa stiker diskon/banner merah."
    ),
    "threads": (
        "Organic Candid / Zero-Ad Feel (1:1): foto candid autentik seperti dokumentasi pribadi di kafe/meja harian "
        "dengan pencahayaan daylight lembut & depth of field natural. DILARANG menaruh teks iklan, stiker, tombol, "
        "atau banner promo di atas gambar agar terasa 100% organik saat dibaca bersama utas Threads."
    ),
    "instagram": (
        "Editorial Spotlight (9:16 Story): komposisi editorial modern vertikal dengan pencahayaan studio/rim light "
        "lembut dan latar arsitektural hangat, jaga safe margin atas dan bawah untuk UI Story, ruang lega di atas "
        "untuk headline editorial bersih dan di bawah untuk pill CTA lembut."
    ),
}


LAYOUT_ARCHITECTURES = (
    "premium_beauty_editorial",
    "lifestyle_split_warm",
    "editorial_fashion_magazine",
    "futuristic_tech_hud",
    "cozy_home_card",
    "creative_promo_pop",
)

DEFAULT_PALETTES_BY_LAYOUT = {
    "premium_beauty_editorial": ["#FBF5F2", "#F2DDD5", "#9C5B51", "#2B1E1A"],
    "lifestyle_split_warm": ["#F7EFE5", "#E8D5C4", "#B85D3B", "#2D221B"],
    "editorial_fashion_magazine": ["#F4F3EF", "#E2DFD7", "#111111", "#141414"],
    "futuristic_tech_hud": ["#0A0F1E", "#131C33", "#00D4FF", "#F3F7FF"],
    "cozy_home_card": ["#F5F1E9", "#FFFFFF", "#7A8450", "#2C2E26"],
    "creative_promo_pop": ["#FFF6E5", "#FFE0B5", "#EA580C", "#1F160F"],
}

_HEX_COLOR_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")

# Batasi concurrency agar tidak membanjiri kuota/kapasitas Gemini.
# Nilai maksimum sengaja dibatasi 2; dapat diatur ke 1 jika sering mendapat 503.
DESIGN_IMAGE_WORKERS = max(
    1,
    min(int(os.getenv("DESIGN_IMAGE_WORKERS", "2")), 2),
)

PLATFORM_MAPPING = {
    "facebook": "facebook",
    "instagram": "instagram_story",
    "threads": "threads",
}


def _detect_image_mime_type(image_bytes: bytes | None) -> str:
    """Deteksi MIME type gambar berdasarkan signature byte."""
    if not image_bytes:
        return "image/jpeg"
    if image_bytes.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if image_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if len(image_bytes) >= 12 and image_bytes[:4] == b"RIFF" and image_bytes[8:12] == b"WEBP":
        return "image/webp"
    if image_bytes.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    return "image/jpeg"


def _extract_recent_concepts(client, limit: int = 8) -> list[dict]:
    """Mengambil ringkasan konsep desain terakhir agar Gemini tidak mengulang konsep yang sama."""
    try:
        resp = (
            client.table("image_assets")
            .select("title, ai_prompt, design_data, platform, created_at")
            .order("created_at", desc=True)
            .limit(limit)
            .execute()
        )
        rows = resp.data or []
    except Exception as exc:
        print(f"[design] Gagal mengambil riwayat konsep: {exc}")
        return []

    summaries = []
    seen = set()
    for row in rows:
        ddata = row.get("design_data") if isinstance(row.get("design_data"), dict) else {}
        concept = str(ddata.get("creative_concept") or row.get("ai_prompt") or "").strip()
        layout_arch = str(ddata.get("layout_architecture") or ddata.get("layout") or "").strip()
        palette = ddata.get("dominant_colors") or ddata.get("color_palette") or []
        lighting = str(ddata.get("lighting") or "").strip()
        camera_angle = str(ddata.get("camera_angle") or "").strip()

        signature = (concept.lower(), layout_arch.lower())
        if not (concept or layout_arch) or signature in seen:
            continue
        seen.add(signature)
        summaries.append(
            {
                "platform": row.get("platform"),
                "title": row.get("title"),
                "creative_concept": concept[:120],
                "layout_architecture": layout_arch,
                "dominant_colors": palette[:4] if isinstance(palette, list) else [],
                "lighting": lighting,
                "camera_angle": camera_angle,
            }
        )
    return summaries[:5]


def _normalize_model_segment(raw: object) -> str:
    val = str(raw or "").strip().lower().replace("-", "_").replace(" ", "_")
    aliases = {
        "wanita_dewasa": "wanita_dewasa",
        "wanita": "wanita_dewasa",
        "perempuan_dewasa": "wanita_dewasa",
        "ibu": "wanita_dewasa",
        "adult_female": "wanita_dewasa",
        "adult_women": "wanita_dewasa",
        "laki_laki_dewasa": "laki_laki_dewasa",
        "pria_dewasa": "laki_laki_dewasa",
        "pria": "laki_laki_dewasa",
        "laki_laki": "laki_laki_dewasa",
        "cowok_dewasa": "laki_laki_dewasa",
        "adult_male": "laki_laki_dewasa",
        "adult_men": "laki_laki_dewasa",
        "remaja_wanita": "remaja_wanita",
        "remaja_perempuan": "remaja_wanita",
        "abg_wanita": "remaja_wanita",
        "teen_girl": "remaja_wanita",
        "anak_laki_laki": "anak_laki_laki",
        "anak_lakilaki": "anak_laki_laki",
        "anak_laki": "anak_laki_laki",
        "anak_cowok": "anak_laki_laki",
        "boy": "anak_laki_laki",
    }
    return aliases.get(val, "none")


def _resolve_model_segment(
    product_details: dict,
    research_data: dict,
    copywriter_data: dict,
    llm_segment: object = None,
) -> str:
    """
    Menentukan apakah produk menggunakan salah satu dari 4 model orang (`frontend/model`)
    atau tanpa model (`none`):
    - wanita_dewasa -> wanita_dewasa.jpg
    - laki_laki_dewasa -> laki_laki_dewasa.jpg
    - remaja_wanita -> remaja_wanita.jpg
    - anak_laki_laki -> anak_laki_laki.png/jpg
    - Selain itu (unisex, anak perempuan, perlengkapan rumah umum, dll.) -> none (tanpa model).
    """
    text_blob = " ".join(
        str(x or "")
        for x in (
            product_details.get("name"),
            product_details.get("category"),
            research_data.get("product_name"),
            research_data.get("target_audience"),
            research_data.get("category"),
        )
    ).lower()

    audience_cw = str(copywriter_data.get("target_audience") or "").strip().lower()

    # Anak perempuan tidak termasuk daftar model -> buat gambar tanpa model
    if audience_cw == "anak_perempuan" or any(
        kw in text_blob
        for kw in ("anak perempuan", "anak cewek", "gamis anak", "dress anak", "baju anak perempuan")
    ):
        return "none"

    if any(
        kw in text_blob
        for kw in ("anak laki", "anak cowok", "koko anak", "setelan anak laki", "kaos anak laki", "sepatu anak laki")
    ) or audience_cw == "anak_laki_laki":
        return "anak_laki_laki"

    if any(
        kw in text_blob
        for kw in ("remaja wanita", "remaja perempuan", "abg", "mahasiswi", "pelajar putri", "sma", "smp", "teen girl", "hijab remaja", "korean style cewek")
    ):
        return "remaja_wanita"

    llm_norm = _normalize_model_segment(llm_segment)
    if llm_norm in MODEL_SEGMENT_FILES:
        # Jaga agar produk unisex/umum tidak dipaksakan memakai model
        if audience_cw == "unisex" and not any(
            kw in text_blob
            for kw in ("wanita", "cewek", "pria", "cowok", "gamis", "mukena", "hijab", "dress", "handbag wanita", "sarung", "koko")
        ):
            return "none"
        return llm_norm

    if audience_cw == "wanita_dewasa" or any(
        kw in text_blob
        for kw in ("wanita dewasa", "muslimah", "gamis", "mukena", "handbag wanita", "dress kondangan", "tas wanita", "sandal wanita", "jam tangan wanita", "cewek")
    ):
        return "wanita_dewasa"

    if audience_cw in ("pria_dewasa", "laki_laki_dewasa") or any(
        kw in text_blob
        for kw in ("pria dewasa", "laki-laki dewasa", "jam tangan pria", "kaos polo pria", "parfum pria", "cowok", "sarung", "bapak")
    ):
        return "laki_laki_dewasa"

    return "none"


def _candidate_model_dirs() -> list[Path]:
    """Prioritaskan folder frontend/model, lalu backend/assets/models untuk deployment Vercel."""
    backend_dir = Path(__file__).resolve().parents[2]
    repo_root = backend_dir.parent
    return [
        repo_root / "frontend" / "model",
        backend_dir / "assets" / "models",
    ]


def _load_model_reference(model_segment: str) -> tuple[bytes | None, str, str | None]:
    filenames = MODEL_SEGMENT_FILES.get(model_segment)
    if not filenames:
        return None, "image/jpeg", None

    for folder in _candidate_model_dirs():
        for fname in filenames:
            path = folder / fname
            if path.is_file():
                data = path.read_bytes()
                return data, _detect_image_mime_type(data), fname

    print(f"[design] File model untuk segmen '{model_segment}' tidak ditemukan di frontend/model.")
    return None, "image/jpeg", None


def _normalize_blueprint(
    blueprint: dict,
    platform_key: str,
    model_segment: str = "none",
    model_filename: str | None = None,
) -> dict:
    """Menjaga kelengkapan field kreatif & kompatibilitas dengan quality/video/renderer."""
    normalized = dict(blueprint)

    default_ratios = {
        "facebook": "1:1",
        "instagram": "9:16",
        "threads": "1:1",
    }
    aspect_ratio = str(normalized.get("aspect_ratio") or "").strip()
    if aspect_ratio not in ("1:1", "4:5", "9:16"):
        aspect_ratio = default_ratios.get(platform_key, "1:1")
    normalized["aspect_ratio"] = aspect_ratio

    layout_arch = str(
        normalized.get("layout_architecture") or normalized.get("layout") or ""
    ).strip().lower()
    if layout_arch not in LAYOUT_ARCHITECTURES:
        layout_arch = (
            "editorial_fashion_magazine"
            if platform_key == "instagram"
            else "lifestyle_split_warm"
        )
    normalized["layout_architecture"] = layout_arch
    normalized["layout"] = str(normalized.get("layout") or layout_arch)
    normalized["visual_source"] = str(normalized.get("visual_source") or "ai_generated")
    normalized["model_segment"] = model_segment
    normalized["model_file"] = model_filename
    normalized["use_human_model"] = bool(model_filename)

    # Konsep Threads: organic candid / zero-ad feel tanpa overlay teks promosi
    if platform_key == "threads":
        normalized["suppress_text_overlay"] = True
        normalized["badge_text"] = ""
    else:
        normalized["suppress_text_overlay"] = bool(
            normalized.get("suppress_text_overlay", False)
        )

    raw_colors = normalized.get("dominant_colors") or normalized.get("color_palette") or []
    valid_colors = [
        str(c).strip()
        for c in raw_colors
        if isinstance(c, str) and _HEX_COLOR_RE.match(c.strip())
    ]
    fallback_palette = DEFAULT_PALETTES_BY_LAYOUT[layout_arch]
    while len(valid_colors) < 4:
        valid_colors.append(fallback_palette[len(valid_colors)])
    normalized["dominant_colors"] = valid_colors[:4]
    normalized["color_palette"] = valid_colors[:4]

    if not normalized.get("creative_concept"):
        normalized["creative_concept"] = layout_arch.replace("_", " ").title()
    if not normalized.get("visual_concept"):
        normalized["visual_concept"] = (
            f"{normalized['creative_concept']} — "
            f"{normalized.get('visual_style') or normalized.get('object_composition') or ''}"
        ).strip(" —")
    if not normalized.get("background_style"):
        normalized["background_style"] = str(
            normalized.get("background_direction") or layout_arch
        )

    motifs = normalized.get("background_motifs")
    if not isinstance(motifs, list):
        normalized["background_motifs"] = ["radial_glow"]

    return normalized


def _build_image_generation_prompt(
    blueprint: dict,
    platform_key: str = "facebook",
    product_name: str = "",
    has_model_ref: bool = False,
    model_segment: str = "none",
) -> str:
    """Menyusun prompt visual produk berdasarkan konsep tiap platform dan model opsional."""
    platform_concept = PLATFORM_REFERENCE_CONCEPTS.get(
        platform_key, PLATFORM_REFERENCE_CONCEPTS["facebook"]
    )
    if has_model_ref:
        model_direction = (
            f"Include the EXACT human model from the second attached reference image "
            f"(segment: {model_segment}). Preserve their natural face, skin tone, hair/hijab, "
            f"and authentic Indonesian look. Show them naturally holding, wearing, or using the "
            f"exact product from the first reference image in a relaxed candid/lifestyle pose."
        )
        reference_block = """
PRODUCT & MODEL PRESERVATION:
- The FIRST reference image shows the exact product. Preserve its recognizable shape, color, material, and details accurately.
- The SECOND reference image shows the exact human model. Keep the model's facial identity and appearance consistent while interacting naturally with the product.
- Do not replace the product or swap the model with a stranger.
- Do not include text, letters, numbers, watermarks, price tags, or promotional stickers.
- Leave clean breathing negative space matching the platform concept for later editorial typography (except Threads which stays pure candid photo).
""".strip()
    else:
        model_direction = (
            "NO HUMAN MODEL: do NOT show any person, face, body, or hands in the frame. "
            "Make the product itself the sole visual hero."
        )
        reference_block = """
PRODUCT PRESERVATION (NO MODEL):
- Use the first reference image to understand and preserve the exact product shape, color, material, proportions, and surface details.
- Do NOT include any human person, face, hand, or human model in the scene.
- Create a fresh, realistic editorial/lifestyle/candid scene appropriate for the platform concept.
- Fill the entire canvas edge-to-edge with natural shadows, realistic depth, and clean negative space; no text, letters, price tags, or stickers.
""".strip()

    return f"""
Create a realistic commercial social media campaign photograph.

PRODUCT:
{product_name}

PLATFORM CONCEPT:
{platform_concept}

CREATIVE CONCEPT:
{blueprint.get("creative_concept", "")}

ART DIRECTION:
{blueprint.get("visual_style", "")}

HUMAN MODEL DIRECTION:
{model_direction}

BACKGROUND:
{blueprint.get("background_direction", "")}

OBJECT COMPOSITION:
{blueprint.get("object_composition", "")}

LIGHTING:
{blueprint.get("lighting", "")}

CAMERA ANGLE:
{blueprint.get("camera_angle", "")}

COLOR DIRECTION:
{json.dumps(blueprint.get("dominant_colors", []), ensure_ascii=False)}

ADDITIONAL VISUAL DIRECTION:
{blueprint.get("image_generation_prompt", "")}

{reference_block}
""".strip()


def _generate_platform_image(
    platform_key: str,
    blueprint: dict,
    product_image_bytes: bytes | None,
    product_image_mime_type: str,
    product_name: str = "",
    model_image_bytes: bytes | None = None,
    model_image_mime_type: str = "image/jpeg",
    model_segment: str = "none",
):
    """Generate visual AI untuk satu platform. Fungsi ini dijalankan di worker terpisah."""
    started = time.perf_counter()
    prompt = _build_image_generation_prompt(
        blueprint,
        platform_key=platform_key,
        product_name=product_name,
        has_model_ref=bool(model_image_bytes),
        model_segment=model_segment,
    )

    try:
        result = generate_image(
            prompt=prompt,
            aspect_ratio=str(blueprint.get("aspect_ratio") or "1:1"),
            reference_image_bytes=product_image_bytes,
            reference_image_mime_type=product_image_mime_type,
            model_image_bytes=model_image_bytes,
            model_image_mime_type=model_image_mime_type,
        )
        elapsed = time.perf_counter() - started
        print(
            f"[design] Image generation {platform_key}: "
            f"{elapsed:.1f}s | model={model_segment} | result={'available' if result else 'empty'}"
        )
        return result
    except Exception as exc:
        elapsed = time.perf_counter() - started
        print(
            f"[design] Image generation {platform_key} gagal "
            f"setelah {elapsed:.1f}s: {exc}"
        )
        return None


def run_design_agent(run_id: UUID, revision_context: dict | None = None) -> dict:
    """
    Design Agent:
    1. Membaca hasil Research dan Copywriter.
    2. Membuat tiga blueprint desain.
    3. Menyimpan tiga aset desain ke image_assets.
    4. Generate gambar AI dengan concurrency terbatas.
    5. Render dan upload aset, lalu menandai task selesai.
    """
    agent_started = time.perf_counter()
    client = db()
    design_task_id = None

    try:
        stage_started = time.perf_counter()

        run_response = (
            client.table("agent_runs")
            .select("id, product_id")
            .eq("id", str(run_id))
            .single()
            .execute()
        )
        run_data = run_response.data

        if not run_data:
            raise RuntimeError("Agent run tidak ditemukan.")

        product_id = run_data.get("product_id")
        product_details = {}
        product_image_url = None

        if product_id:
            prod_resp = (
                client.table("products")
                .select("name, category, price, image_url, affiliate_url")
                .eq("id", product_id)
                .limit(1)
                .execute()
            )
            if prod_resp.data:
                product_details = prod_resp.data[0]
                product_image_url = product_details.get("image_url")

        tasks_response = (
            client.table("agent_tasks")
            .select("*")
            .eq("run_id", str(run_id))
            .execute()
        )
        tasks = tasks_response.data or []

        research_task = next(
            (
                task for task in tasks
                if task["agent_name"] == "research"
                and task["status"] == "done"
            ),
            None,
        )
        copywriter_task = next(
            (
                task for task in tasks
                if task["agent_name"] == "copywriter"
                and task["status"] == "done"
            ),
            None,
        )
        design_task = next(
            (task for task in tasks if task["agent_name"] == "design"),
            None,
        )

        if not research_task:
            raise RuntimeError("Hasil Research Agent belum tersedia.")
        if not copywriter_task:
            raise RuntimeError("Hasil Copywriter Agent belum tersedia.")
        if not design_task:
            raise RuntimeError("Design task tidak ditemukan.")

        design_task_id = design_task["id"]
        mark_task_running(client, run_id, design_task_id, "design")

        research_data = research_task["output_data"] or {}
        copywriter_data = copywriter_task["output_data"] or {}

        print(
            f"[design] Load run, product, dan task selesai "
            f"{time.perf_counter() - stage_started:.1f}s"
        )

        stage_started = time.perf_counter()
        previous_concepts = _extract_recent_concepts(client, limit=8)
        print(
            f"[design] Ambil riwayat konsep selesai "
            f"{time.perf_counter() - stage_started:.1f}s"
        )

        stage_started = time.perf_counter()
        product_name_for_search = (
            product_details.get("name")
            or research_data.get("product_name")
            or ""
        )
        image_ref = resolve_product_image_reference(
            client=client,
            product_id=str(product_id) if product_id else None,
            product_name=str(product_name_for_search),
            affiliate_url=product_details.get("affiliate_url"),
            existing_image_url=product_image_url,
            category=product_details.get("category"),
        )
        product_image_url = image_ref.get("image_url") or product_image_url
        product_image_bytes = image_ref.get("image_bytes")
        product_image_mime_type = _detect_image_mime_type(product_image_bytes)

        if product_image_url:
            product_details["image_url"] = product_image_url

        print(
            f"[design] Resolusi referensi produk selesai "
            f"{time.perf_counter() - stage_started:.1f}s | "
            f"reference={'available' if product_image_bytes else 'unavailable'}"
        )

        preliminary_segment = _resolve_model_segment(
            product_details=product_details,
            research_data=research_data,
            copywriter_data=copywriter_data,
        )
        model_ref_bytes, model_ref_mime, model_filename = _load_model_reference(
            preliminary_segment
        )

        vision_note = (
            "Foto referensi produk asli DILAMPIRKAN bersama prompt ini. Amati warna, bentuk, material, dan nuansa foto tersebut agar palet warna dominan, pencahayaan, dan konsep desainmu selaras dengan tampilan produk aslinya."
            if product_image_bytes
            else "Foto referensi produk belum tersedia; buat konsep desain yang tetap kuat dan selaras dengan kategori produk."
        )
        model_note = (
            f"Segmen terdeteksi menggunakan model orang: '{preliminary_segment}' (file: {model_filename}). "
            "Konsep visual HARUS menampilkan model tersebut berinteraksi/memakai/memegang produk secara natural."
            if model_filename
            else "Produk ini TIDAK memakai model manusia (segment='none' — berlaku untuk produk unisex, anak perempuan, perlengkapan rumah/dapur umum). Buat fokus produk tanpa manusia."
        )

        prompt = f"""
Kamu adalah Autonomous Creative Art Director & Design Agent untuk sistem Shopee Affiliate.
Tugasmu adalah mengambil KEPUTUSAN KREATIF SENDIRI yang segar dan sesuai referensi konsep tiap platform.

Data produk terverifikasi:
{json.dumps(product_details, ensure_ascii=False)}

Panduan referensi visual:
{vision_note}

Panduan penggunaan model orang (WAJIB):
{model_note}
Aturan penentuan "model_segment":
- "wanita_dewasa" -> khusus barang untuk wanita dewasa (pakai wanita_dewasa.jpg)
- "laki_laki_dewasa" -> khusus barang untuk laki-laki dewasa (pakai laki_laki_dewasa.jpg)
- "remaja_wanita" -> khusus barang untuk remaja wanita (pakai remaja_wanita.jpg)
- "anak_laki_laki" -> khusus barang untuk anak laki-laki (pakai anak_laki_laki.png/jpg)
- "none" -> selain kategori di atas (produk unisex, anak perempuan, alat rumah tangga umum, dll.) WAJIB tanpa model!

Konsep Referensi Wajib per Platform:
- facebook (1:1): {PLATFORM_REFERENCE_CONCEPTS["facebook"]}
- threads (1:1): {PLATFORM_REFERENCE_CONCEPTS["threads"]}
- instagram (9:16): {PLATFORM_REFERENCE_CONCEPTS["instagram"]}

Informasi riset produk:
{json.dumps(research_data, ensure_ascii=False)}

KONTEKS REVISI QUALITY:
{json.dumps(revision_context or {}, ensure_ascii=False)}

Konten copywriting (soft selling):
{json.dumps(copywriter_data, ensure_ascii=False)}

Riwayat konsep desain sebelumnya (DILARANG mengulang konsep, palet warna dominan, lighting, atau layout yang sama jika sudah pernah dipakai):
{json.dumps(previous_concepts, ensure_ascii=False)}

Panduan inspirasi konsep berdasarkan kategori / karakter produk (kamu boleh berinovasi dan menyesuaikan secara kreatif):
- Skincare / Kecantikan / Kosmetik -> Premium beauty campaign (layout_architecture: "premium_beauty_editorial")
- Peralatan dapur / Masak / Minuman -> Lifestyle photography (layout_architecture: "lifestyle_split_warm")
- Fashion / Pakaian / Tas / Sepatu -> Editorial fashion (layout_architecture: "editorial_fashion_magazine")
- Elektronik / Gadget / Audio / Aksesoris Tech -> Futuristic product advertising (layout_architecture: "futuristic_tech_hud")
- Perlengkapan rumah / Kamar / Dekorasi -> Cozy lifestyle (layout_architecture: "cozy_home_card")
- Produk murah / Kebutuhan harian / Impulsif -> Creative promotional campaign (layout_architecture: "creative_promo_pop")

Untuk SETIAP platform (facebook 1:1, instagram 9:16, threads 1:1), tentukan keputusan kreatif secara mandiri pada 8 dimensi berikut:
1. "object_composition": komposisi fotografi full-bleed mengikuti konsep referensi tiap platform; DILARANG memakai product card kotak atau stiker promo murahan.
2. "dominant_colors": array 4 warna hex kontras & harmonis dengan format [background_primary, background_secondary_atau_surface, accent_color, text_primary].
3. "background_direction": suasana fotografi sinematik/editorial yang sesuai platform (meja kerja/rumah untuk FB, kafe/meja candid untuk Threads, dinding arsitektural/studio hangat untuk IG).
4. "lighting": pilih 1 dari ["soft_studio_rim", "warm_golden_sunbeam", "neon_cyber_glow", "high_key_bright", "diffused_editorial"].
5. "camera_angle": pilih 1 dari ["eye_level_hero", "flatlay_top_down", "45_degree_three_quarter", "low_angle_monumental", "macro_detail_crop"].
6. "typography_style": pilih 1 dari ["editorial_bold", "clean_modern", "tech_condensed", "playful_pop", "serif_luxury"].
7. "visual_style": deskripsi gaya visual modern, autentik, dan sesuai karakter platform.
8. "promo_layout": untuk Facebook letakkan badge pill singkat + headline bersih di ruang negatif atas-kiri; untuk Instagram Story headline editorial di atas + pill CTA lembut di bawah; untuk Threads TANPA teks di gambar.
Dan pilih "layout_architecture" dari salah satu:
["premium_beauty_editorial", "lifestyle_split_warm", "editorial_fashion_magazine", "futuristic_tech_hud", "cozy_home_card", "creative_promo_pop"]
(Berikan variasi nuansa untuk Facebook, Instagram Story, dan Threads, dan JANGAN mengulang konsep dari riwayat di atas).

Ketentuan wajib:
- Gunakan HANYA fakta produk terverifikasi; DILARANG mengarang harga, persentase diskon fiktif, klaim medis/berlebihan, atau merek/logo palsu.
- Untuk facebook: "badge_text" berisi label suasana singkat 2-3 kata (mis. "Teman Kerja Harian"), "headline" singkat 3-6 kata, "supporting_text" opsional sangat ringkas, "cta" kosong.
- Untuk threads: "headline" hanya sebagai judul internal (renderer TIDAK menampilkan teks iklan di gambar Threads), "badge_text": "", "cta": "".
- Untuk instagram: "headline" editorial singkat 3-5 kata, "badge_text": "", "cta" pill halus 2-3 kata (mis. "Intip Detailnya").
- "image_generation_prompt": deskripsi bahasa Inggris untuk foto full-bleed sesuai konsep platform (dan menyertakan arahan interaksi model bila segmen memakai model, atau tegas tanpa manusia bila "none"), tanpa teks/huruf.

Keluarkan JSON valid sesuai skema tepat berikut:
{{
  "model_segment": "{preliminary_segment}",
  "facebook": {{
    "aspect_ratio": "1:1",
    "creative_concept": "",
    "layout_architecture": "",
    "object_composition": "",
    "dominant_colors": ["#...", "#...", "#...", "#..."],
    "color_palette": ["#...", "#...", "#...", "#..."],
    "background_direction": "",
    "background_motifs": ["radial_glow"],
    "lighting": "",
    "camera_angle": "",
    "typography_style": "",
    "visual_style": "",
    "promo_layout": "",
    "badge_text": "",
    "headline": "",
    "supporting_text": "",
    "cta": "",
    "visual_concept": "",
    "background_style": "",
    "layout": "",
    "image_generation_prompt": ""
  }},
  "instagram": {{
    "aspect_ratio": "9:16",
    "creative_concept": "",
    "layout_architecture": "",
    "object_composition": "",
    "dominant_colors": ["#...", "#...", "#...", "#..."],
    "color_palette": ["#...", "#...", "#...", "#..."],
    "background_direction": "",
    "background_motifs": ["radial_glow"],
    "lighting": "",
    "camera_angle": "",
    "typography_style": "",
    "visual_style": "",
    "promo_layout": "",
    "badge_text": "",
    "headline": "",
    "supporting_text": "",
    "cta": "",
    "visual_concept": "",
    "background_style": "",
    "layout": "",
    "image_generation_prompt": ""
  }},
  "threads": {{
    "aspect_ratio": "1:1",
    "creative_concept": "",
    "layout_architecture": "",
    "object_composition": "",
    "dominant_colors": ["#...", "#...", "#...", "#..."],
    "color_palette": ["#...", "#...", "#...", "#..."],
    "background_direction": "",
    "background_motifs": ["radial_glow"],
    "lighting": "",
    "camera_angle": "",
    "typography_style": "",
    "visual_style": "",
    "promo_layout": "",
    "badge_text": "",
    "headline": "",
    "supporting_text": "",
    "cta": "",
    "visual_concept": "",
    "background_style": "",
    "layout": "",
    "image_generation_prompt": ""
  }}
}}
"""

        system_instruction = """
Kamu adalah Creative Art Director senior untuk kampanye sosial media e-commerce.
Setiap keputusan warna, pencahayaan, sudut kamera, tipografi, dan tata letak harus terasa unik, modern, berkarakter sesuai produk, dan tidak pernah mengulang konsep sebelumnya.
Jangan mengarang fakta, harga, atau diskon produk.
Keluarkan JSON valid tanpa markdown.
"""

        stage_started = time.perf_counter()
        design_data = generate_json(
            prompt=prompt,
            system_instruction=system_instruction,
            image_bytes=product_image_bytes,
            image_mime_type=product_image_mime_type,
        )

        if not isinstance(design_data, dict):
            raise RuntimeError("Output Design Agent harus berupa objek JSON.")

        final_model_segment = _resolve_model_segment(
            product_details=product_details,
            research_data=research_data,
            copywriter_data=copywriter_data,
            llm_segment=design_data.get("model_segment"),
        )
        if final_model_segment != preliminary_segment:
            model_ref_bytes, model_ref_mime, model_filename = _load_model_reference(
                final_model_segment
            )
        design_data["model_segment"] = final_model_segment
        design_data["model_file"] = model_filename

        for platform_key in ("facebook", "instagram", "threads"):
            blueprint = design_data.get(platform_key)
            if not isinstance(blueprint, dict):
                raise RuntimeError(f"Blueprint {platform_key} tidak valid.")
            design_data[platform_key] = _normalize_blueprint(
                blueprint,
                platform_key,
                model_segment=final_model_segment,
                model_filename=model_filename,
            )

        print(
            f"[design] Generate blueprint selesai "
            f"{time.perf_counter() - stage_started:.1f}s | "
            f"model_segment={final_model_segment} | model_file={model_filename or 'none'}"
        )

        # Buat/update ketiga record image_assets terlebih dahulu.
        # Operasi database tetap sequential; hanya request generate gambar yang paralel.
        prepared_assets = []
        stage_started = time.perf_counter()

        for key, platform in PLATFORM_MAPPING.items():
            blueprint = design_data[key]
            ai_summary = (
                f"{blueprint.get('creative_concept', '')} | "
                f"{blueprint.get('layout_architecture', '')} | "
                f"{blueprint.get('visual_style', '')}"
            ).strip(" |")

            asset_payload = {
                "run_id": str(run_id),
                "product_id": product_id,
                "platform": platform,
                "aspect_ratio": blueprint.get("aspect_ratio", "1:1"),
                "title": blueprint.get("headline", key.title()),
                "ai_prompt": ai_summary or blueprint.get("visual_concept", ""),
                "design_data": blueprint,
                "status": "draft",
            }

            existing_response = (
                client.table("image_assets")
                .select("id")
                .eq("run_id", str(run_id))
                .eq("platform", platform)
                .execute()
            )
            existing_assets = existing_response.data or []

            if existing_assets:
                asset_response = (
                    client.table("image_assets")
                    .update(asset_payload)
                    .eq("id", existing_assets[0]["id"])
                    .execute()
                )
            else:
                asset_response = (
                    client.table("image_assets")
                    .insert(asset_payload)
                    .execute()
                )

            if not asset_response.data:
                raise RuntimeError(f"Gagal menyimpan image asset: {platform}")

            prepared_assets.append(
                {
                    "key": key,
                    "platform": platform,
                    "blueprint": blueprint,
                    "asset_id": asset_response.data[0]["id"],
                }
            )

        print(
            f"[design] Persiapan 3 image_assets selesai "
            f"{time.perf_counter() - stage_started:.1f}s"
        )

        # Jalankan generate gambar maksimal 2 request secara bersamaan.
        # Hasil dikumpulkan berdasarkan key agar tidak tertukar antar-platform.
        generation_started = time.perf_counter()
        generated_images = {}

        worker_count = min(DESIGN_IMAGE_WORKERS, len(prepared_assets))
        with ThreadPoolExecutor(max_workers=worker_count) as executor:
            future_to_key = {
                executor.submit(
                    _generate_platform_image,
                    item["key"],
                    item["blueprint"],
                    product_image_bytes,
                    product_image_mime_type,
                    str(product_name_for_search),
                    model_ref_bytes,
                    model_ref_mime,
                    final_model_segment,
                ): item["key"]
                for item in prepared_assets
            }

            for future in as_completed(future_to_key):
                key = future_to_key[future]
                try:
                    generated_images[key] = future.result()
                except Exception as exc:
                    # Pengaman tambahan: satu platform gagal tidak menghentikan platform lain.
                    print(f"[design] Worker {key} gagal: {exc}")
                    generated_images[key] = None

        print(
            f"[design] Semua request generate gambar selesai "
            f"{time.perf_counter() - generation_started:.1f}s "
            f"| workers={worker_count}"
        )

        # Render dan upload tetap sequential untuk mengurangi beban memori,
        # menghindari konflik file, dan menjaga stabilitas Supabase Storage.
        saved_assets = []
        render_upload_started = time.perf_counter()

        for item in prepared_assets:
            key = item["key"]
            platform = item["platform"]
            blueprint = item["blueprint"]
            asset_id = item["asset_id"]
            ai_product_visual_bytes = generated_images.get(key)

            render_started = time.perf_counter()
            local_path = render_design(
                asset_id=UUID(asset_id),
                design_data=blueprint,
                ai_product_visual_bytes=ai_product_visual_bytes,
                product_reference_bytes=product_image_bytes,
                model_reference_bytes=model_ref_bytes,
            )
            render_elapsed = time.perf_counter() - render_started

            upload_started = time.perf_counter()
            storage_path = upload_image(
                asset_id=asset_id,
                local_path=local_path,
            )
            upload_elapsed = time.perf_counter() - upload_started

            updated_asset = (
                client.table("image_assets")
                .select("*")
                .eq("id", asset_id)
                .single()
                .execute()
            )
            if not updated_asset.data:
                raise RuntimeError(
                    f"Gagal mengambil image asset setelah upload: {platform}"
                )

            saved_assets.append(updated_asset.data)

            print(
                f"[design] Asset selesai: {platform} | "
                f"render={render_elapsed:.1f}s | "
                f"upload={upload_elapsed:.1f}s | "
                f"storage={storage_path}"
            )

        print(
            f"[design] Render + upload seluruh aset selesai "
            f"{time.perf_counter() - render_upload_started:.1f}s"
        )

        # Task baru ditandai done setelah semua asset berhasil dibuat dan di-upload.
        mark_task_done(client, design_task_id, design_data)

        total_elapsed = time.perf_counter() - agent_started
        print(f"[design] RUN {run_id} selesai dalam {total_elapsed:.1f}s")

        return {
            "agent_name": "design",
            "status": "done",
            "output_data": design_data,
            "saved_assets": saved_assets,
        }

    except Exception as exc:
        try:
            mark_task_failed(
                client,
                run_id,
                "design",
                str(exc),
                task_id=design_task_id,
            )
        except Exception as task_error:
            print(f"[design] Gagal memperbarui status task: {task_error}")

        raise RuntimeError(f"Design Agent gagal: {str(exc)}") from exc
