
import json
from uuid import UUID

from app.agents.task_helpers import (
    mark_task_done,
    mark_task_failed,
    mark_task_running,
)
from app.services.database import db
from app.services.gemini_service import generate_json
from app.services.image_renderer import render_design
from app.services.image_storage import upload_image

def run_design_agent(run_id: UUID) -> dict:
    """
    Design Agent:
    1. Membaca hasil Research dan Copywriter.
    2. Membuat tiga blueprint desain.
    3. Menyimpan blueprint ke agent_tasks.
    4. Menyimpan tiga aset desain ke image_assets.
    """

    client = db()
    design_task_id = None

    try:
        # Ambil data run untuk mendapatkan product_id
        run_response = (
            client.table("agent_runs")
            .select("id, product_id")
            .eq("id", str(run_id))
            .single()
            .execute()
        )

        run_data = run_response.data

        if not run_data:
            raise RuntimeError("Agent run tidak ditemukan.")

        product_id = run_data.get("product_id")
        product_image_url = None
        if product_id:
            prod_resp = (
                client.table("products")
                .select("image_url")
                .eq("id", product_id)
                .limit(1)
                .execute()
            )
            if prod_resp.data:
                product_image_url = prod_resp.data[0].get("image_url")

        tasks_response = (
            client.table("agent_tasks")
            .select("*")
            .eq("run_id", str(run_id))
            .execute()
        )

        tasks = tasks_response.data or []

        research_task = next(
            (
                task for task in tasks
                if task["agent_name"] == "research"
                and task["status"] == "done"
            ),
            None
        )

        copywriter_task = next(
            (
                task for task in tasks
                if task["agent_name"] == "copywriter"
                and task["status"] == "done"
            ),
            None
        )

        design_task = next(
            (
                task for task in tasks
                if task["agent_name"] == "design"
            ),
            None
        )

        if not research_task:
            raise RuntimeError(
                "Hasil Research Agent belum tersedia."
            )

        if not copywriter_task:
            raise RuntimeError(
                "Hasil Copywriter Agent belum tersedia."
            )

        if not design_task:
            raise RuntimeError(
                "Design task tidak ditemukan."
            )

        design_task_id = design_task["id"]
        mark_task_running(client, run_id, design_task_id, "design")

        research_data = research_task["output_data"] or {}
        copywriter_data = copywriter_task["output_data"] or {}

        prompt = f"""
Kamu adalah Design Agent untuk sistem
Shopee Affiliate Content Assistant.

Informasi riset produk:
{json.dumps(research_data, ensure_ascii=False)}

Konten copywriting:
{json.dumps(copywriter_data, ensure_ascii=False)}

Buat blueprint desain untuk tiga platform:

1. Facebook Feed
2. Instagram Story
3. Threads Feed

Ketentuan:
- Gunakan informasi produk yang sudah diverifikasi.
- Jangan mengubah fakta produk.
- Jangan membuat klaim berlebihan.
- Jangan membuat harga atau diskon fiktif.
- Gunakan desain yang bersih dan mudah dibaca.
- Sisakan area untuk foto produk.
- Sisakan area untuk CTA.
- Jangan membuat logo atau identitas merek palsu.
- Jangan menambahkan spesifikasi yang tidak tersedia.

Format ukuran:
- Facebook Feed: 1:1
- Instagram Story: 9:16
- Threads Feed: 1:1

Keluarkan JSON valid:

{{
  "facebook": {{
    "aspect_ratio": "1:1",
    "visual_concept": "",
    "background_style": "",
    "headline": "",
    "supporting_text": "",
    "cta": "",
    "color_palette": [],
    "layout": ""
  }},
  "instagram": {{
    "aspect_ratio": "9:16",
    "visual_concept": "",
    "background_style": "",
    "headline": "",
    "supporting_text": "",
    "cta": "",
    "color_palette": [],
    "layout": ""
  }},
  "threads": {{
    "aspect_ratio": "1:1",
    "visual_concept": "",
    "background_style": "",
    "headline": "",
    "supporting_text": "",
    "cta": "",
    "color_palette": [],
    "layout": ""
  }}
}}
"""

        system_instruction = """
Kamu adalah art director yang teliti.
Buat konsep desain yang dapat diterapkan
dengan template HTML/CSS lokal.
Jangan mengarang informasi produk.
Keluarkan JSON valid tanpa markdown.
"""

        design_data = generate_json(
            prompt=prompt,
            system_instruction=system_instruction
        )

        if not isinstance(design_data, dict):
            raise RuntimeError("Output Design Agent harus berupa objek JSON.")

        # Simpan blueprint ke agent_tasks
        mark_task_done(client, design_task_id, design_data)

        # Mapping nama platform dan rasio
        platform_mapping = {
            "facebook": "facebook",
            "instagram": "instagram_story",
            "threads": "threads"
        }

        
        # Simpan, render, dan upload image_assets
        saved_assets = []

        for key, platform in platform_mapping.items():
            blueprint = design_data.get(key)

            if not isinstance(blueprint, dict):
                raise RuntimeError(
                    f"Blueprint {key} tidak valid."
                )

            asset_payload = {
                "run_id": str(run_id),
                "product_id": product_id,
                "platform": platform,
                "aspect_ratio": blueprint.get(
                    "aspect_ratio", "1:1"
                ),
                "title": blueprint.get(
                    "headline", key.title()
                ),
                "ai_prompt": blueprint.get(
                    "visual_concept", ""
                ),
                "design_data": blueprint,
                "status": "draft"
            }

            existing_response = (
                client.table("image_assets")
                .select("id")
                .eq("run_id", str(run_id))
                .eq("platform", platform)
                .execute()
            )

            existing_assets = existing_response.data or []

            if existing_assets:
                asset_response = (
                    client.table("image_assets")
                    .update(asset_payload)
                    .eq("id", existing_assets[0]["id"])
                    .execute()
                )
            else:
                asset_response = (
                    client.table("image_assets")
                    .insert(asset_payload)
                    .execute()
                )

            if not asset_response.data:
                raise RuntimeError(
                    f"Gagal menyimpan image asset: {platform}"
                )

            # Ambil ID aset yang sudah tersimpan
            asset_id = asset_response.data[0]["id"]

            # Render blueprint menjadi PNG (dengan foto produk jika tersedia)
            local_path = render_design(
                asset_id=UUID(asset_id),
                design_data=blueprint,
                product_image_url=product_image_url,
            )

            # Upload PNG ke Supabase Storage
            storage_path = upload_image(
                asset_id=asset_id,
                local_path=local_path
            )

            # Ambil data terbaru setelah upload
            updated_asset = (
                client.table("image_assets")
                .select("*")
                .eq("id", asset_id)
                .single()
                .execute()
            )

            saved_assets.append(updated_asset.data)

            print(
                f"Design asset selesai: {platform} | {storage_path}"
            )

        return {
            "agent_name": "design",
            "status": "done",
            "output_data": design_data,
            "saved_assets": saved_assets
        }

    except Exception as e:
        mark_task_failed(client, run_id, "design", str(e), task_id=design_task_id)

        raise RuntimeError(
            f"Design Agent gagal: {str(e)}"
        ) from e
