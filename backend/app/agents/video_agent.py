
import io
import json
import os
import tempfile
import textwrap
from pathlib import Path
from uuid import UUID

import imageio_ffmpeg
from PIL import Image, ImageDraw, ImageFont, ImageOps

from app.agents.task_helpers import (
    mark_task_done,
    mark_task_failed,
    mark_task_running,
)
from app.services.database import db
from app.services.gemini_service import generate_json
from app.services.product_image_finder import resolve_product_image_reference


BUCKET_NAME = "image-assets"

VIDEO_WIDTH = 720
VIDEO_HEIGHT = 1280
VIDEO_FPS = 24
VIDEO_DURATION = 30

VIDEO_STORAGE_PREFIX = "videos"


def _load_font(size: int):
    """Mencari font yang mendukung karakter bahasa Indonesia."""

    candidates = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation2/LiberationSans-Bold.ttf",
        "DejaVuSans-Bold.ttf",
    ]

    for font_path in candidates:
        if os.path.exists(font_path):
            try:
                return ImageFont.truetype(font_path, size=size)
            except Exception:
                pass

    return ImageFont.load_default()


def _download_storage_image(client, image_path: str):
    """Mengunduh gambar dari bucket Supabase private."""

    if not image_path:
        return None

    try:
        result = client.storage.from_(BUCKET_NAME).download(image_path)

        if isinstance(result, bytes):
            return result

        if hasattr(result, "data"):
            data = result.data
            if isinstance(data, bytes):
                return data

        return None

    except Exception as exc:
        print(f"Gagal mengunduh gambar {image_path}: {exc}")
        return None


def _wrap_text(text: str, max_chars: int = 30):
    """Membagi teks agar tidak terlalu panjang di layar."""

    text = str(text or "").strip()

    if not text:
        return []

    return textwrap.wrap(
        text,
        width=max_chars,
        break_long_words=False,
        break_on_hyphens=False,
    )


def _create_scene_frame(
    source_image,
    scene: dict,
    scene_number: int,
    total_scenes: int,
):
    """Membuat satu frame vertikal dengan gambar dan teks scene."""

    if source_image:
        background = ImageOps.fit(
            source_image.convert("RGB"),
            (VIDEO_WIDTH, VIDEO_HEIGHT),
            method=Image.Resampling.LANCZOS,
            centering=(0.5, 0.5),
        )
    else:
        background = Image.new(
            "RGB",
            (VIDEO_WIDTH, VIDEO_HEIGHT),
            (28, 31, 38),
        )

    # Lapisan gelap agar teks lebih mudah dibaca.
    overlay = Image.new(
        "RGBA",
        (VIDEO_WIDTH, VIDEO_HEIGHT),
        (0, 0, 0, 0),
    )

    draw_overlay = ImageDraw.Draw(overlay)

    draw_overlay.rectangle(
        (0, 760, VIDEO_WIDTH, VIDEO_HEIGHT),
        fill=(0, 0, 0, 175),
    )

    background = Image.alpha_composite(
        background.convert("RGBA"),
        overlay,
    )

    draw = ImageDraw.Draw(background)

    title_font = _load_font(43)
    body_font = _load_font(32)
    small_font = _load_font(23)

    text_overlay = str(scene.get("text_overlay") or "").strip()
    subtitle = str(
        scene.get("voiceover_or_subtitle") or ""
    ).strip()

    # Nomor scene.
    draw.text(
        (45, 815),
        f"SCENE {scene_number}/{total_scenes}",
        font=small_font,
        fill=(220, 220, 220, 255),
    )

    # Teks utama.
    y_position = 865

    for line in _wrap_text(text_overlay, 25)[:3]:
        draw.text(
            (45, y_position),
            line,
            font=title_font,
            fill=(255, 255, 255, 255),
            stroke_width=1,
            stroke_fill=(0, 0, 0, 180),
        )
        y_position += 58

    # Subtitle atau voiceover.
    y_position += 20

    for line in _wrap_text(subtitle, 38)[:4]:
        draw.text(
            (45, y_position),
            line,
            font=body_font,
            fill=(235, 235, 235, 255),
        )
        y_position += 43

    # Indikator urutan scene.
    progress_width = int(
        VIDEO_WIDTH * scene_number / total_scenes
    )

    draw.rectangle(
        (0, VIDEO_HEIGHT - 12, VIDEO_WIDTH, VIDEO_HEIGHT),
        fill=(255, 255, 255, 65),
    )

    draw.rectangle(
        (0, VIDEO_HEIGHT - 12, progress_width, VIDEO_HEIGHT),
        fill=(255, 255, 255, 255),
    )

    return background.convert("RGB")


