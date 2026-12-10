
from uuid import uuid4

from app.services.image_renderer import render_design


sample_design = {
    "aspect_ratio": "1:1",
    "headline": "Temukan Produk Pilihan",
    "supporting_text": "Desain sederhana untuk memperkenalkan produk.",
    "cta": "Lihat Produk",
    "color_palette": [
        "#F3F4F6",
        "#2563EB",
        "#111827"
    ]
}

output_path = render_design(
    asset_id=uuid4(),
    design_data=sample_design
)

print("Image berhasil dibuat!")
print("Lokasi:", output_path)
