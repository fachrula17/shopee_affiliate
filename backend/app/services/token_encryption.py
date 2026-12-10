
import os

from cryptography.fernet import Fernet, InvalidToken
from fastapi import HTTPException


def get_fernet():
    key = os.getenv("TOKEN_ENCRYPTION_KEY")

    if not key:
        raise HTTPException(
            status_code=503,
            detail="TOKEN_ENCRYPTION_KEY belum dikonfigurasi."
        )

    try:
        return Fernet(key.encode())
    except Exception:
        raise HTTPException(
            status_code=500,
            detail="Konfigurasi encryption key tidak valid."
        )


def encrypt_token(token: str) -> str:
    if not token:
        raise ValueError("Token tidak boleh kosong.")

    encrypted = get_fernet().encrypt(token.encode())
    return encrypted.decode()


def decrypt_token(encrypted_token: str) -> str:
    if not encrypted_token:
        raise ValueError("Encrypted token tidak boleh kosong.")

    try:
        decrypted = get_fernet().decrypt(
            encrypted_token.encode()
        )
        return decrypted.decode()

    except InvalidToken:
        raise ValueError("Token tidak valid atau gagal didekripsi.")
