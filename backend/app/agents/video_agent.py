
import io
import json
import logging
import os
import tempfile
import textwrap
from pathlib import Path
from uuid import UUID

import imageio_ffmpeg
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

from app.agents.task_helpers import (
    mark_task_done,
    mark_task_failed,
    mark_task_running,
)
from app.services.database import db
from app.services.gemini_service import generate_json


logger = logging.getLogger(__name__)

BUCKET_NAME = "image-assets"
VIDEO_STORAGE_PREFIX = "videos"

VIDEO_WIDTH = 720
VIDEO_HEIGHT = 1280
VIDEO_FPS = 24

VIDEO_MIN_DURATION = 15
VIDEO_MAX_DURATION = 20
VIDEO_DEFAULT_DURATION = 17

SCENE_COUNT = 5


# ---------------------------------------------------------
# BASIC HELPERS
# ---------------------------------------------------------

def _to_dict(value):
    if isinstance(value, dict):
        return value

    if isinstance(value, str):
        try:
            parsed = json.loads(value)
            return parsed if isinstance(parsed, dict) else {}
        except Exception:
            return {}

    return {}


def _safe_text(value, default=""):
    if value is None:
        return default

    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)

    return str(value).strip()


def _clamp_duration(value):
    try:
        duration = int(float(value))
    except (TypeError, ValueError):
        duration = VIDEO_DEFAULT_DURATION

    return max(
        VIDEO_MIN_DURATION,
        min(VIDEO_MAX_DURATION, duration),
    )


def _load_font(size, bold=False):
    candidates = []

    if bold:
        candidates.extend([
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/truetype/liberation2/LiberationSans-Bold.ttf",
        ])
    else:
        candidates.extend([
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf",
        ])

    for candidate in candidates:
        if os.path.exists(candidate):
            try:
                return ImageFont.truetype(candidate, size=size)
            except Exception:
                pass

    return ImageFont.load_default()


def _wrap_text(value, max_chars=29):
    value = _safe_text(value)

    if not value:
        return []

    return textwrap.wrap(
        value,
        width=max_chars,
        break_long_words=False,
        break_on_hyphens=False,
    )


def _extract_scene_text(item):
    if isinstance(item, str):
        return item.strip()

    if isinstance(item, dict):
        for key in (
            "description",
            "visual",
            "action",
            "scene",
            "narration",
            "text",
            "title",
        ):
            value = item.get(key)
            if value:
                return _safe_text(value)

    return ""


def _allocate_scene_durations(total_duration):
    """
    Membagi durasi menjadi 5 scene.
    Total durasi selalu sama dengan target.
    """
    base = total_duration // SCENE_COUNT
    remainder = total_duration % SCENE_COUNT

    durations = []

    for index in range(SCENE_COUNT):
        durations.append(base + (1 if index < remainder else 0))

    return durations


# ---------------------------------------------------------
# STORAGE HELPERS
# ---------------------------------------------------------

def _download_storage_image(client, image_path):
    if not image_path:
        return None

    try:
        result = (
            client.storage
            .from_(BUCKET_NAME)
            .download(str(image_path))
        )

        if result:
            return result

    except Exception as exc:
        logger.warning(
            "Gagal download image asset %s: %s",
            image_path,
            exc,
        )

    return None


def _upload_video(client, run_id, local_path):
    storage_path = (
        f"{VIDEO_STORAGE_PREFIX}/"
        f"{run_id}/video_{run_id}.mp4"
    )

    with open(local_path, "rb") as file:
        video_bytes = file.read()

    client.storage.from_(BUCKET_NAME).upload(
        storage_path,
        video_bytes,
        file_options={
            "content-type": "video/mp4",
            "upsert": "true",
        },
    )

    return {
        "video_bucket": BUCKET_NAME,
        "video_storage_bucket": BUCKET_NAME,
        "video_path": storage_path,
        "video_mime_type": "video/mp4",
        "video_file_size": len(video_bytes),
    }


# ---------------------------------------------------------
# VIDEO BRIEF
# ---------------------------------------------------------

