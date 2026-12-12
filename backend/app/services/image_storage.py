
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


def delete_storage_files(paths: list[str]) -> list[str]:
    """
    Menghapus file gambar dari Supabase Storage bucket `image-assets`.
    Mengembalikan daftar path yang diproses untuk dihapus.
    """

    unique_paths = list(dict.fromkeys(
        str(p).strip() for p in paths if p and str(p).strip()
    ))
    if not unique_paths:
        return []

    try:
        db().storage.from_(BUCKET_NAME).remove(unique_paths)
    except Exception as exc:
        print(f"Gagal menghapus file storage {unique_paths}: {exc}")

    return unique_paths
