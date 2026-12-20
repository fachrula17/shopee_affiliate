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
    "image/jpeg", "image/png", "image/webp", "image/gif",
}
SUPPORTED_ASPECT_RATIOS = {
    "1:1", "3:4", "4:3", "9:16", "16:9", "4:5", "5:4",
}

# Routing default. Semua nilai dapat dioverride melalui environment Vercel.
# Fallback dibatasi maksimal tiga model berbeda per agent.
AGENT_MODEL_DEFAULTS = {
    "research": (
        "gemini-4-hydrogen",
        ["gemini-3.6-flash", "gemini-3.5-flash-lite", "gemini-3.1-flash-lite"],
    ),
    "content_analyze": (
        "gemini-4-hydrogen",
        ["gemini-3.6-flash", "gemini-3.5-flash-lite", "gemini-3.1-flash-lite"],
    ),
    "copywriter": (
        "gemini-3.5-flash-lite",
        ["gemini-3.1-flash-lite", "gemini-3.6-flash", "gemini-4-hydrogen"],
    ),
    "design": (
        "gemini-3.1-flash-lite",
        ["gemini-3.5-flash-lite", "gemini-3.6-flash", "gemini-4-hydrogen"],
    ),
    "video": (
        "gemini-3.1-flash-lite",
        ["gemini-3.5-flash-lite", "gemini-3.6-flash", "gemini-4-hydrogen"],
    ),
    "quality": (
        "gemini-4-hydrogen",
        ["gemini-3.6-flash", "gemini-3.5-flash-lite", "gemini-3.1-flash-lite"],
    ),
}

# Publishing tidak membutuhkan model AI. Nama agent lain yang tidak dikenal
# tetap menggunakan konfigurasi global lama agar kompatibel.


def _normalize_agent(agent: str | None) -> str | None:
    if not agent:
        return None
    normalized = re.sub(r"[^a-z0-9]+", "_", str(agent).strip().lower()).strip("_")
    aliases = {
        "content_analyzer": "content_analyze",
        "content_analysis": "content_analyze",
        "design_agent": "design",
        "video_agent": "video",
        "research_agent": "research",
        "copywriter_agent": "copywriter",
        "quality_agent": "quality",
    }
    return aliases.get(normalized, normalized)


def _env_model_list(value: str) -> list[str]:
    return list(dict.fromkeys(
        item.strip() for item in (value or "").split(",") if item.strip()
    ))


def get_gemini_model(agent: str | None = None) -> str:
    agent_key = _normalize_agent(agent)
    if agent_key in AGENT_MODEL_DEFAULTS:
        default_model = AGENT_MODEL_DEFAULTS[agent_key][0]
        return (
            os.getenv(f"GEMINI_MODEL_{agent_key.upper()}")
            or default_model
        )
    return os.getenv("GEMINI_MODEL") or DEFAULT_GEMINI_MODEL


def get_gemini_fallback_models(agent: str | None = None) -> list[str]:
    agent_key = _normalize_agent(agent)
    if agent_key in AGENT_MODEL_DEFAULTS:
        default_models = AGENT_MODEL_DEFAULTS[agent_key][1]
        configured = os.getenv(f"GEMINI_FALLBACK_MODELS_{agent_key.upper()}")
        if configured is None:
            configured = ",".join(default_models)
    else:
        configured = os.getenv("GEMINI_FALLBACK_MODELS", "gemini-3.1-flash-lite")

    primary = get_gemini_model(agent_key)
    return [
        model for model in _env_model_list(configured)
        if model != primary
    ][:3]


def get_gemini_models(agent: str | None = None) -> list[str]:
    primary = get_gemini_model(agent)
    return list(dict.fromkeys([primary, *get_gemini_fallback_models(agent)]))


def get_gemini_image_model() -> str:
    return os.getenv("GEMINI_IMAGE_MODEL") or DEFAULT_GEMINI_IMAGE_MODEL


