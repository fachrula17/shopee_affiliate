
import os
import math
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
    "background": (241, 237, 229),
    "secondary": (250, 247, 241),
    "accent": (174, 105, 76),
    "text": (39, 36, 32),
}


SUPPORTED_LAYOUTS = {
    "premium_beauty_editorial",
    "lifestyle_split_warm",
    "editorial_fashion_magazine",
    "futuristic_tech_hud",
    "cozy_home_card",
    "creative_promo_pop",
}


# ============================================================
# FONT
# ============================================================

def load_font(size: int, bold: bool = False, serif: bool = False):
    base_dir = os.path.dirname(
        os.path.dirname(os.path.dirname(__file__))
    )

    bundled_dir = os.path.join(
        base_dir,
        "assets",
        "fonts",
    )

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
        else (30, 29, 27)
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
        DEFAULT_PALETTE["secondary"],
    )

    accent = parse_color(
        palette[2] if len(palette) > 2 else None,
        DEFAULT_PALETTE["accent"],
    )

    text = parse_color(
        palette[3] if len(palette) > 3 else None,
        contrast_color(bg),
    )

    if abs(luminance(text) - luminance(bg)) < 0.30:
        text = contrast_color(bg)

    return {
        "background": bg,
        "secondary": secondary,
        "accent": accent,
        "text": text,
        "muted": blend(text, bg, 0.42),
        "on_accent": contrast_color(accent),
    }


# ============================================================
# CANVAS AND BACKGROUND
# ============================================================

def create_background(width, height, theme):
    """
    Membuat background gradasi halus.
    Tidak menggunakan kotak atau ornamen dekoratif berlebihan.
    """

    top = blend(
        theme["background"],
        (255, 255, 255),
        0.16,
    )

    bottom = blend(
        theme["background"],
        theme["secondary"],
        0.45,
    )

    strip = Image.new("RGB", (1, 256))

    for y in range(256):
        strip.putpixel(
            (0, y),
            blend(top, bottom, y / 255),
        )

    canvas = strip.resize(
        (width, height),
        Image.Resampling.BICUBIC,
    )

    return canvas.convert("RGBA")


def add_soft_glow(
    canvas,
    position,
    radius,
    color,
    opacity=45,
):
    overlay = Image.new(
        "RGBA",
        canvas.size,
        (0, 0, 0, 0),
    )

    draw = ImageDraw.Draw(overlay)

    x, y = position

    draw.ellipse(
        (
            x - radius,
            y - radius,
            x + radius,
            y + radius,
        ),
        fill=(*color, opacity),
    )

    overlay = overlay.filter(
        ImageFilter.GaussianBlur(
            max(20, int(radius * 0.45))
        )
    )

    canvas.alpha_composite(overlay)


def add_grain(canvas, opacity=8):
    """
    Grain tipis untuk mengurangi kesan flat digital.
    """

    noise = Image.effect_noise(
        canvas.size,
        18,
    ).convert("L")

    noise = noise.point(
        lambda value: int(value * opacity / 255)
    )

    overlay = Image.new(
        "RGBA",
        canvas.size,
        (255, 255, 255, 0),
    )

    overlay.putalpha(noise)

    canvas.alpha_composite(overlay)


# ============================================================
# PRODUCT IMAGE
# ============================================================

def load_product_visual(image_bytes):
    if not image_bytes:
        raise ValueError(
            "Foto produk kosong. "
            "Renderer membutuhkan foto produk yang valid."
        )

    try:
        source = Image.open(
            BytesIO(image_bytes)
        )

        source = ImageOps.exif_transpose(source)
        source.load()

        if source.width < 100 or source.height < 100:
            raise ValueError(
                "Resolusi foto produk terlalu kecil."
            )

        if source.mode in ("RGBA", "LA"):
            background = Image.new(
                "RGBA",
                source.size,
                (255, 255, 255, 255),
            )

            background.alpha_composite(
                source.convert("RGBA")
            )

            source = background.convert("RGB")
        else:
            source = source.convert("RGB")

        return source

    except Exception as exc:
        raise ValueError(
            f"Foto produk tidak valid: {exc}"
        ) from exc


