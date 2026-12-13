
import html
import os
import re
from html.parser import HTMLParser
from io import BytesIO
from urllib.parse import urljoin, urlparse

import httpx
from PIL import Image

GOOGLE_CSE_ENDPOINT = "https://www.googleapis.com/customsearch/v1"

_BLOCKED_STOCK_DOMAINS = (
    "shutterstock.com",
    "istockphoto.com",
    "alamy.com",
    "123rf.com",
    "depositphotos.com",
    "dreamstime.com",
    "vecteezy.com",
)

_PROMO_NOISE_RE = re.compile(
    r"\b(?:12\.12|11\.11|10\.10|9\.9|deals|promo|termurah|terlaris|cod|"
    r"flash\s+sale|gratis\s+ongkir|diskon|big\s+sale)\b",
    flags=re.IGNORECASE,
)

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/126.0.0.0 Safari/537.36"
)


class _MetaImageParser(HTMLParser):
    """Membaca metadata gambar dari HTML tanpa bergantung urutan atribut."""

    def __init__(self):
        super().__init__()
        self.image_url = None

    def handle_starttag(self, tag, attrs):
        if tag.lower() != "meta":
            return

        attrs = dict(attrs)

        property_name = (
            attrs.get("property") or attrs.get("name") or ""
        ).lower()

        if property_name not in (
            "og:image",
            "og:image:secure_url",
            "twitter:image",
        ):
            return

        content = attrs.get("content")

        if content and not self.image_url:
            self.image_url = html.unescape(content.strip())


def is_google_cse_configured() -> bool:
    """Memeriksa apakah konfigurasi Google CSE tersedia."""
    return bool(
        (os.getenv("GOOGLE_CSE_API_KEY") or "").strip()
        and (os.getenv("GOOGLE_CSE_CX") or "").strip()
    )


def build_image_search_query(
    product_name: str,
    category: str | None = None,
) -> str:
    cleaned = re.sub(
        r"\[[^\]]*\]|\([^)]*\)",
        " ",
        str(product_name or ""),
    )

    cleaned = _PROMO_NOISE_RE.sub(" ", cleaned)
    cleaned = re.sub(r"[^\w\s.-]", " ", cleaned)

    tokens = [
        token
        for token in cleaned.split()
        if len(token) > 1 or token.isdigit()
    ]

    core = " ".join(tokens[:7]).strip()

    if not core:
        core = str(product_name or "").strip()[:60]

    if (
        category
        and len(tokens) <= 4
        and category.lower() not in core.lower()
    ):
        core = f"{core} {category.strip()}"

    return core.strip()


def _extract_og_image_from_url(
    page_url: str | None,
) -> str | None:
    """
    Mengambil gambar dari metadata halaman publik.
    Tidak melakukan bypass CAPTCHA, login, atau anti-bot.
    """

    if not page_url:
        return None

    parsed = urlparse(str(page_url))

    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return None

    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml",
        "Accept-Language": "id-ID,id;q=0.9,en;q=0.8",
    }

    try:
        with httpx.Client(
            timeout=12.0,
            follow_redirects=True,
        ) as client:
            response = client.get(
                str(page_url),
                headers=headers,
            )

            if response.status_code >= 400:
                print(
                    "Halaman produk tidak dapat dibaca:",
                    response.status_code,
                )
                return None

            content_type = (
                response.headers.get("content-type") or ""
            ).lower()

            if "html" not in content_type:
                return None

            body = response.text[:250_000]
            final_url = str(response.url)

            final_parsed = urlparse(final_url)

            if final_parsed.scheme not in ("http", "https"):
                return None

    except Exception as exc:
        print("Gagal membaca halaman produk:", str(exc)[:200])
        return None

    parser = _MetaImageParser()

    try:
        parser.feed(body)
    except Exception:
        return None

    if not parser.image_url:
        print("Metadata og:image tidak ditemukan.")
        return None

    image_url = urljoin(final_url, parser.image_url)
    image_parsed = urlparse(image_url)

    if (
        image_parsed.scheme not in ("http", "https")
        or not image_parsed.hostname
        or "favicon" in image_url.lower()
    ):
        return None

    return image_url


def search_google_cse_images(
    query: str,
    num: int = 5,
) -> list[str]:
    """
    Google CSE bersifat opsional.
    Tidak dijalankan secara default karena project saat ini
    mendapat PERMISSION_DENIED.
    """

    enabled = (
        os.getenv("ENABLE_GOOGLE_CSE", "false").lower()
        == "true"
    )

    if not enabled:
        return []

    api_key = (os.getenv("GOOGLE_CSE_API_KEY") or "").strip()
    cx = (os.getenv("GOOGLE_CSE_CX") or "").strip()

    if not api_key or not cx or not query.strip():
        return []

    params = {
        "key": api_key,
        "cx": cx,
        "q": query.strip(),
        "searchType": "image",
        "num": min(10, max(1, num)),
        "safe": "active",
        "gl": "id",
        "hl": "id",
    }

    try:
        with httpx.Client(timeout=12.0) as client:
            response = client.get(
                GOOGLE_CSE_ENDPOINT,
                params=params,
            )

            if response.status_code != 200:
                print(
                    "Google CSE gagal:",
                    response.status_code,
                    response.text[:500],
                )
                return []

            payload = response.json()

    except Exception as exc:
        print("Google CSE request gagal:", str(exc)[:200])
        return []

    results = []

    for item in payload.get("items") or []:
        link = str(item.get("link") or "").strip()
        parsed = urlparse(link)

        if parsed.scheme not in ("http", "https"):
            continue

        domain = (parsed.hostname or "").lower()

        if any(
            blocked in domain
            for blocked in _BLOCKED_STOCK_DOMAINS
        ):
            continue

        if ".svg" in link.lower():
            continue

        results.append(link)

    return results


