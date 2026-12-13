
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

_HEX_COLOR_RE = re.compile(
    r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$"
)


def _detect_image_mime_type(
    image_bytes: bytes | None,
) -> str:
    """Mendeteksi MIME type berdasarkan signature gambar."""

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
    """Memastikan data memiliki signature gambar yang didukung."""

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
            f"{label} bukan file gambar JPEG, PNG, WEBP, atau GIF yang valid."
        )

    return image_bytes


def _extract_recent_concepts(
    client,
    limit: int = 8,
) -> list[dict]:
    """Mengambil riwayat konsep visual agar hasil tidak monoton."""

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
            "background_direction": str(
                design_data.get("background_direction") or ""
            )[:120],
            "camera_angle": str(
                design_data.get("camera_angle") or ""
            )[:80],
        })

    return summaries[:5]


def _normalize_blueprint(
    blueprint: dict,
    platform_key: str,
) -> dict:
    """Menormalisasi data konsep visual dari Gemini."""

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

    if not normalized["image_generation_prompt"]:
        raise RuntimeError(
            f"image_generation_prompt {platform_key} kosong."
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
            and _HEX_COLOR_RE.match(color.strip())
        )
    ]

    normalized["dominant_colors"] = colors[:4]
    normalized["color_palette"] = colors[:4]

    # Field kompatibilitas dengan data desain lama.
    normalized["headline"] = ""
    normalized["supporting_text"] = ""
    normalized["cta"] = ""
    normalized["badge_text"] = ""
    normalized["typography_style"] = "none"
    normalized["promo_layout"] = "none"
    normalized["layout_architecture"] = "full_bleed_gemini"
    normalized["layout"] = "full_bleed_gemini"

    return normalized


def _build_revision_instruction(
    revision_context: dict | None,
) -> str:
    """Membuat instruksi revisi dari Quality Agent."""

    if not revision_context:
        return (
            "Tidak ada instruksi revisi khusus. "
            "Buat visual terbaik berdasarkan data produk dan research."
        )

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
{reason or "Perbaiki kualitas visual sesuai hasil pemeriksaan QA."}

Bagian yang harus diperbaiki:
{json.dumps(clean_sections, ensure_ascii=False)}

Aturan:
- Perbaiki kualitas visual berdasarkan catatan QA.
- Jangan mengubah identitas produk.
- Jangan menambahkan fakta atau fitur produk yang tidak terverifikasi.
- Hasil akhir tetap berupa gambar penuh tanpa teks atau elemen promosi.
- Pertahankan bagian visual yang sudah benar.
"""


def _build_image_generation_prompt(
    blueprint: dict,
    product_name: str,
) -> str:
    """Membuat prompt gambar final."""

    model_prompt = str(
        blueprint.get("image_generation_prompt") or ""
    ).strip()

    concept = str(
        blueprint.get("creative_concept") or ""
    ).strip()

    visual_style = str(
        blueprint.get("visual_style") or ""
    ).strip()

    composition = str(
        blueprint.get("object_composition") or ""
    ).strip()

    background = str(
        blueprint.get("background_direction") or ""
    ).strip()

    lighting = str(
        blueprint.get("lighting") or ""
    ).strip()

    camera_angle = str(
        blueprint.get("camera_angle") or ""
    ).strip()

    colors = blueprint.get("dominant_colors") or []

    return f"""
You are a senior commercial advertising photographer and visual art director.

Create ONE complete, polished, premium commercial campaign IMAGE.
The generated image itself is the final deliverable. Do not create a
design template, poster layout, social media mockup, or graphic composition.

PRODUCT:
{product_name}

CREATIVE CONCEPT:
{concept}

ART DIRECTION:
{visual_style}

OBJECT COMPOSITION:
{composition}

BACKGROUND:
{background}

LIGHTING:
{lighting}

CAMERA ANGLE:
{camera_angle}

COLOR DIRECTION:
{json.dumps(colors, ensure_ascii=False)}

ADDITIONAL VISUAL DIRECTION:
{model_prompt}

REFERENCE IMAGE RULES:
- The attached image is the product identity reference.
- Recreate the same recognizable physical product.
- Preserve its shape, proportions, color, material, texture, pattern,
  components, and visible product details as accurately as possible.
- Do not substitute it with a similar-looking product.
- Do not invent accessories or product features.
- Do not redesign the product.
- The reference photo is for product identity only.
- Create a new photographic environment and a new composition.
- Do not simply reproduce the original reference-photo background.

IMAGE COMPOSITION:
- Create a visually rich, premium, professionally art-directed image.
- The product must be the clear main subject.
- Use realistic commercial photography, natural shadows,
  believable reflections, and coherent lighting.
