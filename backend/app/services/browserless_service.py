import os
import re

import httpx

DEFAULT_BROWSERLESS_BASE_URL = "https://production-sfo.browserless.io"


def get_browserless_token() -> str:
    return (os.getenv("BROWSERLESS_TOKEN") or "").strip()


def get_browserless_base_url() -> str:
    raw = (os.getenv("BROWSERLESS_BASE_URL") or DEFAULT_BROWSERLESS_BASE_URL).strip()
    return raw.rstrip("/")


def is_browserless_configured() -> bool:
    return bool(get_browserless_token())


def _sanitize_error(message: str, token: str) -> str:
    cleaned = message.replace(token, "[REDACTED]") if token else message
    return re.sub(r"token=[^&\s\"']+", "token=[REDACTED]", cleaned)


def _post_browserless(
    endpoint_path: str,
    *,
    json_payload: dict | None = None,
    js_code: str | None = None,
    timeout: float = 35.0,
) -> httpx.Response:
    token = get_browserless_token()
    if not token:
        raise RuntimeError("BROWSERLESS_TOKEN belum dikonfigurasi.")

    base_url = get_browserless_base_url()
    url = f"{base_url}/{endpoint_path.lstrip('/')}?token={token}"

    try:
        with httpx.Client(timeout=timeout) as client:
            if js_code is not None:
                resp = client.post(
                    url,
                    content=js_code,
                    headers={"Content-Type": "application/javascript"},
                )
            else:
                resp = client.post(url, json=json_payload or {})
            resp.raise_for_status()
            return resp
    except httpx.HTTPStatusError as exc:
        body_preview = _sanitize_error(exc.response.text[:400], token)
        raise RuntimeError(
            f"HTTP {exc.response.status_code} dari Browserless ({base_url}): {body_preview}"
        ) from exc
    except Exception as exc:
        raise RuntimeError(_sanitize_error(str(exc), token)) from exc


def run_browserless_function(
    js_code: str,
    context: dict | None = None,
    timeout: float = 35.0,
) -> dict:
    """
    Menjalankan script Puppeteer/browser langsung di server Browserless melalui REST /function.
    Aman di Vercel Python Serverless karena tidak memakai binary playwright/driver/node.
    """
    if context is not None:
        resp = _post_browserless(
            "function",
            json_payload={"code": js_code, "context": context},
            timeout=timeout,
        )
    else:
        resp = _post_browserless("function", js_code=js_code, timeout=timeout)

    try:
        return resp.json()
    except Exception:
        return {"raw": resp.text}


def fetch_browserless_content(
    target_url: str,
    wait_until: str = "domcontentloaded",
    timeout: float = 35.0,
) -> str:
    """Mengambil HTML hasil render JavaScript dari Browserless REST /content."""
    resp = _post_browserless(
        "content",
        json_payload={
            "url": target_url,
            "gotoOptions": {"waitUntil": wait_until},
        },
        timeout=timeout,
    )
    return resp.text


def scrape_browserless(
    target_url: str,
    elements: list[dict],
    wait_until: str = "domcontentloaded",
    timeout: float = 35.0,
) -> dict:
    """Mengekstrak elemen DOM terstruktur menggunakan Browserless REST /scrape."""
    resp = _post_browserless(
        "scrape",
        json_payload={
            "url": target_url,
            "elements": elements,
            "gotoOptions": {"waitUntil": wait_until},
        },
        timeout=timeout,
    )
    return resp.json()


def test_browserless_connection() -> dict:
    """Menguji koneksi Browserless tanpa dependency binary playwright/driver/node."""
    test_script = """
export default async ({ page }) => {
    await page.goto("https://example.com", { waitUntil: "domcontentloaded", timeout: 20000 });
    const title = await page.title();
    return { title };
};
"""
    raw = run_browserless_function(test_script, timeout=25.0)
    data = raw.get("data") if isinstance(raw, dict) and isinstance(raw.get("data"), dict) else raw
    title = data.get("title") if isinstance(data, dict) else None
    return {
        "success": True,
        "message": "Browserless berhasil terhubung.",
        "mode": "browserless_rest_function",
        "browser": "Chromium (Browserless Cloud)",
        "base_url": get_browserless_base_url(),
        "page_title": title,
    }
