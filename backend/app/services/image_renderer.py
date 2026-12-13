
import os
import textwrap
from io import BytesIO
from uuid import UUID

from PIL import (
    Image,
    ImageDraw,
    ImageFilter,
    ImageFont,
    ImageOps,
)


# ============================================================
# CONFIGURATION
# ============================================================

if os.getenv("VERCEL"):
    OUTPUT_DIR = "/tmp/generated_images"
else:
    OUTPUT_DIR = os.path.join("storage", "generated_images")


CANVAS_SIZES = {
    "1:1": (1080, 1080),
    "4:5": (1080, 1350),
    "9:16": (1080, 1920),
}


DEFAULT_PALETTE = {
    "background": (245, 241, 235),
    "secondary": (255, 255, 255),
    "accent": (185, 103, 75),
    "text": (35, 35, 35),
}


# ============================================================
# FONT
# ============================================================

def load_font(size: int, bold: bool = False, serif: bool = False):
    base_dir = os.path.dirname(
        os.path.dirname(os.path.dirname(__file__))
    )

    bundled_dir = os.path.join(base_dir, "assets", "fonts")

    candidates = []

    if serif:
        candidates.extend([
            "C:/Windows/Fonts/georgiab.ttf"
            if bold else "C:/Windows/Fonts/georgia.ttf",

            "/usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf"
            if bold else "/usr/share/fonts/truetype/dejavu/DejaVuSerif.ttf",
        ])

    candidates.extend([
        os.path.join(
            bundled_dir,
            "DejaVuSans-Bold.ttf"
            if bold else "DejaVuSans.ttf",
        ),

        "C:/Windows/Fonts/arialbd.ttf"
        if bold else "C:/Windows/Fonts/arial.ttf",

        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
        if bold else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",

        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"
        if bold else "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    ])

    for path in candidates:
        if path and os.path.exists(path):
            try:
                return ImageFont.truetype(path, size)
            except OSError:
                continue

    return ImageFont.load_default()


# ============================================================
# COLOR UTILITIES
# ============================================================

def parse_color(value, fallback):
    if not isinstance(value, str):
        return fallback

    value = value.strip().lstrip("#")

    if len(value) == 3:
        value = "".join(ch * 2 for ch in value)

    if len(value) != 6:
        return fallback

    try:
        return tuple(
            int(value[i:i + 2], 16)
            for i in (0, 2, 4)
        )
    except ValueError:
        return fallback


def blend(c1, c2, amount):
    amount = max(0.0, min(1.0, amount))

    return tuple(
        int(a + (b - a) * amount)
        for a, b in zip(c1, c2)
    )


def luminance(color):
    return (
        0.299 * color[0]
        + 0.587 * color[1]
        + 0.114 * color[2]
    ) / 255


def contrast_color(color):
    return (
        (255, 255, 255)
        if luminance(color) < 0.52
        else (25, 25, 25)
    )


def extract_theme(data):
    palette = (
        data.get("dominant_colors")
        or data.get("color_palette")
        or []
    )

    bg = parse_color(
        palette[0] if len(palette) > 0 else None,
        DEFAULT_PALETTE["background"],
    )

    secondary = parse_color(
        palette[1] if len(palette) > 1 else None,
        blend(bg, (255, 255, 255), 0.4),
    )

    accent = parse_color(
        palette[2] if len(palette) > 2 else None,
        DEFAULT_PALETTE["accent"],
    )

    text = parse_color(
        palette[3] if len(palette) > 3 else None,
        contrast_color(bg),
    )

    if abs(luminance(text) - luminance(bg)) < 0.28:
        text = contrast_color(bg)

    return {
        "background": bg,
        "secondary": secondary,
        "accent": accent,
        "text": text,
        "muted": blend(text, bg, 0.35),
        "on_accent": contrast_color(accent),
        "on_secondary": contrast_color(secondary),
    }


# ============================================================
# BACKGROUND
# ============================================================

def create_background(width, height, theme):
    strip = Image.new("RGB", (1, 256))

    for y in range(256):
        strip.putpixel(
            (0, y),
            blend(
                theme["background"],
                theme["secondary"],
                y / 255,
            ),
        )

    image = strip.resize(
        (width, height),
        Image.Resampling.BICUBIC,
    )

    overlay = Image.new(
        "RGBA",
        (width, height),
        (0, 0, 0, 0),
    )

    draw = ImageDraw.Draw(overlay)

    accent = theme["accent"]

    draw.ellipse(
        (
            int(width * 0.45),
            int(height * 0.05),
            int(width * 1.15),
            int(height * 0.65),
        ),
        fill=(*accent, 28),
    )

    draw.ellipse(
        (
            int(-width * 0.2),
            int(height * 0.55),
            int(width * 0.55),
            int(height * 1.15),
        ),
        fill=(*theme["secondary"], 65),
    )

    overlay = overlay.filter(
        ImageFilter.GaussianBlur(
            max(25, int(width * 0.055))
        )
    )

    image = Image.alpha_composite(
        image.convert("RGBA"),
        overlay,
    ).convert("RGB")

    return image


def draw_decoration(image, theme, style):
    width, height = image.size

    overlay = Image.new(
        "RGBA",
        (width, height),
        (0, 0, 0, 0),
    )

    draw = ImageDraw.Draw(overlay)

    accent = theme["accent"]

    if style == "geometric":
        draw.polygon(
            [
                (0, 0),
                (width * 0.4, 0),
                (0, height * 0.35),
            ],
            fill=(*accent, 35),
        )

        draw.polygon(
            [
                (width, height * 0.65),
                (width, height),
                (width * 0.65, height),
            ],
            fill=(*accent, 28),
        )

    elif style == "editorial":
        margin = int(width * 0.07)

        draw.rectangle(
            (
                margin,
                margin,
                width - margin,
                height - margin,
            ),
            outline=(*accent, 55),
            width=3,
        )

    elif style == "organic":
        draw.ellipse(
            (
                -width * 0.2,
                height * 0.68,
                width * 0.7,
                height * 1.2,
            ),
            fill=(*accent, 35),
        )

        draw.ellipse(
            (
                width * 0.68,
                -height * 0.1,
                width * 1.2,
                height * 0.35,
            ),
            fill=(*theme["secondary"], 60),
        )

    elif style == "minimal":
        margin = int(width * 0.06)

        draw.line(
            (
                margin,
                int(height * 0.12),
                width - margin,
                int(height * 0.12),
            ),
            fill=(*accent, 90),
            width=3,
        )

    image = Image.alpha_composite(
        image.convert("RGBA"),
        overlay,
    ).convert("RGB")

    return image


# ============================================================
# PRODUCT IMAGE
# ============================================================

def load_product_visual(image_bytes):
    if not image_bytes:
        raise ValueError(
            "Gambar produk hasil Gemini kosong. "
            "Renderer tidak akan membuat placeholder."
        )

    try:
        source = Image.open(
            BytesIO(image_bytes)
        )

        source = ImageOps.exif_transpose(source)
        source.load()

        if source.width < 100 or source.height < 100:
            raise ValueError(
                "Resolusi gambar produk terlalu kecil."
            )

        return source.convert("RGB")

    except Exception as exc:
        raise ValueError(
            f"Gambar produk dari Gemini tidak valid: {exc}"
        ) from exc


def rounded_product_photo(
    photo,
    size,
    radius=30,
    fit_mode="contain",
):
    width, height = size

    if fit_mode == "cover":
        content = ImageOps.fit(
            photo,
            (width, height),
            method=Image.Resampling.LANCZOS,
        )

    else:
        content = Image.new(
            "RGB",
            (width, height),
            (255, 255, 255),
        )

        fitted = ImageOps.contain(
            photo,
            (width, height),
            method=Image.Resampling.LANCZOS,
        )

        x = (width - fitted.width) // 2
        y = (height - fitted.height) // 2

        content.paste(fitted, (x, y))

    mask = Image.new(
        "L",
        (width, height),
        0,
    )

    ImageDraw.Draw(mask).rounded_rectangle(
        (0, 0, width - 1, height - 1),
        radius=radius,
        fill=255,
    )

    return content.convert("RGBA"), mask


def place_product(
    canvas,
    photo,
    box,
    theme,
    radius=30,
    fit_mode="contain",
    shadow=True,
    border=True,
):
    x1, y1, x2, y2 = map(int, box)

    width = max(20, x2 - x1)
    height = max(20, y2 - y1)

    content, mask = rounded_product_photo(
        photo,
        (width, height),
        radius=radius,
        fit_mode=fit_mode,
    )

    if shadow:
        shadow_layer = Image.new(
            "RGBA",
            canvas.size,
            (0, 0, 0, 0),
        )

        shadow_draw = ImageDraw.Draw(shadow_layer)

        shadow_draw.rounded_rectangle(
            (
                x1 + 8,
                y1 + 14,
                x2 + 8,
                y2 + 14,
            ),
            radius=radius,
            fill=(0, 0, 0, 65),
        )

        shadow_layer = shadow_layer.filter(
            ImageFilter.GaussianBlur(22)
        )

        canvas.paste(
            shadow_layer,
            (0, 0),
            shadow_layer,
        )

    canvas.paste(
        content,
        (x1, y1),
        mask,
    )

    if border:
        ImageDraw.Draw(canvas).rounded_rectangle(
            (x1, y1, x2 - 1, y2 - 1),
            radius=radius,
            outline=theme["secondary"],
            width=5,
        )


# ============================================================
# TEXT UTILITIES
# ============================================================

def wrap_by_width(draw, text, font, max_width):
    words = str(text or "").split()

    if not words:
        return []

    lines = []
    current = ""

    for word in words:
        candidate = (
            f"{current} {word}".strip()
        )

        bbox = draw.textbbox(
            (0, 0),
            candidate,
            font=font,
        )

        if bbox[2] - bbox[0] <= max_width:
            current = candidate
        else:
            if current:
                lines.append(current)

            current = word

    if current:
        lines.append(current)

    return lines


def draw_text(
    draw,
    text,
    position,
    font,
    fill,
    max_width,
    max_lines=3,
    line_spacing=1.25,
    align="left",
):
    x, y = position

    lines = wrap_by_width(
        draw,
        text,
        font,
        max_width,
    )[:max_lines]

    line_height = int(
        font.size * line_spacing
    )

    for line in lines:
        if align == "center":
            draw.text(
                (x, y),
                line,
                font=font,
                fill=fill,
                anchor="mt",
            )
        elif align == "right":
            draw.text(
                (x, y),
                line,
                font=font,
                fill=fill,
                anchor="rt",
            )
        else:
            draw.text(
                (x, y),
                line,
                font=font,
                fill=fill,
            )

        y += line_height

    return y


def draw_badge(
    draw,
    text,
    box,
    theme,
    font_size=24,
):
    x, y = box

    font = load_font(
        font_size,
        bold=True,
    )

    label = str(
        text or "Pilihan Produk"
    ).strip()[:40]

    bbox = draw.textbbox(
        (0, 0),
        label,
        font=font,
    )

    width = bbox[2] - bbox[0] + 42
    height = bbox[3] - bbox[1] + 24

    draw.rounded_rectangle(
        (
            x,
            y,
            x + width,
            y + height,
        ),
        radius=18,
        fill=theme["accent"],
    )

    draw.text(
        (
            x + width // 2,
            y + height // 2,
        ),
        label,
        font=font,
        fill=theme["on_accent"],
        anchor="mm",
    )

    return y + height


def draw_cta(
    draw,
    text,
    box,
    theme,
    font_size=29,
):
    x1, y1, x2, y2 = map(int, box)

    draw.rounded_rectangle(
        (x1, y1, x2, y2),
        radius=24,
        fill=theme["accent"],
    )

    font = load_font(
        font_size,
        bold=True,
    )

    label = str(
        text or "Lihat Detail Produk"
    )[:42]

    draw.text(
        (
            (x1 + x2) // 2,
            (y1 + y2) // 2,
        ),
        label,
        font=font,
        fill=theme["on_accent"],
        anchor="mm",
    )


# ============================================================
# LAYOUT COMPOSITIONS
# ============================================================

def render_layout(
    canvas,
    data,
    photo,
    theme,
    layout,
):
    width, height = canvas.size

    draw = ImageDraw.Draw(canvas)

    is_tall = height > width * 1.3

    margin = int(width * 0.075)

    headline = str(
        data.get("headline")
        or "Pilihan Produk Menarik"
    )

    supporting = str(
        data.get("supporting_text")
        or ""
    )

    badge = str(
        data.get("badge_text")
        or data.get("creative_concept")
        or "Pilihan Favorit"
    )

    cta = str(
        data.get("cta")
        or "Lihat Detail Produk"
    )

    typography = str(
        data.get("typography_style")
        or "clean_modern"
    ).lower()

    serif = typography == "serif_luxury"

    uppercase = typography in (
        "editorial_bold",
        "tech_condensed",
    )

    if uppercase:
        headline = headline.upper()

    # --------------------------------------------------------
    # 1. PREMIUM / CENTERED EDITORIAL
    # --------------------------------------------------------

    if layout == "premium_beauty_editorial":
        draw_badge(
            draw,
            badge,
            (width // 2 - 130, int(height * 0.055)),
            theme,
        )

        photo_width = int(width * 0.56)
        photo_height = int(height * 0.40)

        px = (width - photo_width) // 2
        py = int(height * 0.16)

        place_product(
            canvas,
            photo,
            (
                px,
                py,
                px + photo_width,
                py + photo_height,
            ),
            theme,
            radius=photo_width // 2 if False else 32,
            fit_mode="contain",
        )

        draw = ImageDraw.Draw(canvas)

        draw_text(
            draw,
            headline,
            (width // 2, int(height * 0.62)),
            load_font(52, bold=True, serif=True),
            theme["text"],
            int(width * 0.82),
            max_lines=2,
            align="center",
        )

        draw_text(
            draw,
            supporting,
            (width // 2, int(height * 0.75)),
            load_font(27, serif=serif),
            theme["muted"],
            int(width * 0.78),
            max_lines=3,
            align="center",
        )

        draw_cta(
            draw,
            cta,
            (
                int(width * 0.17),
                int(height * 0.88),
                int(width * 0.83),
                int(height * 0.95),
            ),
            theme,
        )

    # --------------------------------------------------------
    # 2. LIFESTYLE / SPLIT COMPOSITION
    # --------------------------------------------------------

    elif layout == "lifestyle_split_warm":
        if is_tall:
            photo_box = (
                margin,
                int(height * 0.06),
                width - margin,
                int(height * 0.51),
            )

            text_y = int(height * 0.57)

        else:
            photo_box = (
                int(width * 0.43),
                int(height * 0.12),
                int(width * 0.94),
                int(height * 0.78),
            )

            text_y = int(height * 0.14)

        place_product(
            canvas,
            photo,
            photo_box,
            theme,
            radius=32,
            fit_mode="contain",
        )

        draw = ImageDraw.Draw(canvas)

        draw_badge(
            draw,
            badge,
            (margin, text_y),
            theme,
        )

        text_width = (
            int(width * 0.84)
            if is_tall
            else int(width * 0.39)
        )

        text_x = margin

        y = draw_text(
            draw,
            headline,
            (text_x, text_y + 75),
            load_font(48, bold=True, serif=serif),
            theme["text"],
            text_width,
            max_lines=3,
        )

        draw_text(
            draw,
            supporting,
            (text_x, y + 18),
            load_font(27),
            theme["muted"],
            text_width,
            max_lines=4 if is_tall else 3,
        )

        draw_cta(
            draw,
            cta,
            (
                margin,
                int(height * 0.87),
                int(width * 0.55) if not is_tall else width - margin,
                int(height * 0.94),
            ),
            theme,
        )

    # --------------------------------------------------------
    # 3. EDITORIAL / MAGAZINE
    # --------------------------------------------------------

    elif layout == "editorial_fashion_magazine":
        top = int(height * 0.05)

        draw.text(
            (margin, top),
            badge.upper()[:28],
            font=load_font(23, bold=True),
            fill=theme["accent"],
        )

        draw.line(
            (
                margin,
                top + 42,
                width - margin,
                top + 42,
            ),
            fill=theme["text"],
            width=3,
        )

        y = draw_text(
            draw,
            headline,
            (margin, top + 65),
            load_font(52, bold=True, serif=True),
            theme["text"],
            width - margin * 2,
            max_lines=2,
        )

        photo_top = y + 20
        photo_bottom = int(height * 0.73)

        draw.rectangle(
            (
                margin + 20,
                photo_top + 20,
                width - margin,
                photo_bottom + 15,
            ),
            fill=theme["accent"],
        )

        place_product(
            canvas,
            photo,
            (
                margin,
                photo_top,
                width - margin - 22,
                photo_bottom,
            ),
            theme,
            radius=8,
            fit_mode="contain",
            shadow=False,
        )

        draw = ImageDraw.Draw(canvas)

        draw_text(
            draw,
            supporting,
            (margin, photo_bottom + 35),
            load_font(26),
            theme["muted"],
            width - margin * 2,
            max_lines=2,
        )

        draw_cta(
            draw,
            cta.upper(),
            (
                margin,
                int(height * 0.88),
                width - margin,
                int(height * 0.95),
            ),
            theme,
        )

    # --------------------------------------------------------
    # 4. FUTURISTIC / TECH
    # --------------------------------------------------------

    elif layout == "futuristic_tech_hud":
        draw.text(
            (margin, int(height * 0.055)),
            badge.upper()[:30],
            font=load_font(23, bold=True),
            fill=theme["accent"],
        )

        photo_box = (
            int(width * 0.13),
            int(height * 0.15),
            int(width * 0.87),
            int(height * 0.57),
        )

        place_product(
            canvas,
            photo,
            photo_box,
            theme,
            radius=18,
            fit_mode="contain",
        )

        draw = ImageDraw.Draw(canvas)

        left, top, right, bottom = photo_box

        length = 38

        for x, y, dx, dy in [
            (left, top, 1, 1),
            (right, top, -1, 1),
            (left, bottom, 1, -1),
            (right, bottom, -1, -1),
        ]:
            draw.line(
                (
                    x,
                    y,
                    x + dx * length,
                    y,
                ),
                fill=theme["accent"],
                width=5,
            )

            draw.line(
                (
                    x,
                    y,
                    x,
                    y + dy * length,
                ),
                fill=theme["accent"],
                width=5,
            )

        draw_text(
            draw,
            headline,
            (margin, int(height * 0.63)),
            load_font(48, bold=True),
            theme["text"],
            width - margin * 2,
            max_lines=2,
        )

        draw_text(
            draw,
            supporting,
            (margin, int(height * 0.76)),
            load_font(27),
            theme["muted"],
            width - margin * 2,
            max_lines=2,
        )

        draw_cta(
            draw,
            cta,
            (
                margin,
                int(height * 0.88),
                width - margin,
                int(height * 0.95),
            ),
            theme,
        )

    # --------------------------------------------------------
    # 5. COZY / PRODUCT CARD
    # --------------------------------------------------------

    elif layout == "cozy_home_card":
        outer = int(width * 0.055)

        draw.rounded_rectangle(
            (
                outer,
                int(height * 0.045),
                width - outer,
                int(height * 0.955),
            ),
            radius=45,
            fill=theme["secondary"],
            outline=theme["accent"],
            width=3,
        )

        inner = int(width * 0.105)

        photo_top = int(height * 0.09)
        photo_bottom = int(height * 0.54)

        place_product(
            canvas,
            photo,
            (
                inner,
                photo_top,
                width - inner,
                photo_bottom,
            ),
            theme,
            radius=30,
            fit_mode="contain",
        )

        draw = ImageDraw.Draw(canvas)

        draw_badge(
            draw,
            badge,
            (inner, int(height * 0.59)),
            theme,
        )

        y = draw_text(
            draw,
            headline,
            (inner, int(height * 0.66)),
            load_font(47, bold=True, serif=serif),
            theme["on_secondary"],
            width - inner * 2,
            max_lines=2,
        )

        draw_text(
            draw,
            supporting,
            (inner, y + 10),
            load_font(26),
            theme["muted"],
            width - inner * 2,
            max_lines=2,
        )

        draw_cta(
            draw,
            cta,
            (
                inner,
                int(height * 0.865),
                width - inner,
                int(height * 0.93),
            ),
            theme,
        )

    # --------------------------------------------------------
    # 6. CREATIVE PROMO
    # --------------------------------------------------------

    elif layout == "creative_promo_pop":
        draw.polygon(
            [
                (0, 0),
                (width, 0),
                (width, int(height * 0.24)),
                (0, int(height * 0.32)),
            ],
            fill=theme["accent"],
        )

        draw_badge(
            draw,
            badge,
            (margin, int(height * 0.055)),
            {
                **theme,
                "accent": theme["text"],
                "on_accent": contrast_color(theme["text"]),
            },
        )

        photo_box = (
            int(width * 0.14),
            int(height * 0.15),
            int(width * 0.86),
            int(height * 0.57),
        )

        draw.rounded_rectangle(
            (
                photo_box[0] + 18,
                photo_box[1] + 18,
                photo_box[2] + 18,
                photo_box[3] + 18,
            ),
            radius=28,
            fill=theme["text"],
        )

        place_product(
            canvas,
            photo,
            photo_box,
            theme,
            radius=28,
            fit_mode="contain",
            shadow=False,
        )

        draw = ImageDraw.Draw(canvas)

        draw_text(
            draw,
            headline,
            (margin, int(height * 0.62)),
            load_font(50, bold=True),
            theme["text"],
            width - margin * 2,
            max_lines=2,
        )

        draw_text(
            draw,
            supporting,
            (margin, int(height * 0.75)),
            load_font(27),
            theme["muted"],
            width - margin * 2,
            max_lines=2,
        )

        draw_cta(
            draw,
            cta,
            (
                margin,
                int(height * 0.87),
                width - margin,
                int(height * 0.95),
            ),
            theme,
        )

    else:
        raise ValueError(
            f"Layout tidak dikenal: {layout}"
        )


# ============================================================
# MAIN RENDERER
# ============================================================

LAYOUT_RENDERERS = {
    "premium_beauty_editorial",
    "lifestyle_split_warm",
    "editorial_fashion_magazine",
    "futuristic_tech_hud",
    "cozy_home_card",
    "creative_promo_pop",
}


def render_design(
    asset_id: UUID,
    design_data: dict,
    ai_product_visual_bytes: bytes | None = None,
) -> str:
    """
    Render desain promosi berdasarkan blueprint Design Agent.

    Catatan:
    - Foto produk harus berasal dari hasil generasi Gemini.
    - Foto asli Shopee tidak ditempel langsung.
    - Jika visual Gemini gagal, proses dihentikan.
    - Tidak ada placeholder FOTO PRODUK.
    """

    if not isinstance(design_data, dict):
        raise ValueError(
            "design_data harus berupa dictionary."
        )

    aspect_ratio = str(
        design_data.get("aspect_ratio") or "1:1"
    )

    if aspect_ratio not in CANVAS_SIZES:
        aspect_ratio = "1:1"

    width, height = CANVAS_SIZES[aspect_ratio]

    layout = str(
        design_data.get("layout_architecture")
        or design_data.get("layout")
        or "lifestyle_split_warm"
    ).strip().lower()

    if layout not in LAYOUT_RENDERERS:
        raise ValueError(
            f"Layout tidak didukung: {layout}"
        )

    # Validasi visual produk sebelum membuat desain.
    product_photo = load_product_visual(
        ai_product_visual_bytes
    )

    theme = extract_theme(design_data)

    canvas = create_background(
        width,
        height,
        theme,
    )

    decoration_style = str(
        design_data.get("background_style")
        or design_data.get("background_motifs")
        or "organic"
    ).lower()

    if isinstance(
        design_data.get("background_motifs"),
        list,
    ):
        motifs = design_data["background_motifs"]

        decoration_style = (
            str(motifs[0]).lower()
            if motifs
            else "organic"
        )

    if "grid" in decoration_style:
        decoration_style = "geometric"
    elif "minimal" in decoration_style:
        decoration_style = "minimal"
    elif "editorial" in decoration_style:
        decoration_style = "editorial"
    elif "organic" in decoration_style or "wave" in decoration_style:
        decoration_style = "organic"
    else:
        decoration_style = "geometric"

    canvas = draw_decoration(
        canvas,
        theme,
        decoration_style,
    )

    render_layout(
        canvas=canvas,
        data=design_data,
        photo=product_photo,
        theme=theme,
        layout=layout,
    )

    os.makedirs(
        OUTPUT_DIR,
        exist_ok=True,
    )

    output_path = os.path.join(
        OUTPUT_DIR,
        f"{asset_id}.png",
    )

    canvas.save(
        output_path,
        format="PNG",
        optimize=True,
    )

    if not os.path.exists(output_path):
        raise RuntimeError(
            "File hasil desain gagal dibuat."
        )

    if os.path.getsize(output_path) < 10_000:
        raise RuntimeError(
            "File hasil desain terlalu kecil atau tidak valid."
        )

    print(
        f"Design rendered successfully: {output_path}"
    )

    print(
        f"Layout: {layout} | Aspect ratio: {aspect_ratio}"
    )

    print(
        f"Product visual: {product_photo.size}"
    )

    return output_path
