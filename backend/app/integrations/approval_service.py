
import os
from uuid import UUID

from dotenv import load_dotenv

from app.services.affiliate_catalog_service import (
    approve_catalog_product,
    cleanup_rejected_publishing_job,
    reject_catalog_product,
)
from app.services.database import db

load_dotenv()


def _verify_telegram_user(telegram_user_id: str) -> dict | None:
    allowed_user_id = os.getenv("TELEGRAM_ALLOWED_USER_ID")

    if not allowed_user_id:
        return {
            "success": False,
            "message": "Approval belum dikonfigurasi.",
        }

    if str(telegram_user_id) != str(allowed_user_id):
        return {
            "success": False,
            "message": "Akses approval ditolak.",
        }

    return None


def process_product_approval(
    callback_data: str,
    telegram_user_id: str,
) -> dict:
    auth_error = _verify_telegram_user(telegram_user_id)
    if auth_error:
        return auth_error

    try:
        action, catalog_id = callback_data.split(":", 1)
        if action not in ("prod_approve", "prod_reject"):
            raise ValueError("Aksi tidak valid.")
        catalog_id = str(UUID(catalog_id))
    except (ValueError, AttributeError):
        return {
            "success": False,
            "message": "Data approval produk tidak valid.",
        }

    if action == "prod_approve":
        return approve_catalog_product(catalog_id)
    return reject_catalog_product(catalog_id)


def process_approval(
    callback_data: str,
    telegram_user_id: str,
    telegram_username: str | None = None
) -> dict:

    auth_error = _verify_telegram_user(telegram_user_id)
    if auth_error:
        return auth_error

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

        if result.get("success") and final_status == "rejected":
            try:
                result["cleanup"] = cleanup_rejected_publishing_job(job_id)
            except Exception:
                pass

        return result

    except Exception:
        return {
            "success": False,
            "message": "Gagal menyimpan keputusan approval."
        }
