import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

from app.integrations.threads_publisher import format_threads_caption, publish_threads_job
from app.main import threads_oauth_callback
from app.services.social_account_service import disconnect_social_account, save_social_account


class FakeQuery:
    def __init__(self, table_name, store):
        self.table_name = table_name
        self.store = store
        self.op = "select"
        self.payload = None
        self.filters = []

    def select(self, *_args):
        self.op = "select"
        return self

    def insert(self, payload):
        self.op = "insert"
        self.payload = payload
        return self

    def update(self, payload):
        self.op = "update"
        self.payload = payload
        return self

    def delete(self):
        self.op = "delete"
        return self

    def eq(self, key, value):
        self.filters.append((key, value))
        return self

    def order(self, *_args, **_kwargs):
        return self

    def limit(self, *_args):
        return self

    def _matches(self, row):
        return all(row.get(k) == v for k, v in self.filters)

    def execute(self):
        rows = self.store.setdefault(self.table_name, [])
        if self.op == "select":
            return SimpleNamespace(data=[dict(r) for r in rows if self._matches(r)])
        if self.op == "insert":
            items = self.payload if isinstance(self.payload, list) else [self.payload]
            inserted = []
            for item in items:
                record = {"id": item.get("id") or str(uuid4()), **item}
                rows.append(record)
                inserted.append(dict(record))
            return SimpleNamespace(data=inserted)
        if self.op == "update":
            updated = []
            for r in rows:
                if self._matches(r):
                    r.update(self.payload)
                    updated.append(dict(r))
            return SimpleNamespace(data=updated)
        if self.op == "delete":
            kept = [r for r in rows if not self._matches(r)]
            deleted = [dict(r) for r in rows if self._matches(r)]
            self.store[self.table_name] = kept
            return SimpleNamespace(data=deleted)
        return SimpleNamespace(data=[])


class FakeStorageBucket:
    def create_signed_url(self, path, _expires):
        return {"signedURL": f"https://example.supabase.co/storage/v1/object/sign/image-assets/{path}?token=abc"}


class FakeDB:
    def __init__(self, store):
        self.store = store
        self.storage = SimpleNamespace(from_=lambda _bucket: FakeStorageBucket())

    def table(self, name):
        return FakeQuery(name, self.store)


class ThreadsIntegrationTests(unittest.TestCase):
    def test_format_threads_caption_truncates_at_500_chars(self):
        long_text = "A" * 550
        formatted = format_threads_caption(long_text)
        self.assertEqual(len(formatted), 500)
        self.assertTrue(formatted.endswith("..."))

    def test_oauth_callback_redirects_to_frontend_on_error(self):
        with patch.dict("os.environ", {"FRONTEND_URL": "http://localhost:5173"}):
            resp = threads_oauth_callback(error="access_denied")
            self.assertEqual(resp.status_code, 302)
            location = resp.headers["location"]
            self.assertIn("http://localhost:5173/social-accounts?", location)
            self.assertIn("threads_oauth=error", location)

    def test_oauth_callback_redirects_to_frontend_on_success(self):
        with (
            patch.dict("os.environ", {"FRONTEND_URL": "http://localhost:5173"}),
            patch("app.main.verify_oauth_state", return_value=True),
            patch("app.main.exchange_threads_code", return_value={"success": True, "account": {"account_label": "@toko_uji (123)"}}),
        ):
            resp = threads_oauth_callback(code="abc", state="xyz")
            self.assertEqual(resp.status_code, 302)
            location = resp.headers["location"]
            self.assertIn("threads_oauth=success", location)
            self.assertIn("%40toko_uji", location)

    def test_social_account_upsert_and_disconnect(self):
        store = {"social_accounts": []}
        fake_db = FakeDB(store)
        with (
            patch("app.services.social_account_service.db", return_value=fake_db),
            patch("app.services.social_account_service.encrypt_token", side_effect=lambda t: f"enc:{t}"),
        ):
            first = save_social_account(
                platform="threads",
                access_token="tok_1",
                account_label="Threads account 123",
                external_user_id="123",
            )
            second = save_social_account(
                platform="threads",
                access_token="tok_2",
                account_label="@toko (123)",
                external_user_id="123",
            )
            self.assertEqual(len(store["social_accounts"]), 1)
            self.assertEqual(first["id"], second["id"])
            self.assertEqual(second["account_label"], "@toko (123)")

            disconnected = disconnect_social_account(second["id"])
            self.assertEqual(disconnected["connection_status"], "disconnected")
            self.assertIsNone(store["social_accounts"][0]["encrypted_access_token"])

    def test_publish_threads_job_success(self):
        job_id = str(uuid4())
        run_id = str(uuid4())
        store = {
            "publishing_jobs": [{
                "id": job_id,
                "run_id": run_id,
                "platform": "threads",
                "media_type": "image",
                "media_path": "asset/test.png",
                "caption": "Produk uji coba terbaik!",
                "status": "approved",
            }],
            "published_posts": [],
            "agent_runs": [{"id": run_id, "status": "waiting_approval"}],
        }
        fake_db = FakeDB(store)

        create_resp = MagicMock(is_error=False)
        create_resp.json.return_value = {"id": "container_123"}

        status_resp = MagicMock(is_error=False)
        status_resp.json.return_value = {"status": "FINISHED"}

        publish_resp = MagicMock(is_error=False)
        publish_resp.json.return_value = {"id": "post_999"}

        permalink_resp = MagicMock(is_success=True)
        permalink_resp.json.return_value = {"id": "post_999", "permalink": "https://www.threads.net/@toko_uji/post/xyz"}

        mock_http = MagicMock()
        mock_http.__enter__.return_value = mock_http
        mock_http.__exit__.return_value = None
        mock_http.post.side_effect = [create_resp, publish_resp]
        mock_http.get.side_effect = [status_resp, permalink_resp]

        with (
            patch("app.integrations.threads_publisher.db", return_value=fake_db),
            patch("app.integrations.threads_publisher.get_connected_social_account", return_value={
                "account": {"id": str(uuid4()), "account_label": "@toko_uji (123)"},
                "access_token": "tok_secret",
            }),
            patch("app.integrations.threads_publisher.fetch_threads_profile", return_value={"id": "123", "username": "toko_uji"}),
            patch("app.integrations.threads_publisher.httpx.Client", return_value=mock_http),
        ):
            result = publish_threads_job(job_id)

        self.assertTrue(result["success"])
        self.assertEqual(result["platform_post_id"], "post_999")
        self.assertEqual(result["permalink"], "https://www.threads.net/@toko_uji/post/xyz")
        self.assertEqual(store["publishing_jobs"][0]["status"], "published")
        self.assertEqual(store["publishing_jobs"][0]["platform_post_id"], "post_999")
        self.assertEqual(store["agent_runs"][0]["status"], "completed")
        self.assertEqual(len(store["published_posts"]), 1)


if __name__ == "__main__":
    unittest.main()
