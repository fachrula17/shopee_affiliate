import unittest
from unittest.mock import patch
from uuid import uuid4

from app.agents.copywriter_agent import _ensure_affiliate_link_in_content
from app.integrations.threads_publisher import format_threads_caption
from app.services.affiliate_catalog_service import (
    approve_catalog_product,
    cleanup_rejected_publishing_job,
    parse_shopee_affiliate_csv,
    reject_catalog_product,
    select_catalog_batch,
)
from app.services.product_image_finder import backfill_missing_product_images
from test_threads_integration import FakeDB


class AffiliateCatalogTests(unittest.TestCase):
    def test_parse_shopee_affiliate_csv_indonesian_headers(self):
        csv_text = (
            "Nama Produk,Link Affiliate,Harga,Kategori,URL Gambar,Rating,Jumlah Pembelian,Komisi,Komisi Ekstra\n"
            '"Botol Vacuum 1L","https://shope.ee/abc123","Rp89.000","Dapur","https://cf.shopee.co.id/1.jpg",5,"1,2rb","Rp12.500",ya\n'
        ).encode("utf-8")

        items = parse_shopee_affiliate_csv(csv_text)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["name"], "Botol Vacuum 1L")
        self.assertEqual(items[0]["price"], 89000.0)
        self.assertEqual(items[0]["rating"], 5.0)
        self.assertEqual(items[0]["sold_count"], 1200)
        self.assertEqual(items[0]["commission"], 12500.0)
        self.assertTrue(items[0]["extra_commission"])

    def test_parse_real_shopee_affiliate_csv_format(self):
        csv_text = (
            "\ufeffID Produk,Nama Produk,Harga,Penjualan,Nama Toko,Komisi hingga,Komisi,Link Produk,Link Komisi Ekstra\n"
            '54518441747,Anesca - Aluna Dress,"138,3RB",1RB+,anesca store,"11,5%",Rp15.210,https://shopee.co.id/product/809036651/54518441747,https://s.shopee.co.id/6L6ixNKC6g\n'
            '43552063639,"Jas Hujan 2IN1","199,5RB",59,BOSSH STORE,"16,5%",Rp31.920,https://shopee.co.id/product/1421408342/43552063639,https://s.shopee.co.id/30qGzFWssF\n'
        ).encode("utf-8")

        items = parse_shopee_affiliate_csv(csv_text)
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0]["external_item_id"], "54518441747")
        self.assertEqual(items[0]["affiliate_url"], "https://s.shopee.co.id/6L6ixNKC6g")
        self.assertEqual(items[0]["price"], 138300.0)
        self.assertEqual(items[0]["sold_count"], 1000)
        self.assertEqual(items[0]["shop_name"], "anesca store")
        self.assertEqual(items[0]["commission_rate"], 11.5)
        self.assertEqual(items[0]["commission"], 15210.0)
        self.assertIsNone(items[0]["rating"])
        self.assertTrue(items[0]["extra_commission"])
        self.assertEqual(items[1]["sold_count"], 59)

    def test_select_catalog_batch_picks_top_3_and_prevents_duplicate_slot(self):
        store = {
            "affiliate_product_catalog": [
                {"id": str(uuid4()), "name": "Low Rating", "affiliate_url": "https://s.id/1", "rating": 4.9, "sold_count": 300, "commission": 10000, "extra_commission": True, "status": "available"},
                {"id": str(uuid4()), "name": "Low Sold", "affiliate_url": "https://s.id/2", "rating": 5.0, "sold_count": 100, "commission": 10000, "extra_commission": True, "status": "available"},
                {"id": str(uuid4()), "name": "No Comm", "affiliate_url": "https://s.id/3", "rating": 5.0, "sold_count": 500, "commission": 0, "extra_commission": False, "status": "available"},
                {"id": str(uuid4()), "name": "Good A", "affiliate_url": "https://s.id/4", "rating": 5.0, "sold_count": 200, "commission": 5000, "extra_commission": True, "status": "available"},
                {"id": str(uuid4()), "name": "Good B", "affiliate_url": "https://s.id/5", "rating": 5.0, "sold_count": 400, "commission": 15000, "extra_commission": True, "status": "available"},
                {"id": str(uuid4()), "name": "Good C", "affiliate_url": "https://s.id/6", "rating": 5.0, "sold_count": 150, "commission": 25000, "extra_commission": True, "status": "available"},
                {"id": str(uuid4()), "name": "Good D", "affiliate_url": "https://s.id/7", "rating": 5.0, "sold_count": 110, "commission": 1000, "extra_commission": True, "status": "available"},
            ]
        }
        fake_db = FakeDB(store)
        q_cls = fake_db.table("x").__class__

        class CatalogQuery(q_cls):
            def in_(self, key, values):
                self.filters.append((key, list(values)))
                return self

            def _matches(self, row):
                for k, v in self.filters:
                    if isinstance(v, list):
                        if row.get(k) not in v:
                            return False
                    elif row.get(k) != v:
                        return False
                return True

        fake_db.table = lambda name: CatalogQuery(name, store)

        with patch("app.services.affiliate_catalog_service.db", return_value=fake_db):
            first = select_catalog_batch(slot="08:00", limit=3)
            second = select_catalog_batch(slot="08:00", limit=3)

        self.assertFalse(first["already_processed"])
        self.assertEqual(len(first["selected"]), 3)
        # Prioritas utama: terjual paling banyak (sold_count DESC), lalu komisi paling besar (commission DESC)
        self.assertEqual([x["name"] for x in first["selected"]], ["Good B", "Good A", "Good C"])
        self.assertTrue(second["already_processed"])
        self.assertEqual(len(second["selected"]), 0)

    def test_approve_and_reject_catalog_product_deletes_data_and_storage(self):
        cat_ok = str(uuid4())
        cat_rej = str(uuid4())
        prod_rej_id = str(uuid4())
        run_rej_id = str(uuid4())
        store = {
            "affiliate_product_catalog": [
                {
                    "id": cat_ok,
                    "name": "Produk Disetujui",
                    "affiliate_url": "https://shope.ee/ok",
                    "price": 50000,
                    "category": "Rumah",
                    "image_url": "https://cf.shopee.co.id/ok.jpg",
                    "rating": 5.0,
                    "sold_count": 200,
                    "commission": 8000,
                    "status": "pending_approval",
                },
                {
                    "id": cat_rej,
                    "name": "Produk Ditolak",
                    "affiliate_url": "https://shope.ee/no",
                    "imported_product_id": prod_rej_id,
                    "status": "pending_approval",
                },
            ],
            "products": [
                {"id": prod_rej_id, "name": "Produk Ditolak", "affiliate_url": "https://shope.ee/no", "status": "waiting"},
            ],
            "agent_runs": [
                {"id": run_rej_id, "product_id": prod_rej_id, "status": "waiting_approval"},
            ],
            "image_assets": [
                {"id": str(uuid4()), "product_id": prod_rej_id, "run_id": run_rej_id, "image_path": "asset/rej_1.png"},
            ],
            "publishing_jobs": [
                {"id": str(uuid4()), "run_id": run_rej_id, "media_path": "asset/rej_2.png", "status": "pending_approval"},
            ],
            "agent_tasks": [],
        }
        fake_db = FakeDB(store)
        removed_paths = []

        with (
            patch("app.services.affiliate_catalog_service.db", return_value=fake_db),
            patch("app.services.database.db", return_value=fake_db),
            patch("app.services.product_image_finder.download_and_validate_image", return_value=b"fake-jpeg"),
            patch("app.services.affiliate_catalog_service.delete_storage_files", side_effect=lambda paths: removed_paths.extend(paths) or paths),
        ):
            res_ok = approve_catalog_product(cat_ok)
            res_rej = reject_catalog_product(cat_rej)

        self.assertTrue(res_ok["success"])
        self.assertEqual(len(store["products"]), 1)
        self.assertEqual(store["products"][0]["name"], "Produk Disetujui")
        self.assertEqual(store["products"][0]["status"], "waiting")
        self.assertEqual(store["affiliate_product_catalog"][0]["status"], "approved")

        # Produk ditolak benar-benar terhapus dari catalog, products, agent_runs, image_assets, dan storage
        self.assertTrue(res_rej["success"])
        self.assertTrue(res_rej["deleted"])
        self.assertEqual(len(store["affiliate_product_catalog"]), 1)
        self.assertEqual(len(store["agent_runs"]), 0)
        self.assertEqual(len(store["image_assets"]), 0)
        self.assertIn("asset/rej_1.png", removed_paths)
        self.assertIn("asset/rej_2.png", removed_paths)

    def test_approve_catalog_product_resolves_null_image_and_saves_to_products(self):
        cat_id = str(uuid4())
        resolved_img = "https://down-id.img.susercontent.com/file/resolved-dress-123.jpg"
        store = {
            "affiliate_product_catalog": [
                {
                    "id": cat_id,
                    "name": "Anesca - Aluna Dress",
                    "affiliate_url": "https://s.shopee.co.id/6L6ixNKC6g",
                    "shop_name": "anesca store",
                    "price": 138300,
                    "image_url": None,
                    "sold_count": 1000,
                    "commission": 15210,
                    "status": "pending_approval",
                }
            ],
            "products": [],
        }
        fake_db = FakeDB(store)

        with (
            patch("app.services.affiliate_catalog_service.db", return_value=fake_db),
            patch(
                "app.services.product_image_finder._quick_http_shopee_meta",
                return_value=(None, []),
            ),
            patch(
                "app.services.product_image_finder.search_google_cse_images",
                return_value=[],
            ),
            patch(
                "app.services.product_image_finder.search_bing_images",
                return_value=[resolved_img],
            ),
            patch(
                "app.services.product_image_finder.download_and_validate_image",
                return_value=b"valid-jpeg-bytes",
            ),
        ):
            res = approve_catalog_product(cat_id)

        self.assertTrue(res["success"])
        self.assertEqual(store["affiliate_product_catalog"][0]["image_url"], resolved_img)
        self.assertEqual(len(store["products"]), 1)
        self.assertEqual(store["products"][0]["image_url"], resolved_img)
        self.assertEqual(store["products"][0]["status"], "waiting")

    def test_backfill_missing_product_images_updates_null_rows(self):
        prod_id = str(uuid4())
        resolved_img = "https://down-id.img.susercontent.com/file/backfilled-tumbler.jpg"
        store = {
            "products": [
                {
                    "id": prod_id,
                    "name": "CucuLemon Tumbler 890ML",
                    "affiliate_url": "https://s.shopee.co.id/4B2ENOSRVI",
                    "image_url": None,
                }
            ],
            "affiliate_product_catalog": [
                {
                    "id": str(uuid4()),
                    "name": "CucuLemon Tumbler 890ML",
                    "affiliate_url": "https://s.shopee.co.id/4B2ENOSRVI",
                    "imported_product_id": prod_id,
                    "image_url": None,
                }
            ],
        }
        fake_db = FakeDB(store)
        q_cls = fake_db.table("x").__class__

        class NullFilterQuery(q_cls):
            def is_(self, key, val):
                target = None if str(val).lower() == "null" else val
                self.filters.append((key, target))
                return self

        fake_db.table = lambda name: NullFilterQuery(name, store)

        with (
            patch("app.services.database.db", return_value=fake_db),
            patch(
                "app.services.product_image_finder._quick_http_shopee_meta",
                return_value=(None, []),
            ),
            patch(
                "app.services.product_image_finder.search_google_cse_images",
                return_value=[],
            ),
            patch(
                "app.services.product_image_finder.search_bing_images",
                return_value=[resolved_img],
            ),
            patch(
                "app.services.product_image_finder.download_and_validate_image",
                return_value=b"valid-jpeg-bytes",
            ),
        ):
            res = backfill_missing_product_images(limit=10, include_catalog=True)

        self.assertTrue(res["success"])
        self.assertEqual(res["updated_products_count"], 1)
        self.assertEqual(store["products"][0]["image_url"], resolved_img)
        self.assertEqual(store["affiliate_product_catalog"][0]["image_url"], resolved_img)

    def test_cleanup_rejected_publishing_job_purges_product_when_all_jobs_rejected(self):
        cat_id = str(uuid4())
        prod_id = str(uuid4())
        run_id = str(uuid4())
        job_id = str(uuid4())
        store = {
            "affiliate_product_catalog": [
                {"id": cat_id, "name": "Produk X", "affiliate_url": "https://shope.ee/x", "imported_product_id": prod_id, "status": "approved"},
            ],
            "products": [
                {"id": prod_id, "name": "Produk X", "affiliate_url": "https://shope.ee/x", "status": "done"},
            ],
            "agent_runs": [
                {"id": run_id, "product_id": prod_id, "status": "waiting_approval"},
            ],
            "image_assets": [
                {"id": str(uuid4()), "product_id": prod_id, "run_id": run_id, "image_path": "asset/x_threads.png"},
            ],
            "publishing_jobs": [
                {"id": job_id, "run_id": run_id, "media_path": "asset/x_threads.png", "status": "rejected"},
            ],
        }
        fake_db = FakeDB(store)
        removed_paths = []

        with (
            patch("app.services.affiliate_catalog_service.db", return_value=fake_db),
            patch("app.services.affiliate_catalog_service.delete_storage_files", side_effect=lambda paths: removed_paths.extend(paths) or paths),
        ):
            cleanup = cleanup_rejected_publishing_job(job_id)

        self.assertTrue(cleanup["purged_product"])
        self.assertIn("asset/x_threads.png", removed_paths)
        self.assertEqual(len(store["products"]), 0)
        self.assertEqual(len(store["affiliate_product_catalog"]), 0)
        self.assertEqual(len(store["image_assets"]), 0)

    def test_copywriter_and_threads_preserve_affiliate_link(self):
        url = "https://shope.ee/link-asli-produk"
        data = {
            "threads": {"title": "t", "caption": "Cerita panjang " * 40, "cta": "Cek ya"},
            "instagram_reels": {"title": "r", "caption": "Cerita reels", "cta": "Klik"},
            "instagram_story": {"title": "s", "caption": "Cerita story", "cta": "Tap"},
            "instagram": {"title": "i", "caption": "Cerita ig", "cta": "Lihat"},
            "facebook": {"title": "f", "caption": "Cerita fb", "cta": "Info"},
        }
        ensured = _ensure_affiliate_link_in_content(data, url)
        for plat in ("threads", "instagram_reels", "instagram_story", "instagram", "facebook"):
            self.assertIn(url, ensured[plat]["cta"])

        combined_threads = f"{ensured['threads']['caption']}\n\n{ensured['threads']['cta']}"
        formatted = format_threads_caption(combined_threads)
        self.assertLessEqual(len(formatted), 500)
        self.assertIn(url, formatted)


if __name__ == "__main__":
    unittest.main()