def create_product_card(
    photo,
    size,
    background=(255, 255, 255),
    padding=20,
):
    width, height = size

    card = Image.new(
        "RGB",
        (width, height),
        background,
    )

    available_width = max(20, width - padding * 2)
    available_height = max(20, height - padding * 2)

    fitted = ImageOps.contain(
        photo,
        (available_width, available_height),
        method=Image.Resampling.LANCZOS,
    )

    x = (width - fitted.width) // 2
    y = (height - fitted.height) // 2

    card.paste(fitted, (x, y))

    return card


def rounded_mask(size, radius):
    mask = Image.new(
        "L",
        size,
        0,
    )

    ImageDraw.Draw(mask).rounded_rectangle(
        (
            0,
            0,
            size[0] - 1,
            size[1] - 1,
        ),
        radius=radius,
        fill=255,
    )

    return mask


def place_product(
    canvas,
    photo,
    box,
    theme,
    radius=28,
    padding=22,
    background=None,
    shadow=True,
):
    """
    Menampilkan foto produk tanpa mengubah proporsi aslinya.
    """

    x1, y1, x2, y2 = map(int, box)

    width = max(20, x2 - x1)
    height = max(20, y2 - y1)

    background = background or theme["secondary"]

    product_card = create_product_card(
        photo,
        (width, height),
        background=background,
        padding=padding,
    )

    product_rgba = product_card.convert("RGBA")
    mask = rounded_mask(
        (width, height),
        radius,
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
                y1 + 15,
                x2 + 8,
                y2 + 15,
            ),
            radius=radius,
            fill=(30, 25, 20, 55),
        )

        shadow_layer = shadow_layer.filter(
            ImageFilter.GaussianBlur(25)
        )

        canvas.alpha_composite(shadow_layer)

    canvas.paste(
        product_rgba,
        (x1, y1),
        mask,
    )


# ============================================================
# TEXT UTILITIES
# ============================================================

def text_width(draw, text, font):
    bbox = draw.textbbox(
        (0, 0),
        str(text),
        font=font,
    )

    return bbox[2] - bbox[0]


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

        if text_width(draw, candidate, font) <= max_width:
            current = candidate
        else:
            if current:
                lines.append(current)

            # Pecah kata yang terlalu panjang agar tidak keluar kanvas.
            if text_width(draw, word, font) > max_width:
                part = ""

                for char in word:
                    candidate_part = part + char

                    if text_width(
                        draw,
                        candidate_part,
                        font,
                    ) <= max_width:
                        part = candidate_part
                    else:
                        if part:
                            lines.append(part)
                        part = char

                current = part
            else:
                current = word

    if current:
        lines.append(current)

    return lines


def draw_text_block(
    draw,
    text,
    position,
    font,
    fill,
    max_width,
    max_lines=3,
    line_spacing=1.2,
    align="left",
):
    x, y = position

    lines = wrap_by_width(
        draw,
        text,
        font,
        max_width,
    )[:max_lines]

    line_height = int(font.size * line_spacing)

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


def fit_font(
    draw,
    text,
    max_width,
    initial_size,
    min_size=25,
    bold=True,
    serif=False,
):
    size = initial_size

    while size >= min_size:
        font = load_font(
            size,
            bold=bold,
            serif=serif,
        )

        if text_width(draw, text, font) <= max_width:
            return font

        size -= 2

    return load_font(
        min_size,
        bold=bold,
        serif=serif,
    )


def draw_eyebrow(
    draw,
    text,
    position,
    theme,
    font_size=20,
):
    label = str(text or "").strip().upper()[:45]

    if not label:
        return

    font = load_font(
        font_size,
        bold=True,
    )

    draw.text(
        position,
        label,
        font=font,
        fill=theme["accent"],
    )


