import os
import unittest
from unittest.mock import patch

from fastapi import HTTPException

from app.main import browserless_test
from app.services import browserless_service


class _FakeResponse:
    def __init__(self, status_code=200, json_data=None, text=""):
        self.status_code = status_code
        self._json = json_data
        self.text = text

    def raise_for_status(self):
        if self.status_code >= 400:
            import httpx

            req = httpx.Request("POST", "https://production-sfo.browserless.io/function")
            resp = httpx.Response(self.status_code, text=self.text, request=req)
            raise httpx.HTTPStatusError("err", request=req, response=resp)

    def json(self):
        if self._json is not None:
            return self._json
        raise ValueError("not json")


class TestBrowserlessService(unittest.TestCase):
    def test_test_browserless_connection_uses_rest_function_and_strips_token(self):
        captured = {}

        class _FakeClient:
            def __init__(self, *args, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def post(self, url, **kwargs):
                captured["url"] = url
                captured["kwargs"] = kwargs
                return _FakeResponse(json_data={"data": {"title": "Example Domain"}})

        with patch.dict(
            os.environ,
            {
                "BROWSERLESS_TOKEN": "  secret-tok-123 \n",
                "BROWSERLESS_BASE_URL": "https://production-lon.browserless.io/",
            },
        ), patch("app.services.browserless_service.httpx.Client", _FakeClient):
            res = browserless_service.test_browserless_connection()

        self.assertTrue(res["success"])
        self.assertEqual(res["page_title"], "Example Domain")
        self.assertEqual(res["mode"], "browserless_rest_function")
        self.assertEqual(
            captured["url"],
            "https://production-lon.browserless.io/function?token=secret-tok-123",
        )

    def test_error_sanitizes_token_from_exception_message(self):
        class _FailClient:
            def __init__(self, *args, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def post(self, url, **kwargs):
                return _FakeResponse(status_code=401, text="Unauthorized for token=my-secret-abc")

        with patch.dict(
            os.environ,
            {"BROWSERLESS_TOKEN": "my-secret-abc"},
        ), patch("app.services.browserless_service.httpx.Client", _FailClient):
            with self.assertRaises(RuntimeError) as ctx:
                browserless_service.test_browserless_connection()

        msg = str(ctx.exception)
        self.assertIn("HTTP 401", msg)
        self.assertNotIn("my-secret-abc", msg)
        self.assertIn("[REDACTED]", msg)

    def test_browserless_test_endpoint_requires_token_and_handles_success(self):
        with patch.dict(os.environ, {"BROWSERLESS_TOKEN": ""}, clear=False):
            with self.assertRaises(HTTPException) as ctx:
                browserless_test()
            self.assertEqual(ctx.exception.status_code, 500)

        with patch.dict(os.environ, {"BROWSERLESS_TOKEN": "abc"}, clear=False), patch(
            "app.main.test_browserless_connection",
            return_value={"success": True, "page_title": "Example Domain"},
        ):
            out = browserless_test()
            self.assertEqual(out["page_title"], "Example Domain")


if __name__ == "__main__":
    unittest.main()
