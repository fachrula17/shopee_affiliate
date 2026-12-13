import html
import os
import re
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
    r"flash\s*sale|gratis\s*ongkir|beli\s*1\s*gratis\s*1|diskon|big\s*sale)\b",
    flags=re.IGNORECASE,
)

_OG_META_PATTERNS = (
    re.compile(
        r'<meta[^>]+(?:property|name)=["\'](?:og:image|og:image:secure_url|twitter:image)["\'][^>]+content=["\']([^"\']+)["\']',
        flags=re.IGNORECASE,
    ),
    re.compile(
        r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+(?:property|name)=["\'](?:og:image|og:image:secure_url|twitter:image)["\']',
        flags=re.IGNORECASE,
    ),
)


def is_google_cse_configured() -> bool:
    return bool(
        (os.getenv("GOOGLE_CSE_API_KEY") or "").strip()
        and (os.getenv("GOOGLE_CSE_CX") or "").strip()
    )


def build_image_search_query(product_name: str, category: str | None = None) -> str:
    """Membersihkan judul produk marketplace agar query Google Image Search lebih akurat."""
    cleaned = re.sub(r"\[[^\]]*\]|\([^)]*\)", " ", str(product_name or ""))
    cleaned = _PROMO_NOISE_RE.sub(" ", cleaned)
    cleaned = re.sub(r"[^\w\s.-]", " ", cleaned)
    tokens = [tok for tok in cleaned.split() if len(tok) > 1 or tok.isdigit()]
    core = " ".join(tokens[:7]).strip()
    if not core:
        core = str(product_name or "").strip()[:60]
    if category and len(tokens) <= 4 and category.lower() not in core.lower():
        core = f"{core} {category.strip()}"
    return core.strip()


def _extract_og_image_from_url(page_url: str | None) -> str | None:
    """Mengambil og:image secara standar (tanpa bypass anti-bot/CAPTCHA)."""
    if not page_url or not str(page_url).startswith(("http://", "https://")):
        return None
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "id-ID,id;q=0.9,en-US;q=0.8,en;q=0.7",
    }
    try:
        with httpx.Client(timeout=8.0, follow_redirects=True) as client:
            resp = client.get(str(page_url), headers=headers)
            if resp.status_code >= 400:
                return None
            content_type = (resp.headers.get("content-type") or "").lower()
            if "text/html" not in content_type and "xhtml" not in content_type:
                return None
            body = resp.text[:250_000]
            final_url = str(resp.url)
    except Exception:
        return None

    for pattern in _OG_META_PATTERNS:
        match = pattern.search(body)
        if match:
            raw_img = html.unescape(match.group(1).strip())
            resolved = urljoin(final_url, raw_img)
            lowered = resolved.lower()
            if resolved.startswith(("http://", "https://")) and "favicon" not in lowered:
                return resolved
    return None


def _score_cse_candidate(item: dict) -> float:
    link = str(item.get("link") or "").lower()
    image_meta = item.get("image") or {}
    width = int(image_meta.get("width") or 0)
    height = int(image_meta.get("height") or 0)

    score = 0.0
    if width >= 500 and height >= 500:
        score += 3.0
    elif width >= 300 and height >= 300:
        score += 1.5

    if width > 0 and height > 0:
        ratio = max(width / height, height / width)
        if ratio <= 1.35:
            score += 2.0
        elif ratio <= 2.0:
            score += 1.0

    domain = urlparse(link).netloc.lower()
    if any(cdn in domain for cdn in ("susercontent", "tokopedia", "lazada", "blibli", "shopify", "cloudfront")):
        score += 2.5
    if link.endswith((".jpg", ".jpeg", ".png", ".webp")):
        score += 1.0
    return score