def _build_local_storyboard(
    video_brief,
    research_data,
    copywriter_data,
    product,
    duration,
):
    """
    Storyboard lokal tanpa AI.
    Isi scene menggunakan brief dan data yang sudah tersedia.
    Tidak membuat klaim spesifikasi produk baru.
    """

    video_brief = _to_dict(video_brief)
    research_data = _to_dict(research_data)
    copywriter_data = _to_dict(copywriter_data)

    product_name = _safe_text(
        product.get("name"),
        "Produk pilihan",
    )

    main_concept = _safe_text(
        video_brief.get("main_concept"),
        f"Perkenalkan {product_name} secara natural.",
    )

    hook = _safe_text(
        video_brief.get("hook_3s"),
        f"Lagi mencari {product_name}?",
    )

    visual_direction = _safe_text(
        video_brief.get("visual_direction"),
        "Tampilan produk yang bersih, modern, dan natural.",
    )

    soft_cta = _safe_text(
        video_brief.get("soft_cta"),
        "Cek detail produknya melalui tautan yang tersedia.",
    )

    sequence = video_brief.get("scene_sequence") or []

    sequence_text = [
        _extract_scene_text(item)
        for item in sequence
    ]
    sequence_text = [item for item in sequence_text if item]

    # Ambil fakta yang tersedia dari hasil Research.
    research_summary = ""

    for key in (
        "product_analysis",
        "key_findings",
        "product_facts",
        "summary",
        "research_summary",
    ):
        value = research_data.get(key)

        if isinstance(value, str) and value.strip():
            research_summary = value.strip()
            break

        if isinstance(value, dict):
            research_summary = _safe_text(value)
            break

    scenes = [
        {
            "title": "HOOK",
            "visual": visual_direction,
            "narration": hook,
            "subtitle": hook,
        },
        {
            "title": "CERITA",
            "visual": sequence_text[0] if len(sequence_text) > 0 else main_concept,
            "narration": sequence_text[0] if len(sequence_text) > 0 else main_concept,
            "subtitle": sequence_text[0] if len(sequence_text) > 0 else main_concept,
        },
        {
            "title": "KENALI PRODUK",
            "visual": sequence_text[1] if len(sequence_text) > 1 else product_name,
            "narration": sequence_text[1] if len(sequence_text) > 1 else product_name,
            "subtitle": product_name,
        },
        {
            "title": "PERTIMBANGAN",
            "visual": sequence_text[2] if len(sequence_text) > 2 else research_summary or main_concept,
            "narration": sequence_text[2] if len(sequence_text) > 2 else main_concept,
            "subtitle": sequence_text[2] if len(sequence_text) > 2 else main_concept,
        },
        {
            "title": "PENUTUP",
            "visual": visual_direction,
            "narration": soft_cta,
            "subtitle": soft_cta,
        },
    ]

    durations = _allocate_scene_durations(duration)

    for index, scene in enumerate(scenes):
        scene["duration_seconds"] = durations[index]
        scene["scene_number"] = index + 1

    return {
        "video_title": f"Video {product_name}",
        "main_concept": main_concept,
        "duration_seconds": duration,
        "aspect_ratio": "9:16",
        "fps": VIDEO_FPS,
        "visual_direction": visual_direction,
        "scenes": scenes,
        "background_music": {
            "type": "none",
            "note": "Tambahkan musik bebas lisensi saat editing jika diperlukan.",
        },
        "closing_cta": soft_cta,
        "storyboard_source": "local_fallback",
    }


# ---------------------------------------------------------
# STORYBOARD VALIDATION
# ---------------------------------------------------------

