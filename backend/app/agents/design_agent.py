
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


PLATFORMS = ("facebook", "instagram", "threads")

PLATFORM_MAPPING = {
    "facebook": "facebook",
    "instagram": "instagram_story",
    "threads": "threads",
}

DEFAULT_ASPECT_RATIOS = {
    "facebook": "1:1",
    "instagram": "9:16",
    "threads": "1:1",
}

DESIGN_FORMATS = {
    "image",
    "carousel",
    "video_design",
}

HEX_COLOR_RE = re.compile(
    r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$"
)

PILLOW_COLORS = {
    "fashion": ["#29252C", "#766477", "#D9C7BD", "#F4EDE8"],
    "beauty": ["#49333D", "#A87983", "#E8CFCB", "#F8F0EC"],
    "electronics": ["#142B3B", "#315A70", "#A9C4D0", "#EAF0F2"],
    "home": ["#51483D", "#8D806D", "#D5C6AC", "#F3EBDD"],
    "food": ["#493629", "#96714D", "#D9B982", "#F5E9D3"],
    "default": ["#263746", "#526B7B", "#C9BDAA", "#F2EEE7"],
}


# ============================================================
# PRODUCTION REQUIREMENTS
# ============================================================

def _normalize_platform_key(value: str) -> str | None:
    value = str(value or "").strip().lower()

    aliases = {
        "fb": "facebook",
        "facebook_reels": "facebook",
        "instagram_story": "instagram",
        "instagram_reels": "instagram",
        "ig": "instagram",
        "threads": "threads",
    }

    value = aliases.get(value, value)

    return value if value in PLATFORMS else None


def _get_platform_strategy(
    client,
    run_id: UUID,
) -> dict:
    response = (
        client.table("agent_tasks")
        .select("status, output_data")
        .eq("run_id", str(run_id))
        .eq("agent_name", "content_analyze")
        .limit(1)
        .execute()
    )

    rows = response.data or []

    if not rows:
        raise RuntimeError(
            "Content Analyze task tidak ditemukan."
        )

    task = rows[0]

    if task.get("status") != "done":
        raise RuntimeError(
            "Content Analyze Agent belum selesai."
        )

    output_data = task.get("output_data") or {}

    if not isinstance(output_data, dict):
        raise RuntimeError(
            "Output Content Analyze harus berupa JSON object."
        )

    strategy = output_data.get("platform_strategy")

    if not isinstance(strategy, dict) or not strategy:
        raise RuntimeError(
            "platform_strategy dari Content Analyze tidak tersedia."
        )

    return strategy


def _get_required_design_platforms(
    client,
    run_id: UUID,
) -> list[str]:
    strategy = _get_platform_strategy(
        client,
        run_id,
    )

    required = []

    for raw_platform, config in strategy.items():
        platform = _normalize_platform_key(raw_platform)

        if not platform or not isinstance(config, dict):
            continue

        content_format = str(
            config.get("content_format") or ""
        ).strip().lower()

        if content_format in DESIGN_FORMATS:
            if platform not in required:
                required.append(platform)

    return [
        platform
        for platform in PLATFORMS
        if platform in required
    ]


def _get_existing_ready_asset(
    client,
    run_id: UUID,
    platform: str,
) -> dict | None:
    response = (
        client.table("image_assets")
        .select("*")
        .eq("run_id", str(run_id))
        .eq("platform", platform)
        .eq("status", "ready")
        .execute()
    )

    for asset in response.data or []:
        if asset.get("image_path"):
            return asset

    return None


def _get_existing_asset(
    client,
    run_id: UUID,
    platform: str,
) -> dict | None:
    response = (
        client.table("image_assets")
        .select("*")
        .eq("run_id", str(run_id))
        .eq("platform", platform)
        .execute()
    )

    rows = response.data or []

    if not rows:
        return None

    # Prioritaskan aset ready dengan image_path.
    for asset in rows:
        if (
            asset.get("status") == "ready"
            and asset.get("image_path")
        ):
            return asset

    return rows[0]


def _get_revision_platforms(
    revision_context: dict | None,
) -> set[str]:
    """
    Mengambil platform yang disebutkan dalam instruksi revisi.

    Jika Quality Agent tidak menyebut platform secara jelas,
    semua platform desain yang diwajibkan akan diregenerasi.
    """

    if not isinstance(revision_context, dict):
        return set()

    sections = revision_context.get(
        "affected_sections",
        [],
    )

    if not isinstance(sections, list):
        return set()

    result = set()

    for section in sections:
        value = str(section or "").lower()

        for platform in PLATFORMS:
            if platform in value:
                result.add(platform)

    return result


