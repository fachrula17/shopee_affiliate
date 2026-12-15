import base64
import binascii
import io
import json
import os
import random
import re
import time

import httpx
from dotenv import load_dotenv
from google import genai
from google.genai import types
from PIL import Image, ImageOps

load_dotenv()


DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"
DEFAULT_GEMINI_IMAGE_MODEL = "gemini-2.5-flash-image"

CLOUDFLARE_IMAGE_MODEL = "@cf/black-forest-labs/flux-2-klein-9b"

_IMAGE_GEN_QUOTA_DISABLED_UNTIL = 0.0

SUPPORTED_IMAGE_MIME_TYPES = {
    "image/jpeg",
    "image/png",
    "image/webp",
    "image/gif",
}

SUPPORTED_ASPECT_RATIOS = {
    "1:1",
    "3:4",
    "4:3",
    "9:16",
    "16:9",
    "4:5",
    "5:4",
}


# =========================================================
# GEMINI CONFIGURATION
# =========================================================

def get_gemini_model() -> str:
    return (
        os.getenv("GEMINI_MODEL")
        or DEFAULT_GEMINI_MODEL
    )


def get_gemini_fallback_models() -> list[str]:
    """
    Mengambil daftar model alternatif dari environment.
    """

    configured = os.getenv(
        "GEMINI_FALLBACK_MODELS",
        "gemini-3.8-flash",
    )

    primary = get_gemini_model()

    models = [
        item.strip()
        for item in configured.split(",")
        if item.strip()
    ]

    return list(dict.fromkeys(
        model
        for model in models
        if model != primary
    ))


def get_gemini_image_model() -> str:
    return (
        os.getenv("GEMINI_IMAGE_MODEL")
        or DEFAULT_GEMINI_IMAGE_MODEL
    )


def is_gemini_image_gen_enabled() -> bool:
    return os.getenv(
        "ENABLE_GEMINI_IMAGE_GEN",
        "false",
    ).strip().lower() in {
        "1",
        "true",
        "yes",
    }


# =========================================================
# GEMINI ERROR HANDLING
# =========================================================

def _get_gemini_status_code(exc: Exception) -> int | None:
    """Mengambil HTTP status code dari pesan error Gemini."""
    match = re.search(r"\\b(429|500|502|503|504)\\b", str(exc))
    return int(match.group(1)) if match else None


def _is_retryable_gemini_error(exc: Exception) -> bool:
    """Memeriksa apakah error Gemini bersifat sementara."""
    status_code = _get_gemini_status_code(exc)

    if status_code in {429, 500, 502, 503, 504}:
        return True

    message = str(exc).lower()
    retryable_signals = (
        "unavailable",
        "high demand",
        "resource_exhausted",
        "rate limit",
        "deadline exceeded",
        "timeout",
        "temporarily",
        "connection reset",
        "connection error",
        "server disconnected",
        "network error",
    )

    return any(signal in message for signal in retryable_signals)


def _get_gemini_retry_delay(
    exc: Exception,
    attempt: int,
    base_delay: float,
    max_delay: float = 20.0,
) -> float:
    """Exponential backoff dengan jitter untuk error sementara."""
    status_code = _get_gemini_status_code(exc)

    if status_code == 429:
        base = max(base_delay, 8.0)
    elif status_code == 503:
        base = max(base_delay, 4.0)
    else:
        base = base_delay

    delay = base * (2 ** attempt)
    delay += random.uniform(0.5, 2.0)

    return min(delay, max_delay)


def _get_gemini_client(api_key: str):
    """
    Membuat client Gemini.

    Retry dikelola sendiri agar perpindahan model
    dan jumlah percobaan dapat dikontrol.
    """

    return genai.Client(
        api_key=api_key,
        http_options=types.HttpOptions(
            retry_options=types.HttpRetryOptions(
                attempts=1,
            )
        ),
    )


# =========================================================
# CLOUDFLARE CONFIGURATION
# =========================================================

def is_cloudflare_image_fallback_enabled() -> bool:
    return os.getenv(
        "ENABLE_CLOUDFLARE_IMAGE_FALLBACK",
        "false",
    ).strip().lower() in {
        "1",
        "true",
        "yes",
    }


def _cloudflare_dimensions(
    aspect_ratio: str,
) -> tuple[int, int]:

    dimensions = {
        "1:1": (1024, 1024),
        "3:4": (768, 1024),
        "4:3": (1024, 768),
        "9:16": (576, 1024),
        "16:9": (1024, 576),
        "4:5": (819, 1024),
        "5:4": (1024, 819),
    }

    return dimensions.get(
        aspect_ratio,
        (1024, 1024),
    )


