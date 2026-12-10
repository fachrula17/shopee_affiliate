
import os

from dotenv import load_dotenv
from google import genai
from google.genai import types

load_dotenv()


def generate_text(
    prompt: str,
    system_instruction: str | None = None
) -> str:
    """
    Layanan Gemini terpusat untuk seluruh AI Agent.
    Menggunakan model yang ditentukan di backend/.env.
    """

    api_key = os.getenv("GEMINI_API_KEY")
    model = os.getenv(
        "GEMINI_MODEL",
        "gemini-3.1-flash-lite"
    )

    if not api_key:
        raise RuntimeError(
            "GEMINI_API_KEY belum dikonfigurasi."
        )

    try:
        client = genai.Client(api_key=api_key)

        config = None

        if system_instruction:
            config = types.GenerateContentConfig(
                system_instruction=system_instruction
            )

        
        import time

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

        result = response.text

        if not result:
            raise RuntimeError(
                "Gemini tidak menghasilkan teks."
            )

        return result.strip()

    except Exception as e:
        raise RuntimeError(
            f"Gagal menghasilkan respons Gemini: {str(e)}"
        ) from e