- Use depth, environment, and composition to create visual interest.
- Make the image feel like a real premium product campaign.
- Use the entire canvas edge to edge.
- The image must be complete and visually balanced.
- Keep important product details visible.
- Do not leave empty placeholder areas for text.

ABSOLUTELY FORBIDDEN:
- No text.
- No letters.
- No numbers.
- No typography.
- No headline.
- No caption.
- No slogan.
- No CTA.
- No button.
- No link.
- No price.
- No discount.
- No promotional badge.
- No sticker.
- No added logo.
- No watermark.
- No border.
- No frame.
- No card layout.
- No collage.
- No social media interface.
- No mockup.
- No split-screen template.
- No graphic overlay.

OUTPUT:
A single full-bleed commercial product campaign image.
The image must fill the entire canvas.
Do not return a description. Generate the image only.
"""


def _generate_product_visual(
    blueprint: dict,
    product_name: str,
    product_image_bytes: bytes,
    product_image_mime_type: str,
    platform: str,
) -> bytes:
    """
    Membuat gambar final menggunakan AI Image Generation.

    Provider utama:
        Gemini Image.

    Provider fallback:
        Cloudflare FLUX.2 Klein 9B.

    Tidak menggunakan foto Shopee sebagai fallback.
    Jika kedua provider gagal, proses dihentikan.
    """

    prompt = _build_image_generation_prompt(
        blueprint=blueprint,
        product_name=product_name,
    )

    try:
        generated_bytes = generate_image(
            prompt=prompt,
            aspect_ratio=str(
                blueprint.get("aspect_ratio") or "1:1"
            ),
            reference_image_bytes=product_image_bytes,
            reference_image_mime_type=product_image_mime_type,
        )

    except Exception as exc:
        raise RuntimeError(
            f"AI Image Generation gagal untuk {platform}: "
            f"{str(exc)[:300]}"
        ) from exc

    if not generated_bytes:
        raise RuntimeError(
            f"Image Generation gagal untuk {platform}. "
            "Gemini dan Cloudflare tidak menghasilkan gambar. "
            "Periksa API key, kuota Gemini, Cloudflare Account ID, "
            "API Token, dan environment variables."
        )

    generated_bytes = _validate_image_bytes(
        generated_bytes,
        f"Gambar final AI untuk {platform}",
    )

    generated_mime_type = _detect_image_mime_type(
        generated_bytes
    )

    print(
        f"Gambar final AI siap: {platform} | "
        f"mime={generated_mime_type} | "
        f"bytes={len(generated_bytes)}"
    )

    return generated_bytes


def run_design_agent(
    run_id: UUID,
    revision_context: dict | None = None,
) -> dict:
    """
    Design Agent:

    1. Membaca hasil Research dan Copywriter.
    2. Membaca instruksi revisi Quality Agent.
    3. Mengambil foto referensi produk.
    4. Membuat tiga konsep visual.
    5. Membuat gambar final menggunakan Gemini/Cloudflare.
    6. Menyimpan gambar tanpa overlay atau komposisi Pillow.
    7. Mengunggah gambar ke storage.
    8. Menandai task selesai setelah semua aset berhasil.
    """

    client = db()
    design_task_id = None

    try:
        revision_instruction = _build_revision_instruction(
            revision_context
        )

        # --------------------------------------------------
        # 1. AMBIL DATA AGENT RUN
        # --------------------------------------------------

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
                "Product ID tidak tersedia pada agent run."
            )

        # --------------------------------------------------
        # 2. AMBIL DATA PRODUK
        # --------------------------------------------------

        prod_resp = (
            client.table("products")
            .select(
                "name, category, price, image_url, affiliate_url"
            )
            .eq("id", product_id)
            .limit(1)
            .execute()
        )

        if not prod_resp.data:
            raise RuntimeError(
                "Data produk tidak ditemukan."
            )

        product_details = prod_resp.data[0]

        product_name = str(
            product_details.get("name") or ""
        ).strip()

        if not product_name:
            raise RuntimeError(
                "Nama produk tidak tersedia."
            )

        product_image_url = product_details.get(
            "image_url"
        )

        # --------------------------------------------------
        # 3. AMBIL TASK RESEARCH, COPYWRITER, DESIGN
        # --------------------------------------------------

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

        research_data = research_task.get(
            "output_data"
        ) or {}

        copywriter_data = copywriter_task.get(
            "output_data"
        ) or {}

        if not isinstance(research_data, dict):
            raise RuntimeError(
                "Output Research Agent harus berupa JSON object."
            )

        if not isinstance(copywriter_data, dict):
            raise RuntimeError(
                "Output Copywriter Agent harus berupa JSON object."
            )

        # --------------------------------------------------
        # 4. AMBIL RIWAYAT KONSEP VISUAL
        # --------------------------------------------------

        previous_concepts = _extract_recent_concepts(
            client,
            limit=8,
        )

        # --------------------------------------------------
        # 5. CARI FOTO REFERENSI PRODUK
        # --------------------------------------------------

        image_ref = resolve_product_image_reference(
            client=client,
            product_id=str(product_id),
            product_name=product_name,
            affiliate_url=product_details.get(
                "affiliate_url"
            ),
            existing_image_url=product_image_url,
            category=product_details.get("category"),
        )

        if not isinstance(image_ref, dict):
            raise RuntimeError(
                "Product Image Finder tidak menghasilkan referensi gambar."
            )

        product_image_url = (
            image_ref.get("image_url")
            or product_image_url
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

        product_details["image_url"] = product_image_url

        print(
            f"Foto referensi produk siap digunakan: {product_name}"
        )

        # --------------------------------------------------
        # 6. BUAT TIGA KONSEP VISUAL
        # --------------------------------------------------

        prompt = f"""