# ============================================================
# IMAGE HELPERS
# ============================================================

def _detect_image_mime_type(
    image_bytes: bytes | None,
) -> str:
    if not image_bytes:
        return "application/octet-stream"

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

    return "application/octet-stream"


def _validate_image_bytes(
    image_bytes: bytes | None,
    label: str,
) -> bytes:
    if not image_bytes:
        raise RuntimeError(
            f"{label} tidak tersedia atau kosong."
        )

    if not isinstance(image_bytes, bytes):
        try:
            image_bytes = bytes(image_bytes)
        except Exception as exc:
            raise RuntimeError(
                f"{label} bukan data gambar yang valid."
            ) from exc

    mime_type = _detect_image_mime_type(image_bytes)

    if mime_type not in (
        "image/jpeg",
        "image/png",
        "image/webp",
        "image/gif",
    ):
        raise RuntimeError(
            f"{label} bukan gambar JPEG, PNG, WEBP, atau GIF yang valid."
        )

    from PIL import Image
    from io import BytesIO

    try:
        with Image.open(BytesIO(image_bytes)) as image:
            image.verify()
    except Exception as exc:
        raise RuntimeError(
            f"{label} tidak dapat dibaca: {exc}"
        ) from exc

    return image_bytes


# ============================================================
# COPYWRITER HELPERS
# ============================================================

def _find_platform_content(
    copywriter_data: dict,
    platform_key: str,
) -> dict:
    aliases = {
        "facebook": ("facebook", "fb"),
        "instagram": (
            "instagram",
            "instagram_story",
            "instagram_reels",
        ),
        "threads": ("threads",),
    }

    for key in aliases.get(platform_key, (platform_key,)):
        value = copywriter_data.get(key)

        if isinstance(value, dict):
            return value

    for container_key in (
        "platforms",
        "content",
        "contents",
        "platform_content",
    ):
        container = copywriter_data.get(container_key)

        if not isinstance(container, dict):
            continue

        for key in aliases.get(platform_key, (platform_key,)):
            value = container.get(key)

            if isinstance(value, dict):
                return value

    return {}


def _extract_copywriting(
    copywriter_data: dict,
    platform_key: str,
    product_name: str,
) -> tuple[str, str]:
    content = _find_platform_content(
        copywriter_data,
        platform_key,
    )

    headline = str(
        content.get("headline")
        or content.get("title")
        or ""
    ).strip()

    supporting = str(
        content.get("supporting_text")
        or content.get("description")
        or ""
    ).strip()

    caption = str(
        content.get("caption")
        or content.get("text")
        or ""
    ).strip()

    if not headline and caption:
        sentences = re.split(
            r"(?<=[.!?])\s+",
            caption,
        )

        headline = sentences[0].strip()

        if len(sentences) > 1 and not supporting:
            supporting = sentences[1].strip()

    if not headline:
        headline = product_name

    headline = " ".join(headline.split())[:85]
    supporting = " ".join(supporting.split())[:120]

    return headline, supporting


# ============================================================
# DESIGN HISTORY
# ============================================================

def _extract_recent_concepts(
    client,
    limit: int = 8,
) -> list[dict]:
    try:
        response = (
            client.table("image_assets")
            .select(
                "title, ai_prompt, design_data, platform, created_at"
            )
            .order("created_at", desc=True)
            .limit(limit)
            .execute()
        )

        rows = response.data or []

    except Exception as exc:
        print(
            f"Gagal mengambil riwayat konsep desain: {exc}"
        )
        return []

    summaries = []
    seen = set()

    for row in rows:
        design_data = (
            row.get("design_data")
            if isinstance(row.get("design_data"), dict)
            else {}
        )

        concept = str(
            design_data.get("creative_concept")
            or row.get("ai_prompt")
            or row.get("title")
            or ""
        ).strip()

        if not concept:
            continue

        signature = concept.lower()

        if signature in seen:
            continue

        seen.add(signature)

        summaries.append({
            "platform": row.get("platform"),
            "creative_concept": concept[:180],
            "visual_style": str(
                design_data.get("visual_style") or ""
            )[:120],
        })

    return summaries[:5]