def is_gemini_image_gen_enabled() -> bool:
    return os.getenv("ENABLE_GEMINI_IMAGE_GEN", "false").strip().lower() in {
        "1", "true", "yes",
    }


def _get_gemini_status_code(exc: Exception) -> int | None:
    match = re.search(r"\b(429|500|502|503|504)\b", str(exc))
    return int(match.group(1)) if match else None


def _is_retryable_gemini_error(exc: Exception) -> bool:
    status_code = _get_gemini_status_code(exc)
    if status_code in {429, 500, 502, 503, 504}:
        return True
    message = str(exc).lower()
    return any(signal in message for signal in (
        "unavailable", "high demand", "resource_exhausted", "rate limit",
        "deadline exceeded", "timeout", "temporarily", "connection reset",
        "connection error", "server disconnected", "network error",
    ))


def _is_daily_quota_error(exc: Exception) -> bool:
    message = str(exc).lower()
    return (
        _get_gemini_status_code(exc) == 429
        and any(term in message for term in (
            "per_day", "per day", "daily", "requests_per_day",
            "quota exceeded", "quota_exceeded",
        ))
    )


def _get_gemini_retry_delay(
    exc: Exception, attempt: int, base_delay: float, max_delay: float = 20.0,
) -> float:
    status_code = _get_gemini_status_code(exc)
    if status_code == 429:
        base = max(base_delay, 8.0)
    elif status_code == 503:
        base = max(base_delay, 4.0)
    else:
        base = base_delay
    return min(base * (2 ** attempt) + random.uniform(0.5, 2.0), max_delay)


def _get_gemini_client(api_key: str):
    return genai.Client(
        api_key=api_key,
        http_options=types.HttpOptions(
            retry_options=types.HttpRetryOptions(attempts=1)
        ),
    )


# ------------------------- Cloudflare configuration -------------------------

def is_cloudflare_image_fallback_enabled() -> bool:
    return os.getenv("ENABLE_CLOUDFLARE_IMAGE_FALLBACK", "false").strip().lower() in {
        "1", "true", "yes",
    }


def _cloudflare_dimensions(aspect_ratio: str) -> tuple[int, int]:
    dimensions = {
        "1:1": (1024, 1024), "3:4": (768, 1024), "4:3": (1024, 768),
        "9:16": (576, 1024), "16:9": (1024, 576), "4:5": (819, 1024),
        "5:4": (1024, 819),
    }
    return dimensions.get(aspect_ratio, (1024, 1024))


# ------------------------------ Image utilities ----------------------------

def _strip_markdown_fences(text: str) -> str:
    cleaned = text.strip()
    match = re.match(r"^```(?:json)?\s*\n?(.*?)\n?```$", cleaned, re.DOTALL | re.IGNORECASE)
    return match.group(1).strip() if match else cleaned


def _detect_image_mime_type(image_bytes: bytes) -> str | None:
    if not image_bytes:
        return None
    if image_bytes.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if image_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if len(image_bytes) >= 12 and image_bytes[:4] == b"RIFF" and image_bytes[8:12] == b"WEBP":
        return "image/webp"
    if image_bytes.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    return None


def _normalize_image_mime_type(image_bytes: bytes, declared_mime_type: str | None) -> str:
    detected = _detect_image_mime_type(image_bytes)
    if detected:
        return detected
    declared = (declared_mime_type or "").strip().lower()
    if declared in SUPPORTED_IMAGE_MIME_TYPES:
        return declared
    raise ValueError("Format gambar tidak dikenali. Gunakan JPEG, PNG, WEBP, atau GIF.")


def _is_valid_image_bytes(image_bytes: bytes | None) -> bool:
    return (
        isinstance(image_bytes, bytes)
        and len(image_bytes) >= 100
        and _detect_image_mime_type(image_bytes) is not None
    )


