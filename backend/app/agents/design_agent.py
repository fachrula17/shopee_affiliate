import json
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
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


def _normalize_blueprint(blueprint: dict, platform_key: str) -> dict:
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
        layout_arch = "lifestyle_split_warm"
    normalized["layout_architecture"] = layout_arch
    normalized["layout"] = str(normalized.get("layout") or layout_arch)
    normalized["visual_source"] = str(normalized.get("visual_source") or "ai_generated")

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


def _build_image_generation_prompt(blueprint: dict) -> str:
    """Menyusun prompt visual produk berdasarkan blueprint tiap platform."""
    return f"""
Create a premium commercial product photograph based on the
provided reference image. The reference image is for product
identity only, not for copying the original photograph.

CREATIVE CONCEPT:
{blueprint.get("creative_concept", "")}

VISUAL STYLE:
{blueprint.get("visual_style", "")}

BACKGROUND DIRECTION:
{blueprint.get("background_direction", "")}

OBJECT COMPOSITION:
{blueprint.get("object_composition", "")}

LIGHTING:
{blueprint.get("lighting", "")}

CAMERA ANGLE:
{blueprint.get("camera_angle", "")}

COLOR PALETTE:
{json.dumps(blueprint.get("dominant_colors", []), ensure_ascii=False)}

IMAGE GENERATION DIRECTION:
{blueprint.get("image_generation_prompt", "")}

PRODUCT PRESERVATION:
- Use the reference image only to understand the actual product.
- Generate a completely new commercial product photograph.
- Preserve recognizable product identity, shape, color, material,
  pattern, proportions, and important details as closely as possible.
- Do not replace the product with a different product.
- Do not invent product features, accessories, labels, or branding.
- Do not reproduce or reuse the original image background or composition.
- Create a new environment that follows the selected creative concept.
- Create a full-bleed editorial advertising photograph that fills the entire canvas edge-to-edge.
- Make the product large, visually dominant, elegant, and naturally integrated into the scene.
- Use an art-directed lifestyle/studio environment, cinematic light, natural shadows, and generous negative space for later typography.
- No card, product frame, rectangular panel, border, mockup, badge, sticker, button, or boxed composition.
- Do not crop essential product identity/details; keep the product recognizable.
- Do not include text, letters, numbers, logos, or watermarks.
- Do not include promotional badges or typography.

Generate the product visual only.
""".strip()


def _generate_platform_image(
    platform_key: str,
    blueprint: dict,
    product_image_bytes: bytes | None,
    product_image_mime_type: str,
):
    """Generate visual AI untuk satu platform. Fungsi ini dijalankan di worker terpisah."""
    started = time.perf_counter()
    prompt = _build_image_generation_prompt(blueprint)

    try:
        result = generate_image(
            prompt=prompt,
            aspect_ratio=str(blueprint.get("aspect_ratio") or "1:1"),
            reference_image_bytes=product_image_bytes,
            reference_image_mime_type=product_image_mime_type,
        )
        elapsed = time.perf_counter() - started
        print(
            f"[design] Image generation {platform_key}: "
            f"{elapsed:.1f}s | result={'available' if result else 'empty'}"
        )
        return result
    except Exception as exc:
        elapsed = time.perf_counter() - started
        print(
            f"[design] Image generation {platform_key} gagal "
            f"setelah {elapsed:.1f}s: {exc}"
        )
        # Renderer tetap dijalankan agar fallback yang tersedia tetap bisa dipakai.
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

        vision_note = (
            "Foto referensi produk asli DILAMPIRKAN bersama prompt ini. Amati warna, bentuk, material, dan nuansa foto tersebut agar palet warna dominan, pencahayaan, dan konsep desainmu selaras dengan tampilan produk aslinya."
            if product_image_bytes
            else "Foto referensi produk belum tersedia; buat konsep desain yang tetap kuat dan selaras dengan kategori produk."
        )

        prompt = f"""
Kamu adalah Autonomous Creative Art Director & Design Agent untuk sistem Shopee Affiliate.
Tugasmu adalah mengambil KEPUTUSAN KREATIF SENDIRI yang segar dan tidak template-an untuk produk berikut.

Data produk terverifikasi:
{json.dumps(product_details, ensure_ascii=False)}

Panduan referensi visual:
{vision_note}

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
1. "object_composition": komposisi fotografi produk full-bleed, produk besar dan dominan, framing editorial bebas/asimetris. DILARANG memakai product card, frame kotak, border, panel, atau mockup kartu.
2. "dominant_colors": array 4 warna hex kontras & harmonis dengan format [background_primary, background_secondary_atau_surface, accent_color, text_primary] (WAJIB kontras teks tinggi agar mudah dibaca!).
3. "background_direction": suasana fotografi sinematik/editorial yang menyatu dengan foto produk. Hindari frame, garis tepi, panel, card, badge, dan ornamen berbentuk kotak. Motif hanya berupa cahaya, bayangan, tekstur, bokeh, atau elemen organik yang natural.
4. "lighting": pilih 1 dari ["soft_studio_rim", "warm_golden_sunbeam", "neon_cyber_glow", "high_key_bright", "diffused_editorial"].
5. "camera_angle": pilih 1 dari ["eye_level_hero", "flatlay_top_down", "45_degree_three_quarter", "low_angle_monumental", "macro_detail_crop"].
6. "typography_style": pilih 1 dari ["editorial_bold", "clean_modern", "tech_condensed", "playful_pop", "serif_luxury"].
7. "visual_style": deskripsi gaya visual premium, modern, elegan, dan sesuai kategori produk.
8. "promo_layout": penempatan headline dan supporting text secara editorial di ruang negatif; tanpa badge promosi dan tanpa kotak teks.
Dan pilih "layout_architecture" dari salah satu:
["premium_beauty_editorial", "lifestyle_split_warm", "editorial_fashion_magazine", "futuristic_tech_hud", "cozy_home_card", "creative_promo_pop"]
(Berikan variasi komposisi atau nuansa yang cocok untuk karakter masing-masing platform Facebook, Instagram Story, dan Threads, dan JANGAN mengulang konsep dari riwayat di atas).

Ketentuan wajib:
- Gunakan HANYA fakta produk terverifikasi; DILARANG mengarang harga, persentase diskon fiktif, klaim medis/berlebihan, atau merek/logo palsu.
- Headline dan supporting_text singkat, elegan, natural, mudah dibaca.
- Produk harus memenuhi perhatian visual; teks ditempatkan pada ruang negatif.
- Tidak boleh ada frame kotak, card, border, mockup, badge, stiker, atau tombol CTA.
- Jangan gunakan badge_text, label promo, stiker, tombol, panel, frame, atau card. Isi badge_text dengan string kosong.
- "image_generation_prompt": deskripsi bahasa Inggris untuk foto kampanye produk full-bleed, tanpa teks/huruf, tanpa frame/card/border, produk besar dan dominan.

Keluarkan JSON valid sesuai skema tepat berikut:
{{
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

        for platform_key in ("facebook", "instagram", "threads"):
            blueprint = design_data.get(platform_key)
            if not isinstance(blueprint, dict):
                raise RuntimeError(f"Blueprint {platform_key} tidak valid.")
            design_data[platform_key] = _normalize_blueprint(
                blueprint,
                platform_key,
            )

        print(
            f"[design] Generate blueprint selesai "
            f"{time.perf_counter() - stage_started:.1f}s"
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