def _validate_storyboard(video_data, fallback_data, duration):
    video_data = _to_dict(video_data)

    scenes = video_data.get("scenes")

    if not isinstance(scenes, list) or len(scenes) < 3:
        return fallback_data

    normalized_scenes = []

    for index, scene in enumerate(scenes[:SCENE_COUNT]):
        if not isinstance(scene, dict):
            scene = {
                "title": f"SCENE {index + 1}",
                "visual": _safe_text(scene),
                "narration": _safe_text(scene),
                "subtitle": _safe_text(scene),
            }

        normalized_scenes.append({
            "scene_number": index + 1,
            "title": _safe_text(
                scene.get("title"),
                f"SCENE {index + 1}",
            ),
            "visual": _safe_text(
                scene.get("visual"),
                scene.get("description", ""),
            ),
            "narration": _safe_text(
                scene.get("narration"),
                scene.get("voice_over", ""),
            ),
            "subtitle": _safe_text(
                scene.get("subtitle"),
                scene.get("narration", ""),
            ),
        })

    while len(normalized_scenes) < SCENE_COUNT:
        normalized_scenes.append(
            fallback_data["scenes"][len(normalized_scenes)]
        )

    durations = _allocate_scene_durations(duration)

    for index, scene in enumerate(normalized_scenes):
        scene["duration_seconds"] = durations[index]

    result = {
        **fallback_data,
        **video_data,
        "duration_seconds": duration,
        "aspect_ratio": "9:16",
        "fps": VIDEO_FPS,
        "scenes": normalized_scenes,
        "storyboard_source": "gemini",
    }

    return result


# ---------------------------------------------------------
# IMAGE FRAME GENERATION
# ---------------------------------------------------------

def _prepare_background(source_image):
    if source_image is None:
        background = Image.new(
            "RGB",
            (VIDEO_WIDTH, VIDEO_HEIGHT),
            (27, 29, 42),
        )

        draw = ImageDraw.Draw(background)

        # Gradient sederhana tanpa dependensi tambahan.
        for y in range(VIDEO_HEIGHT):
            ratio = y / VIDEO_HEIGHT
            color = (
                int(24 + 20 * ratio),
                int(28 + 12 * ratio),
                int(45 + 35 * ratio),
            )
            draw.line(
                (0, y, VIDEO_WIDTH, y),
                fill=color,
            )

        return background

    image = source_image.convert("RGB")

    # Gunakan background blur agar gambar produk tidak terpotong.
    background = ImageOps.fit(
        image,
        (VIDEO_WIDTH, VIDEO_HEIGHT),
    ).filter(ImageFilter.GaussianBlur(radius=22))

    overlay = Image.new(
        "RGBA",
        (VIDEO_WIDTH, VIDEO_HEIGHT),
        (10, 12, 20, 95),
    )

    background = Image.alpha_composite(
        background.convert("RGBA"),
        overlay,
    ).convert("RGB")

    foreground = ImageOps.contain(
        image,
        (VIDEO_WIDTH - 100, 760),
    )

    x = (VIDEO_WIDTH - foreground.width) // 2
    y = 140 + (760 - foreground.height) // 2

    background.paste(foreground, (x, y))

    return background


def _create_scene_frame(
    source_image,
    scene,
    scene_number,
    total_scenes,
):
    frame = _prepare_background(source_image)

    # Overlay gelap di bagian bawah agar teks terbaca.
    overlay = Image.new(
        "RGBA",
        (VIDEO_WIDTH, VIDEO_HEIGHT),
        (0, 0, 0, 0),
    )

    overlay_draw = ImageDraw.Draw(overlay)

    overlay_draw.rectangle(
        (0, 850, VIDEO_WIDTH, VIDEO_HEIGHT),
        fill=(8, 10, 18, 205),
    )

    frame = Image.alpha_composite(
        frame.convert("RGBA"),
        overlay,
    )

    draw = ImageDraw.Draw(frame)

    title_font = _load_font(38, bold=True)
    body_font = _load_font(29)
    small_font = _load_font(20)

    title = _safe_text(
        scene.get("title"),
        f"SCENE {scene_number}",
    )

    subtitle = _safe_text(
        scene.get("subtitle"),
        scene.get("narration", ""),
    )

    visual = _safe_text(scene.get("visual"))

    # Judul scene.
    draw.text(
        (48, 890),
        title[:45],
        font=title_font,
        fill=(255, 255, 255, 255),
        stroke_width=1,
        stroke_fill=(0, 0, 0, 180),
    )

    # Subtitle.
    lines = _wrap_text(subtitle, max_chars=31)

    y = 965

    for line in lines[:4]:
        draw.text(
            (48, y),
            line,
            font=body_font,
            fill=(255, 255, 255, 255),
            stroke_width=1,
            stroke_fill=(0, 0, 0, 150),
        )
        y += 43

    # Arah visual kecil untuk informasi scene.
    if visual and not subtitle:
        draw.text(
            (48, 1130),
            visual[:65],
            font=small_font,
            fill=(220, 220, 225, 255),
        )

    # Indikator scene.
    draw.text(
        (48, 70),
        f"{scene_number:02d} / {total_scenes:02d}",
        font=small_font,
        fill=(255, 255, 255, 230),
    )

    # Progress bar.
    bar_width = VIDEO_WIDTH - 96
    progress = int(bar_width * scene_number / total_scenes)

    draw.rounded_rectangle(
        (48, 1200, 48 + bar_width, 1210),
        radius=5,
        fill=(255, 255, 255, 75),
    )

    draw.rounded_rectangle(
        (48, 1200, 48 + progress, 1210),
        radius=5,
        fill=(255, 255, 255, 240),
    )

    return frame.convert("RGB")