def _extract_image_bytes(response) -> bytes | None:
    parts_to_check = []
    for candidate in (getattr(response, "candidates", None) or []):
        content = getattr(candidate, "content", None)
        parts_to_check.extend(getattr(content, "parts", None) or [])
    if not parts_to_check:
        parts_to_check.extend(getattr(response, "parts", None) or [])

    for part in parts_to_check:
        inline_data = getattr(part, "inline_data", None)
        raw_data = getattr(inline_data, "data", None) if inline_data else None
        if isinstance(raw_data, bytes):
            image_bytes = raw_data
        elif isinstance(raw_data, bytearray):
            image_bytes = bytes(raw_data)
        elif isinstance(raw_data, str):
            try:
                image_bytes = base64.b64decode(raw_data, validate=True)
            except (binascii.Error, ValueError):
                continue
        else:
            continue
        if _is_valid_image_bytes(image_bytes):
            return image_bytes
    return None


def _prepare_cloudflare_reference(image_bytes: bytes) -> bytes:
    try:
        with Image.open(io.BytesIO(image_bytes)) as image:
            image = ImageOps.exif_transpose(image)
            if image.mode in ("RGBA", "LA") or (
                image.mode == "P" and "transparency" in image.info
            ):
                rgba = image.convert("RGBA")
                background = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
                image = Image.alpha_composite(background, rgba).convert("RGB")
            else:
                image = image.convert("RGB")
            image.thumbnail((511, 511), Image.Resampling.LANCZOS)
            output = io.BytesIO()
            image.save(output, format="JPEG", quality=90, optimize=True)
            return output.getvalue()
    except Exception as exc:
        raise RuntimeError(f"Gagal menyiapkan foto referensi untuk Cloudflare: {exc}") from exc


def _build_cloudflare_prompt(
    original_prompt: str = "",
    has_product_ref: bool = True,
    has_model_ref: bool = False,
) -> str:
    def extract_section(source: str, heading: str) -> str:
        pattern = (
            rf"^{re.escape(heading)}:\s*\n(.*?)"
            rf"(?=^[A-Z][A-Z _-]*:\s*$|\Z)"
        )
        match = re.search(pattern, source, flags=re.MULTILINE | re.DOTALL)
        return re.sub(r"\s+", " ", match.group(1)).strip()[:700] if match else ""

    section_names = {
        "Product": "PRODUCT",
        "Platform style": "PLATFORM CONCEPT",
        "Creative concept": "CREATIVE CONCEPT",
        "Art direction": "ART DIRECTION",
        "Model direction": "HUMAN MODEL DIRECTION",
        "Composition": "OBJECT COMPOSITION",
        "Environment": "BACKGROUND",
        "Lighting": "LIGHTING",
        "Camera angle": "CAMERA ANGLE",
        "Color direction": "COLOR DIRECTION",
        "Additional direction": "ADDITIONAL VISUAL DIRECTION",
    }
    creative_direction = "\n".join(
        f"{label}: {extract_section(original_prompt, heading)}"
        for label, heading in section_names.items()
        if extract_section(original_prompt, heading)
    )

    if has_product_ref and has_model_ref:
        identity_rules = """
DUAL REFERENCE IDENTITY:
- First reference image (input_image_0): the EXACT product to showcase. Preserve its recognizable shape, proportions, colors, material, and details.
- Second reference image (input_image_1): the EXACT human model person from the model folder. Keep their facial features, skin tone, hair/hijab, and natural likeness consistent, posing naturally holding, wearing, or using the product in the scene.
- Do not swap the model's face or replace the product with an unrelated item.
""".strip()
    elif has_model_ref:
        identity_rules = """
MODEL REFERENCE IDENTITY:
- Reference image (input_image_0): the EXACT human model person. Keep their natural facial features, skin tone, and hair/hijab consistent while interacting naturally with the described product.
""".strip()
    else:
        identity_rules = """
PRODUCT IDENTITY (NO HUMAN MODEL):
- Use the attached reference image as the primary source for the physical identity of the product. Preserve its recognizable shape, proportions, colors, materials, surface texture, construction, and visible details.
- Do NOT include any human person, face, or human model in the scene unless explicitly instructed otherwise.
""".strip()

    return f"""
Create one high-quality, realistic commercial lifestyle or editorial photograph.

{identity_rules}

CREATIVE ART DIRECTION:
{creative_direction}

PHOTOGRAPHY QUALITY:
- Create an authentic, professionally art-directed social media campaign photograph.
- Use realistic environmental details, natural depth, balanced composition, believable shadows, and natural lighting.
- Keep zero embedded text, zero letters, zero watermarks, and zero promotional stickers or price tags.
- Fill the entire canvas edge-to-edge without borders, cards, or frames.
""".strip()