# ============================================================
# BLUEPRINT HELPERS
# ============================================================

def _normalize_blueprint(
    blueprint: dict,
    platform_key: str,
) -> dict:
    if not isinstance(blueprint, dict):
        raise RuntimeError(
            f"Blueprint {platform_key} harus berupa JSON object."
        )

    normalized = dict(blueprint)

    aspect_ratio = str(
        normalized.get("aspect_ratio") or ""
    ).strip()

    if aspect_ratio not in ("1:1", "4:5", "9:16"):
        aspect_ratio = DEFAULT_ASPECT_RATIOS[platform_key]

    normalized["aspect_ratio"] = aspect_ratio

    text_fields = (
        "creative_concept",
        "visual_style",
        "object_composition",
        "background_direction",
        "lighting",
        "camera_angle",
        "image_generation_prompt",
    )

    for field in text_fields:
        normalized[field] = str(
            normalized.get(field) or ""
        ).strip()

    if not normalized["creative_concept"]:
        normalized["creative_concept"] = (
            f"Premium product campaign - {platform_key}"
        )

    raw_colors = (
        normalized.get("dominant_colors")
        or normalized.get("color_palette")
        or []
    )

    if not isinstance(raw_colors, list):
        raw_colors = []

    colors = [
        str(color).strip()
        for color in raw_colors
        if (
            isinstance(color, str)
            and HEX_COLOR_RE.match(color.strip())
        )
    ]

    normalized["dominant_colors"] = colors[:4]
    normalized["color_palette"] = colors[:4]

    normalized["headline"] = ""
    normalized["supporting_text"] = ""
    normalized["cta"] = ""
    normalized["badge_text"] = ""

    normalized["typography_style"] = "modern_editorial"
    normalized["promo_layout"] = "none"
    normalized["layout_architecture"] = "product_campaign"
    normalized["layout"] = "product_campaign"

    return normalized


def _build_pillow_blueprint(
    platform_key: str,
    product_name: str,
    category: str,
    copywriter_data: dict,
) -> dict:
    category_lower = str(category or "").lower()

    if any(
        word in category_lower
        for word in ("fashion", "pakaian", "baju", "tas", "sepatu")
    ):
        palette_key = "fashion"
    elif any(
        word in category_lower
        for word in ("beauty", "kecantikan", "skincare", "kosmetik")
    ):
        palette_key = "beauty"
    elif any(
        word in category_lower
        for word in ("elektronik", "gadget", "teknologi")
    ):
        palette_key = "electronics"
    elif any(
        word in category_lower
        for word in ("rumah", "home", "dapur", "perabot")
    ):
        palette_key = "home"
    elif any(
        word in category_lower
        for word in ("makanan", "minuman", "food")
    ):
        palette_key = "food"
    else:
        palette_key = "default"

    headline, supporting = _extract_copywriting(
        copywriter_data,
        platform_key,
        product_name,
    )

    return {
        "aspect_ratio": DEFAULT_ASPECT_RATIOS[platform_key],
        "creative_concept": (
            f"Modern elegant product composition - {platform_key}"
        ),
        "visual_style": "Modern elegant editorial product campaign",
        "object_composition": (
            "Centered product composition with generous breathing space"
        ),
        "background_direction": (
            "Elegant gradient background with subtle decorative shapes"
        ),
        "lighting": "Soft studio lighting",
        "camera_angle": "Natural product perspective",
        "dominant_colors": PILLOW_COLORS[palette_key],
        "color_palette": PILLOW_COLORS[palette_key],
        "image_generation_prompt": "",
        "headline": headline,
        "supporting_text": supporting,
        "cta": "",
        "badge_text": "",
        "typography_style": "modern_editorial",
        "promo_layout": "none",
        "layout_architecture": "pillow_editorial",
        "layout": "pillow_editorial",
        "visual_source": "pillow_generated",
        "render_mode": "pillow_composition",
        "visual_provider_strategy": "pillow_fallback",
    }