# ---------------------------------------------------------
# VIDEO RENDERER
# ---------------------------------------------------------

def _iter_scene_frames(frame, duration_seconds):
    """
    Gerakan Ken Burns sederhana:
    crop bergeser secara perlahan dari frame yang diperbesar.
    Tidak membutuhkan layanan video AI.
    """

    enlarged_width = int(VIDEO_WIDTH * 1.045)
    enlarged_height = int(VIDEO_HEIGHT * 1.045)

    enlarged = frame.resize(
        (enlarged_width, enlarged_height),
        Image.Resampling.LANCZOS,
    )

    max_x = enlarged_width - VIDEO_WIDTH
    max_y = enlarged_height - VIDEO_HEIGHT

    total_frames = int(duration_seconds * VIDEO_FPS)

    for frame_index in range(total_frames):
        progress = (
            frame_index / max(total_frames - 1, 1)
        )

        # Gerakan diagonal yang sangat halus.
        x = int(max_x * progress)
        y = int(max_y * (1 - progress))

        yield enlarged.crop((
            x,
            y,
            x + VIDEO_WIDTH,
            y + VIDEO_HEIGHT,
        ))


def _render_video(output_path, video_data, design_images):
    ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()

    scenes = video_data["scenes"]
    durations = [
        int(scene["duration_seconds"])
        for scene in scenes
    ]

    expected_duration = sum(durations)

    writer = imageio_ffmpeg.write_frames(
        str(output_path),
        size=(VIDEO_WIDTH, VIDEO_HEIGHT),
        pix_fmt_in="rgb24",
        pix_fmt_out="yuv420p",
        fps=VIDEO_FPS,
        codec="libx264",
        quality=7,
        macro_block_size=2,
        ffmpeg_log_level="error",
        output_params=[
            "-movflags",
            "+faststart",
            "-preset",
            "ultrafast",
            "-t",
            str(expected_duration),
        ],
    )

    writer.send(None)

    try:
        for index, scene in enumerate(scenes):
            source_image = None

            if design_images:
                source_image = design_images[
                    index % len(design_images)
                ]

            frame = _create_scene_frame(
                source_image,
                scene,
                index + 1,
                len(scenes),
            )

            for video_frame in _iter_scene_frames(
                frame,
                durations[index],
            ):
                writer.send(
                    video_frame.tobytes()
                )

    finally:
        writer.close()

    if (
        not os.path.exists(output_path)
        or os.path.getsize(output_path) <= 0
    ):
        raise RuntimeError(
            "FFmpeg tidak menghasilkan file video."
        )

    return {
        "video_duration_seconds": expected_duration,
        "video_width": VIDEO_WIDTH,
        "video_height": VIDEO_HEIGHT,
        "video_fps": VIDEO_FPS,
        "video_codec": "libx264",
    }


# ---------------------------------------------------------
# MAIN AGENT
# ---------------------------------------------------------