def draw_cta_minimal(
    draw,
    text,
    position,
    theme,
    font_size=23,
):
    """
    CTA berbentuk editorial text-link.
    Tidak memakai tombol besar generik.
    """

    x, y = position

    label = str(
        text or "Lihat produk"
    ).strip()[:45]

    font = load_font(
        font_size,
        bold=True,
    )

    draw.text(
        (x, y),
        label,
        font=font,
        fill=theme["text"],
    )

    label_width = text_width(
        draw,
        label,
        font,
    )

    line_y = y + font_size + 10

    draw.line(
        (
            x,
            line_y,
            x + min(label_width, 300),
            line_y,
        ),
        fill=theme["accent"],
        width=4,
    )


def draw_index(
    draw,
    number,
    position,
    theme,
):
    draw.text(
        position,
        str(number).zfill(2),
        font=load_font(21, bold=True),
        fill=theme["muted"],
    )


def draw_vertical_rule(
    draw,
    x,
    y1,
    y2,
    theme,
    width=2,
):
    draw.line(
        (x, y1, x, y2),
        fill=theme["accent"],
        width=width,
    )


# ============================================================
# COMPOSITION HELPERS
# ============================================================

def get_content(data, width, height):
    headline = str(
        data.get("headline")
        or "Temukan pilihan yang tepat"
    ).strip()

    supporting = str(
        data.get("supporting_text")
        or ""
    ).strip()

    badge = str(
        data.get("badge_text")
        or data.get("creative_concept")
        or "CURATED SELECTION"
    ).strip()

    cta = str(
        data.get("cta")
        or "Lihat detail produk"
    ).strip()

    typography = str(
        data.get("typography_style")
        or "clean_modern"
    ).lower()

    serif = (
        typography == "serif_luxury"
        or "editorial" in typography
    )

    if typography in (
        "editorial_bold",
        "tech_condensed",
    ):
        headline = headline.upper()

    is_tall = height > width * 1.3

    return {
        "headline": headline,
        "supporting": supporting,
        "badge": badge,
        "cta": cta,
        "serif": serif,
        "is_tall": is_tall,
        "margin": int(width * 0.075),
    }


def add_editorial_footer(
    draw,
    width,
    height,
    theme,
    cta,
    margin,
):
    draw_cta_minimal(
        draw,
        cta,
        (
            margin,
            int(height * 0.94) - 42,
        ),
        theme,
    )

    draw.text(
        (
            width - margin,
            int(height * 0.94) - 42,
        ),
        "DISCOVER MORE",
        font=load_font(15, bold=True),
        fill=theme["muted"],
        anchor="rt",
    )


# ============================================================
# LAYOUT 1: PREMIUM EDITORIAL
# ============================================================

def render_premium_editorial(
    canvas,
    photo,
    theme,
    content,
):
    width, height = canvas.size
    draw = ImageDraw.Draw(canvas)

    margin = content["margin"]
    is_tall = content["is_tall"]

    add_soft_glow(
        canvas,
        (
            int(width * 0.72),
            int(height * 0.32),
        ),
        int(width * 0.45),
        theme["accent"],
        opacity=22,
    )

    draw = ImageDraw.Draw(canvas)

    draw_eyebrow(
        draw,
        content["badge"],
        (margin, int(height * 0.055)),
        theme,
    )

    draw_index(
        draw,
        "01",
        (
            width - margin,
            int(height * 0.055),
        ),
        theme,
    )

    if is_tall:
        photo_box = (
            int(width * 0.08),
            int(height * 0.15),
            int(width * 0.92),
            int(height * 0.56),
        )

        headline_y = int(height * 0.62)
        headline_size = 58
    else:
        photo_box = (
            int(width * 0.43),
            int(height * 0.16),
            int(width * 0.92),
            int(height * 0.82),
        )

        headline_y = int(height * 0.24)
        headline_size = 55

    place_product(
        canvas,
        photo,
        photo_box,
        theme,
        radius=8,
        padding=24,
        background=theme["secondary"],
        shadow=True,
    )

    draw = ImageDraw.Draw(canvas)

    if not is_tall:
        draw_vertical_rule(
            draw,
            margin,
            headline_y - 12,
            headline_y + 175,
            theme,
            width=4,
        )

        headline_x = margin + 24
        headline_width = int(width * 0.34)
    else:
        headline_x = margin
        headline_width = width - margin * 2

    font = fit_font(
        draw,
        content["headline"],
        headline_width,
        headline_size,
        min_size=38,
        serif=content["serif"],
    )

    end_y = draw_text_block(
        draw,
        content["headline"],
        (headline_x, headline_y),
        font,
        theme["text"],
        headline_width,
        max_lines=3,
        line_spacing=1.12,
    )

    draw_text_block(
        draw,
        content["supporting"],
        (
            headline_x,
            end_y + 22,
        ),
        load_font(23),
        theme["muted"],
        headline_width,
        max_lines=3,
    )

    add_editorial_footer(
        draw,
        width,
        height,
        theme,
        content["cta"],
        margin,
    )