# =========================================================
# IMAGE UTILITIES
# =========================================================

def _strip_markdown_fences(text: str) -> str:
    cleaned = text.strip()

    fence_match = re.match(
        r"^```(?:json)?\s*\n?(.*?)\n?```$",
        cleaned,
        flags=re.DOTALL | re.IGNORECASE,
    )

    if fence_match:
        return fence_match.group(1).strip()

    return cleaned


def _detect_image_mime_type(
    image_bytes: bytes,
) -> str | None:
    """
    Mendeteksi format gambar berdasarkan signature file.
    """

    if not image_bytes:
        return None

    if image_bytes.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"

    if image_bytes.startswith(
        b"\x89PNG\r\n\x1a\n"
    ):
        return "image/png"

    if (
        len(image_bytes) >= 12
        and image_bytes[:4] == b"RIFF"
        and image_bytes[8:12] == b"WEBP"
    ):
        return "image/webp"

    if (
        image_bytes.startswith(b"GIF87a")
        or image_bytes.startswith(b"GIF89a")
    ):
        return "image/gif"

    return None


def _normalize_image_mime_type(
    image_bytes: bytes,
    declared_mime_type: str | None,
) -> str:
    """
    Mengutamakan format gambar yang terdeteksi dari bytes.
    """

    detected = _detect_image_mime_type(
        image_bytes
    )

    if detected:
        return detected

    declared = (
        declared_mime_type or ""
    ).strip().lower()

    if declared in SUPPORTED_IMAGE_MIME_TYPES:
        return declared

    raise ValueError(
        "Format gambar tidak dikenali. "
        "Gunakan JPEG, PNG, WEBP, atau GIF."
    )


def _is_valid_image_bytes(
    image_bytes: bytes | None,
) -> bool:
    """
    Memastikan bytes memiliki signature gambar yang dikenal.
    """

    if not isinstance(image_bytes, bytes):
        return False

    if len(image_bytes) < 100:
        return False

    return (
        _detect_image_mime_type(image_bytes)
        is not None
    )


def _extract_image_bytes(
    response,
) -> bytes | None:
    """
    Mengambil gambar dari respons Gemini.
    """

    parts_to_check = []

    candidates = (
        getattr(response, "candidates", None)
        or []
    )

    for candidate in candidates:
        content = getattr(
            candidate,
            "content",
            None,
        )

        parts = (
            getattr(content, "parts", None)
            or []
        )

        parts_to_check.extend(parts)

    if not parts_to_check:
        response_parts = (
            getattr(response, "parts", None)
            or []
        )

        parts_to_check.extend(
            response_parts
        )

    for part in parts_to_check:
        inline_data = getattr(
            part,
            "inline_data",
            None,
        )

        if not inline_data:
            continue

        raw_data = getattr(
            inline_data,
            "data",
            None,
        )

        if not raw_data:
            continue

        if isinstance(raw_data, bytes):
            image_bytes = raw_data

        elif isinstance(raw_data, bytearray):
            image_bytes = bytes(raw_data)

        elif isinstance(raw_data, str):
            try:
                image_bytes = base64.b64decode(
                    raw_data,
                    validate=True,
                )
            except (
                binascii.Error,
                ValueError,
            ):
                continue

        else:
            continue

        if _is_valid_image_bytes(image_bytes):
            return image_bytes

    return None


# =========================================================
# CLOUDFLARE IMAGE REFERENCE
# =========================================================

def _prepare_cloudflare_reference(
    image_bytes: bytes,
) -> bytes:
    """
    Mengubah foto referensi menjadi JPEG RGB
    dengan dimensi maksimal 511 x 511 piksel.
    """

    try:
        with Image.open(
            io.BytesIO(image_bytes)
        ) as image:

            image = ImageOps.exif_transpose(image)

            if image.mode in ("RGBA", "LA") or (
                image.mode == "P"
                and "transparency" in image.info
            ):
                rgba_image = image.convert("RGBA")

                background = Image.new(
                    "RGBA",
                    rgba_image.size,
                    (255, 255, 255, 255),
                )

                image = Image.alpha_composite(
                    background,
                    rgba_image,
                ).convert("RGB")

            else:
                image = image.convert("RGB")

            image.thumbnail(
                (511, 511),
                Image.Resampling.LANCZOS,
            )

            output = io.BytesIO()

            image.save(
                output,
                format="JPEG",
                quality=90,
                optimize=True,
            )

            return output.getvalue()

    except Exception as exc:
        raise RuntimeError(
            "Gagal menyiapkan foto referensi "
            f"untuk Cloudflare: {str(exc)}"
        ) from exc


