
from datetime import datetime, timezone
from uuid import UUID

from fastapi import HTTPException

from app.services.database import db
from app.services.token_encryption import encrypt_token, decrypt_token


SUPPORTED_PLATFORMS = {
    "threads",
    "instagram",
    "facebook"
}


def save_social_account(
    platform: str,
    access_token: str,
    account_label: str = None,
    expires_at: datetime = None
):
    if platform not in SUPPORTED_PLATFORMS:
        raise HTTPException(
            status_code=400,
            detail="Platform tidak didukung."
        )

    if not access_token:
        raise HTTPException(
            status_code=400,
            detail="Access token wajib diisi."
        )

    encrypted_token = encrypt_token(access_token)

    client = db()

    response = (
        client.table("social_accounts")
        .insert({
            "platform": platform,
            "account_label": account_label,
            "connection_status": "connected",
            "encrypted_access_token": encrypted_token,
            "token_expires_at": (
                expires_at.isoformat() if expires_at else None
            )
        })
        .execute()
    )

    if not response.data:
        raise HTTPException(
            status_code=500,
            detail="Gagal menyimpan akun sosial media."
        )

    account = response.data[0]

    account.pop("encrypted_access_token", None)

    return account


def get_social_accounts():
    client = db()

    response = (
        client.table("social_accounts")
        .select(
            "id, platform, account_label, connection_status, "
            "token_expires_at, created_at"
        )
        .order("created_at", desc=True)
        .execute()
    )

    return response.data or []


def get_social_access_token(account_id: str):
    try:
        UUID(account_id)
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail="ID akun tidak valid."
        )

    client = db()

    response = (
        client.table("social_accounts")
        .select("encrypted_access_token, connection_status")
        .eq("id", account_id)
        .limit(1)
        .execute()
    )

    if not response.data:
        raise HTTPException(
            status_code=404,
            detail="Akun sosial media tidak ditemukan."
        )

    account = response.data[0]

    if account["connection_status"] != "connected":
        raise HTTPException(
            status_code=400,
            detail="Akun sosial media tidak aktif."
        )

    encrypted_token = account.get("encrypted_access_token")

    if not encrypted_token:
        raise HTTPException(
            status_code=404,
            detail="Access token tidak tersedia."
        )

    return decrypt_token(encrypted_token)

def get_social_account_by_id(account_id: str):
    try:
        UUID(account_id)
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail="ID akun tidak valid."
        )

    client = db()

    response = (
        client.table("social_accounts")
        .select(
            "id, platform, account_label, connection_status, "
            "token_expires_at, created_at"
        )
        .eq("id", account_id)
        .limit(1)
        .execute()
    )

    if not response.data:
        raise HTTPException(
            status_code=404,
            detail="Akun sosial media tidak ditemukan."
        )

    return response.data[0]