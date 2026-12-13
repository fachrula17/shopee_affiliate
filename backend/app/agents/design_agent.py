
import json
import re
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

PLATFORMS = ("facebook", "instagram", "threads")

DEFAULT_PALETTES_BY_LAYOUT = {
    "premium_beauty_editorial": [
        "#FBF5F2", "#F2DDD5", "#9C5B51", "#2B1E1A"
    ],
    "lifestyle_split_warm": [
        "#F7EFE5", "#E8D5C4", "#B85D3B", "#2D221B"
    ],
    "editorial_fashion_magazine": [
        "#F4F3EF", "#E2DFD7", "#111111", "#141414"
    ],
    "futuristic_tech_hud": [
        "#0A0F1E", "#131C33", "#00D4FF", "#F3F7FF"
    ],
    "cozy_home_card": [
        "#F5F1E9", "#FFFFFF", "#7A8450", "#2C2E26"
    ],
    "creative_promo_pop": [
        "#FFF6E5", "#FFE0B5", "#EA580C", "#1F160F"
    ],
}

_HEX_COLOR_RE = re.compile(
    r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$"
)


def _detect_image_mime_type(image_bytes: bytes | None) -> str:
    """Deteksi MIME type gambar berdasarkan signature byte."""

    if not image_bytes:
        return "image/jpeg"

    if image_bytes.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"

    if image_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"

    if (
        len(image_bytes) >= 12
        and image_bytes[:4] == b"RIFF"
        and image_bytes[8:12] == b"WEBP"
    ):
        return "image/webp"

    if image_bytes.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"

    return "image/jpeg"


def _extract_recent_concepts(
    client,
    limit: int = 8,
) -> list[dict]:
    """Mengambil konsep desain terakhir agar tidak mengulang konsep."""

    try:
        resp = (
            client.table("image_assets")
            .select(
                "title, ai_prompt, design_data, platform, created_at"
            )
            .order("created_at", desc=True)
            .limit(limit)
            .execute()
        )

        rows = resp.data or []

    except Exception:
        return []

    summaries = []
    seen = set()

    for row in rows:
        ddata = (
            row.get("design_data")
            if isinstance(row.get("design_data"), dict)
            else {}
        )

        concept = str(
            ddata.get("creative_concept")
            or row.get("ai_prompt")
            or ""
        ).strip()

        layout_arch = str(
            ddata.get("layout_architecture")
            or ddata.get("layout")
            or ""
        ).strip()

        palette = (
            ddata.get("dominant_colors")
            or ddata.get("color_palette")
            or []
        )

        lighting = str(
            ddata.get("lighting") or ""
        ).strip()

        camera_angle = str(
            ddata.get("camera_angle") or ""
        ).strip()

        signature = (
            concept.lower(),
            layout_arch.lower(),
        )

        if not (concept or layout_arch) or signature in seen:
            continue

        seen.add(signature)

        summaries.append({
            "platform": row.get("platform"),
            "title": row.get("title"),
            "creative_concept": concept[:120],
            "layout_architecture": layout_arch,
            "dominant_colors": (
                palette[:4]
                if isinstance(palette, list)
                else []
            ),
            "lighting": lighting,
            "camera_angle": camera_angle,
        })

    return summaries[:5]


def _normalize_blueprint(
    blueprint: dict,
    platform_key: str,
) -> dict:
    """Menjaga kelengkapan field kreatif dan kompatibilitas renderer."""

    normalized = dict(blueprint)

    default_ratios = {
        "facebook": "1:1",
        "instagram": "9:16",
        "threads": "1:1",
    }

    aspect_ratio = str(
        normalized.get("aspect_ratio") or ""
    ).strip()

    if aspect_ratio not in ("1:1", "4:5", "9:16"):
        aspect_ratio = default_ratios.get(
            platform_key,
            "1:1",
        )

    normalized["aspect_ratio"] = aspect_ratio

    layout_arch = str(
        normalized.get("layout_architecture")
        or normalized.get("layout")
        or ""
    ).strip().lower()

    if layout_arch not in LAYOUT_ARCHITECTURES:
        layout_arch = "lifestyle_split_warm"

    normalized["layout_architecture"] = layout_arch

    normalized["layout"] = str(
        normalized.get("layout") or layout_arch
    )

    raw_colors = (
        normalized.get("dominant_colors")
        or normalized.get("color_palette")
        or []
    )

    if not isinstance(raw_colors, list):
        raw_colors = []

    valid_colors = [
        str(color).strip()
        for color in raw_colors
        if (
            isinstance(color, str)
            and _HEX_COLOR_RE.match(color.strip())
        )
    ]

    fallback_palette = DEFAULT_PALETTES_BY_LAYOUT[
        layout_arch
    ]

    while len(valid_colors) < 4:
        valid_colors.append(
            fallback_palette[len(valid_colors)]
        )

    normalized["dominant_colors"] = valid_colors[:4]
    normalized["color_palette"] = valid_colors[:4]

    if not normalized.get("creative_concept"):
        normalized["creative_concept"] = (
            layout_arch.replace("_", " ").title()
        )

    if not normalized.get("visual_concept"):
        normalized["visual_concept"] = (
            f"{normalized['creative_concept']} — "
            f"{normalized.get('visual_style') or normalized.get('object_composition') or ''}"
        ).strip(" —")

    if not normalized.get("background_style"):
        normalized["background_style"] = str(
            normalized.get("background_direction")
            or layout_arch
        )

    motifs = normalized.get("background_motifs")

    if not isinstance(motifs, list):
        normalized["background_motifs"] = [
            "radial_glow"
        ]

    return normalized