Kamu adalah Autonomous Creative Art Director
untuk kampanye visual produk e-commerce premium.

Buat tiga konsep visual yang berbeda untuk produk yang sama.
Setiap konsep akan digunakan AI Image Generation untuk menghasilkan
SATU GAMBAR FINAL PENUH.

DATA PRODUK:
{json.dumps(product_details, ensure_ascii=False)}

DATA RESEARCH:
{json.dumps(research_data, ensure_ascii=False)}

DATA COPYWRITER (HANYA SEBAGAI KONTEKS PRODUK):
{json.dumps(copywriter_data, ensure_ascii=False)}

RIWAYAT KONSEP VISUAL:
{json.dumps(previous_concepts, ensure_ascii=False)}

INSTRUKSI REVISI:
{revision_instruction}

ARAH KREATIF:
Pilih pendekatan visual yang paling cocok dengan produk.
Jangan memaksakan semua produk menggunakan gaya yang sama.

Contoh pendekatan:
- Premium product focus: fotografi produk premium,
  pencahayaan studio, material dan detail produk menonjol.
- Lifestyle campaign: produk berada dalam lingkungan
  penggunaan yang masuk akal dan terlihat natural.
- Editorial fashion: fotografi editorial dengan komposisi
  artistik dan karakter visual kuat.
- Modern technology: fotografi teknologi yang bersih,
  futuristik, dan realistis.
- Warm home living: suasana rumah yang hangat dan natural.
- Minimal luxury: komposisi sederhana, elegan, dan berkelas.

TIGA OUTPUT:
1. facebook: aspect_ratio 1:1.
2. instagram: aspect_ratio 9:16.
3. threads: aspect_ratio 1:1.

Setiap platform harus mempunyai:
- creative_concept berbeda.
- visual_style berbeda.
- object_composition berbeda.
- background_direction berbeda.
- lighting sesuai konsep.
- camera_angle sesuai produk.
- image_generation_prompt yang rinci dan spesifik.

ATURAN PENTING:
- Output hanya untuk arahan visual gambar.
- Jangan membuat headline atau copywriting.
- Jangan meminta AI menambahkan tulisan.
- Jangan meminta CTA, badge, harga, diskon, atau tombol.
- Jangan meminta logo atau watermark tambahan.
- Jangan mengarang spesifikasi produk.
- Jangan membuat properti atau aksesori yang tidak relevan.
- Pertahankan identitas produk berdasarkan foto referensi.
- Hindari konsep yang sama dengan riwayat sebelumnya.
- image_generation_prompt wajib berbahasa Inggris.
- image_generation_prompt harus menjelaskan hasil fotografi final,
  bukan menjelaskan layout poster atau desain template.

KELUARKAN JSON VALID:

{{
  "facebook": {{
    "aspect_ratio": "1:1",
    "creative_concept": "",
    "visual_style": "",
    "object_composition": "",
    "background_direction": "",
    "lighting": "",
    "camera_angle": "",
    "dominant_colors": ["#...", "#...", "#...", "#..."],
    "image_generation_prompt": ""
  }},
  "instagram": {{
    "aspect_ratio": "9:16",
    "creative_concept": "",
    "visual_style": "",
    "object_composition": "",
    "background_direction": "",
    "lighting": "",
    "camera_angle": "",
    "dominant_colors": ["#...", "#...", "#...", "#..."],
    "image_generation_prompt": ""
  }},
  "threads": {{
    "aspect_ratio": "1:1",
    "creative_concept": "",
    "visual_style": "",
    "object_composition": "",
    "background_direction": "",
    "lighting": "",
    "camera_angle": "",
    "dominant_colors": ["#...", "#...", "#...", "#..."],
    "image_generation_prompt": ""
  }}
}}
"""

        system_instruction = """