# ============================================================
# LAYOUT 2: LIFESTYLE SPLIT
# ============================================================

def render_lifestyle_split(
    canvas,
    photo,
    theme,
    content,
):
    width, height = canvas.size
    draw = ImageDraw.Draw(canvas)

    margin = content["margin"]
    is_tall = content["is_tall"]

    add_soft_glow(
        canvas,
        (
            int(width * 0.28),
            int(height * 0.34),
        ),
        int(width * 0.40),
        theme["accent"],
        opacity=25,
    )

    draw = ImageDraw.Draw(canvas)

    if is_tall:
        photo_box = (
            int(width * 0.07),
            int(height * 0.07),
            int(width * 0.93),
            int(height * 0.56),
        )

        text_x = margin
        text_y = int(height * 0.62)
        text_width = width - margin * 2

    else:
        photo_box = (
            int(width * 0.42),
            int(height * 0.08),
            int(width * 0.95),
            int(height * 0.90),
        )

        text_x = margin
        text_y = int(height * 0.22)
        text_width = int(width * 0.34)

    place_product(
        canvas,
        photo,
        photo_box,
        theme,
        radius=18,
        padding=18,
        background=theme["secondary"],
        shadow=True,
    )

    draw = ImageDraw.Draw(canvas)

    draw_eyebrow(
        draw,
        content["badge"],
        (text_x, text_y),
        theme,
    )

    headline_y = text_y + 48

    font = fit_font(
        draw,
        content["headline"],
        text_width,
        53 if is_tall else 48,
        min_size=35,
        serif=content["serif"],
    )

    end_y = draw_text_block(
        draw,
        content["headline"],
        (text_x, headline_y),
        font,
        theme["text"],
        text_width,
        max_lines=3,
        line_spacing=1.12,
    )

    draw_text_block(
        draw,
        content["supporting"],
        (text_x, end_y + 20),
        load_font(23),
        theme["muted"],
        text_width,
        max_lines=3,
    )

    draw_cta_minimal(
        draw,
        content["cta"],
        (
            text_x,
            int(height * 0.92),
        ),
        theme,
    )

    draw_index(
        draw,
        "02",
        (
            width - margin,
            int(height * 0.045),
        ),
        theme,
    )


# ============================================================
# LAYOUT 3: FASHION MAGAZINE
# ============================================================

