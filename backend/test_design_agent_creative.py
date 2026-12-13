import os
import tempfile
import unittest
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from PIL import Image, ImageChops

from app.agents.design_agent import (
    DEFAULT_PALETTES_BY_LAYOUT,
    LAYOUT_ARCHITECTURES,
    _extract_recent_concepts,
    _normalize_blueprint,
    run_design_agent,
)
from app.agents.video_agent import run_video_agent
from app.services import gemini_service, image_renderer, product_image_finder


class _FakeQuery:
    def __init__(self, table_name: str, store: dict):
        self.table_name = table_name
        self.store = store
        self._op = "select"
        self._payload = None
        self._filters: list[tuple[str, object]] = []
        self._single = False
        self._limit: int | None = None

    def select(self, *_args, **_kwargs):
        self._op = "select"
        return self

    def insert(self, payload):
        self._op = "insert"
        self._payload = payload
        return self

    def update(self, payload):
        self._op = "update"
        self._payload = payload
        return self

    def eq(self, col, val):
        self._filters.append((col, val))
        return self

    def order(self, *_args, **_kwargs):
        return self

    def limit(self, n: int):
        self._limit = n
        return self

    def single(self):
        self._single = True
        return self

    def execute(self):
        rows = self.store.setdefault(self.table_name, [])
        if self._op == "insert":
            item = dict(self._payload)
            item.setdefault("id", str(uuid4()))
            rows.append(item)
            return SimpleNamespace(data=[item])
        if self._op == "update":
            updated = []
            for row in rows:
                if all(str(row.get(k)) == str(v) for k, v in self._filters):
                    row.update(self._payload)
                    updated.append(dict(row))
            return SimpleNamespace(data=updated)

        matched = [
            dict(row)
            for row in rows
            if all(str(row.get(k)) == str(v) for k, v in self._filters)
        ]
        if self._limit is not None:
            matched = matched[: self._limit]
        if self._single:
            return SimpleNamespace(data=matched[0] if matched else None)
        return SimpleNamespace(data=matched)


class _FakeDB:
    def __init__(self, store: dict):
        self.store = store

    def table(self, name: str):
        return _FakeQuery(name, self.store)


