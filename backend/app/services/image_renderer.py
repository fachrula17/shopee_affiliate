
import os
from io import BytesIO
from pathlib import Path
from uuid import UUID

from PIL import (
    Image,
    ImageDraw,
    ImageEnhance,
    ImageFilter,
    ImageFont,
    ImageOps,
    UnidentifiedImageError,
)

OUTPUT_DIR = (
    "/tmp/generated_images"
    if os.getenv("VERCEL")
    else os.path.join("storage", "generated_images")
)

CANVAS_SIZES = {
    "1:1": (1080, 1080),
    "4:5": (1080, 1350),
    "9:16": (1080, 1920),
}

AI_VISUAL_SOURCES = {
    "ai_generated",
    "gemini_generated",
    "cloudflare_generated",
}

PILLOW_VISUAL_SOURCE = "pillow_generated"

FONT_CANDIDATES = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf",
]

FONT_BOLD_CANDIDATES = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation2/LiberationSans-Bold.ttf",
]

FONT_SERIF_CANDIDATES = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSerif.ttf",
    "/usr/share/fonts/truetype/liberation2/LiberationSerif-Regular.ttf",
]


def _open_image(image_bytes: bytes) -> Image.Image:
    if not image_bytes:
        raise ValueError("Data gambar kosong.")

    if not isinstance(image_bytes, bytes):
        image_bytes = bytes(image_bytes)

    try:
        image = Image.open(BytesIO(image_bytes))
        image.seek(0)
        image = ImageOps.exif_transpose(image)
        image.load()

        if image.width < 100 or image.height < 100:
            raise ValueError("Resolusi gambar terlalu kecil.")

        return image.convert("RGBA")

    except UnidentifiedImageError as exc:
        raise ValueError("File gambar tidak valid.") from exc

    except OSError as exc:
        raise ValueError(f"Gagal membaca gambar: {exc}") from exc


def load_generated_visual(image_bytes: bytes) -> Image.Image:
    return _open_image(image_bytes)


def get_canvas_size(design_data: dict) -> tuple[int, int]:
    ratio = str(
        design_data.get("aspect_ratio") or "1:1"
    ).strip()

    if ratio not in CANVAS_SIZES:
        raise ValueError(
            f"Aspect ratio tidak didukung: {ratio}"
        )

    return CANVAS_SIZES[ratio]


def _font(size: int, style: str = "bold"):
    if style == "serif":
        candidates = FONT_SERIF_CANDIDATES
    elif style == "bold":
        candidates = FONT_BOLD_CANDIDATES
    else:
        candidates = FONT_CANDIDATES

    for path in candidates:
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size=size)
            except Exception:
                pass

    return ImageFont.load_default()


def _color(value, fallback=(255, 255, 255)):
    if not isinstance(value, str):
        return fallback

    value = value.strip().lstrip("#")

    if len(value) == 3:
        value = "".join(c * 2 for c in value)

    if len(value) != 6:
        return fallback

    try:
        return tuple(
            int(value[i:i + 2], 16)
            for i in (0, 2, 4)
        )
    except ValueError:
        return fallback


def _wrap(draw, text, font, max_width):
    words = str(text or "").split()
    lines = []
    current = ""

    for word in words:
        candidate = f"{current} {word}".strip()

        if draw.textbbox(
            (0, 0),
            candidate,
            font=font,
        )[2] <= max_width:
            current = candidate
        else:
            if current:
                lines.append(current)
            current = word

    if current:
        lines.append(current)

    return lines


def _text_contrast_overlay(
    canvas: Image.Image,
    top_fraction=0.43,
    bottom_fraction=0.24,
):
    width, height = canvas.size

    overlay = Image.new(
        "RGBA",
        canvas.size,
        (0, 0, 0, 0),
    )

    draw = ImageDraw.Draw(overlay)

    bottom_start = int(
        height * (1 - bottom_fraction)
    )

    top_end = max(
        1,
        int(height * top_fraction),
    )

    for y in range(height):
        top_alpha = int(
            142 * max(
                0.0,
                1 - y / top_end,
            )
        )

        bottom_alpha = int(
            118 * max(
                0.0,
                (y - bottom_start)
                / max(1, height - bottom_start),
            )
        )

        alpha = max(top_alpha, bottom_alpha)

        if alpha:
            draw.line(
                (0, y, width, y),
                fill=(0, 0, 0, alpha),
            )

    canvas.alpha_composite(overlay)


def _draw_editorial_copy(
    canvas: Image.Image,
    design_data: dict,
):
    headline = " ".join(
        str(design_data.get("headline") or "").split()
    ).strip()

    supporting = " ".join(
        str(
            design_data.get("supporting_text") or ""
        ).split()
    ).strip()

    if not headline and not supporting:
        return

    width, height = canvas.size
    draw = ImageDraw.Draw(canvas)

    style_name = str(
        design_data.get("typography_style") or ""
    ).lower()

    style = (
        "serif"
        if "serif" in style_name or "luxury" in style_name
        else "bold"
    )

    text_color = _color(
        design_data.get("text_color"),
        (255, 255, 255),
    )

    margin = int(width * 0.075)

    top = int(
        height * (
            0.075
            if height <= width * 1.25
            else 0.085
        )
    )

    max_width = int(width * 0.82)

    headline_size = int(
        width * (
            0.060
            if height <= width * 1.25
            else 0.067
        )
    )

    support_size = int(width * 0.027)

    if headline:
        font = _font(headline_size, style)

        lines = _wrap(
            draw,
            headline,
            font,
            max_width,
        )

        for line in lines[:3]:
            draw.text(
                (margin, top),
                line,
                font=font,
                fill=(*text_color, 255),
                stroke_width=1,
                stroke_fill=(0, 0, 0, 45),
            )

            top += int(headline_size * 1.17)

    if supporting:
        top += int(height * 0.012)

        font = _font(
            support_size,
            "regular",
        )

        for line in _wrap(
            draw,
            supporting,
            font,
            max_width,
        )[:3]:
            draw.text(
                (margin, top),
                line,
                font=font,
                fill=(*text_color, 238),
                stroke_width=1,
                stroke_fill=(0, 0, 0, 55),
            )

            top += int(support_size * 1.45)


