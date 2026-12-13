
import math
import os
import textwrap
from io import BytesIO
from uuid import UUID

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps


if os.getenv("VERCEL"):
    OUTPUT_DIR = os.path.join("/tmp", "generated_images")
else:
    OUTPUT_DIR = os.path.join("storage", "generated_images")


CANVAS_SIZES = {
    "1:1": (1080, 1080),
    "4:5": (1080, 1350),
    "9:16": (1080, 1920),
}


def load_font(size: int, bold: bool = False, serif: bool = False):
    base_dir = os.path.dirname(os.path.dirname(os.path.dirname(__file__)))
    bundled_dir = os.path.join(base_dir, "assets", "fonts")

    if serif:
        candidates = [
            "C:/Windows/Fonts/georgiab.ttf" if bold else "C:/Windows/Fonts/georgia.ttf",
            "C:/Windows/Fonts/timesbd.ttf" if bold else "C:/Windows/Fonts/times.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf" if bold else "/usr/share/fonts/truetype/dejavu/DejaVuSerif.ttf",
        ]
    else:
        candidates = []

    candidates.extend([
        os.path.join(
            bundled_dir,
            "DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf",
        ),
        "C:/Windows/Fonts/arialbd.ttf" if bold else "C:/Windows/Fonts/arial.ttf",
        "C:/Windows/Fonts/segoeuib.ttf" if bold else "C:/Windows/Fonts/segoeui.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf" if bold else "/System/Library/Fonts/Supplemental/Arial.ttf",
    ])

    for path in candidates:
        if os.path.exists(path):
            return ImageFont.truetype(path, size)

    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def _parse_hex_color(
    value: object,
    fallback: tuple[int, int, int],
) -> tuple[int, int, int]:
    if not isinstance(value, str):
        return fallback

    hex_str = value.strip().lstrip("#")

    if len(hex_str) == 3:
        hex_str = "".join(ch * 2 for ch in hex_str)

    if len(hex_str) != 6:
        return fallback

    try:
        return (
            int(hex_str[0:2], 16),
            int(hex_str[2:4], 16),
            int(hex_str[4:6], 16),
        )
    except ValueError:
        return fallback


def _luminance(rgb: tuple[int, int, int]) -> float:
    return (
        0.299 * rgb[0]
        + 0.587 * rgb[1]
        + 0.114 * rgb[2]
    ) / 255.0


def _contrast_text_color(
    bg_rgb: tuple[int, int, int],
) -> tuple[int, int, int]:
    return (
        (248, 250, 252)
        if _luminance(bg_rgb) < 0.52
        else (20, 22, 28)
    )


def _blend(
    c1: tuple[int, int, int],
    c2: tuple[int, int, int],
    t: float,
) -> tuple[int, int, int]:
    t = max(0.0, min(1.0, t))

    return (
        int(c1[0] + (c2[0] - c1[0]) * t),
        int(c1[1] + (c2[1] - c1[1]) * t),
        int(c1[2] + (c2[2] - c1[2]) * t),
    )


def _extract_theme(design_data: dict) -> dict:
    raw_palette = (
        design_data.get("dominant_colors")
        or design_data.get("color_palette")
        or []
    )

    bg_primary = _parse_hex_color(
        raw_palette[0] if len(raw_palette) > 0 else None,
        (245, 240, 235),
    )

    if len(raw_palette) >= 4:
        bg_secondary = _parse_hex_color(
            raw_palette[1],
            _blend(bg_primary, (255, 255, 255), 0.35),
        )

        accent = _parse_hex_color(
            raw_palette[2],
            (194, 92, 62),
        )

        raw_text = _parse_hex_color(
            raw_palette[3],
            _contrast_text_color(bg_primary),
        )

    elif len(raw_palette) == 3:
        # Kompatibilitas mundur format lama: [bg, accent, text]
        bg_secondary = _blend(
            bg_primary,
            (255, 255, 255),
            0.35,
        )

        accent = _parse_hex_color(
            raw_palette[1],
            (194, 92, 62),
        )

        raw_text = _parse_hex_color(
            raw_palette[2],
            _contrast_text_color(bg_primary),
        )

    else:
        bg_secondary = _blend(
            bg_primary,
            (255, 255, 255),
            0.35,
        )

        accent = _parse_hex_color(
            raw_palette[1] if len(raw_palette) > 1 else None,
            (194, 92, 62),
        )

        raw_text = _contrast_text_color(bg_primary)

    # Pastikan teks tetap terbaca di atas warna utama.
    if abs(
        _luminance(raw_text) - _luminance(bg_primary)
    ) < 0.28:
        text_primary = _contrast_text_color(bg_primary)
    else:
        text_primary = raw_text

    muted_text = _blend(
        text_primary,
        bg_primary,
        0.28,
    )

    typography_style = str(
        design_data.get("typography_style") or "clean_modern"
    ).lower()

    use_serif = typography_style in ("serif_luxury",)

    uppercase_headline = typography_style in (
        "editorial_bold",
        "tech_condensed",
    )

    return {
        "bg_primary": bg_primary,
        "bg_secondary": bg_secondary,
        "accent": accent,
        "text_primary": text_primary,
        "muted_text": muted_text,
        "on_accent": _contrast_text_color(accent),
        "on_secondary": _contrast_text_color(bg_secondary),
        "use_serif": use_serif,
        "uppercase_headline": uppercase_headline,
        "typography_style": typography_style,
        "lighting": str(
            design_data.get("lighting") or "soft_studio_rim"
        ).lower(),
        "camera_angle": str(
            design_data.get("camera_angle") or "eye_level_hero"
        ).lower(),
        "motifs": [
            str(m).lower()
            for m in (
                design_data.get("background_motifs")
                or ["radial_glow"]
            )
        ],
    }