def render_fashion_magazine(
    canvas,
    photo,
    theme,
    content,
):
    width, height = canvas.size
    draw = ImageDraw.Draw(canvas)

    margin = int(width * 0.065)
    is_tall = content["is_tall"]

    draw_eyebrow(
        draw,
        content["badge"],
        (margin, int(height * 0.045)),
        theme,
        font_size=18,
    )

    draw.line(
        (
            margin,
            int(height * 0.085),
            width - margin,
            int(height * 0.085),
        ),
        fill=theme["text"],
        width=2,
    )

    headline_y = int(height * 0.11)

    font = fit_font(
        draw,
        content["headline"],
        width - margin * 2,
        66 if is_tall else 58,
        min_size=38,
        serif=True,
    )

    headline_end = draw_text_block(
        draw,
        content["headline"],
        (margin, headline_y),
        font,
        theme["text"],
        width - margin * 2,
        max_lines=2,
        line_spacing=1.08,
    )

    if is_tall:
        photo_top = max(
            int(height * 0.28),
            headline_end + 22,
        )

        photo_bottom = int(height * 0.77)
    else:
        photo_top = max(
            int(height * 0.30),
            headline_end + 20,
        )

        photo_bottom = int(height * 0.79)

    photo_box = (
        margin,
        photo_top,
        width - margin,
        photo_bottom,
    )

    # Bidang warna di belakang foto sebagai aksen editorial.
    accent_layer = Image.new(
        "RGBA",
        canvas.size,
        (0, 0, 0, 0),
    )

    accent_draw = ImageDraw.Draw(accent_layer)

    accent_draw.rectangle(
        (
            photo_box[0] + 20,
            photo_box[1] + 20,
            photo_box[2] + 20,
            photo_box[3] + 20,
        ),
        fill=(*theme["accent"], 75),
    )

    canvas.alpha_composite(accent_layer)

    place_product(
        canvas,
        photo,
        photo_box,
        theme,
        radius=3,
        padding=20,
        background=theme["secondary"],
        shadow=False,
    )

    draw = ImageDraw.Draw(canvas)

    draw_text_block(
        draw,
        content["supporting"],
        (
            margin,
            int(height * 0.82),
        ),
        load_font(22),
        theme["muted"],
        width - margin * 2,
        max_lines=2,
    )

    draw_cta_minimal(
        draw,
        content["cta"],
        (
            margin,
            int(height * 0.93),
        ),
        theme,
    )

    draw_index(
        draw,
        "03",
        (
            width - margin,
            int(height * 0.93),
        ),
        theme,
    )


# ============================================================
# LAYOUT 4: CONTEMPORARY / TECH
# ============================================================

def render_contemporary(
    canvas,
    photo,
    theme,
    content,
):
    width, height = canvas.size
    draw = ImageDraw.Draw(canvas)

    margin = content["margin"]
    is_tall = content["is_tall"]

    # Garis dan bidang asimetris, bukan ornamen HUD berlebihan.
    draw.rectangle(
        (
            0,
            0,
            int(width * 0.025),
            height,
        ),
        fill=theme["accent"],
    )

    draw_eyebrow(
        draw,
        content["badge"],
        (margin, int(height * 0.06)),
        theme,
    )

    draw_index(
        draw,
        "04",
        (
            width - margin,
            int(height * 0.06),
        ),
        theme,
    )

    if is_tall:
        photo_box = (
            int(width * 0.08),
            int(height * 0.14),
            int(width * 0.92),
            int(height * 0.56),
        )

        headline_y = int(height * 0.63)
    else:
        photo_box = (
            int(width * 0.12),
            int(height * 0.15),
            int(width * 0.88),
            int(height * 0.59),
        )

        headline_y = int(height * 0.66)

    place_product(
        canvas,
        photo,
        photo_box,
        theme,
        radius=14,
        padding=20,
        background=theme["secondary"],
        shadow=True,
    )

    draw = ImageDraw.Draw(canvas)

    font = fit_font(
        draw,
        content["headline"],
        width - margin * 2,
        55,
        min_size=36,
        bold=True,
    )

    end_y = draw_text_block(
        draw,
        content["headline"],
        (margin, headline_y),
        font,
        theme["text"],
        width - margin * 2,
        max_lines=2,
        line_spacing=1.1,
    )

    draw_text_block(
        draw,
        content["supporting"],
        (
            margin,
            end_y + 15,
        ),
        load_font(23),
        theme["muted"],
        width - margin * 2,
        max_lines=2,
    )

    draw_cta_minimal(
        draw,
        content["cta"],
        (
            margin,
            int(height * 0.93),
        ),
        theme,
    )


# ============================================================
# LAYOUT 5: WARM LIFESTYLE
# ============================================================

