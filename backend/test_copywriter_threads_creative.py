import unittest
from unittest.mock import patch
from uuid import uuid4

from app.agents.copywriter_agent import (
    MAX_THREADS_COMMENT_LENGTH,
    STORY_ANGLES,
    _clamp_threads_comment,
    _ensure_affiliate_link,
    _extract_recent_copywriter_history,
    _extract_viral_context,
    _normalize_threads,
    run_copywriter_agent,
)
from app.integrations.threads_publisher import _validate_thread_comments
from test_threads_integration import FakeDB


class TestCopywriterThreadsCreative(unittest.TestCase):
    def test_extract_recent_history_tracks_angles_and_forbidden_openings(self):
        current_run_id = uuid4()
        prev_run_1 = str(uuid4())
        prev_run_2 = str(uuid4())

        store = {
            "agent_tasks": [
                {
                    "id": str(uuid4()),
                    "run_id": str(current_run_id),
                    "agent_name": "copywriter",
                    "status": "done",
                    "output_data": {
                        "story_angle": "unexpected_curiosity",
                        "threads": {"main_post": "Harus diabaikan karena ini run aktif."},
                    },
                },
                {
                    "id": str(uuid4()),
                    "run_id": prev_run_1,
                    "agent_name": "copywriter",
                    "status": "done",
                    "output_data": {
                        "story_angle": "quiet_realization",
                        "campaign_theme": "Hadiah Harian Istri",
                        "viral_hook_used": "Cuaca panas ekstrem minggu ini",
                        "threads": {
                            "topic": "Hadiah",
                            "main_post": "Ternyata hal kecil bikin hati adem. Kalau kamu tim mana?",
                            "comments": [
                                {"sequence": 1, "text": "Aku baru sadar barang harian itu kepake terus."},
                                {"sequence": 2, "text": "Apalagi pas berangkat kerja pagi."},
                                {"sequence": 3, "text": "Sempat lihat banyak pilihan tumbler."},
                                {"sequence": 4, "text": "Modelnya minimalis dan praktis."},
                                {"sequence": 5, "text": "Ini linknya https://s.shopee.co.id/old"},
                            ],
                        },
                        "instagram": {"caption": "Cerita pagi sebelum kerja."},
                        "facebook": {"caption": "Sharing santai soal hadiah harian."},
                    },
                },
                {
                    "id": str(uuid4()),
                    "run_id": prev_run_2,
                    "agent_name": "copywriter",
                    "status": "done",
                    "output_data": {
                        "story_angle": "micro_dilemma_debate",
                        "threads": {
                            "topic": "Dapur",
                            "main_post": "Tim bawa bekal atau jajan di luar? Jujur lebih hemat mana?",
                            "comments": [
                                {"sequence": 1, "text": "Kadang ribetnya cuma di tempat minumnya."},
                                {"sequence": 2, "text": "Kalau bocor di tas tuh bikin bad mood."},
                                {"sequence": 3, "text": "Lagi bandingin beberapa botol tahan suhu."},
                                {"sequence": 4, "text": "Ada yang tutupnya rapat dan pegangan enak."},
                                {"sequence": 5, "text": "Boleh intip di sini https://s.shopee.co.id/old2"},
                            ],
                        },
                    },
                },
            ]
        }
        fake_db = FakeDB(store)

        history = _extract_recent_copywriter_history(fake_db, current_run_id, limit=6)
        self.assertEqual(len(history["recent_posts"]), 2)
        self.assertEqual(history["recently_used_angles"], ["quiet_realization", "micro_dilemma_debate"])
        self.assertNotIn("quiet_realization", history["available_angles"])
        self.assertNotIn("micro_dilemma_debate", history["available_angles"])
        self.assertIn("viral_moment_relatable", history["available_angles"])
        self.assertTrue(
            any("Tim bawa bekal atau jajan di luar?" in item for item in history["forbidden_openings"])
        )
        self.assertFalse(
            any("Harus diabaikan" in item for item in history["forbidden_openings"])
        )

    def test_extract_viral_context_combines_trend_analysis_and_sources(self):
        analyze_data = {
            "trend_analysis": {
                "trending_topics": ["Cuaca panas terik di Jabodetabek"],
                "indonesia_trends": ["Diskusi WFO vs WFA awal pekan"],
                "viral_content_patterns": ["Debat dua kubu di kolom komentar"],
                "trend_sources": {
                    "indonesia": [
                        {"title": "Fenomena bawa tumbler sendiri lagi ramai di kantor"},
                        {"title": "Cuaca panas bikin konsumsi air dingin meningkat"},
                    ],
                    "global": [{"title": "Minimalist insulated bottles trend"}],
                },
            }
        }
        ctx = _extract_viral_context(analyze_data)
        self.assertIn("Cuaca panas terik di Jabodetabek", ctx["live_indonesia_trends"])
        self.assertIn("Fenomena bawa tumbler sendiri lagi ramai di kantor", ctx["live_indonesia_trends"])
        self.assertIn("Minimalist insulated bottles trend", ctx["global_trend_signals"])
        self.assertTrue(ctx["current_wib_date"])
        self.assertTrue(ctx["current_day"])

    def test_threads_comment_clamp_preserves_affiliate_link_within_500_chars(self):
        affiliate_url = "https://s.shopee.co.id/4B2ENOSRVI"
        long_prose = "Kalimat penutup storytelling yang sangat panjang dan detail sekali. " * 12
        content_data = {
            "threads": {
                "topic": "Tumbler Harian",
                "main_post": "Cuaca siang ini terik banget, kalian lebih pilih es kopi di kantor atau bawa air dingin sendiri?",
                "comments": [
                    {"sequence": 1, "text": "Bawa sendiri sebenernya lebih hemat tapi sering males bawa wadah gede."},
                    {"sequence": 2, "text": "Apalagi kalau berangkat pagi naik transportasi umum, tas udah penuh."},
                    {"sequence": 3, "text": "Belakangan lagi perhatiin model tumbler buat istriku yang ada handle-nya."},
                    {"sequence": 4, "text": "Ketemu opsi berbahan stainless steel 304 kapasitas 890ml yang rapi."},
                    {"sequence": 5, "text": long_prose},
                ],
                "hashtags": ["#TumblerHarian", "#DailyCarry"],
            },
            "instagram": {"caption": "Story", "cta": "Cek"},
            "instagram_story": {"caption": "Story", "cta": "Cek"},
            "instagram_reels": {"video_hook": "Hook", "video_script": "Script", "cta": "Cek"},
            "facebook": {"caption": "Story FB", "cta": "Cek"},
        }

        normalized = _normalize_threads(content_data, affiliate_url=affiliate_url)
        ensured = _ensure_affiliate_link(normalized, affiliate_url)

        comments = ensured["threads"]["comments"]
        self.assertEqual(len(comments), 5)
        self.assertLessEqual(len(comments[4]["text"]), MAX_THREADS_COMMENT_LENGTH)
        self.assertIn(affiliate_url, comments[4]["text"])
        validated = _validate_thread_comments(comments)
        self.assertEqual(len(validated), 5)

        raw_clamp = _clamp_threads_comment(
            f"{long_prose}\n\n{affiliate_url}\n\n#Tag1 #Tag2",
            affiliate_url=affiliate_url,
        )
        self.assertLessEqual(len(raw_clamp), MAX_THREADS_COMMENT_LENGTH)
        self.assertIn(affiliate_url, raw_clamp)

    def test_run_copywriter_agent_injects_history_viral_signals_and_rotates_angle(self):
        run_id = uuid4()
        prev_run_id = str(uuid4())
        prod_id = str(uuid4())
        task_copy_id = str(uuid4())
        affiliate_url = "https://s.shopee.co.id/4B2ENOSRVI"

        platform_strategy = {
            "threads": {"content_format": "text", "content_angle": "relatable"},
            "instagram": {"content_format": "image", "content_angle": "lifestyle"},
            "instagram_story": {"content_format": "image", "content_angle": "quick"},
            "instagram_reels": {"content_format": "video", "content_angle": "hook"},
            "facebook": {"content_format": "image", "content_angle": "story"},
        }

        store = {
            "products": [
                {
                    "id": prod_id,
                    "name": "CucuLemon Tumbler Stainless 890ML Wanita",
                    "affiliate_url": affiliate_url,
                    "price": 109000,
                    "rating": 5.0,
                    "sold_count": 4000,
                    "status": "waiting",
                }
            ],
            "agent_runs": [{"id": str(run_id), "product_id": prod_id, "status": "running"}],
            "agent_tasks": [
                {
                    "id": str(uuid4()),
                    "run_id": prev_run_id,
                    "agent_name": "copywriter",
                    "status": "done",
                    "created_at": "2026-12-19T10:00:00+00:00",
                    "output_data": {
                        "story_angle": "quiet_realization",
                        "threads": {
                            "topic": "Tumbler",
                            "main_post": "Ternyata hal kecil bikin istri senang. Pilih mana?",
                            "comments": [
                                {"sequence": 1, "text": "Aku baru sadar barang harian itu penting."},
                                {"sequence": 2, "text": "Dibawa kerja tiap pagi."},
                                {"sequence": 3, "text": "Lagi cari tumbler buat istriku."},
                                {"sequence": 4, "text": "Pilihannya beragam."},
                                {"sequence": 5, "text": "Cek link ini"},
                            ],
                        },
                    },
                },
                {
                    "id": str(uuid4()),
                    "run_id": str(run_id),
                    "agent_name": "research",
                    "status": "done",
                    "output_data": {
                        "product_name": "CucuLemon Tumbler Stainless 890ML",
                        "key_facts": ["Stainless Steel 304", "890ml", "Ada handle"],
                    },
                },
                {
                    "id": str(uuid4()),
                    "run_id": str(run_id),
                    "agent_name": "content_analyze",
                    "status": "done",
                    "output_data": {
                        "overall_recommendation": {"campaign_theme": "Hidrasi Saat Cuaca Panas"},
                        "copywriter_instructions": {"tone": "hangat"},
                        "trend_analysis": {
                            "trending_topics": ["Cuaca terik dan tren bawa tumbler ke kantor"],
                            "viral_content_patterns": ["Pertanyaan dua pilihan"],
                        },
                        "platform_strategy": platform_strategy,
                    },
                },
                {
                    "id": task_copy_id,
                    "run_id": str(run_id),
                    "agent_name": "copywriter",
                    "status": "queued",
                    "output_data": {},
                },
            ],
        }
        fake_db = FakeDB(store)

        llm_output = {
            "target_audience": "wanita_dewasa",
            "campaign_theme": "Tetap Segar di Hari Sibuk",
            "story_angle": "viral_moment_relatable",
            "viral_hook_used": "Cuaca terik dan tren bawa tumbler ke kantor",
            "threads": {
                "content_format": "text",
                "topic": "Hidrasi",
                "main_post": (
                    "Belakangan lagi ramai yang pamer bawa tumbler sendiri pas berangkat kerja, "
                    "apalagi pas siang lagi terik-teriknya.\n\n"
                    "Kalian lebih tim bawa minuman dingin dari rumah atau jajan kopi di jalan?"
                ),
                "comments": [
                    {"sequence": 1, "text": "Bukan cuma soal iritnya, tapi pas macet di luar punya minum dingin itu penyelamat."},
                    {"sequence": 2, "text": "Masalahnya kadang botol yang dipakai di rumah kurang nyaman dibawa-bawa kalau tanpa pegangan."},
                    {"sequence": 3, "text": "Pas lihat istriku siap-siap berangkat tadi, kepikiran buat cari model yang gampang ditenteng."},
                    {"sequence": 4, "text": "Ada yang kapasitasnya 890ml bahan stainless steel 304 plus handle bawaan yang rapi banget."},
                    {"sequence": 5, "text": f"Barangkali ada yang lagi cari model serupa, ini yang tadi ketemu:\n{affiliate_url}\nKalau buat harian lebih suka warna kalem atau mencolok?"},
                ],
                "hashtags": ["#DailyRoutine", "#Tumbler"],
            },
            "instagram": {"content_format": "image", "title": "IG", "caption": "Cerita untuk istriku", "cta": "Cek"},
            "instagram_story": {"content_format": "image", "title": "Story", "caption": "Buat istriku", "cta": "Tap"},
            "instagram_reels": {
                "content_format": "video",
                "title": "Reels",
                "caption": "Buat istriku",
                "cta": "Lihat",
                "video_hook": "Siang terik begini",
                "video_script": "Narasi buat istriku",
            },
            "facebook": {"content_format": "image", "title": "FB", "caption": "Cerita buat istriku", "cta": "Info"},
            "hashtags": ["#DailyRoutine"],
        }

        with (
            patch("app.agents.copywriter_agent.db", return_value=fake_db),
            patch("app.agents.copywriter_agent.generate_json", return_value=llm_output) as mock_gen,
        ):
            res = run_copywriter_agent(run_id)

        sent_prompt = mock_gen.call_args.kwargs["prompt"]
        self.assertIn("Ternyata hal kecil bikin istri senang", sent_prompt)
        self.assertIn("Cuaca terik dan tren bawa tumbler ke kantor", sent_prompt)
        self.assertIn("viral_moment_relatable", sent_prompt)
        self.assertEqual(res["status"], "done")
        self.assertEqual(res["output_data"]["story_angle"], "viral_moment_relatable")
        self.assertIn(affiliate_url, res["output_data"]["threads"]["comments"][4]["text"])
        self.assertLessEqual(
            len(res["output_data"]["threads"]["comments"][4]["text"]),
            MAX_THREADS_COMMENT_LENGTH,
        )
        self.assertEqual(store["products"][0]["status"], "done")
        self.assertIn("viral_moment_relatable", STORY_ANGLES)


if __name__ == "__main__":
    unittest.main()