def _build_revision_instruction(
    revision_context: dict | None,
) -> str:
    if not revision_context:
        return "Tidak ada instruksi revisi khusus."

    if not isinstance(revision_context, dict):
        raise RuntimeError(
            "revision_context harus berupa JSON object."
        )

    reason = str(
        revision_context.get("reason") or ""
    ).strip()

    sections = revision_context.get(
        "affected_sections",
        [],
    )

    if not isinstance(sections, list):
        sections = []

    return f"""
DESIGN REVISION REQUEST

Alasan:
{reason or "Perbaiki hasil desain sesuai pemeriksaan Quality Agent."}

Bagian:
{json.dumps(sections, ensure_ascii=False)}

Jangan mengubah identitas produk.
Jangan menambahkan klaim yang tidak terverifikasi.
"""


# ============================================================
# AI PROMPTS
# ============================================================

def _build_image_generation_prompt(
    blueprint: dict,
    product_name: str,
) -> str:
    return f"""
You are a senior commercial product photographer.

Create one polished premium commercial product photograph.

PRODUCT:
{product_name}

CREATIVE CONCEPT:
{blueprint.get("creative_concept", "")}

ART DIRECTION:
{blueprint.get("visual_style", "")}

COMPOSITION:
{blueprint.get("object_composition", "")}

BACKGROUND:
{blueprint.get("background_direction", "")}

LIGHTING:
{blueprint.get("lighting", "")}

CAMERA:
{blueprint.get("camera_angle", "")}

VISUAL DIRECTION:
{blueprint.get("image_generation_prompt", "")}

REFERENCE IMAGE:
Use the attached image only as product identity reference.
Preserve the recognizable product shape, proportions, colors,
materials, textures, patterns, and visible details.

Do not invent product features or accessories.
Do not substitute the product with another product.
Create a new photographic environment.

COMPOSITION RULES:
- Keep the complete product visible.
- Never crop any part of the product.
- Keep the product within safe margins.
- Use realistic commercial photography.
- Use coherent lighting and natural shadows.
- Make the product the main subject.
- Use a visually balanced composition.

Do not add text, typography, CTA, price, discount,
promotional badge, button, logo, or watermark.

Generate the final image only.
"""


def _generate_product_visual(
    blueprint: dict,
    product_name: str,
    product_image_bytes: bytes,
    product_image_mime_type: str,
    platform: str,
) -> bytes:
    prompt = _build_image_generation_prompt(
        blueprint,
        product_name,
    )

    generated_bytes = generate_image(
        prompt=prompt,
        aspect_ratio=str(
            blueprint.get("aspect_ratio") or "1:1"
        ),
        reference_image_bytes=product_image_bytes,
        reference_image_mime_type=product_image_mime_type,
    )

    generated_bytes = _validate_image_bytes(
        generated_bytes,
        f"Gambar AI {platform}",
    )

    print(
        f"AI image berhasil: {platform} | "
        f"bytes={len(generated_bytes)}"
    )

    return generated_bytes


# ============================================================
# DESIGN AGENT
# ============================================================