def render_warm_lifestyle(
    canvas,
    photo,
    theme,
    content,
):
    width, height = canvas.size
    draw = ImageDraw.Draw(canvas)

    margin = int(width * 0.07)
    is_tall = content["is_tall"]

    add_soft_glow(
        canvas,
        (
            int(width * 0.75),
            int(height * 0.24),
        ),
        int(width * 0.40),
        theme["accent"],
        opacity=20,
    )

    draw = ImageDraw.Draw(canvas)

    draw_eyebrow(
        draw,
        content["badge"],
        (margin, int(height * 0.065)),
        theme,
    )

    if is_tall:
        photo_box = (
            margin,
            int(height * 0.13),
            width - margin,
            int(height * 0.56),
        )

        headline_y = int(height * 0.63)
    else:
        photo_box = (
            int(width * 0.10),
            int(height * 0.12),
            int(width * 0.90),
            int(height * 0.58),
        )

        headline_y = int(height * 0.65)

    place_product(
        canvas,
        photo,
        photo_box,
        theme,
        radius=24,
        padding=24,
        background=theme["secondary"],
        shadow=True,
    )

    draw = ImageDraw.Draw(canvas)

    font = fit_font(
        draw,
        content["headline"],
        width - margin * 2,
        53,
        min_size=36,
        serif=content["serif"],
    )

    end_y = draw_text_block(
        draw,
        content["headline"],
        (margin, headline_y),
        font,
        theme["text"],
        width - margin * 2,
        max_lines=2,
        line_spacing=1.1,
    )

    draw_text_block(
        draw,
        content["supporting"],
        (
            margin,
            end_y + 18,
        ),
        load_font(23),
        theme["muted"],
        width - margin * 2,
        max_lines=2,
    )

    draw_cta_minimal(
        draw,
        content["cta"],
        (
            margin,
            int(height * 0.93),
        ),
        theme,
    )

    draw_index(
        draw,
        "05",
        (
            width - margin,
            int(height * 0.065),
        ),
        theme,
    )


# ============================================================
# LAYOUT 6: CREATIVE CAMPAIGN
# ============================================================

def render_creative_campaign(
    canvas,
    photo,
    theme,
    content,
):
    width, height = canvas.size
    draw = ImageDraw.Draw(canvas)

    margin = content["margin"]
    is_tall = content["is_tall"]

    # Satu bidang aksen besar untuk memberi karakter kampanye.
    accent_layer = Image.new(
        "RGBA",
        canvas.size,
        (0, 0, 0, 0),
    )

    accent_draw = ImageDraw.Draw(accent_layer)

    accent_draw.polygon(
        [
            (int(width * 0.68), 0),
            (width, 0),
            (width, int(height * 0.36)),
            (int(width * 0.86), int(height * 0.31)),
        ],
        fill=(*theme["accent"], 42),
    )

    canvas.alpha_composite(accent_layer)

    draw = ImageDraw.Draw(canvas)

    draw_eyebrow(
        draw,
        content["badge"],
        (margin, int(height * 0.06)),
        theme,
    )

    if is_tall:
        photo_box = (
            int(width * 0.07),
            int(height * 0.15),
            int(width * 0.93),
            int(height * 0.57),
        )

        headline_y = int(height * 0.63)
    else:
        photo_box = (
            int(width * 0.18),
            int(height * 0.12),
            int(width * 0.82),
            int(height * 0.60),
        )

        headline_y = int(height * 0.66)

    place_product(
        canvas,
        photo,
        photo_box,
        theme,
        radius=12,
        padding=18,
        background=theme["secondary"],
        shadow=True,
    )

    draw = ImageDraw.Draw(canvas)

    # Aksen garis tipis untuk menambah ritme visual.
    draw.line(
        (
            margin,
            headline_y - 20,
            width - margin,
            headline_y - 20,
        ),
        fill=theme["accent"],
        width=3,
    )

    font = fit_font(
        draw,
        content["headline"],
        width - margin * 2,
        56,
        min_size=36,
        bold=True,
    )

    end_y = draw_text_block(
        draw,
        content["headline"],
        (margin, headline_y),
        font,
        theme["text"],
        width - margin * 2,
        max_lines=2,
        line_spacing=1.1,
    )

    draw_text_block(
        draw,
        content["supporting"],
        (
            margin,
            end_y + 16,
        ),
        load_font(23),
        theme["muted"],
        width - margin * 2,
        max_lines=2,
    )

    draw_cta_minimal(
        draw,
        content["cta"],
        (
            margin,
            int(height * 0.93),
        ),
        theme,
    )


