
import base64
import binascii
import json
import os
import re
import time

from dotenv import load_dotenv
from google import genai
from google.genai import types

load_dotenv()


DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"
DEFAULT_GEMINI_IMAGE_MODEL = "gemini-2.5-flash-image"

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


def get_gemini_model() -> str:
    return (
        os.getenv("GEMINI_MODEL")
        or DEFAULT_GEMINI_MODEL
    )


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
    Jika tidak terdeteksi, gunakan MIME type yang diberikan.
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

    Mendukung:
    - inline_data.data berupa bytes.
    - inline_data.data berupa base64 string.
    - response.candidates.
    - response.parts sebagai fallback.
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


def generate_text(
    prompt: str,
    system_instruction: str | None = None,
    response_mime_type: str | None = None,
    image_bytes: bytes | None = None,
    image_mime_type: str = "image/jpeg",
) -> str:
    api_key = os.getenv("GEMINI_API_KEY")
    model = get_gemini_model()

    if not api_key:
        raise RuntimeError(
            "GEMINI_API_KEY belum dikonfigurasi."
        )

    if not prompt or not prompt.strip():
        raise ValueError(
            "Prompt Gemini tidak boleh kosong."
        )

    try:
        client = genai.Client(
            api_key=api_key,
            http_options=types.HttpOptions(
                retry_options=types.HttpRetryOptions(
                    attempts=5,
                    initial_delay=1.0,
                    max_delay=20.0,
                    exp_base=2.0,
                    jitter=1.0,
                )
            ),
        )

        config_kwargs = {}

        if system_instruction:
            config_kwargs["system_instruction"] = (
                system_instruction
            )

        if response_mime_type:
            config_kwargs["response_mime_type"] = (
                response_mime_type
            )

        config = (
            types.GenerateContentConfig(
                **config_kwargs
            )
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
                "Gemini tidak menghasilkan teks."
            )

        return result.strip()

    except Exception as e:
        raise RuntimeError(
            "Gagal menghasilkan respons Gemini: "
            f"{str(e)}"
        ) from e


def generate_json(
    prompt: str,
    system_instruction: str | None = None,
    image_bytes: bytes | None = None,
    image_mime_type: str = "image/jpeg",
) -> dict | list:
    raw = generate_text(
        prompt=prompt,
        system_instruction=system_instruction,
        response_mime_type="application/json",
        image_bytes=image_bytes,
        image_mime_type=image_mime_type,
    )

    cleaned = _strip_markdown_fences(raw)

    try:
        result = json.loads(cleaned)

    except json.JSONDecodeError as e:
        raise RuntimeError(
            "Gemini menghasilkan format JSON "
            f"yang tidak valid: {str(e)}"
        ) from e

    if not isinstance(result, (dict, list)):
        raise RuntimeError(
            "Respons JSON Gemini harus berupa object "
            "atau array."
        )

    return result


def generate_image(
    prompt: str,
    aspect_ratio: str = "1:1",
    reference_image_bytes: bytes | None = None,
    reference_image_mime_type: str = "image/jpeg",
) -> bytes | None:
    """
    Menghasilkan gambar menggunakan Gemini Image.

    reference_image_bytes:
        Foto produk asli sebagai referensi visual.

    reference_image_mime_type:
        MIME type foto referensi.

    Mengembalikan:
        Bytes gambar valid jika berhasil.
        None jika image generation dinonaktifkan,
        kuota dibatasi, atau Gemini gagal menghasilkan gambar.
    """

    global _IMAGE_GEN_QUOTA_DISABLED_UNTIL

    if not prompt or not prompt.strip():
        print(
            "Gemini Image Gen dilewati: prompt kosong."
        )
        return None

    if not is_gemini_image_gen_enabled():
        print(
            "Gemini Image Gen tidak aktif. "
            "Periksa ENABLE_GEMINI_IMAGE_GEN."
        )
        return None

    if time.time() < _IMAGE_GEN_QUOTA_DISABLED_UNTIL:
        print(
            "Gemini Image Gen masih dalam masa cooldown kuota."
        )
        return None

    api_key = os.getenv("GEMINI_API_KEY")

    if not api_key:
        print(
            "Gemini Image Gen gagal: "
            "GEMINI_API_KEY belum dikonfigurasi."
        )
        return None

    model = get_gemini_image_model()

    safe_ratio = (
        aspect_ratio
        if aspect_ratio in SUPPORTED_ASPECT_RATIOS
        else "1:1"
    )

    try:
        client = genai.Client(
            api_key=api_key,
        )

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
            reference_mime_type = (
                _normalize_image_mime_type(
                    reference_image_bytes,
                    reference_image_mime_type,
                )
            )

            contents = [
                types.Part.from_bytes(
                    data=reference_image_bytes,
                    mime_type=reference_mime_type,
                ),
                prompt,
            ]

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
                f"Gemini Image Gen berhasil: "
                f"model={model}, "
                f"format={_detect_image_mime_type(image_bytes)}, "
                f"size={len(image_bytes)} bytes."
            )

            return image_bytes

        print(
            f"Gemini Image Gen ({model}) tidak "
            "menghasilkan data gambar yang valid."
        )

        candidates = (
            getattr(response, "candidates", None)
            or []
        )

        for candidate in candidates:
            finish_reason = getattr(
                candidate,
                "finish_reason",
                None,
            )

            if finish_reason:
                print(
                    "Gemini Image Gen finish reason: "
                    f"{finish_reason}"
                )

        return None

    except Exception as e:
        error_message = str(e)

        is_quota_error = (
            "429" in error_message
            or "RESOURCE_EXHAUSTED" in error_message
            or "quota" in error_message.lower()
            or "rate limit" in error_message.lower()
        )

        if is_quota_error:
            _IMAGE_GEN_QUOTA_DISABLED_UNTIL = (
                time.time() + 300
            )

            print(
                f"Gemini Image Gen ({model}) terkena "
                "batas kuota. Image generation "
                "dinonaktifkan sementara selama 5 menit. "
                f"Detail: {error_message[:300]}"
            )

        else:
            print(
                f"Gemini Image Gen ({model}) gagal. "
                f"Detail: {error_message[:300]}"
            )

        return None