def download_and_validate_image(
    image_url: str | None,
    max_side: int = 1280,
) -> bytes | None:
    """Mengunduh dan memvalidasi gambar sebelum dipakai renderer."""

    if not image_url:
        return None

    parsed = urlparse(str(image_url))

    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return None

    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
    }

    try:
        with httpx.Client(
            timeout=15.0,
            follow_redirects=True,
        ) as client:
            with client.stream(
                "GET",
                str(image_url),
                headers=headers,
            ) as response:

                if response.status_code >= 400:
                    return None

                content_type = (
                    response.headers.get("content-type") or ""
                ).lower()

                if (
                    content_type
                    and (
                        not content_type.startswith("image/")
                        or "svg" in content_type
                    )
                ):
                    return None

                chunks = []
                total_size = 0
                max_bytes = 10 * 1024 * 1024

                for chunk in response.iter_bytes():
                    total_size += len(chunk)

                    if total_size > max_bytes:
                        return None

                    chunks.append(chunk)

                raw = b"".join(chunks)

                if len(raw) < 4096:
                    return None

        with Image.open(BytesIO(raw)) as img:
            img.load()

            width, height = img.size

            if (
                width < 200
                or height < 200
                or max(width / height, height / width) > 3.2
            ):
                return None

            if img.mode in ("RGBA", "LA", "P"):
                rgba = img.convert("RGBA")
                background = Image.new(
                    "RGB",
                    rgba.size,
                    (255, 255, 255),
                )
                background.paste(
                    rgba,
                    mask=rgba.getchannel("A"),
                )
                rgb = background
            else:
                rgb = img.convert("RGB")

            if max(rgb.size) > max_side:
                rgb.thumbnail(
                    (max_side, max_side),
                    Image.Resampling.LANCZOS,
                )

            output = BytesIO()
            rgb.save(output, format="JPEG", quality=90)

            return output.getvalue()

    except Exception as exc:
        print("Validasi gambar gagal:", str(exc)[:200])
        return None


def resolve_product_image_reference(
    client,
    product_id: str | None,
    product_name: str,
    affiliate_url: str | None = None,
    existing_image_url: str | None = None,
    category: str | None = None,
) -> dict:
    """
    Urutan pencarian:
    1. Gambar existing di database.
    2. og:image halaman produk.
    3. Google CSE jika secara eksplisit diaktifkan.

    Format hasil tetap kompatibel dengan Design Agent.
    """

    query = build_image_search_query(
        product_name,
        category=category,
    )

    candidates: list[tuple[str, str]] = []

    # Prioritas pertama: gambar yang sudah ada.
    if existing_image_url:
        existing_bytes = download_and_validate_image(
            existing_image_url
        )

        if existing_bytes:
            return {
                "image_url": existing_image_url,
                "image_bytes": existing_bytes,
                "source": "existing",
                "search_query": None,
            }

        print(
            "Gambar existing tidak valid. "
            "Melanjutkan pencarian gambar."
        )

    # Prioritas kedua: metadata gambar halaman produk.
    og_url = _extract_og_image_from_url(affiliate_url)

    if og_url:
        candidates.append((og_url, "affiliate_og"))

    # Prioritas ketiga: Google CSE opsional.
    for image_url in search_google_cse_images(query, num=5):
        candidates.append((image_url, "google_cse"))

    # Validasi setiap kandidat.
    for candidate_url, source in candidates:
        image_bytes = download_and_validate_image(candidate_url)

        if not image_bytes:
            print(
                f"Kandidat gambar tidak valid: {source}"
            )
            continue

        if client is not None and product_id:
            try:
                client.table("products").update(
                    {"image_url": candidate_url}
                ).eq(
                    "id", str(product_id)
                ).execute()

            except Exception as exc:
                print(
                    "Gagal menyimpan products.image_url:",
                    str(exc)[:200],
                )

        print(
            f"Gambar produk ditemukan: {source}"
        )

        return {
            "image_url": candidate_url,
            "image_bytes": image_bytes,
            "source": source,
            "search_query": query,
        }

    print(
        f"Gambar produk belum ditemukan: {product_name}"
    )

    return {
        "image_url": None,
        "image_bytes": None,
        "source": "none",
        "search_query": query,
    }