def _build_revision_instruction(
    revision_context: dict | None,
) -> str:
    """Membuat instruksi revisi dari Quality Agent."""

    if not revision_context:
        return """
Tidak ada instruksi revisi khusus.
Buat desain berdasarkan hasil Research dan Copywriter.
"""

    if not isinstance(revision_context, dict):
        raise RuntimeError(
            "revision_context harus berupa JSON object."
        )

    reason = str(
        revision_context.get("reason") or ""
    ).strip()

    affected_sections = revision_context.get(
        "affected_sections",
        [],
    )

    if not isinstance(affected_sections, list):
        raise RuntimeError(
            "affected_sections pada revision_context harus berupa list."
        )

    clean_sections = [
        str(section).strip()
        for section in affected_sections
        if isinstance(section, str) and section.strip()
    ]

    return f"""
DESIGN REVISION REQUEST DARI QUALITY AGENT

Alasan revisi:
{reason or "Perbaiki kualitas desain sesuai hasil pemeriksaan QA."}

Bagian yang harus diperbaiki:
{json.dumps(clean_sections, ensure_ascii=False)}

ATURAN REVISI:
- Fokus pada bagian yang disebutkan Quality Agent.
- Periksa kembali kesesuaian desain dengan hasil Research.
- Jangan mengubah fakta produk yang sudah terverifikasi.
- Jangan menambahkan klaim, harga, diskon, atau spesifikasi fiktif.
- Pertahankan bagian yang sudah benar dan tidak diminta untuk diubah.
- Jika revisi menyangkut informasi produk, gunakan hanya data terverifikasi.
- Hasil akhir tetap harus menyediakan blueprint Facebook, Instagram,
  dan Threads.
"""