def generate_cloudflare_image(
    prompt: str,
    aspect_ratio: str = "1:1",
    reference_image_bytes: bytes | None = None,
    model_image_bytes: bytes | None = None,
) -> bytes | None:
    if not is_cloudflare_image_fallback_enabled():
        print("Cloudflare Image Fallback tidak aktif.")
        return None
    account_id = os.getenv("CLOUDFLARE_ACCOUNT_ID")
    api_token = os.getenv("CLOUDFLARE_API_TOKEN")
    if not account_id or not api_token:
        print("Cloudflare Image Fallback gagal: Account ID atau API Token belum dikonfigurasi.")
        return None
    if not prompt or not prompt.strip():
        print("Cloudflare dilewati: prompt kosong.")
        return None

    endpoint = (
        "https://api.cloudflare.com/client/v4/accounts/"
        f"{account_id}/ai/run/{CLOUDFLARE_IMAGE_MODEL}"
    )
    width, height = _cloudflare_dimensions(aspect_ratio)
    cloudflare_prompt = _build_cloudflare_prompt(
        prompt,
        has_product_ref=bool(reference_image_bytes),
        has_model_ref=bool(model_image_bytes),
    )

    try:
        data = {"prompt": cloudflare_prompt, "width": str(width),
                "height": str(height), "guidance": "4"}
        files = {}
        ref_idx = 0
        if reference_image_bytes:
            reference_bytes = _prepare_cloudflare_reference(reference_image_bytes)
            files[f"input_image_{ref_idx}"] = ("product_reference.jpg", reference_bytes, "image/jpeg")
            ref_idx += 1
        if model_image_bytes:
            prepared_model = _prepare_cloudflare_reference(model_image_bytes)
            files[f"input_image_{ref_idx}"] = ("model_reference.jpg", prepared_model, "image/jpeg")
            ref_idx += 1
        files = files or None

        print(
            "Cloudflare Image Generation dimulai: "
            f"model={CLOUDFLARE_IMAGE_MODEL}, ratio={aspect_ratio}, "
            f"product_ref={bool(reference_image_bytes)}, model_ref={bool(model_image_bytes)}"
        )
        response = httpx.post(
            endpoint,
            headers={"Authorization": f"Bearer {api_token}"},
            data=data,
            files=files,
            timeout=90.0,
        )
        try:
            payload = response.json()
        except Exception:
            payload = {}

        errors = payload.get("errors") or []
        flagged = any(
            str(error.get("code")) == "3030"
            for error in errors if isinstance(error, dict)
        )
        if flagged:
            print("Cloudflare menolak permintaan gambar (error 3030). Periksa prompt dan foto referensi.")
            return None
        if response.status_code != 200:
            print(f"Cloudflare HTTP error: status={response.status_code}, detail={response.text[:400]}")
            return None
        if not payload.get("success"):
            print(f"Cloudflare mengembalikan success=false: {str(errors or payload)[:400]}")
            return None

        encoded_image = (payload.get("result") or {}).get("image")
        if not encoded_image:
            print("Cloudflare tidak mengembalikan result.image.")
            return None
        try:
            image_bytes = base64.b64decode(encoded_image, validate=True)
        except (binascii.Error, ValueError):
            print("Cloudflare mengembalikan data base64 yang tidak valid.")
            return None
        if not _is_valid_image_bytes(image_bytes):
            print("Cloudflare menghasilkan file yang bukan gambar valid.")
            return None
        print(
            "Cloudflare Image Fallback berhasil: "
            f"format={_detect_image_mime_type(image_bytes)}, size={len(image_bytes)} bytes."
        )
        return image_bytes
    except httpx.TimeoutException:
        print("Cloudflare Image Fallback timeout setelah 90 detik.")
        return None
    except httpx.RequestError as exc:
        print(f"Cloudflare koneksi gagal: {str(exc)[:400]}")
        return None
    except Exception as exc:
        print(f"Cloudflare Image Fallback gagal: {str(exc)[:400]}")
        return None