def _validate_storyboard(video_data: dict):
    """Memastikan storyboard sesuai spesifikasi video."""

    if not isinstance(video_data, dict):
        raise RuntimeError("Output Video Agent bukan JSON object.")

    scenes = video_data.get("scenes")

    if not isinstance(scenes, list):
        raise RuntimeError("Storyboard tidak memiliki daftar scenes.")

    if not 5 <= len(scenes) <= 6:
        raise RuntimeError(
            f"Storyboard harus memiliki 5-6 scene, ditemukan {len(scenes)}."
        )

    total_duration = 0

    for index, scene in enumerate(scenes, start=1):
        if not isinstance(scene, dict):
            raise RuntimeError(f"Scene {index} tidak valid.")

        try:
            duration = int(scene.get("duration_seconds", 0))
        except (TypeError, ValueError):
            raise RuntimeError(
                f"Durasi scene {index} tidak valid."
            )

        if duration <= 0:
            raise RuntimeError(
                f"Durasi scene {index} harus lebih dari 0."
            )

        scene["scene_number"] = index
        scene["duration_seconds"] = duration

        total_duration += duration

    if total_duration != VIDEO_DURATION:
        raise RuntimeError(
            f"Total durasi storyboard harus 30 detik, "
            f"tetapi hasilnya {total_duration} detik."
        )

    video_data["duration_seconds"] = VIDEO_DURATION
    video_data["aspect_ratio"] = "9:16"

    return video_data


def _render_video(
    output_path: str,
    video_data: dict,
    design_images: list,
):
    """Merender storyboard menjadi MP4 menggunakan FFmpeg."""

    ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()

    scenes = video_data["scenes"]

    writer = imageio_ffmpeg.write_frames(
        output_path,
        size=(VIDEO_WIDTH, VIDEO_HEIGHT),
        fps=VIDEO_FPS,
        codec="libx264",
        pix_fmt_in="rgb24",
        pix_fmt_out="yuv420p",
        quality=7,
        macro_block_size=2,
        ffmpeg_log_level="error",
        output_params=[
            "-movflags",
            "+faststart",
            "-preset",
            "ultrafast",
        ],
    )

    try:
        writer.send(None)

        for index, scene in enumerate(scenes):
            source_image = (
                design_images[index % len(design_images)]
                if design_images
                else None
            )

            frame = _create_scene_frame(
                source_image=source_image,
                scene=scene,
                scene_number=index + 1,
                total_scenes=len(scenes),
            )

            frame_bytes = frame.tobytes()

            frame_count = (
                int(scene["duration_seconds"]) * VIDEO_FPS
            )

            for _ in range(frame_count):
                writer.send(frame_bytes)

    finally:
        writer.close()

    if not os.path.exists(output_path):
        raise RuntimeError("File video tidak berhasil dibuat.")

    if os.path.getsize(output_path) <= 0:
        raise RuntimeError("File video yang dihasilkan kosong.")

    return output_path


def _upload_video(client, run_id: UUID, local_path: str):
    """Mengunggah MP4 ke bucket image-assets."""

    storage_path = (
        f"{VIDEO_STORAGE_PREFIX}/{run_id}/"
        f"video_{run_id}.mp4"
    )

    with open(local_path, "rb") as video_file:
        client.storage.from_(BUCKET_NAME).upload(
            path=storage_path,
            file=video_file,
            file_options={
                "content-type": "video/mp4",
                "upsert": "true",
            },
        )

    return storage_path