def run_design_agent(
    run_id: UUID,
    revision_context: dict | None = None,
) -> dict:
    client = db()
    design_task_id = None

    try:
        # ----------------------------------------------------
        # 1. AGENT RUN
        # ----------------------------------------------------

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

        if not product_id:
            raise RuntimeError(
                "Product ID tidak tersedia."
            )

        # ----------------------------------------------------
        # 2. PRODUCT
        # ----------------------------------------------------

        product_response = (
            client.table("products")
            .select(
                "name, category, price, image_url, affiliate_url"
            )
            .eq("id", product_id)
            .limit(1)
            .execute()
        )

        if not product_response.data:
            raise RuntimeError(
                "Data produk tidak ditemukan."
            )

        product_details = product_response.data[0]

        product_name = str(
            product_details.get("name") or ""
        ).strip()

        if not product_name:
            raise RuntimeError(
                "Nama produk tidak tersedia."
            )

        # ----------------------------------------------------
        # 3. AGENT TASKS
        # ----------------------------------------------------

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
                if task.get("agent_name") == "research"
                and task.get("status") == "done"
            ),
            None,
        )

        copywriter_task = next(
            (
                task for task in tasks
                if task.get("agent_name") == "copywriter"
                and task.get("status") == "done"
            ),
            None,
        )

        design_task = next(
            (
                task for task in tasks
                if task.get("agent_name") == "design"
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
                "Output Research harus berupa JSON object."
            )

        if not isinstance(copywriter_data, dict):
            raise RuntimeError(
                "Output Copywriter harus berupa JSON object."
            )

        # ----------------------------------------------------
        # 4. PRODUCTION REQUIREMENTS
        # ----------------------------------------------------

        required_platforms = _get_required_design_platforms(
            client,
            run_id,
        )

        if not required_platforms:
            output_data = {
                "required_platforms": [],
                "generated_platforms": [],
                "reused_platforms": [],
                "saved_assets": [],
                "message": (
                    "Tidak ada platform yang membutuhkan desain "
                    "berdasarkan production_requirements."
                ),
            }

            mark_task_done(
                client,
                design_task_id,
                output_data,
            )

            return {
                "agent_name": "design",
                "status": "done",
                "output_data": output_data,
                "saved_assets": [],
            }

        print(
            "Design requirements: "
            f"{required_platforms}"
        )

        # ----------------------------------------------------
        # 5. CEK ASET YANG SUDAH READY
        # ----------------------------------------------------

        existing_ready_assets = {}
        assets_to_generate = []

        revision_platforms = _get_revision_platforms(
            revision_context
        )

        force_regenerate_all = bool(
            revision_context and not revision_platforms
        )

        for platform_key in required_platforms:
            platform = PLATFORM_MAPPING[platform_key]

            existing_asset = _get_existing_ready_asset(
                client,
                run_id,
                platform,
            )

            should_regenerate = (
                force_regenerate_all
                or platform_key in revision_platforms
            )

            if existing_asset and not should_regenerate:
                existing_ready_assets[platform_key] = (
                    existing_asset
                )
                print(
                    f"Reuse design asset: {platform}"
                )
            else:
                assets_to_generate.append(platform_key)

        saved_assets = list(
            existing_ready_assets.values()
        )

        if not assets_to_generate:
            output_data = {
                "required_platforms": required_platforms,
                "generated_platforms": [],
                "reused_platforms": list(
                    existing_ready_assets.keys()
                ),
                "saved_assets": saved_assets,
                "message": (
                    "Semua desain yang diwajibkan sudah tersedia "
                    "dan berstatus ready. Tidak perlu generate ulang."
                ),
            }

            mark_task_done(
                client,
                design_task_id,
                output_data,
            )

            return {
                "agent_name": "design",
                "status": "done",
                "output_data": output_data,
                "saved_assets": saved_assets,
            }

        print(
            "Platform yang perlu dibuat: "
            f"{assets_to_generate}"
        )

        # ----------------------------------------------------
        # 6. HISTORY
        # ----------------------------------------------------

        previous_concepts = _extract_recent_concepts(
            client,
            limit=8,
        )

        # ----------------------------------------------------
        # 7. PRODUCT IMAGE REFERENCE
        # ----------------------------------------------------

        image_ref = resolve_product_image_reference(
            client=client,
            product_id=str(product_id),
            product_name=product_name,
            affiliate_url=product_details.get("affiliate_url"),
            existing_image_url=product_details.get("image_url"),
            category=product_details.get("category"),
        )

        if not isinstance(image_ref, dict):
            raise RuntimeError(
                "Product Image Finder gagal mendapatkan referensi."
            )

        product_image_bytes = _validate_image_bytes(
            image_ref.get("image_bytes"),
            "Foto referensi produk",
        )

        product_image_mime_type = (
            _detect_image_mime_type(
                product_image_bytes
            )
        )

        product_details["image_url"] = (
            image_ref.get("image_url")
            or product_details.get("image_url")
        )

        print(
            f"Foto referensi produk siap: {product_name}"
        )

        # ----------------------------------------------------
        # 8. GENERATE BLUEPRINT HANYA UNTUK YANG DIPERLUKAN
        # ----------------------------------------------------

        revision_instruction = _build_revision_instruction(
            revision_context
        )

        blueprint_schema = {}

        for platform_key in assets_to_generate:
            blueprint_schema[platform_key] = {
                "aspect_ratio": DEFAULT_ASPECT_RATIOS[platform_key],
                "creative_concept": "",
                "visual_style": "",
                "object_composition": "",
                "background_direction": "",
                "lighting": "",
                "camera_angle": "",
                "dominant_colors": [
                    "#263746",
                    "#526B7B",
                ],
                "image_generation_prompt": "",
            }

        prompt = f"""
Kamu adalah Creative Art Director untuk kampanye produk.

Buat blueprint visual hanya untuk platform berikut:
{json.dumps(assets_to_generate, ensure_ascii=False)}

DATA PRODUK:
{json.dumps(product_details, ensure_ascii=False)}

DATA RESEARCH:
{json.dumps(research_data, ensure_ascii=False)}

COPYWRITER:
{json.dumps(copywriter_data, ensure_ascii=False)}

RIWAYAT KONSEP:
{json.dumps(previous_concepts, ensure_ascii=False)}

REVISI:
{revision_instruction}

Buat desain modern, elegan, dan sesuai karakter kategori produk.
Hindari konsep generik dan variasikan komposisi visual.

Jangan mengarang fakta, fitur, bahan, ukuran, atau manfaat produk.
Jangan meminta gambar AI menambahkan teks atau CTA.
Jaga seluruh bagian produk agar tidak terpotong.

FORMAT:
facebook = 1:1
instagram = 9:16
threads = 1:1

Setiap blueprint harus memiliki konsep, gaya visual,
komposisi, background, lighting, camera angle,
dominant_colors, dan image_generation_prompt.

Keluarkan JSON valid dengan struktur berikut.
Gunakan hanya key yang diminta:

{json.dumps(blueprint_schema, ensure_ascii=False, indent=2)}
"""

        design_data = {}
        blueprint_provider = "gemini"

        try:
            design_data = generate_json(
                prompt=prompt,
                system_instruction=(
                    "You are a senior commercial product "
                    "photography art director. Return valid JSON only."
                ),
                image_bytes=product_image_bytes,
                image_mime_type=product_image_mime_type,
            )

            if not isinstance(design_data, dict):
                raise RuntimeError(
                    "Blueprint AI bukan JSON object."
                )

            for platform_key in assets_to_generate:
                if not isinstance(
                    design_data.get(platform_key),
                    dict,
                ):
                    raise RuntimeError(
                        f"Blueprint {platform_key} tidak tersedia."
                    )

                design_data[platform_key] = _normalize_blueprint(
                    design_data[platform_key],
                    platform_key,
                )

        except Exception as exc:
            blueprint_provider = "local_pillow"

            print(
                "Gemini blueprint gagal. "
                "Menggunakan blueprint lokal: "
                f"{str(exc)[:300]}"
            )

            design_data = {}

            for platform_key in assets_to_generate:
                design_data[platform_key] = (
                    _build_pillow_blueprint(
                        platform_key=platform_key,
                        product_name=product_name,
                        category=product_details.get("category"),
                        copywriter_data=copywriter_data,
                    )
                )

        # ----------------------------------------------------
        # 9. GENERATE / PILLOW FALLBACK
        # ----------------------------------------------------

        generated_platforms = []

        for key in assets_to_generate:
            platform = PLATFORM_MAPPING[key]
            blueprint = design_data[key]

            headline, supporting = _extract_copywriting(
                copywriter_data,
                key,
                product_name,
            )

            blueprint["headline"] = headline
            blueprint["supporting_text"] = supporting
            blueprint["cta"] = ""
            blueprint["badge_text"] = ""

            generated_image_bytes = None
            visual_source = "pillow_generated"

            if blueprint_provider == "gemini":
                try:
                    print(
                        f"Memulai AI Image Generation: {platform}"
                    )

                    generated_image_bytes = (
                        _generate_product_visual(
                            blueprint=blueprint,
                            product_name=product_name,
                            product_image_bytes=product_image_bytes,
                            product_image_mime_type=product_image_mime_type,
                            platform=platform,
                        )
                    )

                    visual_source = "ai_generated"

                except Exception as exc:
                    print(
                        f"AI image gagal untuk {platform}. "
                        "Mengaktifkan Pillow fallback: "
                        f"{str(exc)[:300]}"
                    )

                    generated_image_bytes = None
                    visual_source = "pillow_generated"

            blueprint["visual_source"] = visual_source

            blueprint["visual_provider_strategy"] = (
                "gemini_primary_cloudflare_fallback_pillow"
                if visual_source == "ai_generated"
                else "pillow_fallback"
            )

            blueprint["render_mode"] = (
                "full_bleed_image_only"
                if visual_source == "ai_generated"
                else "pillow_composition"
            )

            blueprint["visual_source_mime_type"] = (
                _detect_image_mime_type(generated_image_bytes)
                if generated_image_bytes
                else "image/png"
            )

            # ------------------------------------------------
            # 10. SAVE IMAGE ASSET
            # ------------------------------------------------

            ai_summary = (
                f"{blueprint.get('creative_concept', '')} | "
                f"{blueprint.get('visual_style', '')}"
            ).strip(" |")

            asset_payload = {
                "run_id": str(run_id),
                "product_id": product_id,
                "platform": platform,
                "aspect_ratio": blueprint.get(
                    "aspect_ratio",
                    DEFAULT_ASPECT_RATIOS[key],
                ),
                "title": blueprint.get(
                    "creative_concept"
                ) or f"Product Visual - {key.title()}",
                "ai_prompt": ai_summary,
                "design_data": blueprint,
                "status": "draft",
            }

            existing_asset = _get_existing_asset(
                client,
                run_id,
                platform,
            )

            if existing_asset:
                asset_id = existing_asset["id"]

                client.table("image_assets").update(
                    asset_payload
                ).eq("id", asset_id).execute()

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

            if not asset_id:
                raise RuntimeError(
                    f"Asset ID tidak tersedia: {platform}"
                )

            # ------------------------------------------------
            # 11. RENDER FINAL IMAGE
            # ------------------------------------------------

            local_path = render_design(
                asset_id=UUID(str(asset_id)),
                design_data=blueprint,
                ai_product_visual_bytes=generated_image_bytes,
                product_reference_bytes=(
                    product_image_bytes
                    if visual_source == "pillow_generated"
                    else None
                ),
            )

            if not local_path:
                raise RuntimeError(
                    f"Renderer tidak menghasilkan file: {platform}"
                )

            # ------------------------------------------------
            # 12. UPLOAD STORAGE
            # ------------------------------------------------

            storage_path = upload_image(
                asset_id=asset_id,
                local_path=local_path,
            )

            if not storage_path:
                raise RuntimeError(
                    f"Upload gambar gagal: {platform}"
                )

            # ------------------------------------------------
            # 13. GET UPDATED ASSET
            # ------------------------------------------------

            updated_asset = (
                client.table("image_assets")
                .select("*")
                .eq("id", asset_id)
                .single()
                .execute()
            )

            if not updated_asset.data:
                raise RuntimeError(
                    f"Gagal mengambil aset terbaru: {platform}"
                )

            saved_assets.append(
                updated_asset.data
            )

            generated_platforms.append(key)

            print(
                f"Design selesai: {platform} | "
                f"source={visual_source} | "
                f"storage={storage_path}"
            )

        # ----------------------------------------------------
        # 14. VALIDATE ASSETS
        # ----------------------------------------------------

        completed_platforms = {
            asset.get("platform")
            for asset in saved_assets
        }

        expected_platforms = {
            PLATFORM_MAPPING[key]
            for key in required_platforms
        }

        if not expected_platforms.issubset(
            completed_platforms
        ):
            missing = (
                expected_platforms - completed_platforms
            )

            raise RuntimeError(
                "Aset desain belum lengkap: "
                f"{sorted(missing)}"
            )

        # ----------------------------------------------------
        # 15. COMPLETE TASK
        # ----------------------------------------------------

        output_data = {
            "required_platforms": required_platforms,
            "generated_platforms": generated_platforms,
            "reused_platforms": list(
                existing_ready_assets.keys()
            ),
            "blueprint_provider": blueprint_provider,
            "design_data": design_data,
            "saved_assets": saved_assets,
        }

        mark_task_done(
            client,
            design_task_id,
            output_data,
        )

        print(
            "Design Agent selesai | "
            f"generated={len(generated_platforms)} | "
            f"reused={len(existing_ready_assets)}"
        )

        return {
            "agent_name": "design",
            "status": "done",
            "output_data": output_data,
            "saved_assets": saved_assets,
        }

    except Exception as exc:
        error_message = str(exc)

        print(
            f"Design Agent gagal: {error_message}"
        )

        if design_task_id:
            try:
                mark_task_failed(
                    client,
                    run_id,
                    "design",
                    error_message,
                    task_id=design_task_id,
                )
            except Exception as task_error:
                print(
                    "Gagal memperbarui status Design task: "
                    f"{task_error}"
                )

        raise RuntimeError(
            f"Design Agent gagal: {error_message}"
        ) from exc
