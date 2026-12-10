
import os

from dotenv import load_dotenv
from supabase import create_client, Client

load_dotenv()


def db() -> Client:
    url = os.getenv("SUPABASE_URL")
    key = os.getenv("SUPABASE_SERVICE_ROLE_KEY")

    if not url or not key:
        raise RuntimeError(
            "SUPABASE_URL atau SUPABASE_SERVICE_ROLE_KEY belum tersedia."
        )

    if not key.startswith("eyJ"):
        raise RuntimeError("Format service role key tidak sesuai.")

    return create_client(url, key)