def _render_ai_visual(
    image_bytes: bytes,
    target_size: tuple[int, int],
    design_data: dict,
) -> Image.Image:
    image = _open_image(image_bytes)

    canvas = ImageOps.fit(
        image,
        target_size,
        method=Image.Resampling.LANCZOS,
        centering=(0.5, 0.5),
    ).convert("RGBA")

    _text_contrast_overlay(canvas)
    _draw_editorial_copy(canvas, design_data)

    return canvas.convert("RGB")


def render_pillow_fallback(
    product_reference_bytes: bytes,
    design_data: dict,
) -> Image.Image:
    if not product_reference_bytes:
        raise ValueError(
            "Foto referensi produk dibutuhkan untuk Pillow fallback."
        )

    product = _open_image(product_reference_bytes)

    target_size = get_canvas_size(design_data)
    width, height = target_size

    backdrop = ImageOps.fit(
        product,
        target_size,
        method=Image.Resampling.LANCZOS,
    ).filter(
        ImageFilter.GaussianBlur(
            max(24, width // 24)
        )
    )

    backdrop = ImageEnhance.Brightness(
        backdrop
    ).enhance(0.58).convert("RGBA")

    tint = Image.new(
        "RGBA",
        target_size,
        (15, 18, 22, 62),
    )

    backdrop.alpha_composite(tint)

    max_product = (
        int(width * 0.88),
        int(
            height * (
                0.66 if height > width else 0.70
            )
        ),
    )

    hero = ImageOps.contain(
        product,
        max_product,
        method=Image.Resampling.LANCZOS,
    )

    x = (width - hero.width) // 2

    y = int(
        height * (
            0.29 if height > width else 0.24
        )
    )

    y = max(
        20,
        min(
            y,
            height - hero.height - 25,
        ),
    )

    shadow = Image.new(
        "RGBA",
        hero.size,
        (0, 0, 0, 0),
    )

    shadow.putalpha(
        hero.getchannel("A").point(
            lambda value: int(value * 0.38)
        )
    )

    shadow = shadow.filter(
        ImageFilter.GaussianBlur(24)
    )

    backdrop.alpha_composite(
        shadow,
        (x + 5, y + 18),
    )

    backdrop.alpha_composite(
        hero,
        (x, y),
    )

    _text_contrast_overlay(backdrop)
    _draw_editorial_copy(backdrop, design_data)

    return backdrop.convert("RGB")


def render_design(
    asset_id: UUID,
    design_data: dict,
    ai_product_visual_bytes: bytes | None = None,
    product_reference_bytes: bytes | None = None,
) -> str:

    if not isinstance(design_data, dict):
        raise ValueError(
            "design_data harus berupa dictionary."
        )

    target_size = get_canvas_size(design_data)

    visual_source = str(
        design_data.get("visual_source")
        or (
            "ai_generated"
            if ai_product_visual_bytes
            else PILLOW_VISUAL_SOURCE
        )
    ).strip().lower()

    # PRIORITAS 1:
    # Gunakan gambar hasil Gemini atau Cloudflare jika tersedia.
    if ai_product_visual_bytes:
        try:
            final_image = _render_ai_visual(
                ai_product_visual_bytes,
                target_size,
                design_data,
            )

            visual_source = (
                visual_source
                if visual_source in AI_VISUAL_SOURCES
                else "ai_generated"
            )

        except Exception as exc:
            print(
                "[renderer] Gambar AI tidak dapat digunakan: "
                f"{exc}"
            )

            ai_product_visual_bytes = None

    # PRIORITAS 2:
    # Jika AI gagal, gunakan foto referensi produk.
    if not ai_product_visual_bytes:
        if not product_reference_bytes:
            raise RuntimeError(
                "Gambar AI tidak tersedia dan foto referensi "
                "produk juga tidak tersedia. "
                "Periksa Gemini Image, Cloudflare, dan sumber "
                "foto produk."
            )

        print(
            "[renderer] Menggunakan Pillow fallback "
            "karena gambar AI tidak tersedia."
        )

        final_image = render_pillow_fallback(
            product_reference_bytes,
            design_data,
        )

        visual_source = PILLOW_VISUAL_SOURCE

    output_dir = Path(OUTPUT_DIR)
    output_dir.mkdir(
        parents=True,
        exist_ok=True,
    )

    output_path = (
        output_dir / f"{asset_id}.png"
    )

    final_image.save(
        output_path,
        format="PNG",
        optimize=True,
    )

    if (
        not output_path.exists()
        or output_path.stat().st_size < 5000
    ):
        raise RuntimeError(
            "File hasil gambar gagal dibuat atau terlalu kecil."
        )

    with Image.open(output_path) as check:
        check.verify()

    print(
        "Design image saved | "
        f"asset_id={asset_id} | "
        f"source={visual_source} | "
        f"dimensions={target_size} | "
        f"file_size={output_path.stat().st_size}"
    )

    return str(output_path)
