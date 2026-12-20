import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch
from uuid import uuid4

from app.agents.social_admin_agent import (
    _generate_safe_threads_comment,
    check_text_safety,
    get_comment_cooldown_info,
    get_social_admin_shift_info,
    is_within_active_hours,
    match_relevant_product,
    run_threads_social_admin_cycle,
)
from test_threads_integration import FakeDB

WIB = timezone(timedelta(hours=7))


class SocialAdminThreadsTests(unittest.TestCase):
    def test_active_hours_schedule_wib(self):
        # Sabtu (19 Des 2026) & Minggu (20 Des 2026): aktif sampai 00:00 WIB (23:59 masih aktif)
        active_times = [
            datetime(2026, 12, 19, 21, 0, tzinfo=WIB),
            datetime(2026, 12, 19, 23, 59, tzinfo=WIB),
            datetime(2026, 12, 20, 8, 0, tzinfo=WIB),
            datetime(2026, 12, 20, 9, 59, tzinfo=WIB),
            datetime(2026, 12, 20, 12, 30, tzinfo=WIB),
            datetime(2026, 12, 20, 18, 0, tzinfo=WIB),
            datetime(2026, 12, 20, 21, 30, tzinfo=WIB),
            datetime(2026, 12, 20, 23, 0, tzinfo=WIB),
            datetime(2026, 12, 20, 23, 59, tzinfo=WIB),
            # Senin (21 Des 2026): aktif sampai 21:00 WIB
            datetime(2026, 12, 21, 20, 59, tzinfo=WIB),
        ]
        for dt in active_times:
            self.assertTrue(is_within_active_hours(dt), f"Harus aktif pada {dt}")
            self.assertEqual(get_social_admin_shift_info(dt)["office_status"], "active_shift")
        self.assertIn(
            "18:00 - 00:00",
            get_social_admin_shift_info(datetime(2026, 12, 20, 23, 0, tzinfo=WIB))["active_windows"],
        )

        offshift_times = [
            datetime(2026, 12, 19, 0, 0, tzinfo=WIB),
            datetime(2026, 12, 20, 0, 0, tzinfo=WIB),
            datetime(2026, 12, 20, 7, 59, tzinfo=WIB),
            datetime(2026, 12, 20, 10, 0, tzinfo=WIB),
            datetime(2026, 12, 20, 11, 59, tzinfo=WIB),
            datetime(2026, 12, 20, 13, 0, tzinfo=WIB),
            datetime(2026, 12, 20, 17, 59, tzinfo=WIB),
            # Senin (21 Des 2026): tepat 00:00 dan setelah 21:00 sudah off-shift (joget)
            datetime(2026, 12, 21, 0, 0, tzinfo=WIB),
            datetime(2026, 12, 21, 21, 0, tzinfo=WIB),
            datetime(2026, 12, 21, 22, 40, tzinfo=WIB),
        ]
        for dt in offshift_times:
            self.assertFalse(is_within_active_hours(dt), f"Harus off-shift pada {dt}")
            self.assertEqual(get_social_admin_shift_info(dt)["office_status"], "dancing")

    def test_safety_filter_blocks_profanity_sara_racism_insult_and_incitement(self):
        unsafe_samples = [
            "Produk ini anjing banget sih kualitasnya",
            "Dasar kafir sesat jangan beli di situ",
            "Serang rame toko penipu ulung itu!",
            "Dasar bodoh otak udang kampungan",
            "Mati aja sana pecundang",
        ]
        for sample in unsafe_samples:
            safe, reason = check_text_safety(sample)
            self.assertFalse(safe, f"Seharusnya diblokir: {sample}")
            self.assertTrue(bool(reason))

        safe_samples = [
            "Setuju banget, tas kerja yang rapi bikin perjalanan jauh lebih nyaman ya!",
            "Makasih sudah mampir, kalau butuh referensi tumbler stainless bisa cek link ini ya.",
        ]
        for sample in safe_samples:
            safe, reason = check_text_safety(sample)
            self.assertTrue(safe, f"Seharusnya aman: {sample} ({reason})")

    def test_product_matching_and_affiliate_link_insertion(self):
        products = [
            {
                "id": str(uuid4()),
                "name": "BAGSMART Travel Backpack Tas Ransel Laptop 38L Waterproof",
                "category": "Tas & Aksesoris",
                "description": "Tas ransel laptop anti air nyaman untuk kerja dan traveling",
                "shop_name": "Bagsmart Official",
                "affiliate_url": "https://s.shopee.co.id/3g6AiQtozb",
                "sold_count": 500,
                "status": "done",
            },
            {
                "id": str(uuid4()),
                "name": "Tumbler Stainless 900ml Sedotan Handle",
                "category": "Perlengkapan Minum",
                "description": "Botol minum tahan dingin dan panas",
                "shop_name": "Tumbler Shop",
                "affiliate_url": "https://s.shopee.co.id/tumbler900",
                "sold_count": 300,
                "status": "done",
            },
        ]

        matched = match_relevant_product(
            "Lagi nyari tas ransel laptop waterproof yang muat banyak buat kerja harian nih",
            products,
        )
        self.assertIsNotNone(matched)
        self.assertEqual(matched["affiliate_url"], "https://s.shopee.co.id/3g6AiQtozb")

        with patch(
            "app.agents.social_admin_agent.generate_json",
            return_value={
                "comment": "Kalau sering bawa laptop kerja, ransel anti air berkapasitas lega memang ngebantu banget. Boleh intip opsi praktis ini: https://s.shopee.co.id/3g6AiQtozb",
                "include_affiliate_link": True,
                "tone": "ramah",
            },
        ):
            generated = _generate_safe_threads_comment(
                mode="viral_comment",
                target_text="Butuh rekomendasi tas ransel laptop anti air",
                topic_keyword="tas kerja",
                product=matched,
                is_exact_product_match=True,
            )

        self.assertTrue(generated["safe"])
        self.assertEqual(generated["affiliate_url"], "https://s.shopee.co.id/3g6AiQtozb")
        self.assertIn("https://s.shopee.co.id/3g6AiQtozb", generated["comment"])
        self.assertLessEqual(len(generated["comment"]), 500)

    def test_cycle_sleeping_outside_active_hours_and_runs_when_active(self):
        # Senin 22:40 WIB (weekday setelah 21:00 = off-shift / joget)
        sleeping_dt = datetime(2026, 12, 21, 22, 40, tzinfo=WIB)
        sleep_res = run_threads_social_admin_cycle(force=False, now=sleeping_dt)
        self.assertEqual(sleep_res["status"], "sleeping")
        self.assertEqual(sleep_res["shift"]["office_status"], "dancing")
        self.assertEqual(sleep_res["viral_comments_posted"], 0)

        prod_id = str(uuid4())
        target_id = str(uuid4())
        store = {
            "products": [
                {
                    "id": prod_id,
                    "name": "Tumbler Stainless 900ml",
                    "category": "Rumah Tangga",
                    "description": "Tumbler tahan panas dingin",
                    "shop_name": "Official Shop",
                    "affiliate_url": "https://s.shopee.co.id/tumbler900",
                    "sold_count": 400,
                    "status": "done",
                }
            ],
            "social_admin_logs": [],
            "social_admin_targets": [
                {
                    "id": target_id,
                    "platform": "threads",
                    "target_post_id": "18447960040180949",
                    "target_url": "https://www.threads.com/@fachrul_a17/post/DhLNOhylUMd",
                    "topic_keyword": "tumbler harian",
                    "source_text": "Lagi rame bahas tumbler stainless buat kerja",
                    "status": "pending",
                }
            ],
        }
        fake_db = FakeDB(store)

        me_resp = MagicMock(is_error=False, is_success=True)
        me_resp.json.return_value = {"id": "29523638167289912", "username": "fachrul_a17"}

        own_posts_resp = MagicMock(is_error=False, is_success=True)
        own_posts_resp.json.return_value = {
            "data": [{"id": "18447960040180949", "text": "Review tas kerja", "permalink": "https://threads.com/p/1"}]
        }

        replies_resp = MagicMock(is_error=False, is_success=True, status_code=200)
        replies_resp.json.return_value = {
            "data": [
                {
                    "id": "9988776655",
                    "text": "Kak bagus banget infonya, bahannya awet ga?",
                    "username": "budi_s",
                    "permalink": "https://threads.com/c/1",
                },
                {
                    "id": "9988776600",
                    "text": "Dasar bodoh otak udang penipu!",
                    "username": "akun_toxic",
                },
            ]
        }

        kw_403_resp = MagicMock(is_error=True, is_success=False, status_code=403)
        kw_403_resp.json.return_value = {"error": {"message": "No permission", "code": 10}}

        create_resp = MagicMock(is_error=False, is_success=True)
        create_resp.json.return_value = {"id": "container_1"}

        pub_resp = MagicMock(is_error=False, is_success=True)
        pub_resp.json.return_value = {"id": "reply_pub_1"}

        meta_resp = MagicMock(is_error=False, is_success=True)
        meta_resp.json.return_value = {"id": "reply_pub_1", "permalink": "https://threads.com/r/1"}

        mock_client = MagicMock()
        mock_client.__enter__.return_value = mock_client
        mock_client.get.side_effect = [
            me_resp,
            own_posts_resp,
            replies_resp,
            meta_resp,
            kw_403_resp,
            meta_resp,
        ]
        mock_client.post.side_effect = [
            create_resp,
            pub_resp,
            create_resp,
            pub_resp,
        ]

        active_dt = datetime(2026, 12, 20, 8, 30, tzinfo=WIB)
        with patch(
            "app.agents.social_admin_agent.get_connected_social_account",
            return_value={"access_token": "tok_threads", "account": {"account_label": "@fachrul_a17"}},
        ), patch("app.agents.social_admin_agent.db", return_value=fake_db), patch(
            "app.agents.social_admin_agent.httpx.Client", return_value=mock_client
        ), patch(
            "app.agents.social_admin_agent._fetch_live_viral_topics", return_value=["tumbler harian"]
        ), patch("app.agents.social_admin_agent.time.sleep", return_value=None), patch(
            "app.agents.social_admin_agent.generate_json",
            side_effect=[
                {"comment": "Makasih Kak Budi! Bahannya kokoh dan nyaman buat harian kok.", "include_affiliate_link": False},
                {"comment": "Betul, tumbler tahan dingin bikin kerja makin semangat. Cek referensi ini: https://s.shopee.co.id/tumbler900", "include_affiliate_link": True},
            ],
        ):
            res = run_threads_social_admin_cycle(force=False, now=active_dt)

        self.assertTrue(res["success"])
        # Maksimal 1 komentar per siklus agar jeda 15 menit terjaga
        self.assertEqual(res["auto_replies_posted"], 1)
        self.assertEqual(res["viral_comments_posted"], 0)
        # Komentar #1 diposting, jadi loop langsung berhenti (komentar toxic #2 belum diproses sampai siklus berikutnya)
        skipped = [r for r in store["social_admin_logs"] if r.get("status") == "skipped"]
        self.assertEqual(len(skipped), 0)
        self.assertEqual(store["social_admin_targets"][0]["status"], "pending")

        # Simulasikan timestamp log posted pada 08:30 WIB lalu jalankan ulang 5 menit kemudian (08:35 WIB) -> cooldown
        for row in store["social_admin_logs"]:
            if row.get("status") == "posted":
                row["created_at"] = active_dt.astimezone(timezone.utc).isoformat()

        cd_info = get_comment_cooldown_info(active_dt, now=active_dt + timedelta(minutes=5))
        self.assertFalse(cd_info["can_comment"])
        self.assertEqual(cd_info["remaining_minutes"], 10)

        with patch(
            "app.agents.social_admin_agent.get_connected_social_account",
            return_value={"access_token": "tok_threads", "account": {"account_label": "@fachrul_a17"}},
        ), patch("app.agents.social_admin_agent.db", return_value=fake_db):
            cd_res = run_threads_social_admin_cycle(force=True, now=active_dt + timedelta(minutes=5))

        self.assertEqual(cd_res["status"], "cooldown")
        self.assertEqual(cd_res["cooldown"]["remaining_minutes"], 10)

        # Setelah 15 menit (08:45 WIB), komentar berikutnya (viral target) boleh dikirim
        later_client = MagicMock()
        later_client.__enter__.return_value = later_client
        later_client.get.side_effect = [
            me_resp,
            own_posts_resp,
            replies_resp,
            kw_403_resp,
            meta_resp,
        ]
        later_client.post.side_effect = [create_resp, pub_resp]

        with patch(
            "app.agents.social_admin_agent.get_connected_social_account",
            return_value={"access_token": "tok_threads", "account": {"account_label": "@fachrul_a17"}},
        ), patch("app.agents.social_admin_agent.db", return_value=fake_db), patch(
            "app.agents.social_admin_agent.httpx.Client", return_value=later_client
        ), patch(
            "app.agents.social_admin_agent._fetch_live_viral_topics", return_value=["tumbler harian"]
        ), patch("app.agents.social_admin_agent.time.sleep", return_value=None), patch(
            "app.agents.social_admin_agent.generate_json",
            return_value={
                "comment": "Betul, tumbler tahan dingin bikin kerja makin semangat. Cek referensi ini: https://s.shopee.co.id/tumbler900",
                "include_affiliate_link": True,
            },
        ):
            res_later = run_threads_social_admin_cycle(force=False, now=active_dt + timedelta(minutes=15))

        self.assertTrue(res_later["success"])
        self.assertEqual(res_later["viral_comments_posted"], 1)
        self.assertTrue(any("threads_keyword_search" in w for w in res_later["permission_warnings"]))
        self.assertEqual(store["social_admin_targets"][0]["status"], "commented")
        skipped_after = [r for r in store["social_admin_logs"] if r.get("status") == "skipped"]
        self.assertEqual(len(skipped_after), 1)


if __name__ == "__main__":
    unittest.main()
