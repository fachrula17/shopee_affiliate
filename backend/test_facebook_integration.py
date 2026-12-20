import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

from app.integrations import facebook_oauth
from app.integrations.facebook_publisher import (
    format_facebook_caption,
    publish_approved_facebook_jobs,
    publish_facebook_job,
)
from app.integrations.facebook_routes import (
    facebook_oauth_callback,
    facebook_oauth_start,
)
from app.integrations.telegram_handler import (
    _auto_publish_after_approval,
    process_callback,
)
from app.integrations.telegram_service import edit_telegram_message
from test_threads_integration import FakeDB


def _drive_coro(coro):
    try:
        coro.send(None)
    except StopIteration as stop:
        return stop.value
    raise RuntimeError("Coroutine yielded unexpectedly in unit test.")


class FacebookIntegrationTests(unittest.TestCase):
    def test_build_authorization_url_uses_facebook_app_id_and_derives_redirect(self):
        store = {"threads_oauth_states": []}
        fake_db = FakeDB(store)

        with patch.dict(
            "os.environ",
            {
                "FACEBOOK_APP_ID": "fb-app-id-999",
                "THREADS_APP_ID": "threads-app-123",
                "FACEBOOK_REDIRECT_URI": "",
                "THREADS_REDIRECT_URI": "https://shopeeaffiliateapi.vercel.app/oauth/threads/callback",
            },
        ), patch("app.integrations.facebook_oauth.db", return_value=fake_db):
            out = facebook_oauth.build_facebook_authorization_url()

        self.assertIn("client_id=fb-app-id-999", out["authorization_url"])
        self.assertNotIn("threads-app-123", out["authorization_url"])
        self.assertIn(
            "redirect_uri=https%3A%2F%2Fshopeeaffiliateapi.vercel.app%2Foauth%2Ffacebook%2Fcallback",
            out["authorization_url"],
        )
        self.assertIn("pages_manage_posts", out["authorization_url"])
        self.assertEqual(len(store["threads_oauth_states"]), 1)

        with patch.dict(
            "os.environ",
            {
                "FACEBOOK_APP_ID": "",
                "THREADS_APP_ID": "threads-app-123",
            },
        ):
            with self.assertRaises(Exception) as ctx:
                facebook_oauth.build_facebook_authorization_url()
            self.assertEqual(ctx.exception.status_code, 503)
            self.assertIn("FACEBOOK_APP_ID", str(ctx.exception.detail))

    def test_facebook_oauth_routes_start_and_callback_redirects(self):
        with patch(
            "app.integrations.facebook_routes.build_facebook_authorization_url",
            return_value={"authorization_url": "https://www.facebook.com/v22.0/dialog/oauth?x=1", "state": "s"},
        ):
            start_res = facebook_oauth_start()
        self.assertTrue(start_res["success"])

        with patch.dict("os.environ", {"FRONTEND_URL": "http://localhost:5173"}):
            err_resp = facebook_oauth_callback(error="access_denied")
        self.assertEqual(err_resp.status_code, 302)
        self.assertIn("facebook_oauth=error", err_resp.headers["location"])

        with patch.dict("os.environ", {"FRONTEND_URL": "http://localhost:5173"}), patch(
            "app.integrations.facebook_routes.verify_facebook_oauth_state", return_value=True
        ), patch(
            "app.integrations.facebook_routes.exchange_facebook_code",
            return_value={"success": True, "account": {"account_label": "Toko Harian (999888)"}},
        ):
            ok_resp = facebook_oauth_callback(code="abc", state="xyz")
        self.assertEqual(ok_resp.status_code, 302)
        self.assertIn("facebook_oauth=success", ok_resp.headers["location"])
        self.assertIn("Toko+Harian", ok_resp.headers["location"])

    def test_exchange_facebook_code_fetches_page_and_saves_page_token(self):
        store = {"social_accounts": []}
        fake_db = FakeDB(store)

        short_resp = MagicMock(is_error=False)
        short_resp.json.return_value = {"access_token": "short_user_tok"}

        long_resp = MagicMock(is_error=False)
        long_resp.json.return_value = {"access_token": "long_user_tok", "expires_in": 5184000}

        mock_client = MagicMock()
        mock_client.__enter__.return_value = mock_client
        mock_client.get.side_effect = [short_resp, long_resp]

        with patch.dict(
            "os.environ",
            {
                "FACEBOOK_APP_ID": "fb-app-123",
                "FACEBOOK_APP_SECRET": "",
                "THREADS_APP_ID": "threads-app-999",
                "THREADS_APP_SECRET": "sec123",
                "THREADS_REDIRECT_URI": "http://localhost:8000/oauth/threads/callback",
                "TOKEN_ENCRYPTION_KEY": __import__("cryptography.fernet", fromlist=["Fernet"]).Fernet.generate_key().decode(),
            },
        ), patch(
            "app.integrations.facebook_oauth.httpx.Client", return_value=mock_client
        ), patch(
            "app.integrations.facebook_oauth.fetch_managed_facebook_pages",
            return_value=[
                {
                    "id": "555666777",
                    "name": "Cerita Belanja Rumah",
                    "access_token": "perm_page_tok_xyz",
                    "tasks": ["MANAGE", "CREATE_CONTENT"],
                }
            ],
        ), patch("app.services.social_account_service.db", return_value=fake_db):
            res = facebook_oauth.exchange_facebook_code("code-123")

        self.assertTrue(res["success"])
        self.assertEqual(res["page_id"], "555666777")
        self.assertEqual(store["social_accounts"][0]["platform"], "facebook")
        self.assertEqual(
            store["social_accounts"][0]["account_label"],
            "Cerita Belanja Rumah (555666777)",
        )

    def test_publish_facebook_job_image_post_and_batch(self):
        job_id = str(uuid4())
        run_id = str(uuid4())
        store = {
            "publishing_jobs": [
                {
                    "id": job_id,
                    "run_id": run_id,
                    "platform": "facebook",
                    "media_type": "image",
                    "media_path": "asset/fb_1.png",
                    "media_bucket": "image-assets",
                    "caption": "Cerita pagi di meja kerja.\n\n\nCek detailnya di https://s.shopee.co.id/4B2ENOSRVI",
                    "status": "approved",
                    "approved_at": "2026-12-20T08:00:00+00:00",
                }
            ],
            "published_posts": [],
            "agent_runs": [{"id": run_id, "status": "waiting_approval"}],
        }
        fake_db = FakeDB(store)

        me_resp = MagicMock(is_error=False, is_success=True)
        me_resp.json.return_value = {"id": "555666777", "name": "Cerita Belanja Rumah"}

        photo_resp = MagicMock(is_error=False, is_success=True)
        photo_resp.json.return_value = {"id": "999", "post_id": "555666777_888"}

        permalink_resp = MagicMock(is_error=False, is_success=True)
        permalink_resp.json.return_value = {
            "permalink_url": "https://www.facebook.com/555666777/posts/888"
        }

        mock_http = MagicMock()
        mock_http.__enter__.return_value = mock_http
        mock_http.get.side_effect = [me_resp, permalink_resp]
        mock_http.post.return_value = photo_resp

        with patch(
            "app.integrations.facebook_publisher.db", return_value=fake_db
        ), patch(
            "app.integrations.facebook_publisher.get_connected_social_account",
            return_value={
                "account": {
                    "id": str(uuid4()),
                    "platform": "facebook",
                    "account_label": "Cerita Belanja Rumah (555666777)",
                },
                "access_token": "perm_page_tok_xyz",
            },
        ), patch(
            "app.integrations.facebook_publisher.httpx.Client", return_value=mock_http
        ):
            res = publish_facebook_job(job_id)

        self.assertTrue(res["success"])
        self.assertEqual(res["platform_post_id"], "555666777_888")
        self.assertEqual(
            res["permalink"], "https://www.facebook.com/555666777/posts/888"
        )
        self.assertEqual(store["publishing_jobs"][0]["status"], "published")
        self.assertEqual(store["agent_runs"][0]["status"], "completed")
        self.assertEqual(len(store["published_posts"]), 1)
        self.assertIn(
            "https://s.shopee.co.id/4B2ENOSRVI",
            mock_http.post.call_args.kwargs["data"]["message"],
        )

        # Format caption normalizes excessive newlines
        self.assertEqual(format_facebook_caption("A\n\n\n\nB"), "A\n\nB")

        # Batch processor test
        job_2 = str(uuid4())
        store["publishing_jobs"].append({"id": job_2, "platform": "facebook", "status": "approved"})
        with patch(
            "app.integrations.facebook_publisher.db", return_value=fake_db
        ), patch(
            "app.integrations.facebook_publisher.publish_facebook_job",
            return_value={"platform_post_id": "555_999", "permalink": "https://fb.com/p"},
        ):
            batch = publish_approved_facebook_jobs(limit=5)
        self.assertTrue(batch["success"])
        self.assertEqual(batch["published_count"], 1)

    def test_telegram_auto_publish_handles_facebook_job(self):
        job_id = str(uuid4())
        store = {"publishing_jobs": [{"id": job_id, "platform": "facebook", "status": "approved"}]}
        fake_db = FakeDB(store)

        async def _inline_to_thread(fn, *args, **kwargs):
            return fn(*args, **kwargs)

        with patch("app.integrations.telegram_handler.db", return_value=fake_db), patch(
            "app.integrations.telegram_handler.asyncio.to_thread", side_effect=_inline_to_thread
        ), patch(
            "app.integrations.telegram_handler.publish_facebook_job",
            return_value={"permalink": "https://www.facebook.com/555/posts/1"},
        ) as mock_pub, patch(
            "app.integrations.telegram_handler.send_telegram_message", new=AsyncMock()
        ) as mock_send:
            coro = _auto_publish_after_approval("999", job_id)
            try:
                coro.send(None)
            except StopIteration:
                pass

        mock_pub.assert_called_once_with(job_id)
        mock_send.assert_awaited_once()
        self.assertIn("Auto-Publish Facebook Berhasil", mock_send.call_args.kwargs["message"])

    def test_telegram_callback_continues_when_answer_callback_expired_and_recovers_approved(self):
        job_id = str(uuid4())
        store = {"publishing_jobs": [{"id": job_id, "platform": "facebook", "status": "approved"}]}
        fake_db = FakeDB(store)

        callback = {
            "id": "cb_expired_1",
            "data": f"approve:{job_id}",
            "from": {"id": 922845707, "username": "owner"},
            "message": {"message_id": 77, "chat": {"id": 922845707, "type": "private"}},
        }

        async def _inline_to_thread(fn, *args, **kwargs):
            return fn(*args, **kwargs)

        # Case 1: answer_telegram_callback raises (e.g. 400 query too old), must STILL auto-publish Facebook
        with patch.dict("os.environ", {"TELEGRAM_CHAT_ID": "922845707"}), patch(
            "app.integrations.telegram_handler.db", return_value=fake_db
        ), patch(
            "app.integrations.telegram_handler.asyncio.to_thread", side_effect=_inline_to_thread
        ), patch(
            "app.integrations.telegram_handler.process_approval",
            return_value={"success": True, "decision": "approved", "job_id": job_id},
        ), patch(
            "app.integrations.telegram_handler.answer_telegram_callback",
            new=AsyncMock(side_effect=RuntimeError("400 query is too old")),
        ), patch(
            "app.integrations.telegram_handler.edit_telegram_message", new=AsyncMock()
        ), patch(
            "app.integrations.telegram_handler.publish_facebook_job",
            return_value={"permalink": "https://www.facebook.com/555/posts/101"},
        ) as mock_pub, patch(
            "app.integrations.telegram_handler.send_telegram_message", new=AsyncMock()
        ) as mock_send:
            _drive_coro(process_callback(callback, await_tasks=True))

        mock_pub.assert_called_once_with(job_id)
        mock_send.assert_awaited_once()

        # Case 2: Webhook retry when job is already status='approved' in DB -> resumes auto-publish
        with patch.dict("os.environ", {"TELEGRAM_CHAT_ID": "922845707"}), patch(
            "app.integrations.telegram_handler.db", return_value=fake_db
        ), patch(
            "app.integrations.telegram_handler.asyncio.to_thread", side_effect=_inline_to_thread
        ), patch(
            "app.integrations.telegram_handler.process_approval",
            return_value={"success": False, "message": "Job tidak ditemukan atau sudah diproses."},
        ), patch(
            "app.integrations.telegram_handler.answer_telegram_callback", new=AsyncMock()
        ), patch(
            "app.integrations.telegram_handler.edit_telegram_message", new=AsyncMock()
        ), patch(
            "app.integrations.telegram_handler.publish_facebook_job",
            return_value={"permalink": "https://www.facebook.com/555/posts/102"},
        ) as mock_pub_retry, patch(
            "app.integrations.telegram_handler.send_telegram_message", new=AsyncMock()
        ):
            _drive_coro(process_callback(callback, await_tasks=True))

        mock_pub_retry.assert_called_once_with(job_id)

    def test_edit_telegram_message_falls_back_to_edit_caption_for_video_messages(self):
        resp_text_err = MagicMock(
            status_code=400,
            text='{"ok":false,"description":"Bad Request: there is no text in the message to edit"}',
        )
        resp_caption_ok = MagicMock(status_code=200)
        resp_caption_ok.json.return_value = {"ok": True}

        mock_async_client = MagicMock()
        mock_async_client.__aenter__ = AsyncMock(return_value=mock_async_client)
        mock_async_client.__aexit__ = AsyncMock(return_value=False)
        mock_async_client.post = AsyncMock(side_effect=[resp_text_err, resp_caption_ok])

        with patch(
            "app.integrations.telegram_service.TELEGRAM_API_URL", "https://api.telegram.org/bot_test"
        ), patch(
            "app.integrations.telegram_service.httpx.AsyncClient", return_value=mock_async_client
        ):
            out = _drive_coro(edit_telegram_message("922", 10, "Status: DISETUJUI"))

        self.assertTrue(out["ok"])
        self.assertEqual(mock_async_client.post.await_count, 2)
        self.assertIn("/editMessageCaption", mock_async_client.post.await_args_list[1].args[0])


if __name__ == "__main__":
    unittest.main()
