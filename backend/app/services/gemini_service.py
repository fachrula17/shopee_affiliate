import base64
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


def get_gemini_model() -> str:
    return os.getenv("GEMINI_MODEL") or DEFAULT_GEMINI_MODEL


def get_gemini_image_model() -> str:
    return os.getenv("GEMINI_IMAGE_MODEL") or DEFAULT_GEMINI_IMAGE_MODEL


def is_gemini_image_gen_enabled() -> bool:
    return os.getenv("ENABLE_GEMINI_IMAGE_GEN", "false").strip().lower() in (
        "1",
        "true",
        "yes",
    )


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



def generate_text(
    prompt: str,
    system_instruction: str | None = None,
    response_mime_type: str | None = None,
    image_bytes: bytes | None = None,
    image_mime_type: str = "image/jpeg",
) -> str:
    """
    Layanan Gemini terpusat untuk seluruh AI Agent.
    Retry otomatis untuk error sementara dari Gemini.
    """

    api_key = os.getenv("GEMINI_API_KEY")
    model = get_gemini_model()

    if not api_key:
        raise RuntimeError("GEMINI_API_KEY belum dikonfigurasi.")

    client = genai.Client(api_key=api_key)

    config_kwargs = {}

    if system_instruction:
        config_kwargs["system_instruction"] = system_instruction

    if response_mime_type:
        config_kwargs["response_mime_type"] = response_mime_type

    config = (
        types.GenerateContentConfig(**config_kwargs)
        if config_kwargs
        else None
    )

    contents: str | list = prompt

    if image_bytes:
        contents = [
            types.Part.from_bytes(
                data=image_bytes,
                mime_type=image_mime_type,
            ),
            prompt,
        ]

    max_attempts = 4

    retryable_errors = (
        "408",
        "429",
        "500",
        "502",
        "503",
        "504",
        "UNAVAILABLE",
        "RESOURCE_EXHAUSTED",
        "INTERNAL",
        "DEADLINE_EXCEEDED",
    )

    last_error = None

    for attempt in range(max_attempts):
        try:
            response = client.models.generate_content(
                model=model,
                contents=contents,
                config=config,
            )

            result = response.text if response else None

            if not result or not result.strip():
                raise RuntimeError(
                    "Gemini tidak menghasilkan teks."
                )

            return result.strip()

        except Exception as e:
            last_error = e
            error_message = str(e).upper()

            is_temporary_error = any(
                code in error_message
                for code in retryable_errors
            )

            if not is_temporary_error or attempt == max_attempts - 1:
                break

            import random

            wait_seconds = min(2 ** (attempt + 1), 20)
            wait_seconds += random.uniform(0, 1)

            print(
                f"Gemini mengalami gangguan sementara "
                f"({error_message[:120]}). "
                f"Percobaan {attempt + 2}/{max_attempts} "
                f"dalam {wait_seconds:.1f} detik."
            )

            time.sleep(wait_seconds)

    raise RuntimeError(
        f"Gagal menghasilkan respons Gemini: {str(last_error)}"
    ) from last_error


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
        return json.loads(cleaned)
    except json.JSONDecodeError as e:
        raise RuntimeError(
            f"Gemini menghasilkan format JSON yang tidak valid: {str(e)}"
        ) from e


def generate_image(
    prompt: str,
    aspect_ratio: str = "1:1",
) -> bytes | None:
    """
    Menghasilkan gambar latar/visual menggunakan model gambar Gemini jika diaktifkan.
    Mengembalikan None secara aman jika fitur nonaktif atau kuota/billing tidak tersedia.
    """
    global _IMAGE_GEN_QUOTA_DISABLED_UNTIL

    if not prompt or not is_gemini_image_gen_enabled():
        return None

    if time.time() < _IMAGE_GEN_QUOTA_DISABLED_UNTIL:
        return None

    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        return None

    model = get_gemini_image_model()
    allowed_ratios = {"1:1", "3:4", "4:3", "9:16", "16:9", "4:5", "5:4"}
    safe_ratio = aspect_ratio if aspect_ratio in allowed_ratios else "1:1"

    try:
        client = genai.Client(api_key=api_key)
        config_kwargs: dict = {"response_modalities": ["IMAGE"]}
        image_config_cls = getattr(types, "ImageConfig", None)
        if image_config_cls is not None:
            config_kwargs["image_config"] = image_config_cls(
                aspect_ratio=safe_ratio
            )

        response = client.models.generate_content(
            model=model,
            contents=prompt,
            config=types.GenerateContentConfig(**config_kwargs),
        )

        candidates = getattr(response, "candidates", None) or []
        for candidate in candidates:
            content = getattr(candidate, "content", None)
            parts = getattr(content, "parts", None) or []
            for part in parts:
                inline_data = getattr(part, "inline_data", None)
                if inline_data and getattr(inline_data, "data", None):
                    raw_data = inline_data.data
                    if isinstance(raw_data, bytes):
                        return raw_data
                    if isinstance(raw_data, str):
                        return base64.b64decode(raw_data)
        return None

    except Exception as e:
        error_message = str(e)
        if (
            "429" in error_message
            or "RESOURCE_EXHAUSTED" in error_message
            or "quota" in error_message.lower()
        ):
            _IMAGE_GEN_QUOTA_DISABLED_UNTIL = time.time() + 300
            print(
                f"Gemini Image Gen ({model}) dilewati sementara karena limit kuota "
                f"(fallback ke renderer kreatif lokal): {error_message[:180]}"
            )
        else:
            print(
                f"Gemini Image Gen ({model}) gagal, fallback ke renderer kreatif lokal: "
                f"{error_message[:180]}"
            )
        return None
