import os
import tempfile
import unittest
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from PIL import Image, ImageChops

from app.agents.design_agent import (
    _load_model_reference,
    _normalize_blueprint,
    _resolve_model_segment,
    run_design_agent,
)
from app.services import gemini_service, image_renderer


def _make_jpeg_bytes(color=(120, 160, 140), size=(400, 400)) -> bytes:
    w, h = size
    img = Image.new("RGB", (w, h), color)
    px = img.load()
    for y in range(h):
        for x in range(w):
            px[x, y] = (
                (color[0] + (x * 3 + y) % 97) % 256,
                (color[1] + (x + y * 5) % 89) % 256,
                (color[2] + (x * 7 + y * 2) % 83) % 256,
            )
    buf = BytesIO()
    img.save(buf, format="JPEG", quality=92)
    return buf.getvalue()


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


class TestDesignAgentModelsAndConcepts(unittest.TestCase):
    def test_model_segment_resolution_maps_exact_4_segments_and_none_otherwise(self):
        self.assertEqual(
            _resolve_model_segment(
                {"name": "Anesca Aluna Dress Gamis Wanita", "category": "Fashion"},
                {},
                {"target_audience": "wanita_dewasa"},
            ),
            "wanita_dewasa",
        )
        self.assertEqual(
            _resolve_model_segment(
                {"name": "Kaos Polo Pria Dewasa", "category": "Fashion Pria"},
                {},
                {"target_audience": "pria_dewasa"},
            ),
            "laki_laki_dewasa",
        )
        self.assertEqual(
            _resolve_model_segment(
                {"name": "Tas Ransel Sekolah Remaja Wanita Korean Style", "category": "Tas"},
                {},
                {"target_audience": "wanita_dewasa"},
            ),
            "remaja_wanita",
        )
        self.assertEqual(
            _resolve_model_segment(
                {"name": "Setelan Koko Anak Laki-Laki", "category": "Anak"},
                {},
                {"target_audience": "anak_laki_laki"},
            ),
            "anak_laki_laki",
        )
        # Selain 4 kategori di atas wajib tanpa model ("none")
        self.assertEqual(
            _resolve_model_segment(
                {"name": "Dress Pesta Anak Perempuan", "category": "Anak"},
                {},
                {"target_audience": "anak_perempuan"},
            ),
            "none",
        )
        self.assertEqual(
            _resolve_model_segment(
                {"name": "CucuLemon Tumbler Stainless 890ML", "category": "Rumah"},
                {},
                {"target_audience": "unisex"},
                llm_segment="wanita_dewasa",
            ),
            "none",
        )

    def test_load_model_reference_finds_all_four_models_in_frontend_model(self):
        expected = {
            "wanita_dewasa": "wanita_dewasa.jpg",
            "laki_laki_dewasa": "laki_laki_dewasa.jpg",
            "remaja_wanita": "remaja_wanita.jpg",
            "anak_laki_laki": "anak_laki_laki.png",
        }
        for segment, expected_file in expected.items():
            raw, mime, fname = _load_model_reference(segment)
            self.assertEqual(fname, expected_file)
            self.assertIsNotNone(raw)
            self.assertGreater(len(raw), 10000)
            self.assertIn(mime, ("image/jpeg", "image/png"))

        raw_none, _, fname_none = _load_model_reference("none")
        self.assertIsNone(raw_none)
        self.assertIsNone(fname_none)

    def test_normalize_blueprint_suppresses_text_for_threads_only(self):
        fb = _normalize_blueprint(
            {"headline": "Teman Kerja Harian", "badge_text": "Pagi Produktif"},
            "facebook",
            model_segment="laki_laki_dewasa",
            model_filename="laki_laki_dewasa.jpg",
        )
        th = _normalize_blueprint(
            {"headline": "Judul Internal", "badge_text": "Should Be Cleared"},
            "threads",
            model_segment="laki_laki_dewasa",
            model_filename="laki_laki_dewasa.jpg",
        )
        self.assertFalse(fb["suppress_text_overlay"])
        self.assertEqual(fb["badge_text"], "Pagi Produktif")
        self.assertTrue(fb["use_human_model"])
        self.assertTrue(th["suppress_text_overlay"])
        self.assertEqual(th["badge_text"], "")

    def test_renderer_respects_threads_zero_text_fb_pill_ig_cta_and_model_fallback(self):
        ai_raw = _make_jpeg_bytes((210, 195, 175), size=(1080, 1080))
        ai_tall = _make_jpeg_bytes((205, 180, 155), size=(1080, 1920))
        prod_raw = _make_jpeg_bytes((110, 145, 115), size=(500, 500))
        model_raw = _make_jpeg_bytes((185, 155, 135), size=(600, 800))

        with tempfile.TemporaryDirectory() as tmpdir, patch.object(
            image_renderer, "OUTPUT_DIR", tmpdir
        ):
            # Threads candid AI image must remain completely free of overlay text
            threads_path = image_renderer.render_design(
                uuid4(),
                {"aspect_ratio": "1:1", "headline": "Judul", "suppress_text_overlay": True},
                ai_product_visual_bytes=ai_raw,
            )
            with Image.open(threads_path) as threads_img, Image.open(BytesIO(ai_raw)) as orig:
                diff = ImageChops.difference(threads_img.convert("RGB"), orig.convert("RGB"))
                self.assertIsNone(diff.getbbox())

            # Facebook lifestyle should draw pill + headline
            fb_path = image_renderer.render_design(
                uuid4(),
                {
                    "aspect_ratio": "1:1",
                    "badge_text": "Teman Kerja Harian",
                    "headline": "Biar Gak Jajan Minum di Jalan",
                    "suppress_text_overlay": False,
                },
                ai_product_visual_bytes=ai_raw,
            )
            with Image.open(fb_path) as fb_img:
                self.assertEqual(fb_img.size, (1080, 1080))

            # Instagram Story 9:16 should draw editorial headline + bottom pill CTA
            ig_path = image_renderer.render_design(
                uuid4(),
                {
                    "aspect_ratio": "9:16",
                    "headline": "Detail Kecil Bikin Nyaman",
                    "cta": "Intip Detailnya",
                    "typography_style": "serif_luxury",
                    "suppress_text_overlay": False,
                },
                ai_product_visual_bytes=ai_tall,
            )
            with Image.open(ig_path) as ig_img:
                self.assertEqual(ig_img.size, (1080, 1920))

            # Pillow fallback with model_reference_bytes + product_reference_bytes
            fb_fallback = image_renderer.render_design(
                uuid4(),
                {"aspect_ratio": "1:1", "headline": "Gamis Nyaman", "suppress_text_overlay": False},
                ai_product_visual_bytes=None,
                product_reference_bytes=prod_raw,
                model_reference_bytes=model_raw,
            )
            self.assertTrue(os.path.exists(fb_fallback))

    def test_run_design_agent_passes_model_bytes_for_wanita_and_skips_for_unisex(self):
        run_id_woman = uuid4()
        prod_woman_id = str(uuid4())
        prod_bytes = _make_jpeg_bytes((100, 130, 160))

        def _make_store(run_id, prod_id, prod_name, target_audience):
            return {
                "agent_runs": [{"id": str(run_id), "product_id": prod_id}],
                "products": [
                    {
                        "id": prod_id,
                        "name": prod_name,
                        "category": "Fashion" if target_audience == "wanita_dewasa" else "Rumah",
                        "price": 135000,
                        "image_url": "https://down-id.img.susercontent.com/file/p.jpg",
                        "affiliate_url": "https://s.shopee.co.id/abc",
                    }
                ],
                "agent_tasks": [
                    {"id": str(uuid4()), "run_id": str(run_id), "agent_name": "research", "status": "done", "output_data": {"product_name": prod_name}},
                    {"id": str(uuid4()), "run_id": str(run_id), "agent_name": "copywriter", "status": "done", "output_data": {"target_audience": target_audience}},
                    {"id": str(uuid4()), "run_id": str(run_id), "agent_name": "design", "status": "pending", "output_data": None},
                ],
                "image_assets": [],
            }

        def _fake_blueprint_json(*_args, **_kwargs):
            return {
                "model_segment": "wanita_dewasa",
                "facebook": {"aspect_ratio": "1:1", "layout_architecture": "lifestyle_split_warm", "badge_text": "Harian", "headline": "Bikin Rapi", "image_generation_prompt": "Lifestyle room"},
                "instagram": {"aspect_ratio": "9:16", "layout_architecture": "editorial_fashion_magazine", "headline": "Detail Nyaman", "cta": "Intip Detailnya", "image_generation_prompt": "Editorial studio"},
                "threads": {"aspect_ratio": "1:1", "layout_architecture": "cozy_home_card", "headline": "Candid", "image_generation_prompt": "Candid cafe"},
            }

        captured_model_refs = []

        def _fake_generate_image(**kwargs):
            captured_model_refs.append(kwargs.get("model_image_bytes"))
            return _make_jpeg_bytes((200, 180, 170), size=(1080, 1080))

        store_w = _make_store(run_id_woman, prod_woman_id, "Anesca Gamis Wanita Dewasa", "wanita_dewasa")
        with tempfile.TemporaryDirectory() as tmpdir, patch(
            "app.agents.design_agent.db", return_value=_FakeDB(store_w)
        ), patch("app.agents.design_agent.mark_task_running"), patch(
            "app.agents.design_agent.mark_task_done"
        ), patch(
            "app.agents.design_agent.resolve_product_image_reference",
            return_value={"image_url": "https://down-id.img.susercontent.com/file/p.jpg", "image_bytes": prod_bytes},
        ), patch(
            "app.agents.design_agent.generate_json", side_effect=_fake_blueprint_json
        ), patch(
            "app.agents.design_agent.generate_image", side_effect=_fake_generate_image
        ), patch(
            "app.agents.design_agent.upload_image", side_effect=lambda asset_id, local_path: f"images/{asset_id}.png"
        ), patch.object(image_renderer, "OUTPUT_DIR", tmpdir):
            res_w = run_design_agent(run_id_woman)

        self.assertEqual(res_w["output_data"]["model_segment"], "wanita_dewasa")
        self.assertEqual(res_w["output_data"]["model_file"], "wanita_dewasa.jpg")
        self.assertEqual(len(captured_model_refs), 3)
        self.assertTrue(all(ref is not None for ref in captured_model_refs))

        # Sekarang uji produk unisex -> harus tanpa model!
        captured_model_refs.clear()
        run_id_uni = uuid4()
        prod_uni_id = str(uuid4())
        store_u = _make_store(run_id_uni, prod_uni_id, "Tumbler Stainless 890ml", "unisex")
        with tempfile.TemporaryDirectory() as tmpdir, patch(
            "app.agents.design_agent.db", return_value=_FakeDB(store_u)
        ), patch("app.agents.design_agent.mark_task_running"), patch(
            "app.agents.design_agent.mark_task_done"
        ), patch(
            "app.agents.design_agent.resolve_product_image_reference",
            return_value={"image_url": "https://down-id.img.susercontent.com/file/p.jpg", "image_bytes": prod_bytes},
        ), patch(
            "app.agents.design_agent.generate_json", side_effect=_fake_blueprint_json
        ), patch(
            "app.agents.design_agent.generate_image", side_effect=_fake_generate_image
        ), patch(
            "app.agents.design_agent.upload_image", side_effect=lambda asset_id, local_path: f"images/{asset_id}.png"
        ), patch.object(image_renderer, "OUTPUT_DIR", tmpdir):
            res_u = run_design_agent(run_id_uni)

        self.assertEqual(res_u["output_data"]["model_segment"], "none")
        self.assertIsNone(res_u["output_data"]["model_file"])
        self.assertEqual(len(captured_model_refs), 3)
        self.assertTrue(all(ref is None for ref in captured_model_refs))

    def test_cloudflare_sends_both_product_and_model_references(self):
        captured = {}
        fake_b64 = __import__("base64").b64encode(_make_jpeg_bytes((150, 150, 150))).decode("ascii")

        def _fake_post(url, headers=None, data=None, files=None, timeout=None):
            captured["url"] = url
            captured["data"] = data
            captured["files"] = files
            return SimpleNamespace(
                status_code=200,
                text="",
                json=lambda: {"success": True, "result": {"image": fake_b64}, "errors": []},
            )

        with patch.dict(
            os.environ,
            {
                "ENABLE_CLOUDFLARE_IMAGE_FALLBACK": "true",
                "CLOUDFLARE_ACCOUNT_ID": "acc123",
                "CLOUDFLARE_API_TOKEN": "tok123",
            },
        ), patch("app.services.gemini_service.httpx.post", side_effect=_fake_post):
            out = gemini_service.generate_cloudflare_image(
                prompt="PRODUCT:\nGamis\nHUMAN MODEL DIRECTION:\nWanita dewasa",
                aspect_ratio="1:1",
                reference_image_bytes=_make_jpeg_bytes((100, 100, 100)),
                model_image_bytes=_make_jpeg_bytes((200, 180, 160)),
            )

        self.assertIsNotNone(out)
        self.assertIn("input_image_0", captured["files"])
        self.assertIn("input_image_1", captured["files"])


if __name__ == "__main__":
    unittest.main()
