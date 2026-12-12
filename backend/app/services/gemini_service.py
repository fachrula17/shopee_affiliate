import json
import os
import re
import time

from dotenv import load_dotenv
from google import genai
from google.genai import types

load_dotenv()

DEFAULT_GEMINI_MODEL = "gemini-2.5-flash"


def get_gemini_model() -> str:
    return os.getenv("GEMINI_MODEL") or DEFAULT_GEMINI_MODEL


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
) -> str:
    """
    Layanan Gemini terpusat untuk seluruh AI Agent.
    Menggunakan model yang ditentukan di backend/.env.
    """

    api_key = os.getenv("GEMINI_API_KEY")
    model = get_gemini_model()

    if not api_key:
        raise RuntimeError(
            "GEMINI_API_KEY belum dikonfigurasi."
        )

    try:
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

        response = None

        for attempt in range(3):
            try:
                response = client.models.generate_content(
                    model=model,
                    contents=prompt,
                    config=config
                )
                break

            except Exception as e:
                error_message = str(e)

                is_temporary_error = (
                    "503" in error_message
                    or "429" in error_message
                    or "UNAVAILABLE" in error_message
                )

                if not is_temporary_error or attempt == 2:
                    raise

                wait_seconds = 2 ** (attempt + 1)

                print(
                    f"Gemini sedang sibuk. "
                    f"Mencoba ulang dalam {wait_seconds} detik..."
                )

                time.sleep(wait_seconds)

        result = response.text if response else None

        if not result:
            raise RuntimeError(
                "Gemini tidak menghasilkan teks."
            )

        return result.strip()

    except Exception as e:
        raise RuntimeError(
            f"Gagal menghasilkan respons Gemini: {str(e)}"
        ) from e


def generate_json(
    prompt: str,
    system_instruction: str | None = None,
) -> dict | list:
    raw = generate_text(
        prompt=prompt,
        system_instruction=system_instruction,
        response_mime_type="application/json",
    )
    cleaned = _strip_markdown_fences(raw)
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError as e:
        raise RuntimeError(
            f"Gemini menghasilkan format JSON yang tidak valid: {str(e)}"
        ) from e
