
import os
from io import BytesIO
from pathlib import Path
from uuid import UUID

from PIL import (
    Image,
    ImageOps,
    UnidentifiedImageError,
)


# ============================================================
# CONFIGURATION
# ============================================================

if os.getenv("VERCEL"):
    OUTPUT_DIR = "/tmp/generated_images"
else:
    OUTPUT_DIR = os.path.join(
        "storage",
        "generated_images",
    )


CANVAS_SIZES = {
    "1:1": (1080, 1080),
    "4:5": (1080, 1350),
    "9:16": (1080, 1920),
}

# Hasil generasi AI dari semua provider yang diizinkan.
ALLOWED_VISUAL_SOURCES = {
    "ai_generated",
    "gemini_generated",
    "cloudflare_generated",
}


# ============================================================
# IMAGE VALIDATION
# ============================================================

def load_generated_visual(
    image_bytes: bytes | None,
) -> Image.Image:
    """
    Membuka dan memvalidasi gambar final hasil generasi AI.

    Mendukung hasil Gemini dan Cloudflare.

    Foto referensi Shopee tidak boleh digunakan sebagai
    pengganti gambar final AI.
    """

    if not image_bytes:
        raise ValueError(
            "Gambar final hasil AI kosong atau tidak tersedia."
        )

    if not isinstance(image_bytes, bytes):
        try:
            image_bytes = bytes(image_bytes)

        except Exception as exc:
            raise ValueError(
                "Data gambar AI bukan bytes yang valid."
            ) from exc

    try:
        source = Image.open(
            BytesIO(image_bytes)
        )

        # Untuk gambar animasi, gunakan frame pertama.
        try:
            source.seek(0)

        except EOFError:
            pass

        source = ImageOps.exif_transpose(source)
        source.load()

        if source.width < 100 or source.height < 100:
            raise ValueError(
                "Resolusi gambar hasil AI terlalu kecil."
            )

        if source.mode not in ("RGB", "RGBA"):
            source = source.convert("RGB")

        return source

    except UnidentifiedImageError as exc:
        raise ValueError(
            "Provider AI tidak menghasilkan file gambar yang valid."
        ) from exc

    except OSError as exc:
        raise ValueError(
            f"Gagal membaca gambar hasil AI: {str(exc)}"
        ) from exc


# ============================================================
# CANVAS SIZE
# ============================================================

def get_canvas_size(
    design_data: dict,
) -> tuple[int, int]:
    """
    Mengambil ukuran canvas berdasarkan aspect ratio.
    """

    aspect_ratio = str(
        design_data.get("aspect_ratio") or "1:1"
    ).strip()

    if aspect_ratio not in CANVAS_SIZES:
        raise ValueError(
            f"Aspect ratio tidak didukung: {aspect_ratio}"
        )

    return CANVAS_SIZES[aspect_ratio]


# ============================================================
# FULL-BLEED IMAGE
# ============================================================

def fit_full_bleed(
    image: Image.Image,
    target_size: tuple[int, int],
) -> Image.Image:
    """
    Memenuhi seluruh canvas tanpa mengubah proporsi gambar.

    Jika rasio gambar berbeda dari target,
    bagian tepi akan dipotong secukupnya.

    Tidak membuat background tambahan.
    Tidak menambahkan frame.
    Tidak menambahkan teks.
    Tidak melakukan compositing.
    """

    if image.size == target_size:
        return image.copy()

    return ImageOps.fit(
        image,
        target_size,
        method=Image.Resampling.LANCZOS,
        centering=(0.5, 0.5),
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
    Menyimpan gambar final hasil generasi AI.

    Provider:
    - Gemini Image
    - Cloudflare FLUX.2 Klein 9B

    Kompatibilitas:
    - Nama fungsi tetap render_design.
    - Parameter tetap kompatibel dengan Design Agent.
    - aspect_ratio tetap dibaca dari design_data.
    - Output tetap berupa path file PNG.

    Hasil:
    - Satu gambar penuh.
    - Tanpa headline tambahan.
    - Tanpa copywriting tambahan.
    - Tanpa CTA tambahan.
    - Tanpa badge tambahan.
    - Tanpa watermark tambahan.
    - Tanpa layout Pillow.
    """

    # --------------------------------------------------------
    # 1. VALIDASI DESIGN DATA
    # --------------------------------------------------------

    if not isinstance(design_data, dict):
        raise ValueError(
            "design_data harus berupa dictionary."
        )

    visual_source = str(
        design_data.get("visual_source") or ""
    ).strip().lower()

    if visual_source not in ALLOWED_VISUAL_SOURCES:
        raise ValueError(
            "Renderer hanya menerima gambar final hasil generasi AI. "
            f"Sumber gambar saat ini: "
            f"{visual_source or 'tidak diketahui'}."
        )

    if design_data.get("render_mode") != "full_bleed_image_only":
        raise ValueError(
            "render_mode harus bernilai full_bleed_image_only."
        )

    # --------------------------------------------------------
    # 2. VALIDASI GAMBAR AI
    # --------------------------------------------------------

    generated_image = load_generated_visual(
        ai_product_visual_bytes
    )

    # --------------------------------------------------------
    # 3. TENTUKAN UKURAN CANVAS
    # --------------------------------------------------------

    target_size = get_canvas_size(
        design_data
    )

    # --------------------------------------------------------
    # 4. FULL-BLEED IMAGE
    # --------------------------------------------------------

    final_image = fit_full_bleed(
        image=generated_image,
        target_size=target_size,
    )

    # --------------------------------------------------------
    # 5. SIMPAN FILE
    # --------------------------------------------------------

    output_directory = Path(OUTPUT_DIR)

    output_directory.mkdir(
        parents=True,
        exist_ok=True,
    )

    output_path = (
        output_directory / f"{asset_id}.png"
    )

    if final_image.mode not in ("RGB", "RGBA"):
        final_image = final_image.convert("RGB")

    final_image.save(
        output_path,
        format="PNG",
        optimize=True,
    )

    # --------------------------------------------------------
    # 6. VALIDASI HASIL SIMPAN
    # --------------------------------------------------------

    if not output_path.exists():
        raise RuntimeError(
            "File hasil gambar AI gagal dibuat."
        )

    file_size = output_path.stat().st_size

    if file_size < 10_000:
        raise RuntimeError(
            "File gambar hasil AI terlalu kecil atau tidak valid."
        )

    try:
        with Image.open(output_path) as check:
            check.verify()

    except Exception as exc:
        raise RuntimeError(
            f"File PNG hasil AI tidak valid: {str(exc)}"
        ) from exc

    print(
        "AI full-bleed image saved successfully | "
        f"asset_id={asset_id} | "
        f"provider_source={visual_source} | "
        f"aspect_ratio={design_data.get('aspect_ratio')} | "
        f"dimensions={final_image.width}x{final_image.height} | "
        f"source_size={generated_image.width}x{generated_image.height} | "
        f"file_size={file_size} bytes | "
        f"path={output_path}"
    )

    return str(output_path)