# =========================================================
# CLOUDFLARE IMAGE PROMPT
# =========================================================

def _build_cloudflare_prompt(
    original_prompt: str = "",
) -> str:

    def extract_section(
        source: str,
        heading: str,
    ) -> str:

        pattern = (
            rf"^{re.escape(heading)}:\s*\n"
            rf"(.*?)"
            rf"(?=^[A-Z][A-Z _-]*:\s*$|\Z)"
        )

        match = re.search(
            pattern,
            source,
            flags=re.MULTILINE | re.DOTALL,
        )

        if not match:
            return ""

        return re.sub(
            r"\s+",
            " ",
            match.group(1),
        ).strip()[:700]

    sections = {
        "Product": extract_section(
            original_prompt,
            "PRODUCT",
        ),
        "Creative concept": extract_section(
            original_prompt,
            "CREATIVE CONCEPT",
        ),
        "Art direction": extract_section(
            original_prompt,
            "ART DIRECTION",
        ),
        "Composition": extract_section(
            original_prompt,
            "OBJECT COMPOSITION",
        ),
        "Environment": extract_section(
            original_prompt,
            "BACKGROUND",
        ),
        "Lighting": extract_section(
            original_prompt,
            "LIGHTING",
        ),
        "Camera angle": extract_section(
            original_prompt,
            "CAMERA ANGLE",
        ),
        "Color direction": extract_section(
            original_prompt,
            "COLOR DIRECTION",
        ),
        "Additional direction": extract_section(
            original_prompt,
            "ADDITIONAL VISUAL DIRECTION",
        ),
    }

    creative_direction = "\n".join(
        f"{key}: {value}"
        for key, value in sections.items()
        if value
    )

    return f"""
Create one high-quality, realistic commercial product photograph.

PRODUCT IDENTITY:
Use the attached reference image as the primary source
for the physical identity of the product.

Preserve the product's recognizable shape, proportions,
colors, materials, surface texture, construction,
and visible details.

Do not replace the product with another product.
Do not invent product features or accessories.

CREATIVE ART DIRECTION:
{creative_direction}

PHOTOGRAPHY QUALITY:
Create a visually rich and professionally art-directed
commercial photograph.

Use realistic environmental details, natural depth,
balanced composition, believable shadows,
professional lighting, and realistic reflections.

The product must remain clearly recognizable
and be the main subject of the image.

Create a new photographic environment based on
the creative direction above.

The final result must look like a real commercial
product campaign photograph, not a graphic design template.

Generate one complete image filling the entire canvas.
""".strip()


# =========================================================
# CLOUDFLARE IMAGE GENERATION
# =========================================================