def run_design_agent(
    run_id: UUID,
    revision_context: dict | None = None,
) -> dict:
    """
    Design Agent:
    1. Membaca hasil Research dan Copywriter.
    2. Membaca instruksi revisi Quality Agent jika tersedia.
    3. Membuat tiga blueprint desain.
    4. Menyimpan blueprint ke agent_tasks.
    5. Menyimpan tiga aset desain ke image_assets.
    6. Membuat visual produk baru menggunakan Gemini.
    7. Menggunakan foto Shopee hanya sebagai referensi Gemini.
    """

    client = db()
    design_task_id = None

    try:
        revision_instruction = _build_revision_instruction(
            revision_context
        )

        run_response = (
            client.table("agent_runs")
            .select("id, product_id")
            .eq("id", str(run_id))
            .single()
            .execute()
        )

        run_data = run_response.data

        if not run_data:
            raise RuntimeError(
                "Agent run tidak ditemukan."
            )

        product_id = run_data.get("product_id")

        product_details = {}
        product_image_url = None

        if product_id:
            prod_resp = (
                client.table("products")
                .select(
                    "name, category, price, image_url, affiliate_url"
                )
                .eq("id", product_id)
                .limit(1)
                .execute()
            )

            if prod_resp.data:
                product_details = prod_resp.data[0]
                product_image_url = product_details.get(
                    "image_url"
                )

        tasks_response = (
            client.table("agent_tasks")
            .select("*")
            .eq("run_id", str(run_id))
            .execute()
        )

        tasks = tasks_response.data or []

        research_task = next(
            (
                task
                for task in tasks
                if task["agent_name"] == "research"
                and task["status"] == "done"
            ),
            None,
        )

        copywriter_task = next(
            (
                task
                for task in tasks
                if task["agent_name"] == "copywriter"
                and task["status"] == "done"
            ),
            None,
        )

        design_task = next(
            (
                task
                for task in tasks
                if task["agent_name"] == "design"
            ),
            None,
        )

        if not research_task:
            raise RuntimeError(
                "Hasil Research Agent belum tersedia."
            )

        if not copywriter_task:
            raise RuntimeError(
                "Hasil Copywriter Agent belum tersedia."
            )

        if not design_task:
            raise RuntimeError(
                "Design task tidak ditemukan."
            )

        design_task_id = design_task["id"]

        mark_task_running(
            client,
            run_id,
            design_task_id,
            "design",
        )

        research_data = research_task.get("output_data") or {}
        copywriter_data = copywriter_task.get("output_data") or {}

        if not isinstance(research_data, dict):
            raise RuntimeError(
                "Output Research Agent harus berupa JSON object."
            )

        if not isinstance(copywriter_data, dict):
            raise RuntimeError(
                "Output Copywriter Agent harus berupa JSON object."
            )

        previous_concepts = _extract_recent_concepts(
            client,
            limit=8,
        )

        product_name_for_search = (
            product_details.get("name")
            or research_data.get("product_name")
            or ""
        )

        image_ref = resolve_product_image_reference(
            client=client,
            product_id=(
                str(product_id)
                if product_id
                else None
            ),
            product_name=str(product_name_for_search),
            affiliate_url=product_details.get("affiliate_url"),
            existing_image_url=product_image_url,
            category=product_details.get("category"),
        )

        product_image_url = (
            image_ref.get("image_url")
            or product_image_url
        )

        product_image_bytes = image_ref.get(
            "image_bytes"
        )

        product_image_mime_type = _detect_image_mime_type(
            product_image_bytes
        )

        if product_image_url:
            product_details["image_url"] = product_image_url

        vision_note = (
            "Foto referensi produk asli dilampirkan bersama prompt. "
            "Amati warna, bentuk, material, pola, dan detail produk."
            if product_image_bytes
            else (
                "Foto referensi produk belum tersedia. "
                "Buat konsep desain yang tetap kuat berdasarkan "
                "informasi produk terverifikasi."
            )
        )

        prompt = f"""
Kamu adalah Autonomous Creative Art Director & Design Agent
untuk sistem Shopee Affiliate.

Tugasmu adalah membuat konsep desain yang segar, kreatif,
dan tidak mengulang konsep sebelumnya.

DATA PRODUK TERVERIFIKASI:
{json.dumps(product_details, ensure_ascii=False)}

PANDUAN REFERENSI VISUAL:
{vision_note}

INFORMASI RESEARCH:
{json.dumps(research_data, ensure_ascii=False)}

KONTEN COPYWRITER:
{json.dumps(copywriter_data, ensure_ascii=False)}

RIWAYAT KONSEP DESAIN:
{json.dumps(previous_concepts, ensure_ascii=False)}

INSTRUKSI REVISI:
{revision_instruction}

PANDUAN INSPIRASI KONSEP:

- Skincare / Kecantikan / Kosmetik:
  premium_beauty_editorial

- Peralatan dapur / Masak / Minuman:
  lifestyle_split_warm

- Fashion / Pakaian / Tas / Sepatu:
  editorial_fashion_magazine

- Elektronik / Gadget / Audio:
  futuristic_tech_hud

- Perlengkapan rumah / Dekorasi:
  cozy_home_card

- Produk kebutuhan harian:
  creative_promo_pop

BUAT DESAIN TERPISAH UNTUK TIGA PLATFORM:

1. Facebook: rasio 1:1.
2. Instagram Story: rasio 9:16.
3. Threads: rasio 1:1.

Tentukan keputusan kreatif secara mandiri:

1. object_composition
2. dominant_colors: empat warna hex.
3. background_direction
4. background_motifs
5. lighting
6. camera_angle
7. typography_style
8. visual_style
9. promo_layout
10. layout_architecture

Pilihan background_motifs:
radial_glow, arch_frame, bokeh_orbs, diagonal_beams,
grid_lines, organic_waves, confetti_shapes, minimal_frames.

Pilihan lighting:
soft_studio_rim, warm_golden_sunbeam, neon_cyber_glow,
high_key_bright, diffused_editorial.

Pilihan camera_angle:
eye_level_hero, flatlay_top_down, 45_degree_three_quarter,
low_angle_monumental, macro_detail_crop.

Pilihan typography_style:
editorial_bold, clean_modern, tech_condensed,
playful_pop, serif_luxury.

Pilihan layout_architecture:
{json.dumps(LAYOUT_ARCHITECTURES)}

KETENTUAN:
- Gunakan hanya fakta produk terverifikasi.
- Jangan mengarang harga, diskon, atau spesifikasi.
- Jangan membuat klaim medis atau klaim berlebihan.
- Copy harus natural dan soft-selling.
- badge_text harus singkat dan tidak fiktif.
- image_generation_prompt harus berbahasa Inggris.
- image_generation_prompt tidak boleh berisi instruksi teks,
  huruf, angka, logo, atau watermark.
- Jangan mengulang konsep desain sebelumnya.
- Setiap platform harus memiliki variasi komposisi yang jelas.
- Pertahankan bagian yang sudah benar jika sedang melakukan revisi.

KELUARKAN JSON VALID DENGAN STRUKTUR:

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
Kamu adalah Creative Art Director senior untuk kampanye
sosial media e-commerce.

Setiap keputusan warna, pencahayaan, sudut kamera,
tipografi, dan tata letak harus unik dan sesuai karakter produk.

Jangan mengarang fakta, harga, diskon, atau spesifikasi produk.

Patuhi instruksi revisi Quality Agent jika tersedia.
Jangan mengubah bagian yang tidak diminta tanpa alasan.

Keluarkan JSON valid tanpa markdown.
"""

        design_data = generate_json(
            prompt=prompt,
            system_instruction=system_instruction,
            image_bytes=product_image_bytes,
            image_mime_type=product_image_mime_type,
        )

        if not isinstance(design_data, dict):
            raise RuntimeError(
                "Output Design Agent harus berupa objek JSON."
            )

        for platform_key in PLATFORMS:
            blueprint = design_data.get(platform_key)

            if not isinstance(blueprint, dict):
                raise RuntimeError(
                    f"Blueprint {platform_key} tidak tersedia."
                )

            design_data[platform_key] = _normalize_blueprint(
                blueprint,
                platform_key,
            )

        mark_task_done(
            client,
            design_task_id,
            design_data,
        )

        platform_mapping = {
            "facebook": "facebook",
            "instagram": "instagram_story",
            "threads": "threads",
        }

        saved_assets = []

        for key, platform in platform_mapping.items():
            blueprint = design_data.get(key)

            if not isinstance(blueprint, dict):
                raise RuntimeError(
                    f"Blueprint {key} tidak valid."
                )

            ai_summary = (
                f"{blueprint.get('creative_concept', '')} | "
                f"{blueprint.get('layout_architecture', '')} | "
                f"{blueprint.get('visual_style', '')}"
            ).strip(" |")

            asset_payload = {
                "run_id": str(run_id),
                "product_id": product_id,
                "platform": platform,
                "aspect_ratio": blueprint.get(
                    "aspect_ratio",
                    "1:1",
                ),
                "title": blueprint.get(
                    "headline",
                    key.title(),
                ),
                "ai_prompt": (
                    ai_summary
                    or blueprint.get("visual_concept", "")
                ),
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

            existing_assets = (
                existing_response.data or []
            )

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
                raise RuntimeError(
                    f"Gagal menyimpan image asset: {platform}"
                )

            asset_id = asset_response.data[0]["id"]

            image_generation_prompt = f"""
Create a premium commercial product photograph based
on the provided reference image.

The reference image is for product identity only.
Do not copy the original photograph.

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

PRODUCT PRESERVATION:
- Use the reference image only to understand the actual product.
- Generate a completely new commercial product photograph.
- Preserve recognizable product identity, shape, color, material,
  pattern, proportions, and important details.
- Do not replace the product with a different product.
- Do not invent product features or accessories.
- Do not reproduce the original image background or composition.
- Create a new environment following the creative concept.
- Keep the product clearly visible and fully inside the frame.
- Do not include text, letters, numbers, logos, or watermarks.
- Do not include promotional badges or typography.

Generate the product visual only.
"""

            ai_product_visual_bytes = generate_image(
                prompt=image_generation_prompt,
                aspect_ratio=str(
                    blueprint.get("aspect_ratio") or "1:1"
                ),
                reference_image_bytes=product_image_bytes,
                reference_image_mime_type=product_image_mime_type,
            )

            local_path = render_design(
                asset_id=UUID(asset_id),
                design_data=blueprint,
                ai_product_visual_bytes=ai_product_visual_bytes,
            )

            storage_path = upload_image(
                asset_id=asset_id,
                local_path=local_path,
            )

            updated_asset = (
                client.table("image_assets")
                .select("*")
                .eq("id", asset_id)
                .single()
                .execute()
            )

            if not updated_asset.data:
                raise RuntimeError(
                    f"Gagal mengambil image asset terbaru: {platform}"
                )

            saved_assets.append(updated_asset.data)

            print(
                f"Design asset selesai: {platform} | {storage_path}"
            )

        return {
            "agent_name": "design",
            "status": "done",
            "output_data": design_data,
            "saved_assets": saved_assets,
        }

    except Exception as e:
        mark_task_failed(
            client,
            run_id,
            "design",
            str(e),
            task_id=design_task_id,
        )

        raise RuntimeError(
            f"Design Agent gagal: {str(e)}"
        ) from e
