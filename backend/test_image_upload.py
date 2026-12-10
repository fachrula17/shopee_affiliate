
from uuid import uuid4

from app.services.database import db
from app.services.image_renderer import render_design
from app.services.image_storage import upload_image


def main():
    client = db()

    asset_id = str(uuid4())

    # 1. Buat record sementara di image_assets
    asset_response = (
        client.table("image_assets")
        .insert({
            "id": asset_id,
            "platform": "threads",
            "aspect_ratio": "1:1",
            "title": "Image Storage Test",
            "design_data": {},
            "status": "draft"
        })
        .execute()
    )

    if not asset_response.data:
        raise RuntimeError("Gagal membuat test image asset.")

    # 2. Render gambar
    design_data = {
        "aspect_ratio": "1:1",
        "headline": "Tes Supabase Storage",
        "supporting_text": "Pengujian upload gambar berhasil.",
        "cta": "Lihat Produk",
        "color_palette": [
            "#F3F4F6",
            "#2563EB",
            "#111827"
        ]
    }

    local_path = render_design(
        asset_id=uuid4(),
        design_data=design_data
    )

    # 3. Upload ke Supabase
    storage_path = upload_image(
        asset_id=asset_id,
        local_path=local_path
    )

    print("Upload berhasil!")
    print("Asset ID:", asset_id)
    print("Storage path:", storage_path)

    # 4. Periksa record terbaru
    check = (
        client.table("image_assets")
        .select("id, image_path, status")
        .eq("id", asset_id)
        .single()
        .execute()
    )

    print("Database result:", check.data)


if __name__ == "__main__":
    main()