# -------------------------- Gemini text generation --------------------------

def _build_contents(prompt: str, image_bytes: bytes | None, image_mime_type: str):
    if not image_bytes:
        return prompt
    mime_type = _normalize_image_mime_type(image_bytes, image_mime_type)
    return [types.Part.from_bytes(data=image_bytes, mime_type=mime_type), prompt]


def _generate_text_for_models(
    prompt: str,
    models: list[str],
    system_instruction: str | None = None,
    response_mime_type: str | None = None,
    image_bytes: bytes | None = None,
    image_mime_type: str = "image/jpeg",
    max_output_tokens: int | None = None,
    max_attempts: int | None = None,
) -> tuple[str, str]:
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY belum dikonfigurasi.")
    if not prompt or not prompt.strip():
        raise ValueError("Prompt Gemini tidak boleh kosong.")
    if not models:
        raise ValueError("Daftar model Gemini kosong.")

    config_kwargs = {}
    if system_instruction:
        config_kwargs["system_instruction"] = system_instruction
    if response_mime_type:
        config_kwargs["response_mime_type"] = response_mime_type
    if max_output_tokens is not None:
        config_kwargs["max_output_tokens"] = int(max_output_tokens)
    config = types.GenerateContentConfig(**config_kwargs) if config_kwargs else None
    contents = _build_contents(prompt, image_bytes, image_mime_type)
    client = _get_gemini_client(api_key)
    errors = []

    attempts = max_attempts or max(
        1, min(int(os.getenv("GEMINI_MAX_ATTEMPTS_PER_MODEL", "2")), 3)
    )
    retry_base = max(1.0, float(os.getenv("GEMINI_RETRY_BASE_DELAY", "4")))
    fallback_delay = max(0.0, float(os.getenv("GEMINI_FALLBACK_DELAY", "1")))
    request_started = time.perf_counter()

    for model_index, model in enumerate(models):
        for attempt in range(attempts):
            attempt_started = time.perf_counter()
            try:
                print(
                    f"Gemini Text Generation: model={model}, "
                    f"attempt={attempt + 1}/{attempts}, prompt_chars={len(prompt)}"
                )
                response = client.models.generate_content(
                    model=model, contents=contents, config=config
                )
                result = getattr(response, "text", None) if response else None
                if not result or not result.strip():
                    raise RuntimeError(f"Model {model} tidak menghasilkan teks.")
                print(
                    f"Gemini berhasil: model={model}, "
                    f"attempt_seconds={time.perf_counter() - attempt_started:.2f}, "
                    f"total_seconds={time.perf_counter() - request_started:.2f}"
                )
                return result.strip(), model
            except Exception as exc:
                status = _get_gemini_status_code(exc)
                message = str(exc)
                errors.append(f"{model}: {message[:300]}")
                print(
                    f"Gemini model gagal: model={model}, status={status}, "
                    f"attempt={attempt + 1}/{attempts}, error={message[:250]}"
                )

                # Daily quota tidak akan pulih dalam beberapa detik: langsung skip.
                if _is_daily_quota_error(exc):
                    print(f"Kuota harian model {model} habis. Langsung pindah ke model berikutnya.")
                    break
                if not _is_retryable_gemini_error(exc):
                    # Error konfigurasi/model tidak valid juga tidak perlu diulang.
                    print(f"Error non-retryable pada {model}; lanjut ke fallback jika tersedia.")
                    break
                if attempt < attempts - 1:
                    delay = _get_gemini_retry_delay(exc, attempt, retry_base)
                    print(f"Retry model {model} dalam {delay:.1f} detik.")
                    time.sleep(delay)

        if model_index < len(models) - 1:
            delay = fallback_delay + random.uniform(0.2, 0.8)
            print(
                f"Model {model} gagal. Beralih ke {models[model_index + 1]} "
                f"setelah {delay:.1f} detik."
            )
            if delay:
                time.sleep(delay)

    raise RuntimeError(
        "Semua model Gemini gagal menghasilkan respons.\nDetail:\n" + "\n".join(errors)
    )


