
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


def _parse_iso_datetime(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed
    except ValueError:
        return None


def _find_existing_account(
    client,
    platform: str,
    account_label: str | None,
    external_user_id: str | None = None,
):
    response = (
        client.table("social_accounts")
        .select("id, account_label")
        .eq("platform", platform)
        .order("created_at", desc=True)
        .execute()
    )
    rows = response.data or []

    for row in rows:
        existing_label = row.get("account_label") or ""
        if external_user_id and external_user_id in existing_label:
            return row
        if account_label and existing_label == account_label:
            return row

    return None


def save_social_account(
    platform: str,
    access_token: str,
    account_label: str = None,
    expires_at: datetime = None,
    external_user_id: str | None = None,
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

    payload = {
        "platform": platform,
        "account_label": account_label,
        "connection_status": "connected",
        "encrypted_access_token": encrypted_token,
        "token_expires_at": (
            expires_at.isoformat() if expires_at else None
        )
    }

    existing = _find_existing_account(
        client=client,
        platform=platform,
        account_label=account_label,
        external_user_id=external_user_id,
    )

    if existing:
        response = (
            client.table("social_accounts")
            .update(payload)
            .eq("id", existing["id"])
            .execute()
        )
    else:
        response = (
            client.table("social_accounts")
            .insert(payload)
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
        .select("encrypted_access_token, connection_status, token_expires_at")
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

    expires_at = _parse_iso_datetime(account.get("token_expires_at"))
    if expires_at and expires_at <= datetime.now(timezone.utc):
        raise HTTPException(
            status_code=401,
            detail="Token akun sosial media sudah kedaluwarsa. Silakan hubungkan ulang."
        )

    encrypted_token = account.get("encrypted_access_token")

    if not encrypted_token:
        raise HTTPException(
            status_code=404,
            detail="Access token tidak tersedia."
        )

    return decrypt_token(encrypted_token)


def get_connected_social_account(
    platform: str,
    account_id: str | None = None,
) -> dict:
    if platform not in SUPPORTED_PLATFORMS:
        raise HTTPException(
            status_code=400,
            detail="Platform tidak didukung."
        )

    client = db()

    if account_id:
        account = get_social_account_by_id(account_id)
        if account["platform"] != platform:
            raise HTTPException(
                status_code=400,
                detail=f"Akun tersebut bukan akun {platform}."
            )
    else:
        response = (
            client.table("social_accounts")
            .select(
                "id, platform, account_label, connection_status, "
                "token_expires_at, created_at"
            )
            .eq("platform", platform)
            .eq("connection_status", "connected")
            .order("created_at", desc=True)
            .limit(1)
            .execute()
        )
        if not response.data:
            raise HTTPException(
                status_code=400,
                detail=f"Belum ada akun {platform} yang terhubung."
            )
        account = response.data[0]

    access_token = get_social_access_token(account["id"])

    return {
        "account": account,
        "access_token": access_token,
    }


def update_social_account_token(
    account_id: str,
    access_token: str,
    expires_at: datetime | None = None,
    account_label: str | None = None,
) -> dict:
    try:
        UUID(account_id)
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail="ID akun tidak valid."
        )

    if not access_token:
        raise HTTPException(
            status_code=400,
            detail="Access token wajib diisi."
        )

    updates = {
        "encrypted_access_token": encrypt_token(access_token),
        "connection_status": "connected",
        "token_expires_at": expires_at.isoformat() if expires_at else None,
    }
    if account_label:
        updates["account_label"] = account_label

    client = db()
    response = (
        client.table("social_accounts")
        .update(updates)
        .eq("id", account_id)
        .execute()
    )

    if not response.data:
        raise HTTPException(
            status_code=404,
            detail="Akun sosial media tidak ditemukan."
        )

    account = response.data[0]
    account.pop("encrypted_access_token", None)
    return account


def disconnect_social_account(account_id: str) -> dict:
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
        .update({
            "connection_status": "disconnected",
            "encrypted_access_token": None,
            "token_expires_at": None,
        })
        .eq("id", account_id)
        .execute()
    )

    if not response.data:
        raise HTTPException(
            status_code=404,
            detail="Akun sosial media tidak ditemukan."
        )

    account = response.data[0]
    account.pop("encrypted_access_token", None)
    return account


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