# ============================================================
# LAYOUT DISPATCHER
# ============================================================

def render_layout(
    canvas,
    data,
    photo,
    theme,
    layout,
):
    content = get_content(
        data,
        *canvas.size,
    )

    renderers = {
        "premium_beauty_editorial": render_premium_editorial,
        "lifestyle_split_warm": render_lifestyle_split,
        "editorial_fashion_magazine": render_fashion_magazine,
        "futuristic_tech_hud": render_contemporary,
        "cozy_home_card": render_warm_lifestyle,
        "creative_promo_pop": render_creative_campaign,
    }

    renderer = renderers.get(layout)

    if renderer is None:
        raise ValueError(
            f"Layout tidak dikenal: {layout}"
        )

    renderer(
        canvas,
        photo,
        theme,
        content,
    )


# ============================================================
# MAIN RENDERER
# ============================================================

def render_design(
    asset_id: UUID,
    design_data: dict,
    ai_product_visual_bytes: bytes | None = None,
) -> str:
    """
    Render desain promosi dengan pendekatan editorial modern.

    Kompatibilitas:
    - Fungsi tetap bernama render_design.
    - Parameter tetap kompatibel dengan Design Agent.
    - Enam layout lama tetap didukung.
    - Foto produk harus tersedia dan valid.
    - Foto produk tidak diubah proporsinya.
    """

    if not isinstance(design_data, dict):
        raise ValueError(
            "design_data harus berupa dictionary."
        )

    aspect_ratio = str(
        design_data.get("aspect_ratio") or "1:1"
    ).strip()

    if aspect_ratio not in CANVAS_SIZES:
        aspect_ratio = "1:1"

    width, height = CANVAS_SIZES[aspect_ratio]

    layout = str(
        design_data.get("layout_architecture")
        or design_data.get("layout")
        or "lifestyle_split_warm"
    ).strip().lower()

    if layout not in SUPPORTED_LAYOUTS:
        raise ValueError(
            f"Layout tidak didukung: {layout}"
        )

    # Validasi foto produk.
    product_photo = load_product_visual(
        ai_product_visual_bytes
    )

    theme = extract_theme(design_data)

    # Background utama.
    canvas = create_background(
        width,
        height,
        theme,
    )

    # Dekorasi cahaya lembut berdasarkan warna aksen.
    add_soft_glow(
        canvas,
        (
            int(width * 0.92),
            int(height * 0.12),
        ),
        int(width * 0.30),
        theme["accent"],
        opacity=14,
    )

    # Komposisi layout.
    render_layout(
        canvas=canvas,
        data=design_data,
        photo=product_photo,
        theme=theme,
        layout=layout,
    )

    # Grain sangat tipis.
    add_grain(
        canvas,
        opacity=5,
    )

    # Simpan hasil.
    os.makedirs(
        OUTPUT_DIR,
        exist_ok=True,
    )

    output_path = os.path.join(
        OUTPUT_DIR,
        f"{asset_id}.png",
    )

    final_image = canvas.convert("RGB")

    final_image.save(
        output_path,
        format="PNG",
        optimize=True,
    )

    if not os.path.exists(output_path):
        raise RuntimeError(
            "File hasil desain gagal dibuat."
        )

    file_size = os.path.getsize(output_path)

    if file_size < 10_000:
        raise RuntimeError(
            "File hasil desain terlalu kecil atau tidak valid."
        )

    # Validasi ulang hasil PNG.
    try:
        with Image.open(output_path) as check:
            check.verify()
    except Exception as exc:
        raise RuntimeError(
            f"File hasil render tidak valid: {exc}"
        ) from exc

    print(
        f"Design rendered successfully: {output_path}"
    )

    print(
        f"Layout: {layout} | Aspect ratio: {aspect_ratio}"
    )

    print(
        f"Product visual: {product_photo.size}"
    )

    print(
        f"Output size: {file_size} bytes"
    )

    return output_path