def _create_backdrop(
    width: int,
    height: int,
    theme: dict,
) -> Image.Image:
    strip = Image.new("RGB", (1, 256))

    for i in range(256):
        color = _blend(
            theme["bg_primary"],
            theme["bg_secondary"],
            i / 255.0,
        )

        strip.putpixel((0, i), color)

    return strip.resize(
        (width, height),
        Image.Resampling.BICUBIC,
    )


def _apply_lighting_overlay(
    image: Image.Image,
    theme: dict,
) -> Image.Image:
    width, height = image.size

    overlay = Image.new(
        "RGBA",
        (width, height),
        (0, 0, 0, 0),
    )

    draw = ImageDraw.Draw(overlay)

    lighting = theme["lighting"]
    accent = theme["accent"]

    if "warm" in lighting or "sun" in lighting:
        draw.ellipse(
            (
                int(width * 0.38),
                int(-height * 0.12),
                int(width * 1.15),
                int(height * 0.55),
            ),
            fill=(255, 224, 168, 72),
        )

    elif "neon" in lighting or "cyber" in lighting:
        draw.ellipse(
            (
                int(-width * 0.15),
                int(height * 0.1),
                int(width * 0.65),
                int(height * 0.72),
            ),
            fill=(
                accent[0],
                accent[1],
                accent[2],
                70,
            ),
        )

        draw.ellipse(
            (
                int(width * 0.42),
                int(height * 0.35),
                int(width * 1.18),
                int(height * 0.95),
            ),
            fill=(139, 92, 246, 55),
        )

    elif "high_key" in lighting:
        draw.ellipse(
            (
                int(width * 0.12),
                int(height * 0.08),
                int(width * 0.88),
                int(height * 0.68),
            ),
            fill=(255, 255, 255, 65),
        )

    elif "diffused" in lighting or "editorial" in lighting:
        draw.rectangle(
            (0, 0, width, int(height * 0.28)),
            fill=(255, 255, 255, 28),
        )

    else:
        # soft_studio_rim
        draw.ellipse(
            (
                int(width * 0.16),
                int(height * 0.16),
                int(width * 0.84),
                int(height * 0.74),
            ),
            fill=(255, 255, 255, 58),
        )

    overlay = overlay.filter(
        ImageFilter.GaussianBlur(
            radius=max(24, int(width * 0.06))
        )
    )

    return Image.alpha_composite(
        image.convert("RGBA"),
        overlay,
    ).convert("RGB")