def generate_cloudflare_image(
    prompt: str,
    aspect_ratio: str = "1:1",
    reference_image_bytes: bytes | None = None,
) -> bytes | None:

    if not is_cloudflare_image_fallback_enabled():
        print("Cloudflare Image Fallback tidak aktif.")
        return None

    account_id = os.getenv("CLOUDFLARE_ACCOUNT_ID")
    api_token = os.getenv("CLOUDFLARE_API_TOKEN")

    if not account_id or not api_token:
        print(
            "Cloudflare Image Fallback gagal: "
            "Account ID atau API Token belum dikonfigurasi."
        )
        return None

    if not prompt or not prompt.strip():
        print("Cloudflare dilewati: prompt kosong.")
        return None

    endpoint = (
        "https://api.cloudflare.com/client/v4/accounts/"
        f"{account_id}/ai/run/{CLOUDFLARE_IMAGE_MODEL}"
    )

    width, height = _cloudflare_dimensions(
        aspect_ratio
    )

    cloudflare_prompt = _build_cloudflare_prompt(
        prompt
    )

    def submit_request() -> httpx.Response:

        data = {
            "prompt": cloudflare_prompt,
            "width": str(width),
            "height": str(height),
            "guidance": "4",
        }

        files = None

        if reference_image_bytes:
            reference_bytes = (
                _prepare_cloudflare_reference(
                    reference_image_bytes
                )
            )

            files = {
                "input_image_0": (
                    "product_reference.jpg",
                    reference_bytes,
                    "image/jpeg",
                )
            }

        return httpx.post(
            endpoint,
            headers={
                "Authorization": f"Bearer {api_token}",
            },
            data=data,
            files=files,
            timeout=90.0,
        )

    try:
        print(
            "Cloudflare Image Generation dimulai: "
            f"model={CLOUDFLARE_IMAGE_MODEL}, "
            f"ratio={aspect_ratio}, "
            f"reference={bool(reference_image_bytes)}"
        )

        response = submit_request()

        try:
            payload = response.json()
        except Exception:
            payload = {}

        errors = payload.get("errors") or []

        is_flagged = any(
            str(error.get("code")) == "3030"
            for error in errors
            if isinstance(error, dict)
        )

        if is_flagged:
            print(
                "Cloudflare menolak permintaan gambar "
                "dengan error 3030."
            )

            print(
                "Gambar tidak digunakan dan tidak disimpan. "
                "Periksa kesesuaian prompt dan foto referensi."
            )

            return None

        if response.status_code != 200:
            print(
                "Cloudflare HTTP error: "
                f"status={response.status_code}, "
                f"detail={response.text[:400]}"
            )
            return None

        if not payload.get("success"):
            print(
                "Cloudflare mengembalikan success=false: "
                f"{str(errors or payload)[:400]}"
            )
            return None

        result = payload.get("result") or {}
        encoded_image = result.get("image")

        if not encoded_image:
            print(
                "Cloudflare tidak mengembalikan result.image."
            )
            return None

        try:
            image_bytes = base64.b64decode(
                encoded_image,
                validate=True,
            )
        except (
            binascii.Error,
            ValueError,
        ):
            print(
                "Cloudflare mengembalikan data base64 "
                "yang tidak valid."
            )
            return None

        if not _is_valid_image_bytes(image_bytes):
            print(
                "Cloudflare menghasilkan file "
                "yang bukan gambar valid."
            )
            return None

        print(
            "Cloudflare Image Fallback berhasil: "
            f"format={_detect_image_mime_type(image_bytes)}, "
            f"size={len(image_bytes)} bytes."
        )

        return image_bytes

    except httpx.TimeoutException:
        print(
            "Cloudflare Image Fallback timeout "
            "setelah 90 detik."
        )
        return None

    except httpx.RequestError as exc:
        print(
            "Cloudflare koneksi gagal: "
            f"{str(exc)[:400]}"
        )
        return None

    except Exception as exc:
        print(
            "Cloudflare Image Fallback gagal: "
            f"{str(exc)[:400]}"
        )
        return None


# =========================================================
# GEMINI TEXT GENERATION WITH MODEL FALLBACK
# =========================================================