def generate_text(
    prompt: str,
    system_instruction: str | None = None,
    response_mime_type: str | None = None,
    image_bytes: bytes | None = None,
    image_mime_type: str = "image/jpeg",
    max_output_tokens: int | None = None,
    agent: str | None = None,
) -> str:
    """Generate teks memakai routing model per agent; agent opsional untuk kompatibilitas."""
    models = get_gemini_models(agent)
    result, used_model = _generate_text_for_models(
        prompt=prompt,
        models=models,
        system_instruction=system_instruction,
        response_mime_type=response_mime_type,
        image_bytes=image_bytes,
        image_mime_type=image_mime_type,
        max_output_tokens=max_output_tokens,
    )
    if used_model != models[0]:
        print(f"Gemini fallback berhasil untuk agent={agent or 'default'}: {used_model}")
    return result


# --------------------------- Gemini JSON generation -------------------------

def generate_json(
    prompt: str,
    system_instruction: str | None = None,
    image_bytes: bytes | None = None,
    image_mime_type: str = "image/jpeg",
    max_output_tokens: int | None = None,
    agent: str | None = None,
) -> dict | list:
    """
    Generate JSON. Jika suatu model mengembalikan JSON rusak, model berikutnya
    dicoba. Parameter agent opsional sehingga pemanggilan lama tetap berjalan.
    """
    models = get_gemini_models(agent)
    errors = []

    for index, model in enumerate(models):
        try:
            raw, used_model = _generate_text_for_models(
                prompt=prompt,
                models=[model],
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
                errors.append(f"{model}: JSON tidak valid: {exc}")
                print(f"Model {model} menghasilkan JSON tidak valid; mencoba fallback.")
                continue

            if not isinstance(result, (dict, list)):
                errors.append(f"{model}: respons JSON bukan object/array.")
                continue

            if index > 0:
                print(f"Gemini JSON fallback berhasil untuk agent={agent or 'default'}: {used_model}")
            return result

        except Exception as exc:
            errors.append(f"{model}: {str(exc)[:300]}")
            print(f"Gemini JSON model {model} gagal: {str(exc)[:250]}")
            continue

    raise RuntimeError(
        "Semua model Gemini gagal menghasilkan JSON yang valid. "
        "Detail:\n" + "\n".join(errors)
    )


# ---------------- Gemini image generation + Cloudflare fallback --------------

def generate_image(
    prompt: str,
    aspect_ratio: str = "1:1",
    reference_image_bytes: bytes | None = None,
    reference_image_mime_type: str = "image/jpeg",
    model_image_bytes: bytes | None = None,
    model_image_mime_type: str = "image/jpeg",
) -> bytes | None:
    """
    Gemini Image sebagai generator utama.
    Cloudflare FLUX menjadi fallback jika Gemini gagal.
    Mendukung foto referensi produk dan opsional foto model orang.
    """

    global _IMAGE_GEN_QUOTA_DISABLED_UNTIL

    if not prompt or not prompt.strip():
        print("Image Generation dilewati: prompt kosong.")
        return None

    safe_ratio = (
        aspect_ratio
        if aspect_ratio in SUPPORTED_ASPECT_RATIOS
        else "1:1"
    )

    if reference_image_bytes:
        try:
            reference_image_mime_type = (
                _normalize_image_mime_type(
                    reference_image_bytes,
                    reference_image_mime_type,
                )
            )
        except Exception as exc:
            print(
                "Foto referensi produk tidak valid: "
                f"{exc}"
            )
            return None

    if model_image_bytes:
        try:
            model_image_mime_type = (
                _normalize_image_mime_type(
                    model_image_bytes,
                    model_image_mime_type,
                )
            )
        except Exception as exc:
            print(
                "Foto referensi model tidak valid, lanjut tanpa model: "
                f"{exc}"
            )
            model_image_bytes = None

    def cloudflare_fallback(reason: str):
        print(
            "[image] Mengaktifkan Cloudflare fallback. "
            f"Alasan: {reason}"
        )

        try:
            result = generate_cloudflare_image(
                prompt=prompt,
                aspect_ratio=safe_ratio,
                reference_image_bytes=reference_image_bytes,
                model_image_bytes=model_image_bytes,
            )

            if _is_valid_image_bytes(result):
                print(
                    "[image] Cloudflare fallback berhasil: "
                    f"{len(result)} bytes."
                )
                return result

            print(
                "[image] Cloudflare fallback tidak "
                "menghasilkan gambar valid."
            )

            return None

        except Exception as exc:
            print(
                "[image] Cloudflare fallback error: "
                f"{str(exc)[:400]}"
            )
            return None

    # Gemini Image dinonaktifkan.
    if not is_gemini_image_gen_enabled():
        return cloudflare_fallback(
            "Gemini Image Gen dinonaktifkan."
        )

    # Gemini Image sedang cooldown.
    if time.time() < _IMAGE_GEN_QUOTA_DISABLED_UNTIL:
        return cloudflare_fallback(
            "Gemini Image Gen masih dalam cooldown."
        )

    api_key = os.getenv("GEMINI_API_KEY")

    if not api_key:
        return cloudflare_fallback(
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
                    aspect_ratio=safe_ratio
                )
            )

        config = types.GenerateContentConfig(
            **config_kwargs
        )

        parts_list = []
        if reference_image_bytes:
            parts_list.append(
                types.Part.from_bytes(
                    data=reference_image_bytes,
                    mime_type=reference_image_mime_type,
                )
            )
        if model_image_bytes:
            parts_list.append(
                types.Part.from_bytes(
                    data=model_image_bytes,
                    mime_type=model_image_mime_type,
                )
            )

        contents = [*parts_list, prompt] if parts_list else prompt

        print(
            "[image] Memulai Gemini Image Generation: "
            f"model={model}, ratio={safe_ratio}, "
            f"product_ref={bool(reference_image_bytes)}, "
            f"model_ref={bool(model_image_bytes)}"
        )

        response = client.models.generate_content(
            model=model,
            contents=contents,
            config=config,
        )

        image_bytes = _extract_image_bytes(response)

        if _is_valid_image_bytes(image_bytes):
            print(
                "[image] Gemini Image Gen berhasil: "
                f"model={model}, "
                f"format={_detect_image_mime_type(image_bytes)}, "
                f"size={len(image_bytes)} bytes."
            )

            return image_bytes

        print(
            "[image] Gemini tidak mengembalikan "
            "gambar yang valid."
        )

        return cloudflare_fallback(
            "Gemini tidak menghasilkan gambar valid."
        )

    except Exception as exc:
        message = str(exc)

        if _is_retryable_gemini_error(exc):
            _IMAGE_GEN_QUOTA_DISABLED_UNTIL = (
                time.time() + 300
            )

            print(
                f"[image] Gemini Image ({model}) mengalami "
                "gangguan atau batas penggunaan. "
                f"Cooldown 5 menit. Detail: {message[:300]}"
            )

        else:
            print(
                f"[image] Gemini Image ({model}) gagal. "
                f"Detail: {message[:300]}"
            )

        return cloudflare_fallback(
            f"Gemini gagal: {message[:250]}"
        )
