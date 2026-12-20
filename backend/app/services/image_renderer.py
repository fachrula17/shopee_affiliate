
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
    "C:/Windows/Fonts/segoeui.ttf",
    "C:/Windows/Fonts/arial.ttf",
]

FONT_BOLD_CANDIDATES = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation2/LiberationSans-Bold.ttf",
    "C:/Windows/Fonts/segoeuib.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
]

FONT_SERIF_CANDIDATES = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSerif.ttf",
    "/usr/share/fonts/truetype/liberation2/LiberationSerif-Regular.ttf",
    "C:/Windows/Fonts/georgia.ttf",
    "C:/Windows/Fonts/times.ttf",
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


def _draw_pill_label(
    canvas: Image.Image,
    center_x: int | None,
    left_x: int,
    y: int,
    text: str,
    font,
    fill_rgba=(255, 255, 255, 215),
    text_rgb=(28, 28, 32),
    outline_rgba=(255, 255, 255, 240),
) -> int:
    clean = " ".join(str(text or "").split()).strip()[:32]
    if not clean:
        return y
    draw = ImageDraw.Draw(canvas)
    bbox = draw.textbbox((0, 0), clean, font=font)
    tw = bbox[2] - bbox[0]
    th = bbox[3] - bbox[1]
    pad_x = max(24, int(canvas.width * 0.028))
    pad_y = max(12, int(canvas.width * 0.014))
    bw = tw + pad_x * 2
    bh = th + pad_y * 2
    x0 = (center_x - bw // 2) if center_x is not None else left_x
    overlay = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay)
    od.rounded_rectangle(
        (x0, y, x0 + bw, y + bh),
        radius=bh // 2,
        fill=fill_rgba,
        outline=outline_rgba,
        width=2,
    )
    canvas.alpha_composite(overlay)
    draw = ImageDraw.Draw(canvas)
    draw.text(
        (x0 + bw // 2, y + bh // 2),
        clean,
        font=font,
        fill=(*text_rgb, 255),
        anchor="mm",
    )
    return y + bh


def _draw_editorial_copy(
    canvas: Image.Image,
    design_data: dict,
):
    if design_data.get("suppress_text_overlay"):
        return

    badge_text = " ".join(
        str(design_data.get("badge_text") or "").split()
    ).strip()

    headline = " ".join(
        str(design_data.get("headline") or "").split()
    ).strip()

    supporting = " ".join(
        str(
            design_data.get("supporting_text") or ""
        ).split()
    ).strip()

    cta_text = " ".join(
        str(design_data.get("cta") or "").split()
    ).strip()

    if not headline and not supporting and not badge_text and not cta_text:
        return

    width, height = canvas.size
    is_story = height > width * 1.25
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
            if not is_story
            else 0.085
        )
    )

    if badge_text and not is_story:
        badge_font = _font(max(18, int(width * 0.024)), "regular")
        top = _draw_pill_label(
            canvas,
            center_x=None,
            left_x=margin,
            y=top,
            text=badge_text,
            font=badge_font,
        ) + int(height * 0.022)
        draw = ImageDraw.Draw(canvas)

    max_width = int(width * (0.84 if is_story else 0.78))

    headline_size = int(
        width * (
            0.056
            if not is_story
            else 0.065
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
            if is_story:
                draw.text(
                    (width // 2, top),
                    line,
                    font=font,
                    fill=(*text_color, 255),
                    stroke_width=1,
                    stroke_fill=(0, 0, 0, 45),
                    anchor="ma",
                )
            else:
                draw.text(
                    (margin, top),
                    line,
                    font=font,
                    fill=(*text_color, 255),
                    stroke_width=1,
                    stroke_fill=(0, 0, 0, 45),
                )

            top += int(headline_size * 1.17)

    if supporting and not is_story:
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
        )[:2]:
            draw.text(
                (margin, top),
                line,
                font=font,
                fill=(*text_color, 238),
                stroke_width=1,
                stroke_fill=(0, 0, 0, 55),
            )

            top += int(support_size * 1.45)

    if cta_text and is_story:
        cta_font = _font(max(20, int(width * 0.027)), "bold")
        _draw_pill_label(
            canvas,
            center_x=width // 2,
            left_x=margin,
            y=int(height * 0.855),
            text=cta_text,
            font=cta_font,
            fill_rgba=(250, 246, 240, 220),
            text_rgb=(32, 30, 28),
        )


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

    if not design_data.get("suppress_text_overlay"):
        _text_contrast_overlay(canvas)
        _draw_editorial_copy(canvas, design_data)

    return canvas.convert("RGB")


def render_pillow_fallback(
    product_reference_bytes: bytes,
    design_data: dict,
    model_reference_bytes: bytes | None = None,
) -> Image.Image:
    if not product_reference_bytes:
        raise ValueError(
            "Foto referensi produk dibutuhkan untuk Pillow fallback."
        )

    product = _open_image(product_reference_bytes)

    target_size = get_canvas_size(design_data)
    width, height = target_size

    if model_reference_bytes:
        try:
            model_img = _open_image(model_reference_bytes)
            backdrop = ImageOps.fit(
                model_img,
                target_size,
                method=Image.Resampling.LANCZOS,
                centering=(0.5, 0.25),
            ).convert("RGBA")
            tint = Image.new("RGBA", target_size, (15, 18, 22, 42))
            backdrop.alpha_composite(tint)

            max_product = (
                int(width * 0.48),
                int(height * (0.40 if height > width else 0.48)),
            )
            hero = ImageOps.contain(
                product,
                max_product,
                method=Image.Resampling.LANCZOS,
            )
            px = width - hero.width - int(width * 0.065)
            py = height - hero.height - int(height * (0.15 if height > width else 0.08))

            shadow = Image.new("RGBA", hero.size, (0, 0, 0, 0))
            shadow.putalpha(
                hero.getchannel("A").point(lambda value: int(value * 0.42))
            )
            shadow = shadow.filter(ImageFilter.GaussianBlur(18))
            backdrop.alpha_composite(shadow, (px + 4, py + 12))
            backdrop.alpha_composite(hero, (px, py))

            if not design_data.get("suppress_text_overlay"):
                _text_contrast_overlay(backdrop)
                _draw_editorial_copy(backdrop, design_data)
            return backdrop.convert("RGB")
        except Exception as exc:
            print(f"[renderer] Model fallback gagal dimuat, lanjut produk saja: {exc}")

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

    if not design_data.get("suppress_text_overlay"):
        _text_contrast_overlay(backdrop)
        _draw_editorial_copy(backdrop, design_data)

    return backdrop.convert("RGB")


def render_design(
    asset_id: UUID,
    design_data: dict,
    ai_product_visual_bytes: bytes | None = None,
    product_reference_bytes: bytes | None = None,
    model_reference_bytes: bytes | None = None,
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
            model_reference_bytes=model_reference_bytes,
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
