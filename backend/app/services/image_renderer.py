
import os
import math
from io import BytesIO
from pathlib import Path
from uuid import UUID

from PIL import (
    Image,
    ImageDraw,
    ImageFont,
    ImageFilter,
    ImageOps,
    UnidentifiedImageError,
)


# ============================================================
# CONFIGURATION
# ============================================================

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

# Font bawaan Pillow atau font sistem yang umum tersedia.
FONT_CANDIDATES = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf",
]

FONT_BOLD_CANDIDATES = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation2/LiberationSans-Bold.ttf",
]


# ============================================================
# IMAGE HELPERS
# ============================================================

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
        raise ValueError(
            f"Gagal membaca gambar: {exc}"
        ) from exc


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


def _load_font(size: int, bold: bool = False):
    candidates = (
        FONT_BOLD_CANDIDATES
        if bold
        else FONT_CANDIDATES
    )

    for font_path in candidates:
        if os.path.exists(font_path):
            try:
                return ImageFont.truetype(
                    font_path,
                    size=size,
                )
            except Exception:
                pass

    return ImageFont.load_default()


def _hex_color(value, default):
    if not isinstance(value, str):
        return default

    value = value.strip().lstrip("#")

    if len(value) == 3:
        value = "".join(ch * 2 for ch in value)

    if len(value) != 6:
        return default

    try:
        return tuple(
            int(value[i:i + 2], 16)
            for i in (0, 2, 4)
        )
    except ValueError:
        return default


def _palette(design_data: dict):
    colors = design_data.get("dominant_colors") or []

    if not isinstance(colors, list):
        colors = []

    valid = [
        _hex_color(color, None)
        for color in colors
    ]

    valid = [color for color in valid if color]

    if len(valid) >= 2:
        return valid[:4]

    return [
        (27, 39, 51),
        (56, 75, 88),
        (218, 207, 187),
        (245, 241, 233),
    ]


# ============================================================
# BACKGROUND
# ============================================================

def _gradient_background(
    size: tuple[int, int],
    colors: list[tuple[int, int, int]],
) -> Image.Image:
    width, height = size

    top = colors[0]
    bottom = colors[-1]

    image = Image.new("RGB", size)
    draw = ImageDraw.Draw(image)

    for y in range(height):
        ratio = y / max(height - 1, 1)

        color = tuple(
            int(
                top[channel] * (1 - ratio)
                + bottom[channel] * ratio
            )
            for channel in range(3)
        )

        draw.line(
            (0, y, width, y),
            fill=color,
        )

    return image.convert("RGBA")


