
from pathlib import Path

from app.services.database import db


BUCKET_NAME = "image-assets"


def upload_image(
    asset_id: str,
    local_path: str
) -> str:
    """
    Upload PNG hasil render ke Supabase Storage.
    Memperbarui image_path pada image_assets.
    """

    file_path = Path(local_path)

    if not file_path.exists():
        raise FileNotFoundError(
            f"File gambar tidak ditemukan: {local_path}"
        )

    client = db()

    storage_path = f"{asset_id}/{file_path.name}"

    with open(file_path, "rb") as image_file:
        client.storage.from_(BUCKET_NAME).upload(
            path=storage_path,
            file=image_file,
            file_options={
                "content-type": "image/png",
                "upsert": "true"
            }
        )

    response = (
        client.table("image_assets")
        .update({
            "image_path": storage_path,
            "status": "ready"
        })
        .eq("id", asset_id)
        .execute()
    )

    if not response.data:
        raise RuntimeError(
            "Gambar terunggah, tetapi image_assets gagal diperbarui."
        )

    return storage_path
