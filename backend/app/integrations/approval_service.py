
import os
from uuid import UUID

from app.services.database import db


def process_approval(
    callback_data: str,
    telegram_user_id: str,
    telegram_username: str | None = None
) -> dict:

    allowed_user_id = os.getenv("TELEGRAM_ALLOWED_USER_ID")

    # 1. Verifikasi identitas Telegram
    if not allowed_user_id:
        return {
            "success": False,
            "message": "Approval belum dikonfigurasi."
        }

    if str(telegram_user_id) != str(allowed_user_id):
        return {
            "success": False,
            "message": "Akses approval ditolak."
        }

    # 2. Validasi callback
    try:
        decision, job_id = callback_data.split(":", 1)

        if decision not in ("approve", "reject"):
            raise ValueError("Keputusan tidak valid.")

        job_id = str(UUID(job_id))

    except (ValueError, AttributeError):
        return {
            "success": False,
            "message": "Data approval tidak valid."
        }

    final_status = (
        "approved" if decision == "approve" else "rejected"
    )

    # 3. Proses atomik melalui Supabase RPC
    try:
        client = db()

        response = client.rpc(
            "process_telegram_approval",
            {
                "p_job_id": job_id,
                "p_decision": final_status,
                "p_user_id": str(telegram_user_id),
                "p_username": telegram_username
            }
        ).execute()

        result = response.data

        if isinstance(result, list) and result:
            result = result[0]

        if not isinstance(result, dict):
            return {
                "success": False,
                "message": "Respons approval tidak valid."
            }

        return result

    except Exception:
        return {
            "success": False,
            "message": "Gagal menyimpan keputusan approval."
        }