def _add_soft_shapes(
    canvas: Image.Image,
    colors: list[tuple[int, int, int]],
):
    width, height = canvas.size

    overlay = Image.new(
        "RGBA",
        canvas.size,
        (0, 0, 0, 0),
    )

    draw = ImageDraw.Draw(overlay)

    accent = colors[1]

    draw.ellipse(
        (
            int(width * 0.55),
            int(height * 0.04),
            int(width * 1.12),
            int(height * 0.48),
        ),
        fill=(*accent, 42),
    )

    draw.ellipse(
        (
            -int(width * 0.25),
            int(height * 0.60),
            int(width * 0.45),
            int(height * 1.15),
        ),
        fill=(*colors[-1], 35),
    )

    overlay = overlay.filter(
        ImageFilter.GaussianBlur(
            max(20, width // 35)
        )
    )

    canvas.alpha_composite(overlay)


# ============================================================
# PRODUCT COMPOSITION
# ============================================================

def _fit_product_without_crop(
    product: Image.Image,
    max_size: tuple[int, int],
) -> Image.Image:
    """
    Menjaga seluruh bagian produk tetap terlihat.
    Tidak melakukan crop dan tidak mengubah rasio produk.
    """

    contained = ImageOps.contain(
        product,
        max_size,
        method=Image.Resampling.LANCZOS,
    )

    return contained


def _add_product_shadow(
    canvas: Image.Image,
    product: Image.Image,
    position: tuple[int, int],
):
    shadow = Image.new(
        "RGBA",
        product.size,
        (0, 0, 0, 0),
    )

    alpha = product.getchannel("A")

    shadow_color = Image.new(
        "RGBA",
        product.size,
        (0, 0, 0, 105),
    )

    shadow.putalpha(
        alpha.point(
            lambda value: int(value * 0.24)
        )
    )

    shadow = shadow.filter(
        ImageFilter.GaussianBlur(22)
    )

    canvas.alpha_composite(
        shadow,
        (
            position[0] + 8,
            position[1] + 20,
        ),
    )


def _product_position(
    canvas_size: tuple[int, int],
    product_size: tuple[int, int],
    vertical: bool,
):
    width, height = canvas_size
    product_width, product_height = product_size

    x = (width - product_width) // 2

    if vertical:
        y = int(height * 0.34)
    else:
        y = int(height * 0.28)

    y = min(
        max(35, y),
        height - product_height - 35,
    )

    return x, y


# ============================================================
# COPYWRITING
# ============================================================

def _clean_copywriting(value, max_length=90):
    if not isinstance(value, str):
        return ""

    value = " ".join(value.split())
    value = value.strip()

    # Hindari kalimat CTA dan ajakan membeli.
    forbidden = (
        "klik link",
        "beli sekarang",
        "cek keranjang",
        "checkout",
        "pesan sekarang",
        "dapatkan sekarang",
        "link di bio",
        "gunakan link",
    )

    lowered = value.lower()

    if any(word in lowered for word in forbidden):
        return ""

    return value[:max_length]


def _get_copywriting(design_data: dict):
    headline = _clean_copywriting(
        design_data.get("headline")
        or design_data.get("copywriting_headline"),
        65,
    )

    supporting = _clean_copywriting(
        design_data.get("supporting_text")
        or design_data.get("copywriting_support"),
        100,
    )

    return headline, supporting


def _draw_copywriting(
    canvas: Image.Image,
    design_data: dict,
    colors,
    vertical: bool,
):
    headline, supporting = _get_copywriting(
        design_data
    )

    if not headline and not supporting:
        return

    width, height = canvas.size

    text_color = _hex_color(
        design_data.get("text_color"),
        (255, 255, 255),
    )

    headline_size = 62 if vertical else 58
    support_size = 30

    margin = int(width * 0.075)
    y = int(height * 0.075)

    draw = ImageDraw.Draw(canvas)

    if headline:
        font = _load_font(
            headline_size,
            bold=True,
        )

        # Batasi lebar teks agar tetap rapi.
        max_width = width - margin * 2
        words = headline.split()
        lines = []
        current = ""

        for word in words:
            candidate = (
                f"{current} {word}".strip()
            )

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

        for line in lines[:3]:
            draw.text(
                (margin, y),
                line,
                font=font,
                fill=(*text_color, 255),
                stroke_width=1,
                stroke_fill=(0, 0, 0, 35),
            )

            y += headline_size + 12

    if supporting:
        font = _load_font(
            support_size,
            bold=False,
        )

        y += 12

        draw.text(
            (margin, y),
            supporting,
            font=font,
            fill=(*text_color, 235),
        )


# ============================================================
# PILLOW CREATIVE FALLBACK
# ============================================================

def render_pillow_fallback(
    product_reference_bytes: bytes,
    design_data: dict,
) -> Image.Image:
    """
    Membuat visual produk mandiri menggunakan Pillow.

    Foto produk:
    - Tetap mempertahankan rasio asli.
    - Tidak dipotong.
    - Tidak diperbesar melebihi batas kanvas.
    - Seluruh produk dipertahankan di dalam kanvas.

    Desain:
    - Background gradient.
    - Soft decorative shapes.
    - Product shadow.
    - Copywriting opsional.
    - Tanpa CTA.
    """

    if not product_reference_bytes:
        raise ValueError(
            "Foto referensi produk dibutuhkan untuk Pillow fallback."
        )

    product = _open_image(
        product_reference_bytes
    )

    target_size = get_canvas_size(
        design_data
    )

    width, height = target_size

    colors = _palette(
        design_data
    )

    canvas = _gradient_background(
        target_size,
        colors,
    )

    _add_soft_shapes(
        canvas,
        colors,
    )

    vertical = height > width

    # Sisakan ruang agar produk dan copywriting
    # tidak saling bertabrakan.
    if vertical:
        max_product_size = (
            int(width * 0.80),
            int(height * 0.48),
        )
    else:
        max_product_size = (
            int(width * 0.76),
            int(height * 0.58),
        )

    fitted_product = _fit_product_without_crop(
        product,
        max_product_size,
    )

    position = _product_position(
        target_size,
        fitted_product.size,
        vertical,
    )

    _add_product_shadow(
        canvas,
        fitted_product,
        position,
    )

    canvas.alpha_composite(
        fitted_product,
        position,
    )

    _draw_copywriting(
        canvas,
        design_data,
        colors,
        vertical,
    )

    # Aksen garis dekoratif minimal.
    draw = ImageDraw.Draw(canvas)

    accent = colors[2]

    margin = int(width * 0.075)

    draw.rounded_rectangle(
        (
            margin,
            int(height * 0.92),
            margin + int(width * 0.18),
            int(height * 0.925),
        ),
        radius=4,
        fill=(*accent, 230),
    )

    return canvas.convert("RGB")


# ============================================================
# MAIN RENDERER
# ============================================================

def render_design(
    asset_id: UUID,
    design_data: dict,
    ai_product_visual_bytes: bytes | None = None,
    product_reference_bytes: bytes | None = None,
) -> str:
    """
    Renderer utama:

    1. Jika gambar AI tersedia, gunakan gambar AI.
    2. Jika gambar AI tidak tersedia, gunakan Pillow.
    3. Simpan hasil akhir sebagai PNG.
    """

    if not isinstance(design_data, dict):
        raise ValueError(
            "design_data harus berupa dictionary."
        )

    visual_source = str(
        design_data.get("visual_source") or ""
    ).strip().lower()

    target_size = get_canvas_size(
        design_data
    )

    if visual_source in AI_VISUAL_SOURCES:
        if not ai_product_visual_bytes:
            raise ValueError(
                "Gambar final AI tidak tersedia."
            )

        generated_image = load_generated_visual(
            ai_product_visual_bytes
        )

        # AI image boleh dipenuhi ke canvas.
        final_image = ImageOps.fit(
            generated_image,
            target_size,
            method=Image.Resampling.LANCZOS,
            centering=(0.5, 0.5),
        )

    elif visual_source == PILLOW_VISUAL_SOURCE:
        final_image = render_pillow_fallback(
            product_reference_bytes=product_reference_bytes,
            design_data=design_data,
        )

    else:
        raise ValueError(
            f"Visual source tidak dikenal: {visual_source}"
        )

    output_directory = Path(
        OUTPUT_DIR
    )

    output_directory.mkdir(
        parents=True,
        exist_ok=True,
    )

    output_path = (
        output_directory / f"{asset_id}.png"
    )

    final_image.save(
        output_path,
        format="PNG",
        optimize=True,
    )

    if not output_path.exists():
        raise RuntimeError(
            "File gambar gagal dibuat."
        )

    file_size = output_path.stat().st_size

    if file_size < 5_000:
        raise RuntimeError(
            "File hasil gambar terlalu kecil."
        )

    with Image.open(output_path) as check:
        check.verify()

    print(
        "Design image saved | "
        f"asset_id={asset_id} | "
        f"source={visual_source} | "
        f"dimensions={target_size} | "
        f"file_size={file_size}"
    )

    return str(output_path)