def generate_text(
    prompt: str,
    system_instruction: str | None = None,
    response_mime_type: str | None = None,
    image_bytes: bytes | None = None,
    image_mime_type: str = "image/jpeg",
    max_output_tokens: int | None = None,
) -> str:
    """
    Gemini Text Generation dengan retry dan model fallback.
    Maksimal dua percobaan per model secara default.
    """

    api_key = os.getenv("GEMINI_API_KEY")

    if not api_key:
        raise RuntimeError("GEMINI_API_KEY belum dikonfigurasi.")

    if not prompt or not prompt.strip():
        raise ValueError("Prompt Gemini tidak boleh kosong.")

    primary_model = get_gemini_model()
    models = [primary_model, *get_gemini_fallback_models()]

    config_kwargs = {}

    if system_instruction:
        config_kwargs["system_instruction"] = system_instruction

    if response_mime_type:
        config_kwargs["response_mime_type"] = response_mime_type

    if max_output_tokens is not None:
        config_kwargs["max_output_tokens"] = int(max_output_tokens)

    config = (
        types.GenerateContentConfig(**config_kwargs)
        if config_kwargs
        else None
    )

    contents = prompt

    if image_bytes:
        mime_type = _normalize_image_mime_type(
            image_bytes,
            image_mime_type,
        )
        contents = [
            types.Part.from_bytes(
                data=image_bytes,
                mime_type=mime_type,
            ),
            prompt,
        ]

    client = _get_gemini_client(api_key)
    errors = []

    max_attempts = max(
        1,
        min(
            int(os.getenv("GEMINI_MAX_ATTEMPTS_PER_MODEL", "2")),
            3,
        ),
    )

    retry_base_delay = max(
        1.0,
        float(os.getenv("GEMINI_RETRY_BASE_DELAY", "4")),
    )

    fallback_delay = max(
        1.0,
        float(os.getenv("GEMINI_FALLBACK_DELAY", "2")),
    )

    request_started = time.perf_counter()

    for model_index, model in enumerate(models):
        for attempt in range(max_attempts):
            try:
                attempt_started = time.perf_counter()

                print(
                    "Gemini Text Generation: "
                    f"model={model}, "
                    f"attempt={attempt + 1}/{max_attempts}, "
                    f"prompt_chars={len(prompt)}"
                )

                response = client.models.generate_content(
                    model=model,
                    contents=contents,
                    config=config,
                )

                result = (
                    getattr(response, "text", None)
                    if response
                    else None
                )

                if not result or not result.strip():
                    raise RuntimeError(
                        f"Model {model} tidak menghasilkan teks."
                    )

                elapsed = time.perf_counter() - attempt_started
                total_elapsed = time.perf_counter() - request_started

                print(
                    "Gemini berhasil: "
                    f"model={model}, "
                    f"attempt_seconds={elapsed:.2f}, "
                    f"total_seconds={total_elapsed:.2f}"
                )

                if model != primary_model:
                    print(f"Gemini fallback berhasil: {model}")

                return result.strip()

            except Exception as exc:
                error_message = str(exc)
                status_code = _get_gemini_status_code(exc)

                errors.append(
                    f"{model}: {error_message[:300]}"
                )

                print(
                    "Gemini model gagal: "
                    f"model={model}, "
                    f"status={status_code}, "
                    f"attempt={attempt + 1}/{max_attempts}, "
                    f"error={error_message[:250]}"
                )

                if not _is_retryable_gemini_error(exc):
                    raise RuntimeError(
                        "Gemini mengalami error permanen "
                        f"pada model {model}: {error_message}"
                    ) from exc

                if attempt < max_attempts - 1:
                    delay = _get_gemini_retry_delay(
                        exc=exc,
                        attempt=attempt,
                        base_delay=retry_base_delay,
                    )

                    print(
                        "Gemini mengalami gangguan sementara. "
                        f"Retry dalam {delay:.1f} detik."
                    )
                    time.sleep(delay)

        if model_index < len(models) - 1:
            next_model = models[model_index + 1]
            delay = fallback_delay + random.uniform(0.5, 1.5)

            print(
                f"Model {model} gagal. "
                f"Beralih ke {next_model} "
                f"setelah {delay:.1f} detik."
            )
            time.sleep(delay)

    error_summary = "\n".join(errors)

    raise RuntimeError(
        "Semua model Gemini gagal menghasilkan respons. "
        "Layanan mungkin sedang mengalami gangguan sementara "
        "atau batas penggunaan API tercapai.\n"
        f"Detail:\n{error_summary}"
    )

# =========================================================
# GEMINI JSON GENERATION
# =========================================================

def generate_json(
    prompt: str,
    system_instruction: str | None = None,
    image_bytes: bytes | None = None,
    image_mime_type: str = "image/jpeg",
    max_output_tokens: int | None = None,
) -> dict | list:

    raw = generate_text(
        prompt=prompt,
        system_instruction=system_instruction,
        response_mime_type="application/json",
        image_bytes=image_bytes,
        image_mime_type=image_mime_type,
        max_output_tokens=max_output_tokens,
    )

    cleaned = _strip_markdown_fences(raw)

    try:
        result = json.loads(cleaned)

    except json.JSONDecodeError as exc:
        raise RuntimeError(
            "Gemini menghasilkan format JSON "
            f"yang tidak valid: {str(exc)}"
        ) from exc

    if not isinstance(result, (dict, list)):
        raise RuntimeError(
            "Respons JSON Gemini harus berupa object "
            "atau array."
        )

    return result

# =========================================================
# GEMINI IMAGE GENERATION + CLOUDFLARE FALLBACK
# =========================================================