class TestCreativeDesignAgentAndRenderer(unittest.TestCase):
    def test_all_six_layouts_render_distinct_valid_pngs(self):
        rendered_images: dict[str, Image.Image] = {}
        with tempfile.TemporaryDirectory() as tmpdir:
            with patch.object(image_renderer, "OUTPUT_DIR", tmpdir), patch.object(
                image_renderer, "_download_product_photo", return_value=None
            ):
                for layout_arch in LAYOUT_ARCHITECTURES:
                    palette = DEFAULT_PALETTES_BY_LAYOUT[layout_arch]
                    blueprint = {
                        "aspect_ratio": "1:1",
                        "creative_concept": f"Concept {layout_arch}",
                        "layout_architecture": layout_arch,
                        "dominant_colors": palette,
                        "color_palette": palette,
                        "lighting": "neon_cyber_glow" if "tech" in layout_arch else "warm_golden_sunbeam",
                        "camera_angle": "45_degree_three_quarter",
                        "typography_style": "editorial_bold" if "fashion" in layout_arch else "clean_modern",
                        "background_motifs": ["grid_lines"] if "tech" in layout_arch else ["bokeh_orbs"],
                        "badge_text": "Pilihan Menarik",
                        "headline": "Produk Harian Praktis",
                        "supporting_text": "Ringan dipakai dan gampang dirawat setiap hari.",
                        "cta": "Cek Detailnya",
                    }
                    out_path = image_renderer.render_design(uuid4(), blueprint)
                    self.assertTrue(os.path.exists(out_path))
                    with Image.open(out_path) as img:
                        self.assertEqual(img.size, (1080, 1080))
                        rendered_images[layout_arch] = img.copy()

                # Story 9:16 + legacy 3-color palette compatibility
                story_path = image_renderer.render_design(
                    uuid4(),
                    {
                        "aspect_ratio": "9:16",
                        "layout_architecture": "premium_beauty_editorial",
                        "color_palette": ["#FAF5F0", "#A855F7", "#1F2937"],
                        "headline": "Skincare Pagi Simpel",
                        "supporting_text": "Cukup satu langkah sebelum aktivitas.",
                        "cta": "Lihat Sekarang",
                    },
                )
                with Image.open(story_path) as story_img:
                    self.assertEqual(story_img.size, (1080, 1920))

        # Pastikan tiap arsitektur benar-benar menghasilkan visual berbeda (tidak template sama)
        keys = list(rendered_images.keys())
        for i in range(len(keys)):
            for j in range(i + 1, len(keys)):
                diff = ImageChops.difference(rendered_images[keys[i]], rendered_images[keys[j]])
                self.assertIsNotNone(diff.getbbox(), f"{keys[i]} sama persis dengan {keys[j]}")

    def test_render_with_ai_background_bytes_and_product_photo(self):
        bg_buf = BytesIO()
        Image.new("RGB", (600, 600), (240, 210, 190)).save(bg_buf, format="PNG")
        prod_img = Image.new("RGB", (400, 400), (90, 140, 200))

        with tempfile.TemporaryDirectory() as tmpdir:
            with patch.object(image_renderer, "OUTPUT_DIR", tmpdir), patch.object(
                image_renderer, "_download_product_photo", return_value=prod_img
            ):
                out_path = image_renderer.render_design(
                    uuid4(),
                    {
                        "aspect_ratio": "1:1",
                        "layout_architecture": "cozy_home_card",
                        "dominant_colors": ["#F5F1E9", "#FFFFFF", "#7A8450", "#2C2E26"],
                        "headline": "Sudut Ruangan Lebih Rapi",
                        "supporting_text": "Cocok untuk meja kerja minimalis.",
                        "cta": "Intip Produknya",
                    },
                    product_image_url="https://example.com/product.jpg",
                    ai_background_bytes=bg_buf.getvalue(),
                )
                self.assertTrue(os.path.exists(out_path))
                with Image.open(out_path) as img:
                    self.assertEqual(img.size, (1080, 1080))

    def test_design_agent_sends_anti_repetition_history_to_gemini(self):
        run_id = uuid4()
        product_id = str(uuid4())
        task_id = str(uuid4())

        store = {
            "agent_runs": [{"id": str(run_id), "product_id": product_id}],
            "products": [
                {
                    "id": product_id,
                    "name": "Blender Mini Portable USB",
                    "category": "Peralatan Dapur",
                    "price": 129000,
                    "image_url": "https://example.com/blender.jpg",
                }
            ],
            "agent_tasks": [
                {"id": str(uuid4()), "run_id": str(run_id), "agent_name": "research", "status": "done", "output_data": {"product_name": "Blender Mini Portable USB"}},
                {"id": str(uuid4()), "run_id": str(run_id), "agent_name": "copywriter", "status": "done", "output_data": {"threads": "Bikin jus pagi cepet banget."}},
                {"id": task_id, "run_id": str(run_id), "agent_name": "design", "status": "pending", "output_data": None},
            ],
            "image_assets": [
                {
                    "id": str(uuid4()),
                    "platform": "facebook",
                    "title": "Konsep Lama",
                    "ai_prompt": "Premium beauty campaign",
                    "design_data": {
                        "creative_concept": "Premium beauty campaign",
                        "layout_architecture": "premium_beauty_editorial",
                        "dominant_colors": ["#FBF5F2", "#F2DDD5", "#9C5B51", "#2B1E1A"],
                        "lighting": "soft_studio_rim",
                        "camera_angle": "eye_level_hero",
                    },
                }
            ],
        }
        fake_db = _FakeDB(store)
        captured_prompts = []
        captured_vision_bytes = []

        def fake_generate_json(
            prompt: str,
            system_instruction: str | None = None,
            image_bytes: bytes | None = None,
            **_kwargs,
        ):
            captured_prompts.append(prompt)
            captured_vision_bytes.append(image_bytes)
            return {
                "facebook": {
                    "aspect_ratio": "1:1",
                    "creative_concept": "Lifestyle photography",
                    "layout_architecture": "lifestyle_split_warm",
                    "object_composition": "Asymmetric right kitchen spotlight",
                    "dominant_colors": ["#F7EFE5", "#E8D5C4", "#B85D3B", "#2D221B"],
                    "background_motifs": ["bokeh_orbs"],
                    "lighting": "warm_golden_sunbeam",
                    "camera_angle": "45_degree_three_quarter",
                    "typography_style": "clean_modern",
                    "visual_style": "Warm Morning Kitchen",
                    "promo_layout": "Left copy + right product",
                    "badge_text": "Teman Sarapan Praktis",
                    "headline": "Jus Segar Sebelum Kerja",
                    "supporting_text": "Praktis dibawa ke kantor tanpa ribet.",
                    "cta": "Intip Detailnya",
                    "image_generation_prompt": "Warm sunlit kitchen counter soft bokeh",
                },
                "instagram": {
                    "aspect_ratio": "9:16",
                    "creative_concept": "Lifestyle photography",
                    "layout_architecture": "lifestyle_split_warm",
                    "dominant_colors": ["#F7EFE5", "#E8D5C4", "#B85D3B", "#2D221B"],
                    "headline": "Rutinitas Pagi Lebih Cepat",
                    "supporting_text": "Tinggal pencet langsung halus.",
                    "cta": "Cek Link Bio",
                },
                "threads": {
                    "aspect_ratio": "1:1",
                    "creative_concept": "Cozy lifestyle",
                    "layout_architecture": "cozy_home_card",
                    "dominant_colors": ["#F5F1E9", "#FFFFFF", "#7A8450", "#2C2E26"],
                    "headline": "Alat Dapur Kecil Andalan",
                    "supporting_text": "Ternyata kepake banget buat smoothies.",
                    "cta": "Lihat Produknya",
                },
            }

        self.assertEqual(len(_extract_recent_concepts(fake_db)), 1)

        sample_ref_buf = BytesIO()
        Image.new("RGB", (300, 300), (110, 180, 220)).save(sample_ref_buf, format="JPEG")
        sample_ref_bytes = sample_ref_buf.getvalue()

        with tempfile.TemporaryDirectory() as tmpdir:
            with patch("app.agents.design_agent.db", return_value=fake_db), patch(
                "app.agents.design_agent.mark_task_running"
            ), patch("app.agents.design_agent.mark_task_done"), patch(
                "app.agents.design_agent.resolve_product_image_reference",
                return_value={
                    "image_url": "https://example.com/blender.jpg",
                    "image_bytes": sample_ref_bytes,
                    "source": "google_cse",
                },
            ), patch(
                "app.agents.design_agent.generate_json", side_effect=fake_generate_json
            ), patch("app.agents.design_agent.generate_image", return_value=None), patch(
                "app.agents.design_agent.upload_image", side_effect=lambda asset_id, local_path: f"images/{asset_id}.png"
            ), patch.object(image_renderer, "OUTPUT_DIR", tmpdir), patch.object(
                image_renderer, "_download_product_photo", return_value=None
            ):
                result = run_design_agent(run_id)

        self.assertEqual(result["status"], "done")
        self.assertEqual(len(result["saved_assets"]), 3)
        self.assertEqual(len(captured_prompts), 1)
        self.assertEqual(captured_vision_bytes[0], sample_ref_bytes)
        self.assertIn("Premium beauty campaign", captured_prompts[0])
        self.assertIn("Blender Mini Portable USB", captured_prompts[0])
        self.assertEqual(len(_extract_recent_concepts(fake_db)), 3)

    def test_normalize_blueprint_validates_colors_and_architecture(self):
        bp = _normalize_blueprint(
            {
                "layout_architecture": "unknown_layout",
                "dominant_colors": ["bukan-hex"],
                "headline": "Test",
            },
            "instagram",
        )
        self.assertEqual(bp["aspect_ratio"], "9:16")
        self.assertIn(bp["layout_architecture"], LAYOUT_ARCHITECTURES)
        self.assertEqual(len(bp["color_palette"]), 4)
        self.assertTrue(all(c.startswith("#") for c in bp["color_palette"]))

    def test_generate_image_graceful_fallback_on_quota_error(self):
        gemini_service._IMAGE_GEN_QUOTA_DISABLED_UNTIL = 0.0

    def test_product_image_finder_query_and_google_cse_flow(self):
        cleaned = product_image_finder.build_image_search_query(
            "[NO.1 TERLARIS] 12.12 DEALS (COD) SOLOCOLO K801 Kipas Genggam Portabel Lipat"
        )
        self.assertNotIn("12.12", cleaned)
        self.assertIn("SOLOCOLO", cleaned)
        self.assertIn("K801", cleaned)

        sample_buf = BytesIO()
        Image.new("RGB", (500, 500), (40, 120, 210)).save(sample_buf, format="JPEG")
        valid_jpeg_bytes = sample_buf.getvalue()

        cse_payload = {
            "items": [
                {
                    "link": "https://www.shutterstock.com/photo.jpg",
                    "image": {"width": 800, "height": 800},
                },
                {
                    "link": "https://example.com/tiny-icon.jpg",
                    "image": {"width": 64, "height": 64},
                },
                {
                    "link": "https://down-id.img.susercontent.com/file/solocolo-k801.jpg",
                    "image": {"width": 700, "height": 700},
                },
            ]
        }

        class _FakeHTTPResp:
            def __init__(self, status_code=200, json_data=None, content=b"", headers=None, host="down-id.img.susercontent.com"):
                self.status_code = status_code
                self._json = json_data
                self.content = content
                self.headers = headers or {}
                self.text = ""
                self.url = SimpleNamespace(host=host)

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def __str__(self):
                return f"https://{self.url.host}/"

            def iter_bytes(self):
                if self.content:
                    yield self.content

            def raise_for_status(self):
                if self.status_code >= 400:
                    raise RuntimeError("http error")

            def json(self):
                return self._json

        class _FakeHTTPClient:
            def __init__(self, *args, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def get(self, url, **_kwargs):
                if "googleapis.com/customsearch" in url:
                    return _FakeHTTPResp(json_data=cse_payload)
                if "susercontent.com" in url:
                    return _FakeHTTPResp(
                        content=valid_jpeg_bytes,
                        headers={"content-type": "image/jpeg"},
                        host="down-id.img.susercontent.com",
                    )
                return _FakeHTTPResp(status_code=404, host="s.shopee.co.id")

            def stream(self, _method, url, **_kwargs):
                if "susercontent.com" in url:
                    return _FakeHTTPResp(
                        content=valid_jpeg_bytes,
                        headers={"content-type": "image/jpeg"},
                        host="down-id.img.susercontent.com",
                    )
                return _FakeHTTPResp(status_code=404, host="example.com")

        product_id = str(uuid4())
        store = {
            "products": [
                {
                    "id": product_id,
                    "name": "SOLOCOLO K801 Kipas Genggam",
                    "affiliate_url": "https://s.shopee.co.id/40ioB5T4qH",
                    "image_url": None,
                }
            ]
        }
        fake_db = _FakeDB(store)

        with patch.dict(
            os.environ,
            {
                "GOOGLE_CSE_API_KEY": "cse-key",
                "GOOGLE_CSE_CX": "cse-cx",
                "ENABLE_GOOGLE_CSE": "",
                "BROWSERLESS_TOKEN": "",
            },
        ), patch("app.services.product_image_finder.httpx.Client", _FakeHTTPClient):
            ref = product_image_finder.resolve_product_image_reference(
                client=fake_db,
                product_id=product_id,
                product_name="SOLOCOLO K801 Kipas Genggam",
                affiliate_url="https://s.shopee.co.id/40ioB5T4qH",
                existing_image_url=None,
            )

        self.assertEqual(ref["source"], "google_cse")
        self.assertEqual(
            ref["image_url"],
            "https://down-id.img.susercontent.com/file/solocolo-k801.jpg",
        )
        self.assertIsNotNone(ref["image_bytes"])
        self.assertEqual(
            store["products"][0]["image_url"],
            "https://down-id.img.susercontent.com/file/solocolo-k801.jpg",
        )

    def test_video_agent_receives_product_image_reference_and_design_assets(self):
        run_id = uuid4()
        product_id = str(uuid4())
        video_task_id = str(uuid4())
        sample_buf = BytesIO()
        Image.new("RGB", (320, 320), (200, 120, 90)).save(sample_buf, format="JPEG")

        store = {
            "agent_runs": [{"id": str(run_id), "product_id": product_id}],
            "products": [
                {
                    "id": product_id,
                    "name": "SOLOCOLO K801",
                    "category": "Elektronik",
                    "affiliate_url": "https://s.shopee.co.id/abc",
                    "image_url": "https://cdn.example.com/k801.jpg",
                }
            ],
            "agent_tasks": [
                {"id": str(uuid4()), "run_id": str(run_id), "agent_name": "research", "status": "done", "output_data": {"product_name": "SOLOCOLO K801"}},
                {"id": str(uuid4()), "run_id": str(run_id), "agent_name": "copywriter", "status": "done", "output_data": {"video_brief": "Tunjukkan dinginnya."}},
                {"id": str(uuid4()), "run_id": str(run_id), "agent_name": "design", "status": "done", "output_data": {"instagram": {"headline": "Adem Terus"}}},
                {"id": video_task_id, "run_id": str(run_id), "agent_name": "video", "status": "pending", "output_data": None},
            ],
            "image_assets": [
                {"id": "asset-1", "run_id": str(run_id), "platform": "instagram_story", "aspect_ratio": "9:16", "image_path": "asset-1/a.png", "title": "Adem Terus"}
            ],
        }
        fake_db = _FakeDB(store)
        captured = {}

        def fake_video_json(prompt, system_instruction=None, image_bytes=None):
            captured["prompt"] = prompt
            captured["image_bytes"] = image_bytes
            return {
                "video_title": "Kipas Mini Bikin Penasaran",
                "duration_seconds": 30,
                "aspect_ratio": "9:16",
                "hook_opening": "Panas di jalan?",
                "scenes": [{"scene_number": 1, "duration_seconds": 30, "visual_description": "Close up", "text_overlay": "K801", "voiceover_or_subtitle": "Cobain", "transition": "cut"}],
                "closing_cta": "Cek link",
            }

        with patch("app.agents.video_agent.db", return_value=fake_db), patch(
            "app.agents.video_agent.mark_task_running"
        ), patch("app.agents.video_agent.mark_task_done"), patch(
            "app.agents.video_agent.resolve_product_image_reference",
            return_value={
                "image_url": "https://cdn.example.com/k801.jpg",
                "image_bytes": sample_buf.getvalue(),
                "source": "existing",
            },
        ), patch("app.agents.video_agent.generate_json", side_effect=fake_video_json):
            res = run_video_agent(run_id)

        self.assertEqual(res["status"], "done")
        self.assertIsNotNone(captured["image_bytes"])
        self.assertIn("https://cdn.example.com/k801.jpg", captured["prompt"])
        self.assertEqual(res["output_data"]["reference_image_url"], "https://cdn.example.com/k801.jpg")
        self.assertEqual(len(res["output_data"]["reference_design_assets"]), 1)

    def test_gemini_generate_text_supports_multimodal_image_bytes(self):
        captured = {}

        class _FakeModels:
            def generate_content(self, model, contents, config=None):
                captured["model"] = model
                captured["contents"] = contents
                return SimpleNamespace(text='{"ok": true}')

        class _FakeClient:
            def __init__(self, api_key):
                self.models = _FakeModels()

        with patch.dict(os.environ, {"GEMINI_API_KEY": "dummy"}), patch(
            "app.services.gemini_service.genai.Client", _FakeClient
        ):
            out = gemini_service.generate_text("Analisa produk", image_bytes=b"fakejpg")

        self.assertEqual(out, '{"ok": true}')
        self.assertIsInstance(captured["contents"], list)
        self.assertEqual(len(captured["contents"]), 2)

    def test_bing_images_fallback_when_google_cse_returns_403(self):
        product_image_finder._GOOGLE_CSE_DISABLED_UNTIL = 0.0
        sample_buf = BytesIO()
        Image.new("RGB", (600, 600), (80, 140, 200)).save(sample_buf, format="JPEG")
        valid_jpeg_bytes = sample_buf.getvalue()

        bing_html = (
            '<a m="{&quot;murl&quot;:&quot;https://www.shutterstock.com/skip.jpg&quot;}"></a>'
            '<a m="{&quot;murl&quot;:&quot;https://down-id.img.susercontent.com/file/id-tumbler-900ml&quot;}"></a>'
        )

        class _Resp:
            def __init__(self, status_code=200, text="", content=b"", headers=None, host="down-id.img.susercontent.com"):
                self.status_code = status_code
                self.text = text
                self.content = content
                self.headers = headers or {}
                self.url = SimpleNamespace(host=host)

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def iter_bytes(self):
                if self.content:
                    yield self.content

        class _Client:
            def __init__(self, *args, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def get(self, url, **_kwargs):
                if "googleapis.com/customsearch" in url:
                    return _Resp(status_code=403, text="PERMISSION_DENIED")
                if "bing.com/images/async" in url:
                    return _Resp(status_code=200, text=bing_html)
                return _Resp(status_code=404, host="s.shopee.co.id")

            def stream(self, _method, url, **_kwargs):
                if "susercontent.com" in url:
                    return _Resp(
                        status_code=200,
                        content=valid_jpeg_bytes,
                        headers={"content-type": "image/jpeg"},
                        host="down-id.img.susercontent.com",
                    )
                return _Resp(status_code=404, host="example.com")

        prod_id = str(uuid4())
        store = {
            "products": [
                {
                    "id": prod_id,
                    "name": "Tumbler Custom Grafir Laser 900ML",
                    "affiliate_url": "https://s.shopee.co.id/3VmXaAUyrM",
                    "image_url": None,
                }
            ]
        }
        fake_db = _FakeDB(store)

        with patch.dict(
            os.environ,
            {
                "GOOGLE_CSE_API_KEY": "cse-key",
                "GOOGLE_CSE_CX": "cse-cx",
                "ENABLE_GOOGLE_CSE": "true",
                "BROWSERLESS_TOKEN": "",
            },
        ), patch("app.services.product_image_finder.httpx.Client", _Client):
            ref = product_image_finder.resolve_product_image_reference(
                client=fake_db,
                product_id=prod_id,
                product_name="Tumbler Custom Grafir Laser 900ML",
                affiliate_url="https://s.shopee.co.id/3VmXaAUyrM",
                shop_name="Tumbler Kreatif",
            )

        self.assertEqual(ref["source"], "bing_images")
        self.assertEqual(
            ref["image_url"],
            "https://down-id.img.susercontent.com/file/id-tumbler-900ml",
        )
        self.assertEqual(
            store["products"][0]["image_url"],
            "https://down-id.img.susercontent.com/file/id-tumbler-900ml",
        )
        product_image_finder._GOOGLE_CSE_DISABLED_UNTIL = 0.0
        with patch.dict(os.environ, {"ENABLE_GEMINI_IMAGE_GEN": "false"}):
            self.assertIsNone(gemini_service.generate_image("studio backdrop"))

        class _BoomClient:
            def __init__(self, api_key):
                self.models = self

            def generate_content(self, **_kwargs):
                raise RuntimeError("429 RESOURCE_EXHAUSTED limit: 0")

        with patch.dict(
            os.environ,
            {"ENABLE_GEMINI_IMAGE_GEN": "true", "GEMINI_API_KEY": "dummy-key"},
        ), patch("app.services.gemini_service.genai.Client", _BoomClient):
            res = gemini_service.generate_image("studio backdrop", "1:1")
            self.assertIsNone(res)
            self.assertGreater(gemini_service._IMAGE_GEN_QUOTA_DISABLED_UNTIL, 0.0)
        gemini_service._IMAGE_GEN_QUOTA_DISABLED_UNTIL = 0.0

    def test_product_image_finder_query_and_google_cse_flow(self):
        cleaned = product_image_finder.build_image_search_query(
            "[NO.1 TERLARIS] 12.12 DEALS (COD) SOLOCOLO K801 Kipas Genggam Portabel Lipat"
        )
        self.assertNotIn("12.12", cleaned)
        self.assertIn("SOLOCOLO", cleaned)
        self.assertIn("K801", cleaned)

        sample_buf = BytesIO()
        Image.new("RGB", (500, 500), (40, 120, 210)).save(sample_buf, format="JPEG")
        valid_jpeg_bytes = sample_buf.getvalue()

        cse_payload = {
            "items": [
                {
                    "link": "https://www.shutterstock.com/photo.jpg",
                    "image": {"width": 800, "height": 800},
                },
                {
                    "link": "https://example.com/tiny-icon.jpg",
                    "image": {"width": 64, "height": 64},
                },
                {
                    "link": "https://down-id.img.susercontent.com/file/solocolo-k801.jpg",
                    "image": {"width": 700, "height": 700},
                },
            ]
        }

        class _FakeHTTPResp:
            def __init__(self, status_code=200, json_data=None, content=b"", headers=None, host="down-id.img.susercontent.com"):
                self.status_code = status_code
                self._json = json_data
                self.content = content
                self.headers = headers or {}
                self.text = ""
                self.url = SimpleNamespace(host=host)

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def __str__(self):
                return f"https://{self.url.host}/"

            def iter_bytes(self):
                if self.content:
                    yield self.content

            def raise_for_status(self):
                if self.status_code >= 400:
                    raise RuntimeError("http error")

            def json(self):
                return self._json

        class _FakeHTTPClient:
            def __init__(self, *args, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def get(self, url, **_kwargs):
                if "googleapis.com/customsearch" in url:
                    return _FakeHTTPResp(json_data=cse_payload)
                if "susercontent.com" in url:
                    return _FakeHTTPResp(
                        content=valid_jpeg_bytes,
                        headers={"content-type": "image/jpeg"},
                        host="down-id.img.susercontent.com",
                    )
                return _FakeHTTPResp(status_code=404, host="s.shopee.co.id")

            def stream(self, _method, url, **_kwargs):
                if "susercontent.com" in url:
                    return _FakeHTTPResp(
                        content=valid_jpeg_bytes,
                        headers={"content-type": "image/jpeg"},
                        host="down-id.img.susercontent.com",
                    )
                return _FakeHTTPResp(status_code=404, host="example.com")

        product_id = str(uuid4())
        store = {
            "products": [
                {
                    "id": product_id,
                    "name": "SOLOCOLO K801 Kipas Genggam",
                    "affiliate_url": "https://s.shopee.co.id/40ioB5T4qH",
                    "image_url": None,
                }
            ]
        }
        fake_db = _FakeDB(store)

        with patch.dict(
            os.environ,
            {
                "GOOGLE_CSE_API_KEY": "cse-key",
                "GOOGLE_CSE_CX": "cse-cx",
                "ENABLE_GOOGLE_CSE": "",
                "BROWSERLESS_TOKEN": "",
            },
        ), patch("app.services.product_image_finder.httpx.Client", _FakeHTTPClient):
            ref = product_image_finder.resolve_product_image_reference(
                client=fake_db,
                product_id=product_id,
                product_name="SOLOCOLO K801 Kipas Genggam",
                affiliate_url="https://s.shopee.co.id/40ioB5T4qH",
                existing_image_url=None,
            )

        self.assertEqual(ref["source"], "google_cse")
        self.assertEqual(
            ref["image_url"],
            "https://down-id.img.susercontent.com/file/solocolo-k801.jpg",
        )
        self.assertIsNotNone(ref["image_bytes"])
        self.assertEqual(
            store["products"][0]["image_url"],
            "https://down-id.img.susercontent.com/file/solocolo-k801.jpg",
        )

    def test_video_agent_receives_product_image_reference_and_design_assets(self):
        run_id = uuid4()
        product_id = str(uuid4())
        video_task_id = str(uuid4())
        sample_buf = BytesIO()
        Image.new("RGB", (320, 320), (200, 120, 90)).save(sample_buf, format="JPEG")

        store = {
            "agent_runs": [{"id": str(run_id), "product_id": product_id}],
            "products": [
                {
                    "id": product_id,
                    "name": "SOLOCOLO K801",
                    "category": "Elektronik",
                    "affiliate_url": "https://s.shopee.co.id/abc",
                    "image_url": "https://cdn.example.com/k801.jpg",
                }
            ],
            "agent_tasks": [
                {"id": str(uuid4()), "run_id": str(run_id), "agent_name": "research", "status": "done", "output_data": {"product_name": "SOLOCOLO K801"}},
                {"id": str(uuid4()), "run_id": str(run_id), "agent_name": "copywriter", "status": "done", "output_data": {"video_brief": "Tunjukkan dinginnya."}},
                {"id": str(uuid4()), "run_id": str(run_id), "agent_name": "design", "status": "done", "output_data": {"instagram": {"headline": "Adem Terus"}}},
                {"id": video_task_id, "run_id": str(run_id), "agent_name": "video", "status": "pending", "output_data": None},
            ],
            "image_assets": [
                {"id": "asset-1", "run_id": str(run_id), "platform": "instagram_story", "aspect_ratio": "9:16", "image_path": "asset-1/a.png", "title": "Adem Terus"}
            ],
        }
        fake_db = _FakeDB(store)
        captured = {}

        def fake_video_json(prompt, system_instruction=None, image_bytes=None):
            captured["prompt"] = prompt
            captured["image_bytes"] = image_bytes
            return {
                "video_title": "Kipas Mini Bikin Penasaran",
                "duration_seconds": 30,
                "aspect_ratio": "9:16",
                "hook_opening": "Panas di jalan?",
                "scenes": [{"scene_number": 1, "duration_seconds": 30, "visual_description": "Close up", "text_overlay": "K801", "voiceover_or_subtitle": "Cobain", "transition": "cut"}],
                "closing_cta": "Cek link",
            }

        with patch("app.agents.video_agent.db", return_value=fake_db), patch(
            "app.agents.video_agent.mark_task_running"
        ), patch("app.agents.video_agent.mark_task_done"), patch(
            "app.agents.video_agent.resolve_product_image_reference",
            return_value={
                "image_url": "https://cdn.example.com/k801.jpg",
                "image_bytes": sample_buf.getvalue(),
                "source": "existing",
            },
        ), patch("app.agents.video_agent.generate_json", side_effect=fake_video_json):
            res = run_video_agent(run_id)

        self.assertEqual(res["status"], "done")
        self.assertIsNotNone(captured["image_bytes"])
        self.assertIn("https://cdn.example.com/k801.jpg", captured["prompt"])
        self.assertEqual(res["output_data"]["reference_image_url"], "https://cdn.example.com/k801.jpg")
        self.assertEqual(len(res["output_data"]["reference_design_assets"]), 1)

    def test_gemini_generate_text_supports_multimodal_image_bytes(self):
        captured = {}

        class _FakeModels:
            def generate_content(self, model, contents, config=None):
                captured["model"] = model
                captured["contents"] = contents
                return SimpleNamespace(text='{"ok": true}')

        class _FakeClient:
            def __init__(self, api_key):
                self.models = _FakeModels()

        with patch.dict(os.environ, {"GEMINI_API_KEY": "dummy"}), patch(
            "app.services.gemini_service.genai.Client", _FakeClient
        ):
            out = gemini_service.generate_text("Analisa produk", image_bytes=b"fakejpg")

        self.assertEqual(out, '{"ok": true}')
        self.assertIsInstance(captured["contents"], list)
        self.assertEqual(len(captured["contents"]), 2)

    def test_bing_images_fallback_when_google_cse_returns_403(self):
        product_image_finder._GOOGLE_CSE_DISABLED_UNTIL = 0.0
        sample_buf = BytesIO()
        Image.new("RGB", (600, 600), (80, 140, 200)).save(sample_buf, format="JPEG")
        valid_jpeg_bytes = sample_buf.getvalue()

        bing_html = (
            '<a m="{&quot;murl&quot;:&quot;https://www.shutterstock.com/skip.jpg&quot;}"></a>'
            '<a m="{&quot;murl&quot;:&quot;https://down-id.img.susercontent.com/file/id-tumbler-900ml&quot;}"></a>'
        )

        class _Resp:
            def __init__(self, status_code=200, text="", content=b"", headers=None, host="down-id.img.susercontent.com"):
                self.status_code = status_code
                self.text = text
                self.content = content
                self.headers = headers or {}
                self.url = SimpleNamespace(host=host)

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def iter_bytes(self):
                if self.content:
                    yield self.content

        class _Client:
            def __init__(self, *args, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def get(self, url, **_kwargs):
                if "googleapis.com/customsearch" in url:
                    return _Resp(status_code=403, text="PERMISSION_DENIED")
                if "bing.com/images/async" in url:
                    return _Resp(status_code=200, text=bing_html)
                return _Resp(status_code=404, host="s.shopee.co.id")

            def stream(self, _method, url, **_kwargs):
                if "susercontent.com" in url:
                    return _Resp(
                        status_code=200,
                        content=valid_jpeg_bytes,
                        headers={"content-type": "image/jpeg"},
                        host="down-id.img.susercontent.com",
                    )
                return _Resp(status_code=404, host="example.com")

        prod_id = str(uuid4())
        store = {
            "products": [
                {
                    "id": prod_id,
                    "name": "Tumbler Custom Grafir Laser 900ML",
                    "affiliate_url": "https://s.shopee.co.id/3VmXaAUyrM",
                    "image_url": None,
                }
            ]
        }
        fake_db = _FakeDB(store)

        with patch.dict(
            os.environ,
            {
                "GOOGLE_CSE_API_KEY": "cse-key",
                "GOOGLE_CSE_CX": "cse-cx",
                "ENABLE_GOOGLE_CSE": "true",
                "BROWSERLESS_TOKEN": "",
            },
        ), patch("app.services.product_image_finder.httpx.Client", _Client):
            ref = product_image_finder.resolve_product_image_reference(
                client=fake_db,
                product_id=prod_id,
                product_name="Tumbler Custom Grafir Laser 900ML",
                affiliate_url="https://s.shopee.co.id/3VmXaAUyrM",
                shop_name="Tumbler Kreatif",
            )

        self.assertEqual(ref["source"], "bing_images")
        self.assertEqual(
            ref["image_url"],
            "https://down-id.img.susercontent.com/file/id-tumbler-900ml",
        )
        self.assertEqual(
            store["products"][0]["image_url"],
            "https://down-id.img.susercontent.com/file/id-tumbler-900ml",
        )
        product_image_finder._GOOGLE_CSE_DISABLED_UNTIL = 0.0


if __name__ == "__main__":
    unittest.main()