def run_video_agent(
    run_id: UUID,
    revision_context: dict | None = None,
):
    client = db()

    video_task_id = None

    try:
        # ---------------------------------------------
        # 1. Load all tasks
        # ---------------------------------------------

        task_rows = (
            client.table("agent_tasks")
            .select("*")
            .eq("run_id", str(run_id))
            .execute()
            .data
            or []
        )

        agent_results = {}

        for task in task_rows:
            agent_name = task.get("agent_name")

            if agent_name:
                agent_results[agent_name] = task

        required_agents = ("research", "copywriter")

        for agent_name in required_agents:
            task = agent_results.get(agent_name)

            if not task or task.get("status") != "done":
                raise RuntimeError(
                    f"Task {agent_name} belum selesai."
                )

        content_task = agent_results.get("content_analyze")

        if not content_task or content_task.get("status") != "done":
            raise RuntimeError(
                "Content Analyze harus selesai sebelum Video Agent."
            )

        # Design boleh skipped untuk video-only.
        design_task = agent_results.get("design")

        if design_task:
            design_status = design_task.get("status")

            if design_status not in ("done", "skipped"):
                raise RuntimeError(
                    "Design Agent belum selesai atau belum di-skip."
                )

        video_task = agent_results.get("video")

        if not video_task:
            raise RuntimeError(
                "Task Video Agent tidak ditemukan."
            )

        video_task_id = video_task.get("id")

        mark_task_running(
            client,
            run_id,
            video_task_id,
            "video",
        )

        # ---------------------------------------------
        # 2. Read previous agent outputs
        # ---------------------------------------------

        research_data = _to_dict(
            agent_results["research"].get("output_data")
        )

        copywriter_data = _to_dict(
            agent_results["copywriter"].get("output_data")
        )

        content_data = _to_dict(
            content_task.get("output_data")
        )

        design_data = _to_dict(
            design_task.get("output_data")
            if design_task
            else {}
        )

        video_brief = _to_dict(
            content_data.get("video_brief")
        )

        # ---------------------------------------------
        # 3. Read product
        # ---------------------------------------------

        run_rows = (
            client.table("agent_runs")
            .select("product_id")
            .eq("id", str(run_id))
            .limit(1)
            .execute()
            .data
            or []
        )

        if not run_rows:
            raise RuntimeError(
                "Data agent_runs tidak ditemukan."
            )

        product_id = run_rows[0].get("product_id")

        product_rows = (
            client.table("products")
            .select(
                "name, category, image_url, affiliate_url"
            )
            .eq("id", product_id)
            .limit(1)
            .execute()
            .data
            or []
        )

        if not product_rows:
            raise RuntimeError(
                "Data produk tidak ditemukan."
            )

        product = product_rows[0]

        # ---------------------------------------------
        # 4. Read design image assets (optional)
        # ---------------------------------------------

        asset_rows = (
            client.table("image_assets")
            .select(
                "id, platform, aspect_ratio, image_path, title"
            )
            .eq("run_id", str(run_id))
            .execute()
            .data
            or []
        )

        design_images = []

        for asset in asset_rows:
            image_path = asset.get("image_path")

            image_bytes = _download_storage_image(
                client,
                image_path,
            )

            if not image_bytes:
                continue

            try:
                image = Image.open(
                    io.BytesIO(image_bytes)
                ).convert("RGB")

                design_images.append(image)

            except Exception as exc:
                logger.warning(
                    "Asset gambar tidak valid: %s",
                    exc,
                )

        # Jika tidak ada design asset, buat video
        # dengan visual lokal. Video tetap bisa dibuat.
        if not design_images:
            logger.info(
                "Tidak ada design asset. Menggunakan visual lokal."
            )

        # ---------------------------------------------
        # 5. Determine video duration
        # ---------------------------------------------

        requested_duration = (
            video_brief.get("recommended_duration_seconds")
        )

        duration = _clamp_duration(
            requested_duration
        )

        # ---------------------------------------------
        # 6. Build local fallback storyboard
        # ---------------------------------------------

        fallback_storyboard = _build_local_storyboard(
            video_brief=video_brief,
            research_data=research_data,
            copywriter_data=copywriter_data,
            product=product,
            duration=duration,
        )

        # ---------------------------------------------
        # 7. Try Gemini free tier
        # ---------------------------------------------

        storyboard = fallback_storyboard

        prompt = f"""
Buat storyboard video affiliate vertikal 9:16.

DURASI WAJIB: {duration} detik.
Jumlah scene: 5.
Total durasi semua scene harus tepat {duration} detik.

DATA PRODUK:
{json.dumps(product, ensure_ascii=False, default=str)}

VIDEO BRIEF DARI CONTENT ANALYZE:
{json.dumps(video_brief, ensure_ascii=False, default=str)}

HASIL RESEARCH:
{json.dumps(research_data, ensure_ascii=False, default=str)}

HASIL COPYWRITER:
{json.dumps(copywriter_data, ensure_ascii=False, default=str)}

DESIGN BRIEF:
{json.dumps(design_data, ensure_ascii=False, default=str)}

REVISION CONTEXT:
{json.dumps(revision_context or {}, ensure_ascii=False, default=str)}

ATURAN:
- Ikuti hook_3s dari video brief.
- Ikuti scene_sequence dari video brief.
- Gunakan visual_direction.
- Akhiri dengan soft_cta.
- Jangan mengarang spesifikasi, harga, bahan, fitur, atau klaim produk.
- Gaya bahasa Indonesia natural dan soft-selling.
- Setiap scene memiliki title, visual, narration, subtitle.
- Buat tepat 5 scene.
- Jangan menambahkan informasi yang tidak ada di sumber.

Kembalikan JSON dengan struktur:
{{
  "video_title": "judul video",
  "duration_seconds": {duration},
  "aspect_ratio": "9:16",
  "scenes": [
    {{
      "title": "judul scene",
      "visual": "deskripsi visual",
      "narration": "narasi",
      "subtitle": "teks layar"
    }}
  ],
  "closing_cta": "CTA"
}}
"""

        try:
            generated = generate_json(
                prompt,
                system_instruction=(
                    "Kamu adalah video content planner. "
                    "Buat storyboard berdasarkan data yang diberikan. "
                    "Jangan mengarang fakta produk."
                ),
            )

            validated = _validate_storyboard(
                generated,
                fallback_storyboard,
                duration,
            )

            if validated.get("storyboard_source") == "gemini":
                storyboard = validated
            else:
                logger.warning(
                    "Output Gemini tidak valid. Menggunakan storyboard lokal."
                )

        except Exception as exc:
            logger.warning(
                "Gemini storyboard gagal, menggunakan fallback lokal: %s",
                exc,
            )

        # ---------------------------------------------
        # 8. Render MP4 locally
        # ---------------------------------------------

        with tempfile.TemporaryDirectory() as temp_dir:
            output_path = Path(temp_dir) / "affiliate_video.mp4"

            render_metadata = _render_video(
                output_path,
                storyboard,
                design_images,
            )

            upload_metadata = _upload_video(
                client,
                run_id,
                output_path,
            )

        # ---------------------------------------------
        # 9. Save output data
        # ---------------------------------------------

        video_output = {
            **storyboard,
            **render_metadata,
            **upload_metadata,
            "video_rendered": True,
            "video_platforms": (
                content_data.get("production_requirements", {})
                .get("video_platforms", [])
                if isinstance(
                    content_data.get("production_requirements"),
                    dict,
                )
                else []
            ),
            "product_id": str(product_id),
            "design_asset_count": len(design_images),
            "video_engine": "imageio-ffmpeg",
            "video_generation_mode": "local_render",
        }

        mark_task_done(
            client,
            video_task_id,
            video_output,
        )

        return {
            "agent_name": "video",
            "status": "done",
            "output_data": video_output,
        }

    except Exception as exc:
        logger.exception(
            "Video Agent gagal untuk run_id=%s",
            run_id,
        )

        mark_task_failed(
            client,
            run_id,
            "video",
            str(exc),
            task_id=video_task_id,
        )

        raise RuntimeError(
            f"Video Agent gagal: {exc}"
        ) from exc
