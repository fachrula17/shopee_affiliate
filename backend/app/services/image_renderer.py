
import os
import textwrap
from io import BytesIO
from uuid import UUID

import httpx
from PIL import Image, ImageDraw, ImageFont, ImageOps


if os.getenv("VERCEL"):
    OUTPUT_DIR = os.path.join("/tmp", "generated_images")
else:
    OUTPUT_DIR = os.path.join("storage", "generated_images")

CANVAS_SIZES = {
    "1:1": (1080, 1080),
    "4:5": (1080, 1350),
    "9:16": (1080, 1920),
}


def load_font(size: int, bold: bool = False):
    base_dir = os.path.dirname(os.path.dirname(os.path.dirname(__file__)))
    bundled_dir = os.path.join(base_dir, "assets", "fonts")

    candidates = [
        os.path.join(bundled_dir, "DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"),
        "C:/Windows/Fonts/arialbd.ttf" if bold else "C:/Windows/Fonts/arial.ttf",
        "C:/Windows/Fonts/segoeuib.ttf" if bold else "C:/Windows/Fonts/segoeui.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf" if bold else "/System/Library/Fonts/Supplemental/Arial.ttf",
    ]

    for path in candidates:
        if os.path.exists(path):
            return ImageFont.truetype(path, size)

    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def _download_product_photo(image_url: str | None) -> Image.Image | None:
    if not image_url or not str(image_url).startswith(("http://", "https://")):
        return None
    try:
        with httpx.Client(timeout=15.0, follow_redirects=True) as client:
            resp = client.get(str(image_url))
            resp.raise_for_status()
            if len(resp.content) > 10 * 1024 * 1024:
                return None
            return Image.open(BytesIO(resp.content)).convert("RGB")
    except Exception:
        return None


def render_design(
    asset_id: UUID,
    design_data: dict,
    product_image_url: str | None = None,
) -> str:
    """
    Mengubah blueprint Design Agent menjadi gambar PNG.
    Mengembalikan path file hasil render.
    """

    aspect_ratio = design_data.get("aspect_ratio", "1:1")
    width, height = CANVAS_SIZES.get(
        aspect_ratio,
        CANVAS_SIZES["1:1"]
    )

    os.makedirs(OUTPUT_DIR, exist_ok=True)

    palette = design_data.get("color_palette") or []

    background_color = "#F3F4F6"
    accent_color = "#2563EB"
    text_color = "#111827"

    if len(palette) > 0 and isinstance(palette[0], str):
        background_color = palette[0]

    if len(palette) > 1 and isinstance(palette[1], str):
        accent_color = palette[1]

    if len(palette) > 2 and isinstance(palette[2], str):
        text_color = palette[2]

    image = Image.new(
        "RGB",
        (width, height),
        background_color
    )

    draw = ImageDraw.Draw(image)

    margin = int(width * 0.09)

    # Area dekorasi atas
    draw.rounded_rectangle(
        (
            margin,
            margin,
            width - margin,
            int(height * 0.35)
        ),
        radius=40,
        fill=accent_color
    )

    # Area foto produk (placeholder)
    photo_top = int(height * 0.17)
    photo_bottom = int(height * 0.62)

    photo_left = margin + 60
    photo_right = width - margin - 60
    photo_w = photo_right - photo_left
    photo_h = photo_bottom - photo_top

    product_photo = _download_product_photo(product_image_url)

    if product_photo is not None:
        fitted = ImageOps.fit(
            product_photo,
            (photo_w, photo_h),
            method=Image.Resampling.LANCZOS,
        )
        mask = Image.new("L", (photo_w, photo_h), 0)
        mask_draw = ImageDraw.Draw(mask)
        mask_draw.rounded_rectangle(
            (0, 0, photo_w, photo_h),
            radius=30,
            fill=255,
        )
        image.paste(fitted, (photo_left, photo_top), mask)
        draw.rounded_rectangle(
            (photo_left, photo_top, photo_right, photo_bottom),
            radius=30,
            outline="#D1D5DB",
            width=4,
        )
    else:
        draw.rounded_rectangle(
            (
                photo_left,
                photo_top,
                photo_right,
                photo_bottom
            ),
            radius=30,
            fill="#FFFFFF",
            outline="#D1D5DB",
            width=4
        )

        placeholder_font = load_font(34)

        draw.text(
            (width // 2, (photo_top + photo_bottom) // 2),
            "AREA FOTO PRODUK",
            fill="#6B7280",
            font=placeholder_font,
            anchor="mm"
        )

    # Headline
    headline = str(
        design_data.get("headline") or "Pilihan Produk"
    )

    headline_font = load_font(58, bold=True)

    headline_lines = textwrap.wrap(
        headline,
        width=25
    )[:3]

    y = int(height * 0.67)

    for line in headline_lines:
        draw.text(
            (margin, y),
            line,
            fill=text_color,
            font=headline_font
        )
        y += 72

    # Supporting text
    supporting_text = str(
        design_data.get("supporting_text") or ""
    )

    supporting_font = load_font(32)

    supporting_lines = textwrap.wrap(
        supporting_text,
        width=48
    )[:3]

    y += 20

    for line in supporting_lines:
        draw.text(
            (margin, y),
            line,
            fill=text_color,
            font=supporting_font
        )
        y += 44

    # CTA
    cta = str(
        design_data.get("cta") or "Lihat Selengkapnya"
    )

    button_top = int(height * 0.88)
    button_bottom = int(height * 0.95)

    draw.rounded_rectangle(
        (
            margin,
            button_top,
            width - margin,
            button_bottom
        ),
        radius=24,
        fill=accent_color
    )

    cta_font = load_font(34, bold=True)

    draw.text(
        (
            width // 2,
            (button_top + button_bottom) // 2
        ),
        cta,
        fill="#FFFFFF",
        font=cta_font,
        anchor="mm"
    )

    output_path = os.path.join(
        OUTPUT_DIR,
        f"{asset_id}.png"
    )

    image.save(output_path, format="PNG")

    return output_path