def search_google_cse_images(query: str, num: int = 5) -> list[str]:
    """Mencari URL kandidat gambar produk menggunakan Google Custom Search JSON API."""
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
        "imgType": "photo",
        "gl": "id",
        "hl": "id",
    }

    try:
        with httpx.Client(timeout=12.0) as client:
            resp = client.get(GOOGLE_CSE_ENDPOINT, params=params)
            resp.raise_for_status()
            payload = resp.json()
    except Exception as exc:
        print(f"Google Custom Search Image gagal untuk '{query}': {str(exc)[:180]}")
        return []

    raw_items = payload.get("items") or []
    filtered: list[dict] = []
    for item in raw_items:
        link = str(item.get("link") or "").strip()
        if not link.startswith(("http://", "https://")):
            continue
        lowered = link.lower()
        if lowered.startswith("data:") or ".svg" in lowered:
            continue
        domain = urlparse(lowered).netloc
        if any(blocked in domain for blocked in _BLOCKED_STOCK_DOMAINS):
            continue
        image_meta = item.get("image") or {}
        width = int(image_meta.get("width") or 0)
        height = int(image_meta.get("height") or 0)
        if (width and width < 220) or (height and height < 220):
            continue
        filtered.append(item)

    filtered.sort(key=_score_cse_candidate, reverse=True)
    return [str(item["link"]).strip() for item in filtered]


def download_and_validate_image(image_url: str | None, max_side: int = 1280) -> bytes | None:
    """Mengunduh gambar kandidat, memvalidasi format/resolusi, dan menormalkannya ke JPEG."""
    if not image_url or not str(image_url).startswith(("http://", "https://")):
        return None

    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
        ),
        "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
    }
    try:
        with httpx.Client(timeout=12.0, follow_redirects=True) as client:
            resp = client.get(str(image_url), headers=headers)
            if resp.status_code >= 400:
                return None
            content_type = (resp.headers.get("content-type") or "").lower()
            if content_type and (not content_type.startswith("image/") or "svg" in content_type):
                return None
            raw = resp.content
            if len(raw) < 4096 or len(raw) > 10 * 1024 * 1024:
                return None

        with Image.open(BytesIO(raw)) as img:
            w, h = img.size
            if w < 200 or h < 200 or max(w / h, h / w) > 3.2:
                return None

            if img.mode in ("RGBA", "LA", "P"):
                rgba = img.convert("RGBA")
                bg = Image.new("RGB", rgba.size, (255, 255, 255))
                bg.paste(rgba, mask=rgba.split()[-1])
                rgb = bg
            else:
                rgb = img.convert("RGB")

            if max(rgb.size) > max_side:
                rgb.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)

            out = BytesIO()
            rgb.save(out, format="JPEG", quality=90)
            return out.getvalue()
    except Exception:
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
    Memastikan produk memiliki referensi gambar valid:
    1. Jika products.image_url sudah ada, unduh bytes untuk referensi Vision/render.
    2. Jika kosong, coba og:image dari affiliate_url lalu Google Custom Search JSON API.
    3. Jika ditemukan, simpan URL gambar ke products.image_url agar dipakai ulang Video Agent.
    """
    if existing_image_url and str(existing_image_url).startswith(("http://", "https://")):
        existing_bytes = download_and_validate_image(existing_image_url)
        return {
            "image_url": existing_image_url,
            "image_bytes": existing_bytes,
            "source": "existing",
            "search_query": None,
        }

    candidates: list[tuple[str, str]] = []
    og_url = _extract_og_image_from_url(affiliate_url)
    if og_url:
        candidates.append((og_url, "affiliate_og"))

    query = build_image_search_query(product_name, category=category)
    for cse_url in search_google_cse_images(query, num=5):
        candidates.append((cse_url, "google_cse"))

    for candidate_url, source in candidates:
        img_bytes = download_and_validate_image(candidate_url)
        if not img_bytes:
            continue

        if client is not None and product_id:
            try:
                client.table("products").update({"image_url": candidate_url}).eq(
                    "id", str(product_id)
                ).execute()
            except Exception as exc:
                print(f"Gagal menyimpan products.image_url otomatis: {exc}")

        print(f"Referensi gambar produk ditemukan ({source}): {candidate_url[:100]}")
        return {
            "image_url": candidate_url,
            "image_bytes": img_bytes,
            "source": source,
            "search_query": query,
        }

    return {
        "image_url": None,
        "image_bytes": None,
        "source": "none",
        "search_query": query,
    }