def run_video_agent(
    run_id: UUID,
    revision_context: dict | None = None,
) -> dict:
    """
    Video Agent:
    1. Membaca hasil Research, Copywriter, dan Design.
    2. Membuat storyboard dengan Gemini.
    3. Memvalidasi storyboard 30 detik.
    4. Merender video MP4 vertikal 9:16.
    5. Mengunggah video ke Supabase Storage.
    6. Menyimpan hasil ke agent_tasks.
    """

    client = db()
    video_task_id = None

    try:
        response = (
            client.table("agent_tasks")
            .select("*")
            .eq("run_id", str(run_id))
            .execute()
        )

        tasks = response.data or []

        required_agents = [
            "research",
            "copywriter",
            "design",
        ]

        agent_results = {}

        for agent_name in required_agents:
            task = next(
                (
                    item
                    for item in tasks
                    if item.get("agent_name") == agent_name
                    and item.get("status") == "done"
                ),
                None,
            )

            if not task:
                raise RuntimeError(
                    f"Hasil {agent_name} belum tersedia."
                )

            agent_results[agent_name] = task.get("output_data") or {}

        video_task = next(
            (
                item
                for item in tasks
                if item.get("agent_name") == "video"
            ),
            None,
        )

        if not video_task:
            raise RuntimeError("Video task tidak ditemukan.")

        video_task_id = video_task["id"]

        mark_task_running(
            client,
            run_id,
            video_task_id,
            "video",
        )

        # --------------------------------------------------
        # 1. Ambil data produk dan foto referensi
        # --------------------------------------------------

        product_image_url = None
        product_image_bytes = None

        product_name_hint = str(
            (agent_results["research"] or {}).get("product_name") or ""
        )

        affiliate_url_hint = None
        category_hint = None

        run_resp = (
            client.table("agent_runs")
            .select("product_id")
            .eq("id", str(run_id))
            .limit(1)
            .execute()
        )

        run_rows = run_resp.data or []
        product_id = run_rows[0].get("product_id") if run_rows else None

        if product_id:
            prod_resp = (
                client.table("products")
                .select(
                    "name, category, image_url, affiliate_url"
                )
                .eq("id", product_id)
                .limit(1)
                .execute()
            )

            if prod_resp.data:
                product = prod_resp.data[0]

                product_image_url = product.get("image_url")
                product_name_hint = (
                    product.get("name") or product_name_hint
                )
                affiliate_url_hint = product.get("affiliate_url")
                category_hint = product.get("category")

            if product_image_url or product_name_hint:
                try:
                    image_reference = resolve_product_image_reference(
                        client=client,
                        product_id=str(product_id),
                        product_name=product_name_hint,
                        affiliate_url=affiliate_url_hint,
                        existing_image_url=product_image_url,
                        category=category_hint,
                    )

                    product_image_url = (
                        image_reference.get("image_url")
                        or product_image_url
                    )

                    product_image_bytes = image_reference.get(
                        "image_bytes"
                    )

                except Exception as exc:
                    print(
                        f"Gagal mengambil referensi foto produk: {exc}"
                    )

        # --------------------------------------------------
        # 2. Ambil gambar hasil Design Agent
        # --------------------------------------------------

        assets_resp = (
            client.table("image_assets")
            .select(
                "id, platform, aspect_ratio, image_path, title"
            )
            .eq("run_id", str(run_id))
            .execute()
        )

        design_assets = assets_resp.data or []

        design_images = []

        for asset in design_assets:
            image_path = asset.get("image_path")

            if not image_path:
                continue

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
                print(
                    f"Gagal membaca gambar desain "
                    f"{image_path}: {exc}"
                )

        # Foto produk menjadi fallback visual jika tidak ada desain.
        if not design_images and product_image_bytes:
            try:
                product_image = Image.open(
                    io.BytesIO(product_image_bytes)
                ).convert("RGB")

                design_images.append(product_image)

            except Exception as exc:
                print(
                    f"Gagal membaca foto produk: {exc}"
                )

        # --------------------------------------------------
        # 3. Buat storyboard dengan Gemini
        # --------------------------------------------------

        visual_ref_note = (
            "Foto produk asli dilampirkan sebagai referensi visual. "
            "Gunakan hanya detail yang benar-benar terlihat. "
            "Jangan mengarang spesifikasi."
            if product_image_bytes
            else
            "Gunakan hasil Design Agent dan fakta Research sebagai "
            "referensi visual. Jangan mengarang spesifikasi."
        )

        prompt = f"""
Kamu adalah Video Agent untuk sistem Shopee Affiliate Content Assistant.

HASIL RESEARCH:
{json.dumps(agent_results["research"], ensure_ascii=False, default=str)}

HASIL COPYWRITER:
{json.dumps(agent_results["copywriter"], ensure_ascii=False, default=str)}

HASIL DESIGN:
{json.dumps(agent_results["design"], ensure_ascii=False, default=str)}

REFERENSI GAMBAR:
- Foto produk: {product_image_url or "(belum tersedia)"}
- Aset desain: {json.dumps(design_assets, ensure_ascii=False, default=str)}
- Catatan visual: {visual_ref_note}

KONTEKS REVISI QUALITY AGENT:
{json.dumps(revision_context or {}, ensure_ascii=False, default=str)}

Buat satu storyboard video promosi vertikal 9:16 berdurasi TEPAT 30 detik.

Ketentuan scene:
- Buat tepat 5 atau 6 scene.
- Total seluruh duration_seconds wajib tepat 30.
- Scene pertama: hook penasaran atau masalah relatable.
- Scene berikutnya: storytelling ringan dan visual produk.
- Scene terakhir: soft CTA untuk mengecek detail produk.
- Gunakan bahasa Indonesia yang natural.
- Ikuti persona pria dari Copywriter.
- Gunakan "istriku" untuk produk wanita dewasa.
- Gunakan "anakku" untuk produk anak perempuan.
- Gunakan "saya" untuk produk pria atau unisex.
- Gunakan fakta yang tersedia saja.
- Jangan mengarang harga, diskon, spesifikasi, atau testimoni.
- Setiap scene harus dapat dibuat dengan gambar, teks, dan transisi lokal.
- Isi text_overlay secara singkat dan mudah dibaca.
- Isi voiceover_or_subtitle dengan kalimat natural.
- Jika ada revisi Quality Agent, perbaiki bagian yang diminta.
- Pertahankan konsistensi dengan Research, Copywriter, dan Design.

Format JSON:

{{
  "video_title": "",
  "duration_seconds": 30,
  "aspect_ratio": "9:16",
  "hook_opening": "",
  "scenes": [
    {{
      "scene_number": 1,
      "duration_seconds": 5,
      "visual_description": "",
      "text_overlay": "",
      "voiceover_or_subtitle": "",
      "transition": ""
    }}
  ],
  "background_music": {{
    "required": false,
    "note": "Gunakan audio yang memiliki izin penggunaan."
  }},
  "closing_cta": ""
}}
"""

        system_instruction = """
Kamu adalah video producer profesional.

Buat storyboard yang realistis untuk diproduksi
dengan FFmpeg dan template lokal.

Jangan mengarang informasi produk.

Jumlah scene harus 5 sampai 6.
Total durasi seluruh scene harus tepat 30 detik.

Keluarkan JSON valid tanpa markdown.
"""

        video_data = generate_json(
            prompt=prompt,
            system_instruction=system_instruction,
            image_bytes=product_image_bytes,
        )

        video_data = _validate_storyboard(video_data)

        # --------------------------------------------------
        # 4. Render MP4
        # --------------------------------------------------

        with tempfile.TemporaryDirectory() as temp_dir:
            local_video_path = str(
                Path(temp_dir) / f"video_{run_id}.mp4"
            )

            _render_video(
                output_path=local_video_path,
                video_data=video_data,
                design_images=design_images,
            )

            # --------------------------------------------------
            # 5. Upload MP4 ke Supabase
            # --------------------------------------------------

            video_storage_path = _upload_video(
                client=client,
                run_id=run_id,
                local_path=local_video_path,
            )

            video_file_size = os.path.getsize(
                local_video_path
            )

        # --------------------------------------------------
        # 6. Simpan metadata hasil Video Agent
        # --------------------------------------------------

        video_data["reference_image_url"] = product_image_url

        video_data["reference_design_assets"] = [
            {
                "asset_id": asset.get("id"),
                "platform": asset.get("platform"),
                "image_path": asset.get("image_path"),
            }
            for asset in design_assets
        ]

        video_data["video_rendered"] = True
        video_data["video_storage_bucket"] = BUCKET_NAME
        video_data["video_path"] = video_storage_path
        video_data["video_mime_type"] = "video/mp4"
        video_data["video_file_size_bytes"] = video_file_size
        video_data["video_width"] = VIDEO_WIDTH
        video_data["video_height"] = VIDEO_HEIGHT
        video_data["video_fps"] = VIDEO_FPS

        mark_task_done(
            client,
            video_task_id,
            video_data,
        )

        return {
            "agent_name": "video",
            "status": "done",
            "output_data": video_data,
        }

    except Exception as exc:
        try:
            mark_task_failed(
                client,
                run_id,
                "video",
                str(exc),
                task_id=video_task_id,
            )
        except Exception as task_error:
            print(
                f"Gagal memperbarui status Video Agent: {task_error}"
            )

        raise RuntimeError(
            f"Video Agent gagal: {str(exc)}"
        ) from exc