def generate_image(
    prompt: str,
    aspect_ratio: str = "1:1",
    reference_image_bytes: bytes | None = None,
    reference_image_mime_type: str = "image/jpeg",
) -> bytes | None:
    """
    IMAGE GENERATION PROVIDER:

    1. Gemini Image sebagai generator utama.
    2. Cloudflare FLUX.2 Klein 9B sebagai fallback.

    Cloudflare dicoba ketika:
    - Gemini terkena error kuota 429.
    - Gemini mengalami error 503.
    - Gemini Image Gen dinonaktifkan.
    - Gemini tidak menghasilkan data gambar valid.
    - Gemini masih dalam cooldown.
    """

    global _IMAGE_GEN_QUOTA_DISABLED_UNTIL

    if not prompt or not prompt.strip():
        print(
            "Image Generation dilewati: prompt kosong."
        )
        return None

    safe_ratio = (
        aspect_ratio
        if aspect_ratio in SUPPORTED_ASPECT_RATIOS
        else "1:1"
    )

    reference_mime_type = reference_image_mime_type

    if reference_image_bytes:
        try:
            reference_mime_type = (
                _normalize_image_mime_type(
                    reference_image_bytes,
                    reference_image_mime_type,
                )
            )

        except Exception as exc:
            print(
                "Foto referensi produk tidak valid: "
                f"{str(exc)}"
            )
            return None

    def run_cloudflare_fallback(
        reason: str,
    ) -> bytes | None:

        print(
            "Mengaktifkan Cloudflare Image Fallback. "
            f"Alasan: {reason}"
        )

        return generate_cloudflare_image(
            prompt=prompt,
            aspect_ratio=safe_ratio,
            reference_image_bytes=reference_image_bytes,
        )

    # Gemini Image dinonaktifkan.
    if not is_gemini_image_gen_enabled():
        print(
            "Gemini Image Gen tidak aktif. "
            "Mencoba Cloudflare."
        )

        return run_cloudflare_fallback(
            "Gemini Image Gen dinonaktifkan."
        )

    # Gemini Image masih dalam cooldown.
    if time.time() < _IMAGE_GEN_QUOTA_DISABLED_UNTIL:
        print(
            "Gemini Image Gen masih dalam cooldown. "
            "Mencoba Cloudflare."
        )

        return run_cloudflare_fallback(
            "Gemini masih dalam cooldown."
        )

    api_key = os.getenv("GEMINI_API_KEY")

    if not api_key:
        print(
            "GEMINI_API_KEY belum dikonfigurasi. "
            "Mencoba Cloudflare."
        )

        return run_cloudflare_fallback(
            "GEMINI_API_KEY tidak tersedia."
        )

    model = get_gemini_image_model()

    try:
        client = _get_gemini_client(api_key)

        config_kwargs = {
            "response_modalities": ["IMAGE"],
        }

        image_config_cls = getattr(
            types,
            "ImageConfig",
            None,
        )

        if image_config_cls is not None:
            config_kwargs["image_config"] = (
                image_config_cls(
                    aspect_ratio=safe_ratio,
                )
            )

        config = types.GenerateContentConfig(
            **config_kwargs,
        )

        contents = prompt

        if reference_image_bytes:
            contents = [
                types.Part.from_bytes(
                    data=reference_image_bytes,
                    mime_type=reference_mime_type,
                ),
                prompt,
            ]

        print(
            "Memulai Gemini Image Generation: "
            f"model={model}, ratio={safe_ratio}"
        )

        response = client.models.generate_content(
            model=model,
            contents=contents,
            config=config,
        )

        image_bytes = _extract_image_bytes(
            response
        )

        if image_bytes:
            print(
                "Gemini Image Gen berhasil: "
                f"model={model}, "
                f"format={_detect_image_mime_type(image_bytes)}, "
                f"size={len(image_bytes)} bytes."
            )

            return image_bytes

        print(
            f"Gemini Image Gen ({model}) tidak "
            "menghasilkan data gambar valid."
        )

        return run_cloudflare_fallback(
            "Gemini tidak menghasilkan gambar valid."
        )

    except Exception as exc:

        error_message = str(exc)

        is_quota_error = (
            "429" in error_message
            or "RESOURCE_EXHAUSTED" in error_message
            or "quota" in error_message.lower()
            or "rate limit" in error_message.lower()
        )

        is_temporary_error = (
            _is_retryable_gemini_error(exc)
        )

        if is_quota_error or is_temporary_error:

            _IMAGE_GEN_QUOTA_DISABLED_UNTIL = (
                time.time() + 300
            )

            print(
                f"Gemini Image Gen ({model}) mengalami "
                "gangguan sementara atau batas kuota. "
                "Cooldown lokal selama 5 menit. "
                f"Detail: {error_message[:300]}"
            )

            return run_cloudflare_fallback(
                "Gemini mengalami gangguan sementara "
                "atau error kuota."
            )

        print(
            f"Gemini Image Gen ({model}) gagal. "
            f"Detail: {error_message[:300]}"
        )

        return None