def _draw_motifs(
    image: Image.Image,
    theme: dict,
) -> Image.Image:
    width, height = image.size

    overlay = Image.new(
        "RGBA",
        (width, height),
        (0, 0, 0, 0),
    )

    draw = ImageDraw.Draw(overlay)

    accent = theme["accent"]
    sec = theme["bg_secondary"]

    for motif in theme["motifs"][:2]:

        if "grid" in motif:
            step = max(56, width // 14)

            line_col = (
                accent[0],
                accent[1],
                accent[2],
                32,
            )

            for x in range(0, width, step):
                draw.line(
                    [(x, 0), (x, height)],
                    fill=line_col,
                    width=1,
                )

            for y in range(0, height, step):
                draw.line(
                    [(0, y), (width, y)],
                    fill=line_col,
                    width=1,
                )

        elif "bokeh" in motif:
            spots = [
                (0.12, 0.18, 0.11, 38),
                (0.86, 0.24, 0.14, 30),
                (0.22, 0.78, 0.13, 28),
                (0.82, 0.72, 0.09, 42),
            ]

            for rx, ry, rr, alpha in spots:
                r = int(width * rr)

                cx = int(width * rx)
                cy = int(height * ry)

                draw.ellipse(
                    (
                        cx - r,
                        cy - r,
                        cx + r,
                        cy + r,
                    ),
                    fill=(255, 255, 255, alpha),
                )

        elif "diagonal" in motif:
            draw.polygon(
                [
                    (0, int(height * 0.18)),
                    (width, 0),
                    (width, int(height * 0.24)),
                    (0, int(height * 0.42)),
                ],
                fill=(
                    accent[0],
                    accent[1],
                    accent[2],
                    24,
                ),
            )

            draw.polygon(
                [
                    (0, int(height * 0.62)),
                    (width, int(height * 0.44)),
                    (width, int(height * 0.56)),
                    (0, int(height * 0.74)),
                ],
                fill=(
                    sec[0],
                    sec[1],
                    sec[2],
                    34,
                ),
            )

        elif "wave" in motif or "organic" in motif:
            draw.ellipse(
                (
                    int(-width * 0.2),
                    int(height * 0.64),
                    int(width * 1.15),
                    int(height * 1.22),
                ),
                fill=(
                    accent[0],
                    accent[1],
                    accent[2],
                    28,
                ),
            )

            draw.ellipse(
                (
                    int(width * 0.35),
                    int(-height * 0.22),
                    int(width * 1.28),
                    int(height * 0.32),
                ),
                fill=(
                    sec[0],
                    sec[1],
                    sec[2],
                    55,
                ),
            )

        elif "confetti" in motif:
            shapes = [
                (0.09, 0.12, 22, accent),
                (0.88, 0.15, 18, accent),
                (0.14, 0.58, 16, sec),
                (0.91, 0.62, 24, accent),
                (0.76, 0.09, 14, theme["text_primary"]),
            ]

            for rx, ry, s, col in shapes:
                cx = int(width * rx)
                cy = int(height * ry)

                draw.rounded_rectangle(
                    (
                        cx - s,
                        cy - s // 2,
                        cx + s,
                        cy + s // 2,
                    ),
                    radius=4,
                    fill=(
                        col[0],
                        col[1],
                        col[2],
                        70,
                    ),
                )

        elif "arch" in motif:
            m = int(width * 0.14)

            draw.rounded_rectangle(
                (
                    m,
                    int(height * 0.11),
                    width - m,
                    int(height * 0.66),
                ),
                radius=(width - 2 * m) // 2,
                outline=(
                    accent[0],
                    accent[1],
                    accent[2],
                    55,
                ),
                width=4,
            )

        elif "minimal" in motif:
            m = int(width * 0.05)

            draw.rectangle(
                (
                    m,
                    m,
                    width - m,
                    height - m,
                ),
                outline=(
                    accent[0],
                    accent[1],
                    accent[2],
                    45,
                ),
                width=2,
            )

        else:
            # radial_glow
            r = int(width * 0.42)

            cx = width // 2
            cy = int(height * 0.40)

            draw.ellipse(
                (
                    cx - r,
                    cy - r,
                    cx + r,
                    cy + r,
                ),
                fill=(
                    accent[0],
                    accent[1],
                    accent[2],
                    32,
                ),
            )

    return Image.alpha_composite(
        image.convert("RGBA"),
        overlay,
    ).convert("RGB")


def _place_product_photo(
    image: Image.Image,
    product_photo: Image.Image | None,
    box: tuple[int, int, int, int],
    radius: int = 28,
    shadow: bool = True,
    outline_color: tuple[int, int, int] | None = None,
    outline_width: int = 4,
    angle_tilt: float = 0.0,
    arch_top: bool = False,
    accent_color: tuple[int, int, int] = (120, 120, 120),
) -> None:
    left, top, right, bottom = box

    w = max(20, right - left)
    h = max(20, bottom - top)

    if product_photo is not None:
        content = ImageOps.fit(
            product_photo,
            (w, h),
            method=Image.Resampling.LANCZOS,
        ).convert("RGBA")

    else:
        content = Image.new(
            "RGBA",
            (w, h),
            (255, 255, 255, 245),
        )

        cd = ImageDraw.Draw(content)

        cd.rounded_rectangle(
            (
                12,
                12,
                w - 12,
                h - 12,
            ),
            radius=max(12, radius - 8),
            outline=(
                accent_color[0],
                accent_color[1],
                accent_color[2],
                90,
            ),
            width=3,
        )

        cd.text(
            (w // 2, h // 2),
            "FOTO PRODUK",
            fill=(107, 114, 128, 255),
            font=load_font(32, bold=True),
            anchor="mm",
        )

    mask = Image.new("L", (w, h), 0)
    md = ImageDraw.Draw(mask)

    if arch_top:
        arch_r = w // 2

        md.ellipse(
            (0, 0, w, min(h, w)),
            fill=255,
        )

        md.rectangle(
            (0, arch_r // 2, w, h),
            fill=255,
        )

    else:
        md.rounded_rectangle(
            (0, 0, w, h),
            radius=radius,
            fill=255,
        )

    framed = Image.new(
        "RGBA",
        (w, h),
        (0, 0, 0, 0),
    )

    framed.paste(
        content,
        (0, 0),
        mask,
    )

    if outline_color is not None and not arch_top:
        od = ImageDraw.Draw(framed)

        od.rounded_rectangle(
            (0, 0, w - 1, h - 1),
            radius=radius,
            outline=outline_color + (255,),
            width=outline_width,
        )

    if shadow:
        pad = 26

        sh_canvas = Image.new(
            "RGBA",
            (w + pad * 2, h + pad * 2),
            (0, 0, 0, 0),
        )

        sd = ImageDraw.Draw(sh_canvas)

        if arch_top:
            sd.ellipse(
                (
                    pad,
                    pad,
                    pad + w,
                    pad + min(h, w),
                ),
                fill=(15, 23, 42, 65),
            )

            sd.rectangle(
                (
                    pad,
                    pad + w // 4,
                    pad + w,
                    pad + h,
                ),
                fill=(15, 23, 42, 65),
            )

        else:
            sd.rounded_rectangle(
                (
                    pad,
                    pad,
                    pad + w,
                    pad + h,
                ),
                radius=radius,
                fill=(15, 23, 42, 65),
            )

        sh_canvas = sh_canvas.filter(
            ImageFilter.GaussianBlur(radius=18)
        )

        if abs(angle_tilt) > 0.1:
            sh_canvas = sh_canvas.rotate(
                angle_tilt,
                resample=Image.Resampling.BICUBIC,
                expand=True,
            )

            framed = framed.rotate(
                angle_tilt,
                resample=Image.Resampling.BICUBIC,
                expand=True,
            )

            cx = (left + right) // 2
            cy = (top + bottom) // 2

            image.paste(
                sh_canvas,
                (
                    cx - sh_canvas.width // 2 + 8,
                    cy - sh_canvas.height // 2 + 16,
                ),
                sh_canvas,
            )

            image.paste(
                framed,
                (
                    cx - framed.width // 2,
                    cy - framed.height // 2,
                ),
                framed,
            )

            return

        image.paste(
            sh_canvas,
            (
                left - pad + 6,
                top - pad + 14,
            ),
            sh_canvas,
        )

    if abs(angle_tilt) > 0.1:
        framed = framed.rotate(
            angle_tilt,
            resample=Image.Resampling.BICUBIC,
            expand=True,
        )

        cx = (left + right) // 2
        cy = (top + bottom) // 2

        image.paste(
            framed,
            (
                cx - framed.width // 2,
                cy - framed.height // 2,
            ),
            framed,
        )

    else:
        image.paste(
            framed,
            (left, top),
            framed,
        )


def _draw_badge(
    draw: ImageDraw.ImageDraw,
    center_or_left: tuple[int, int],
    text: str,
    bg_rgb: tuple[int, int, int],
    fg_rgb: tuple[int, int, int],
    font,
    centered: bool = False,
    radius: int = 20,
    outline: tuple[int, int, int] | None = None,
) -> int:
    clean = (text or "Pilihan Favorit").strip()[:34]

    bbox = draw.textbbox(
        (0, 0),
        clean,
        font=font,
    )

    tw = bbox[2] - bbox[0]
    th = bbox[3] - bbox[1]

    pad_x = 26
    pad_y = 12

    bw = tw + pad_x * 2
    bh = th + pad_y * 2

    x0 = (
        center_or_left[0] - bw // 2
        if centered
        else center_or_left[0]
    )

    y0 = center_or_left[1]

    draw.rounded_rectangle(
        (
            x0,
            y0,
            x0 + bw,
            y0 + bh,
        ),
        radius=radius,
        fill=bg_rgb,
        outline=outline,
        width=2 if outline else 0,
    )

    draw.text(
        (
            x0 + bw // 2,
            y0 + bh // 2,
        ),
        clean,
        fill=fg_rgb,
        font=font,
        anchor="mm",
    )

    return y0 + bh


def _draw_text_block(
    draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    max_chars: int,
    text: str,
    font,
    fill: tuple[int, int, int],
    line_height: int,
    max_lines: int = 3,
    align_center: bool = False,
    center_x: int = 540,
) -> int:
    lines = textwrap.wrap(
        text or "",
        width=max_chars,
    )[:max_lines]

    cur_y = y

    for line in lines:
        if align_center:
            draw.text(
                (center_x, cur_y),
                line,
                fill=fill,
                font=font,
                anchor="ma",
            )
        else:
            draw.text(
                (x, cur_y),
                line,
                fill=fill,
                font=font,
            )

        cur_y += line_height

    return cur_y


def _draw_cta(
    draw: ImageDraw.ImageDraw,
    box: tuple[int, int, int, int],
    cta_text: str,
    fill_rgb: tuple[int, int, int],
    fg_rgb: tuple[int, int, int],
    font,
    radius: int = 24,
    outline: tuple[int, int, int] | None = None,
) -> None:
    x0, y0, x1, y1 = box

    draw.rounded_rectangle(
        (x0, y0, x1, y1),
        radius=radius,
        fill=fill_rgb,
        outline=outline,
        width=3 if outline else 0,
    )

    draw.text(
        (
            (x0 + x1) // 2,
            (y0 + y1) // 2,
        ),
        (cta_text or "Lihat Detailnya")[:42],
        fill=fg_rgb,
        font=font,
        anchor="mm",
    )


def _format_headline(
    design_data: dict,
    theme: dict,
) -> str:
    text = str(
        design_data.get("headline") or "Pilihan Produk Menarik"
    ).strip()

    return (
        text.upper()
        if theme["uppercase_headline"]
        else text
    )


# ---------------------------------------------------------------------------
# 6 ARSITEKTUR LAYOUT KREATIF (Non-Repetitive Layouts)
# ---------------------------------------------------------------------------


def _render_premium_beauty_editorial(
    image: Image.Image,
    design_data: dict,
    theme: dict,
    product_photo: Image.Image | None,
) -> None:
    width, height = image.size

    draw = ImageDraw.Draw(image)

    is_tall = height > width * 1.3
    margin = int(width * 0.09)

    # Delicate centered badge at top.
    badge_font = load_font(24, bold=True)

    _draw_badge(
        draw,
        (
            width // 2,
            int(height * (0.06 if is_tall else 0.055)),
        ),
        str(
            design_data.get("badge_text")
            or design_data.get("creative_concept")
            or "Beauty Edit"
        ),
        bg_rgb=theme["bg_secondary"],
        fg_rgb=theme["on_secondary"],
        font=badge_font,
        centered=True,
        radius=24,
        outline=theme["accent"],
    )

    # Soft decorative arch backdrop & arched photo.
    arch_w = int(
        width * (0.64 if is_tall else 0.50)
    )

    arch_left = (width - arch_w) // 2

    arch_top = int(
        height * (0.14 if is_tall else 0.14)
    )

    arch_bottom = int(
        height * (0.56 if is_tall else 0.60)
    )

    draw.rounded_rectangle(
        (
            arch_left - 18,
            arch_top - 16,
            arch_left + arch_w + 18,
            arch_bottom + 14,
        ),
        radius=(arch_w + 36) // 2,
        outline=theme["accent"],
        width=3,
    )

    _place_product_photo(
        image,
        product_photo,
        (
            arch_left,
            arch_top,
            arch_left + arch_w,
            arch_bottom,
        ),
        arch_top=True,
        shadow=True,
        accent_color=theme["accent"],
    )

    headline_font = load_font(
        54 if is_tall else 48,
        bold=True,
        serif=True,
    )

    sub_font = load_font(
        30 if is_tall else 27,
        serif=theme["use_serif"],
    )

    cta_font = load_font(30, bold=True)

    y = int(
        height * (0.61 if is_tall else 0.64)
    )

    y = _draw_text_block(
        draw,
        margin,
        y,
        max_chars=24,
        text=_format_headline(design_data, theme),
        font=headline_font,
        fill=theme["text_primary"],
        line_height=66 if is_tall else 58,
        max_lines=2,
        align_center=True,
        center_x=width // 2,
    )

    y += 14

    _draw_text_block(
        draw,
        margin,
        y,
        max_chars=40,
        text=str(
            design_data.get("supporting_text") or ""
        ),
        font=sub_font,
        fill=theme["muted_text"],
        line_height=40,
        max_lines=3 if is_tall else 2,
        align_center=True,
        center_x=width // 2,
    )

    btn_w = int(width * 0.68)

    _draw_cta(
        draw,
        (
            (width - btn_w) // 2,
            int(height * 0.88),
            (width + btn_w) // 2,
            int(height * 0.945),
        ),
        str(
            design_data.get("cta") or "Cek Detailnya"
        ),
        fill_rgb=theme["accent"],
        fg_rgb=theme["on_accent"],
        font=cta_font,
        radius=36,
    )


def _render_lifestyle_split_warm(
    image: Image.Image,
    design_data: dict,
    theme: dict,
    product_photo: Image.Image | None,
) -> None:
    width, height = image.size

    draw = ImageDraw.Draw(image)

    is_tall = height > width * 1.3
    margin = int(width * 0.075)

    # Warm accent panel.
    if is_tall:
        draw.rounded_rectangle(
            (
                margin,
                int(height * 0.05),
                width - margin,
                int(height * 0.51),
            ),
            radius=38,
            fill=theme["bg_secondary"],
        )

        photo_box = (
            margin + 28,
            int(height * 0.075),
            width - margin - 28,
            int(height * 0.485),
        )

        copy_top = int(height * 0.56)

    else:
        draw.polygon(
            [
                (int(width * 0.45), 0),
                (width, 0),
                (width, height),
                (int(width * 0.34), height),
            ],
            fill=theme["bg_secondary"],
        )

        photo_box = (
            int(width * 0.46),
            int(height * 0.11),
            int(width * 0.94),
            int(height * 0.72),
        )

        copy_top = int(height * 0.14)

    tilt = (
        -2.5
        if (
            "45" in theme["camera_angle"]
            or "macro" in theme["camera_angle"]
        )
        else 0.0
    )

    _place_product_photo(
        image,
        product_photo,
        photo_box,
        radius=30,
        shadow=True,
        outline_color=(255, 255, 255),
        outline_width=5,
        angle_tilt=tilt,
        accent_color=theme["accent"],
    )

    badge_font = load_font(23, bold=True)

    text_width_chars = 34 if is_tall else 16
    sub_width_chars = 44 if is_tall else 22

    y_after_badge = _draw_badge(
        draw,
        (margin, copy_top),
        str(
            design_data.get("badge_text") or "Lifestyle Pick"
        ),
        bg_rgb=theme["accent"],
        fg_rgb=theme["on_accent"],
        font=badge_font,
        radius=16,
    )

    headline_font = load_font(
        54 if is_tall else 46,
        bold=True,
        serif=theme["use_serif"],
    )

    sub_font = load_font(
        31 if is_tall else 26
    )

    cta_font = load_font(30, bold=True)

    y = _draw_text_block(
        draw,
        margin,
        y_after_badge + 26,
        max_chars=text_width_chars,
        text=_format_headline(design_data, theme),
        font=headline_font,
        fill=theme["text_primary"],
        line_height=64 if is_tall else 54,
        max_lines=3,
    )

    _draw_text_block(
        draw,
        margin,
        y + 18,
        max_chars=sub_width_chars,
        text=str(
            design_data.get("supporting_text") or ""
        ),
        font=sub_font,
        fill=theme["muted_text"],
        line_height=40 if is_tall else 36,
        max_lines=4 if is_tall else 3,
    )

    cta_right = (
        width - margin
        if is_tall
        else int(width * 0.56)
    )

    _draw_cta(
        draw,
        (
            margin,
            int(height * 0.865),
            cta_right,
            int(height * 0.935),
        ),
        str(
            design_data.get("cta") or "Intip Produknya"
        ),
        fill_rgb=theme["accent"],
        fg_rgb=theme["on_accent"],
        font=cta_font,
        radius=20,
    )


def _render_editorial_fashion_magazine(
    image: Image.Image,
    design_data: dict,
    theme: dict,
    product_photo: Image.Image | None,
) -> None:
    width, height = image.size

    draw = ImageDraw.Draw(image)

    is_tall = height > width * 1.3
    margin = int(width * 0.075)

    # Editorial masthead rules at top.
    top_y = int(height * 0.045)

    meta_font = load_font(22, bold=True)

    badge = str(
        design_data.get("badge_text")
        or "EDITORIAL LOOKBOOK"
    ).upper()[:28]

    draw.text(
        (margin, top_y),
        badge,
        fill=theme["accent"],
        font=meta_font,
    )

    draw.text(
        (width - margin, top_y),
        str(
            design_data.get("camera_angle") or "STUDIO"
        ).replace("_", " ").upper()[:18],
        fill=theme["muted_text"],
        font=meta_font,
        anchor="ra",
    )

    rule_y = top_y + 34

    draw.line(
        [
            (margin, rule_y),
            (width - margin, rule_y),
        ],
        fill=theme["text_primary"],
        width=3,
    )

    # Oversized headline above photo.
    headline_font = load_font(
        56 if is_tall else 48,
        bold=True,
        serif=theme["use_serif"],
    )

    y = _draw_text_block(
        draw,
        margin,
        rule_y + 22,
        max_chars=24,
        text=_format_headline(design_data, theme),
        font=headline_font,
        fill=theme["text_primary"],
        line_height=64 if is_tall else 56,
        max_lines=2,
    )

    photo_top = y + 20

    photo_bottom = int(
        height * (0.72 if is_tall else 0.75)
    )

    # Asymmetric editorial accent block behind photo.
    draw.rectangle(
        (
            margin + 24,
            photo_top + 20,
            width - margin,
            photo_bottom + 14,
        ),
        fill=theme["accent"],
    )

    _place_product_photo(
        image,
        product_photo,
        (
            margin,
            photo_top,
            width - margin - 26,
            photo_bottom,
        ),
        radius=6,
        shadow=False,
        outline_color=theme["text_primary"],
        outline_width=3,
        accent_color=theme["accent"],
    )

    sub_font = load_font(
        28 if is_tall else 25
    )

    _draw_text_block(
        draw,
        margin,
        photo_bottom + 34,
        max_chars=44,
        text=str(
            design_data.get("supporting_text") or ""
        ),
        font=sub_font,
        fill=theme["muted_text"],
        line_height=38,
        max_lines=2,
    )

    cta_font = load_font(29, bold=True)

    _draw_cta(
        draw,
        (
            margin,
            int(height * 0.88),
            width - margin,
            int(height * 0.945),
        ),
        str(
            design_data.get("cta") or "Lihat Koleksi"
        ).upper(),
        fill_rgb=theme["text_primary"],
        fg_rgb=theme["bg_primary"],
        font=cta_font,
        radius=4,
    )


def _render_futuristic_tech_hud(
    image: Image.Image,
    design_data: dict,
    theme: dict,
    product_photo: Image.Image | None,
) -> None:
    width, height = image.size

    draw = ImageDraw.Draw(image)

    is_tall = height > width * 1.3
    margin = int(width * 0.08)

    # Top tech header bar.
    tech_font = load_font(22, bold=True)

    badge = str(
        design_data.get("badge_text") or "SMART GEAR"
    ).upper()[:26]

    draw.rectangle(
        (
            margin,
            int(height * 0.055),
            margin + 10,
            int(height * 0.085),
        ),
        fill=theme["accent"],
    )

    draw.text(
        (margin + 24, int(height * 0.056)),
        badge,
        fill=theme["accent"],
        font=tech_font,
    )

    # Hero photo with HUD corner brackets.
    p_left = int(width * 0.14)
    p_right = int(width * 0.86)

    p_top = int(
        height * (0.14 if is_tall else 0.14)
    )

    p_bottom = int(
        height * (0.56 if is_tall else 0.58)
    )

    _place_product_photo(
        image,
        product_photo,
        (
            p_left,
            p_top,
            p_right,
            p_bottom,
        ),
        radius=18,
        shadow=True,
        outline_color=theme["accent"],
        outline_width=2,
        accent_color=theme["accent"],
    )

    # HUD L-brackets around frame.
    bracket = 34
    pad = 14

    corners = [
        [
            (p_left - pad, p_top - pad + bracket),
            (p_left - pad, p_top - pad),
            (p_left - pad + bracket, p_top - pad),
        ],
        [
            (p_right + pad - bracket, p_top - pad),
            (p_right + pad, p_top - pad),
            (p_right + pad, p_top - pad + bracket),
        ],
        [
            (p_left - pad, p_bottom + pad - bracket),
            (p_left - pad, p_bottom + pad),
            (p_left - pad + bracket, p_bottom + pad),
        ],
        [
            (p_right + pad - bracket, p_bottom + pad),
            (p_right + pad, p_bottom + pad),
            (p_right + pad, p_bottom + pad - bracket),
        ],
    ]

    for pts in corners:
        draw.line(
            pts,
            fill=theme["accent"],
            width=5,
        )

    headline_font = load_font(
        54 if is_tall else 46,
        bold=True,
    )

    sub_font = load_font(
        30 if is_tall else 26
    )

    cta_font = load_font(29, bold=True)

    y = _draw_text_block(
        draw,
        margin,
        int(
            height * (0.61 if is_tall else 0.63)
        ),
        max_chars=26,
        text=_format_headline(design_data, theme),
        font=headline_font,
        fill=theme["text_primary"],
        line_height=62 if is_tall else 54,
        max_lines=2,
    )

    _draw_text_block(
        draw,
        margin,
        y + 14,
        max_chars=44,
        text=str(
            design_data.get("supporting_text") or ""
        ),
        font=sub_font,
        fill=theme["muted_text"],
        line_height=38,
        max_lines=3 if is_tall else 2,
    )

    _draw_cta(
        draw,
        (
            margin,
            int(height * 0.87),
            width - margin,
            int(height * 0.94),
        ),
        str(
            design_data.get("cta") or "Cek Spesifikasi"
        ),
        fill_rgb=theme["bg_secondary"],
        fg_rgb=theme["accent"],
        font=cta_font,
        radius=12,
        outline=theme["accent"],
    )


def _render_cozy_home_card(
    image: Image.Image,
    design_data: dict,
    theme: dict,
    product_photo: Image.Image | None,
) -> None:
    width, height = image.size

    draw = ImageDraw.Draw(image)

    is_tall = height > width * 1.3
    outer_m = int(width * 0.065)

    # Floating cozy inner card.
    card_top = int(height * 0.05)
    card_bottom = int(height * 0.95)

    draw.rounded_rectangle(
        (
            outer_m,
            card_top,
            width - outer_m,
            card_bottom,
        ),
        radius=44,
        fill=theme["bg_secondary"],
        outline=_blend(
            theme["accent"],
            theme["bg_secondary"],
            0.6,
        ),
        width=3,
    )

    inner_m = outer_m + int(width * 0.055)

    photo_top = card_top + int(height * 0.04)

    photo_bottom = int(
        height * (0.50 if is_tall else 0.54)
    )

    _place_product_photo(
        image,
        product_photo,
        (
            inner_m,
            photo_top,
            width - inner_m,
            photo_bottom,
        ),
        radius=34,
        shadow=True,
        accent_color=theme["accent"],
    )

    text_on_card = theme["on_secondary"]

    muted_on_card = _blend(
        text_on_card,
        theme["bg_secondary"],
        0.30,
    )

    cozy_badge_bg = _blend(
        theme["accent"],
        theme["bg_secondary"],
        0.78,
    )

    y_badge = _draw_badge(
        draw,
        (
            inner_m,
            photo_bottom + 26,
        ),
        str(
            design_data.get("badge_text")
            or "Bikin Rumah Nyaman"
        ),
        bg_rgb=cozy_badge_bg,
        fg_rgb=_contrast_text_color(cozy_badge_bg),
        font=load_font(23, bold=True),
        radius=20,
    )

    y = _draw_text_block(
        draw,
        inner_m,
        y_badge + 18,
        max_chars=26,
        text=_format_headline(design_data, theme),
        font=load_font(
            50 if is_tall else 44,
            bold=True,
            serif=theme["use_serif"],
        ),
        fill=text_on_card,
        line_height=58 if is_tall else 52,
        max_lines=2,
    )

    _draw_text_block(
        draw,
        inner_m,
        y + 12,
        max_chars=44,
        text=str(
            design_data.get("supporting_text") or ""
        ),
        font=load_font(
            29 if is_tall else 25
        ),
        fill=muted_on_card,
        line_height=38,
        max_lines=3 if is_tall else 2,
    )

    _draw_cta(
        draw,
        (
            inner_m,
            card_bottom - int(height * 0.105),
            width - inner_m,
            card_bottom - int(height * 0.035),
        ),
        str(
            design_data.get("cta") or "Lihat di Shopee"
        ),
        fill_rgb=theme["accent"],
        fg_rgb=theme["on_accent"],
        font=load_font(30, bold=True),
        radius=28,
    )


def _render_creative_promo_pop(
    image: Image.Image,
    design_data: dict,
    theme: dict,
    product_photo: Image.Image | None,
) -> None:
    width, height = image.size

    draw = ImageDraw.Draw(image)

    is_tall = height > width * 1.3
    margin = int(width * 0.075)

    # Bold graphic pop top band.
    draw.polygon(
        [
            (0, 0),
            (width, 0),
            (width, int(height * 0.25)),
            (0, int(height * 0.34)),
        ],
        fill=theme["accent"],
    )

    # Sticker pill at top-left.
    _draw_badge(
        draw,
        (
            margin,
            int(height * 0.05),
        ),
        str(
            design_data.get("badge_text")
            or "WORTH IT BANGET"
        ),
        bg_rgb=theme["text_primary"],
        fg_rgb=theme["bg_primary"],
        font=load_font(25, bold=True),
        radius=14,
    )

    # Offset pop shadow block + slightly rotated dynamic photo.
    p_left = int(width * 0.14)
    p_right = int(width * 0.86)

    p_top = int(
        height * (0.145 if is_tall else 0.14)
    )

    p_bottom = int(
        height * (0.55 if is_tall else 0.58)
    )

    draw.rounded_rectangle(
        (
            p_left + 16,
            p_top + 18,
            p_right + 16,
            p_bottom + 18,
        ),
        radius=26,
        fill=theme["text_primary"],
    )

    _place_product_photo(
        image,
        product_photo,
        (
            p_left,
            p_top,
            p_right,
            p_bottom,
        ),
        radius=26,
        shadow=False,
        outline_color=theme["text_primary"],
        outline_width=5,
        angle_tilt=-2.0,
        accent_color=theme["accent"],
    )

    headline_font = load_font(
        56 if is_tall else 48,
        bold=True,
    )

    sub_font = load_font(
        31 if is_tall else 27
    )

    cta_font = load_font(32, bold=True)

    y = _draw_text_block(
        draw,
        margin,
        int(
            height * (0.60 if is_tall else 0.625)
        ),
        max_chars=24,
        text=_format_headline(design_data, theme),
        font=headline_font,
        fill=theme["text_primary"],
        line_height=64 if is_tall else 56,
        max_lines=2,
    )

    _draw_text_block(
        draw,
        margin,
        y + 14,
        max_chars=42,
        text=str(
            design_data.get("supporting_text") or ""
        ),
        font=sub_font,
        fill=theme["muted_text"],
        line_height=40,
        max_lines=3 if is_tall else 2,
    )

    _draw_cta(
        draw,
        (
            margin,
            int(height * 0.865),
            width - margin,
            int(height * 0.945),
        ),
        str(
            design_data.get("cta") or "Cek Produknya Yuk!"
        ),
        fill_rgb=theme["accent"],
        fg_rgb=theme["on_accent"],
        font=cta_font,
        radius=40,
        outline=theme["text_primary"],
    )


LAYOUT_RENDERERS = {
    "premium_beauty_editorial": _render_premium_beauty_editorial,
    "lifestyle_split_warm": _render_lifestyle_split_warm,
    "editorial_fashion_magazine": _render_editorial_fashion_magazine,
    "futuristic_tech_hud": _render_futuristic_tech_hud,
    "cozy_home_card": _render_cozy_home_card,
    "creative_promo_pop": _render_creative_promo_pop,
}


def render_design(
    asset_id: UUID,
    design_data: dict,
    ai_product_visual_bytes: bytes | None = None,
) -> str:
    """
    Mengubah blueprint kreatif Design Agent menjadi gambar PNG.

    Foto asli dari Shopee tidak digunakan atau ditempel oleh renderer.

    Foto produk hanya digunakan sebagai referensi saat proses generasi
    gambar oleh Gemini. Renderer menerima hasil gambar baru dari Gemini
    melalui ai_product_visual_bytes.

    Jika generasi gambar AI gagal, renderer akan menampilkan placeholder
    dan tidak menggunakan kembali foto asli produk.
    """

    aspect_ratio = str(
        design_data.get("aspect_ratio") or "1:1"
    )

    width, height = CANVAS_SIZES.get(
        aspect_ratio,
        CANVAS_SIZES["1:1"],
    )

    os.makedirs(
        OUTPUT_DIR,
        exist_ok=True,
    )

    theme = _extract_theme(design_data)

    # Buat background baru berdasarkan palet warna konsep desain.
    image = _create_backdrop(
        width,
        height,
        theme,
    )

    image = _apply_lighting_overlay(
        image,
        theme,
    )

    image = _draw_motifs(
        image,
        theme,
    )

    # Hanya gunakan visual produk hasil generasi Gemini.
    product_photo = None

    if ai_product_visual_bytes:
        try:
            product_photo = Image.open(
                BytesIO(ai_product_visual_bytes)
            ).convert("RGB")

            print(
                "AI product visual loaded:",
                product_photo.size,
            )

        except Exception as exc:
            print(
                "Failed to load AI product visual:",
                str(exc),
            )

    if product_photo is None:
        print(
            "WARNING: AI product visual unavailable. "
            "Placeholder will be rendered."
        )

    # Pilih layout berdasarkan blueprint Gemini.
    layout_key = str(
        design_data.get("layout_architecture")
        or design_data.get("layout")
        or ""
    ).strip().lower()

    renderer = LAYOUT_RENDERERS.get(
        layout_key,
        _render_lifestyle_split_warm,
    )

    # Render layout dengan visual produk hasil AI.
    renderer(
        image,
        design_data,
        theme,
        product_photo,
    )

    output_path = os.path.join(
        OUTPUT_DIR,
        f"{asset_id}.png",
    )

    image.save(
        output_path,
        format="PNG",
    )

    return output_path