You are a senior commercial product photography art director.

Create distinct, high-quality visual concepts for each platform.
Focus only on the final photographic image.

Never request text, typography, captions, logos, badges,
promotional graphics, buttons, links, or watermarks.

Preserve product identity and never invent product facts.

Return valid JSON only, without markdown.
"""

        design_data = generate_json(
            prompt=prompt,
            system_instruction=system_instruction,
            image_bytes=product_image_bytes,
            image_mime_type=product_image_mime_type,
        )

        if not isinstance(design_data, dict):
            raise RuntimeError(
                "Output Design Agent harus berupa JSON object."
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

        # --------------------------------------------------
        # 7. GENERATE GAMBAR FINAL DAN SIMPAN TIGA ASET
        # --------------------------------------------------

        saved_assets = []

        for key, platform in PLATFORM_MAPPING.items():
            blueprint = design_data[key]

            print(
                f"Memulai AI Image Generation: {platform}"
            )

            # Gemini menjadi provider utama.
            # Cloudflare menjadi fallback melalui generate_image().
            # Foto Shopee tidak pernah dijadikan hasil desain final.

            generated_image_bytes = _generate_product_visual(
                blueprint=blueprint,
                product_name=product_name,
                product_image_bytes=product_image_bytes,
                product_image_mime_type=product_image_mime_type,
                platform=platform,
            )

            generated_mime_type = (
                _detect_image_mime_type(
                    generated_image_bytes
                )
            )

            blueprint["visual_source"] = "ai_generated"

            blueprint["visual_provider_strategy"] = (
                "gemini_primary_cloudflare_fallback"
            )

            blueprint["visual_source_mime_type"] = (
                generated_mime_type
            )

            blueprint["render_mode"] = (
                "full_bleed_image_only"
            )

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

            # ----------------------------------------------
            # CARI ASET LAMA UNTUK REVISI
            # ----------------------------------------------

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
                asset_id = existing_assets[0]["id"]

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
                    f"Asset ID tidak tersedia untuk {platform}."
                )

            # ----------------------------------------------
            # SIMPAN GAMBAR AI TANPA OVERLAY
            # ----------------------------------------------

            local_path = render_design(
                asset_id=UUID(str(asset_id)),
                design_data=blueprint,
                ai_product_visual_bytes=generated_image_bytes,
            )

            if not local_path:
                raise RuntimeError(
                    f"Renderer tidak menghasilkan file untuk {platform}."
                )

            # ----------------------------------------------
            # UPLOAD KE STORAGE
            # ----------------------------------------------

            storage_path = upload_image(
                asset_id=asset_id,
                local_path=local_path,
            )

            if not storage_path:
                raise RuntimeError(
                    f"Upload gambar gagal untuk {platform}."
                )

            # ----------------------------------------------
            # AMBIL DATA ASET TERBARU
            # ----------------------------------------------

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

            saved_assets.append(
                updated_asset.data
            )

            print(
                f"Design asset selesai: {platform} | "
                "source=ai_generated | "
                "strategy=gemini_primary_cloudflare_fallback | "
                f"{storage_path}"
            )

        # --------------------------------------------------
        # 8. VALIDASI SELURUH ASET
        # --------------------------------------------------

        if len(saved_assets) != len(PLATFORM_MAPPING):
            raise RuntimeError(
                "Tidak semua desain platform berhasil dibuat."
            )

        completed_platforms = {
            asset.get("platform")
            for asset in saved_assets
        }

        expected_platforms = set(
            PLATFORM_MAPPING.values()
        )

        if completed_platforms != expected_platforms:
            raise RuntimeError(
                "Platform desain yang tersimpan tidak lengkap."
            )

        # --------------------------------------------------
        # 9. TASK SELESAI
        # --------------------------------------------------

        mark_task_done(
            client,
            design_task_id,
            design_data,
        )

        print(
            f"Design Agent selesai. Total aset: {len(saved_assets)}"
        )

        return {
            "agent_name": "design",
            "status": "done",
            "output_data": design_data,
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
                    f"{str(task_error)}"
                )

        raise RuntimeError(
            f"Design Agent gagal: {error_message}"
        ) from exc
