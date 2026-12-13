
import html
import json
import os
import re
import time
from html.parser import HTMLParser
from io import BytesIO
from urllib.parse import urljoin, urlparse

import httpx
from PIL import Image


from app.services.browserless_service import (
    get_browserless_base_url,
    get_browserless_token,
)

GOOGLE_CSE_ENDPOINT = "https://www.googleapis.com/customsearch/v1"
BING_IMAGE_ASYNC_ENDPOINT = "https://www.bing.com/images/async"
_GOOGLE_CSE_DISABLED_UNTIL = 0.0

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/126.0.0.0 Safari/537.36"
)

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


def _allowed_hosts() -> tuple[str, ...]:
    """
    Domain halaman Shopee yang diizinkan untuk diekstrak dari affiliate_url.
    """
    defaults = (
        "susercontent.com",
        "shopee.co.id",
        "shopee.com",
        "shope.ee",
    )

    extra = tuple(
        item.strip().lower().lstrip(".")
        for item in os.getenv(
            "IMAGE_ALLOWED_HOSTS", ""
        ).split(",")
        if item.strip()
    )

    return defaults + extra


def _host_is_allowed(hostname: str | None) -> bool:
    if not hostname:
        return False

    hostname = hostname.lower().rstrip(".")

    return any(
        hostname == domain or hostname.endswith("." + domain)
        for domain in _allowed_hosts()
    )


def _is_unsafe_or_private_host(hostname: str | None) -> bool:
    if not hostname:
        return True
    host = hostname.lower().strip().rstrip(".")
    if host in ("localhost", "127.0.0.1", "0.0.0.0", "::1"):
        return True
    if host.startswith(("10.", "192.168.", "169.254.")) or re.match(
        r"^172\.(1[6-9]|2\d|3[01])\.", host
    ):
        return True
    return False


def _valid_image_url(
    url: str | None,
    restrict_hosts: bool = True,
) -> bool:
    if not url:
        return False

    try:
        parsed = urlparse(str(url))
        host = parsed.hostname

        if parsed.scheme != "https" or not host or _is_unsafe_or_private_host(host):
            return False

        if restrict_hosts and not _host_is_allowed(host):
            return False

        lowered_path = parsed.path.lower()
        return (
            "favicon" not in lowered_path
            and not lowered_path.endswith(".svg")
        )
    except Exception:
        return False


def _looks_like_shopee_image_url(url: str) -> bool:
    if not _valid_image_url(url):
        return False

    parsed = urlparse(url)
    path = parsed.path.lower()

    # CDN Shopee biasanya memakai path /file/...
    if parsed.hostname and parsed.hostname.endswith("susercontent.com"):
        return (
            path.startswith("/file/")
            and len(path.split("/")[-1]) >= 8
        )

    return bool(
        re.search(
            r"\.(jpg|jpeg|png|webp)(?:$|/)",
            path,
            flags=re.IGNORECASE,
        )
    )


class _ProductImageParser(HTMLParser):
    """Mengambil metadata dan referensi gambar dari HTML publik."""

    def __init__(self):
        super().__init__()
        self.images = []
        self.jsonld_content = None
        self._inside_jsonld = False
        self._jsonld_parts = []

    def _add(self, value):
        if not value:
            return

        value = html.unescape(str(value).strip())

        if (
            not value
            or value.startswith(("data:", "blob:", "javascript:"))
        ):
            return

        if value not in self.images:
            self.images.append(value)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        tag = tag.lower()

        if tag == "meta":
            key = (
                attrs.get("property")
                or attrs.get("name")
                or ""
            ).lower()

            if key in (
                "og:image",
                "og:image:secure_url",
                "twitter:image",
                "twitter:image:src",
            ):
                self._add(attrs.get("content"))

        elif tag == "img":
            # Prioritaskan gambar aktual, bukan placeholder.
            for key in (
                "data-original",
                "data-src",
                "data-lazy-src",
                "src",
            ):
                self._add(attrs.get(key))

            srcset = attrs.get("srcset") or attrs.get("data-srcset")

            if srcset:
                for item in srcset.split(","):
                    candidate = item.strip().split(" ")[0]
                    self._add(candidate)

        elif tag == "source":
            srcset = attrs.get("srcset")

            if srcset:
                for item in srcset.split(","):
                    candidate = item.strip().split(" ")[0]
                    self._add(candidate)

        elif tag == "script":
            script_type = (
                attrs.get("type") or ""
            ).lower()

            if script_type == "application/ld+json":
                self._inside_jsonld = True
                self._jsonld_parts = []

    def handle_data(self, data):
        if self._inside_jsonld:
            self._jsonld_parts.append(data)

    def handle_endtag(self, tag):
        if tag.lower() == "script" and self._inside_jsonld:
            self._inside_jsonld = False

            content = "".join(self._jsonld_parts)

            if content.strip():
                self.jsonld_content = content


def _extract_jsonld_images(value, results):
    """Mengambil URL gambar dari struktur JSON-LD."""

    if isinstance(value, dict):
        image = value.get("image")

        if isinstance(image, str):
            results.append(image)

        elif isinstance(image, list):
            results.extend(
                item for item in image
                if isinstance(item, str)
            )

        elif isinstance(image, dict):
            url = image.get("url") or image.get("contentUrl")

            if isinstance(url, str):
                results.append(url)

        for child in value.values():
            if isinstance(child, (dict, list)):
                _extract_jsonld_images(child, results)

    elif isinstance(value, list):
        for child in value:
            _extract_jsonld_images(child, results)


def _extract_embedded_image_urls(body: str) -> list[str]:
    """
    Mencari URL gambar Shopee yang tertanam
    dalam JSON atau JavaScript halaman.
    """
    if not body:
        return []

    normalized = (
        body
        .replace(r"\/", "/")
        .replace(r"\u002F", "/")
        .replace(r"\u002f", "/")
        .replace("&amp;", "&")
    )

    pattern = re.compile(
        r'https?://[^\s"\'<>\\\\]+'
        r'|//[^\s"\'<>\\\\]+'
    )

    results = []

    for match in pattern.findall(normalized):
        url = match.rstrip("),;]}")

        if url.startswith("//"):
            url = "https:" + url

        if (
            _looks_like_shopee_image_url(url)
            and url not in results
        ):
            results.append(url)

    return results



def is_google_cse_configured() -> bool:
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



def _quick_http_shopee_meta(page_url: str) -> tuple[str | None, list[str]]:
    """
    Mencoba HTTP GET standar secara cepat (timeout 4.5s) untuk me-resolve shortlink s.shopee.co.id
    dan mengambil metadata og:image / JSON-LD / CDN tanpa menunggu Browserless bila langsung tersedia.
    """
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "id-ID,id;q=0.9,en-US;q=0.8,en;q=0.7",
    }
    try:
        with httpx.Client(timeout=4.5, follow_redirects=True) as client:
            resp = client.get(str(page_url), headers=headers)
            final_url = str(resp.url)
            if resp.status_code >= 400:
                return final_url, []
            content_type = (resp.headers.get("content-type") or "").lower()
            if "html" not in content_type:
                return final_url, []
            body = resp.text[:350_000]
    except Exception:
        return None, []

    found: list[str] = []
    for candidate in _extract_embedded_image_urls(body):
        if candidate not in found:
            found.append(candidate)

    parser = _ProductImageParser()
    try:
        parser.feed(body)
        for raw_url in parser.images:
            resolved = urljoin(final_url, raw_url)
            if _valid_image_url(resolved, restrict_hosts=True) and resolved not in found:
                found.append(resolved)
    except Exception:
        pass
    return final_url, found


def _extract_product_images_via_browserless(target_url: str) -> list[str]:
    """Mengambil HTML ter-render via Browserless /content API dengan batas waktu ringkas."""
    token = get_browserless_token()
    if not token:
        print("BROWSERLESS_TOKEN belum dikonfigurasi.")
        return []

    endpoint = f"{get_browserless_base_url()}/content"

    try:
        response = httpx.post(
            endpoint,
            params={"token": token},
            headers={
                "Cache-Control": "no-cache",
                "Content-Type": "application/json",
            },
            json={
                "url": target_url,
                "gotoOptions": {
                    "waitUntil": "domcontentloaded",
                    "timeout": 15000,
                },
                "waitForSelector": {
                    "selector": 'img[src*="susercontent.com/file/"]',
                    "timeout": 3000,
                },
                "bestAttempt": True,
            },
            timeout=20.0,
        )

        if response.status_code >= 400:
            print(
                "Browserless gagal mengambil halaman:",
                response.status_code,
                response.text[:300],
            )
            return []

        content_type = (
            response.headers.get("content-type") or ""
        ).lower()

        if "html" not in content_type:
            print(
                "Browserless tidak mengembalikan HTML:",
                content_type,
            )
            return []

        body = response.text[:500_000]
        final_url = target_url

        print("BROWSERLESS STATUS:", response.status_code)
        print("BROWSERLESS HTML LENGTH:", len(body))
        print(
            "BROWSERLESS SHOPEE CDN COUNT:",
            body.lower().count("susercontent.com"),
        )

    except httpx.HTTPStatusError as exc:
        print(
            "Browserless HTTP ERROR:",
            exc.response.status_code,
        )
        return []

    except Exception as exc:
        print(
            "Gagal mengambil HTML melalui Browserless:",
            type(exc).__name__,
            str(exc)[:200],
        )
        return []

    return _parse_html_image_candidates(body, final_url)


def _parse_html_image_candidates(body: str, final_url: str) -> list[str]:
    parser = _ProductImageParser()

    try:
        parser.feed(body)
    except Exception as exc:
        print(
            "Gagal parsing HTML Browserless:",
            str(exc)[:150],
        )
        return []

    candidates = []

    for image_url in _extract_embedded_image_urls(body):
        if _valid_image_url(image_url):
            if image_url not in candidates:
                candidates.append(image_url)

    for raw_url in parser.images:
        image_url = urljoin(final_url, raw_url)
        if _valid_image_url(image_url):
            if image_url not in candidates:
                candidates.append(image_url)

    if parser.jsonld_content:
        try:
            jsonld = json.loads(parser.jsonld_content)
            jsonld_images = []
            _extract_jsonld_images(jsonld, jsonld_images)
            for raw_url in jsonld_images:
                image_url = urljoin(final_url, raw_url)
                if (
                    _looks_like_shopee_image_url(image_url)
                    and _valid_image_url(image_url)
                    and image_url not in candidates
                ):
                    candidates.append(image_url)
        except Exception as exc:
            print(
                "JSON-LD tidak dapat diproses:",
                str(exc)[:150],
            )

    def image_priority(image_url: str):
        path = urlparse(image_url).path.lower()
        is_shopee = _looks_like_shopee_image_url(image_url)
        is_resized = "@resize_" in path
        if is_shopee and not is_resized:
            return 0
        if is_shopee and is_resized:
            return 1
        return 2

    candidates.sort(key=image_priority)

    for index, candidate in enumerate(candidates, start=1):
        print(f"IMAGE CANDIDATE {index}:", candidate[:300])

    print("Jumlah kandidat gambar dari HTML:", len(candidates))
    return candidates[:30]


def _extract_product_images_from_url(
    page_url: str | None,
) -> list[str]:
    """
    Mengambil kandidat gambar dari link produk Shopee:
    1. Cek cepat HTTP GET standar (resolve redirect + og:image/CDN).
    2. Jika belum ditemukan dan BROWSERLESS_TOKEN tersedia, gunakan Browserless /content API.
    """
    if not page_url:
        return []

    parsed = urlparse(str(page_url))
    if parsed.scheme != "https" or not _host_is_allowed(parsed.hostname):
        print("Domain halaman produk tidak diizinkan.")
        return []

    resolved_url, quick_candidates = _quick_http_shopee_meta(str(page_url))
    if quick_candidates:
        return quick_candidates[:30]

    target_url = (
        resolved_url
        if resolved_url and _host_is_allowed(urlparse(resolved_url).hostname)
        else str(page_url)
    )
    return _extract_product_images_via_browserless(target_url)


def _extract_og_image_from_url(
    page_url: str | None,
) -> str | None:
    """
    Kompatibilitas dengan pemanggil lama.
    Mengembalikan kandidat gambar pertama.
    """

    candidates = _extract_product_images_from_url(page_url)

    return candidates[0] if candidates else None


def search_google_cse_images(
    query: str,
    num: int = 5,
    shop_name: str | None = None,
) -> list[str]:
    """
    Mencari gambar produk lewat Google Custom Search JSON API.
    Otomatis aktif bila GOOGLE_CSE_API_KEY & GOOGLE_CSE_CX terisi,
    kecuali ENABLE_GOOGLE_CSE=false secara eksplisit.
    Memiliki cooldown otomatis jika API mengembalikan 403/429 agar tidak memperlambat alur.
    """
    global _GOOGLE_CSE_DISABLED_UNTIL

    explicit_flag = os.getenv("ENABLE_GOOGLE_CSE", "").strip().lower()
    if explicit_flag in ("false", "0", "no"):
        return []

    if time.time() < _GOOGLE_CSE_DISABLED_UNTIL:
        return []

    api_key = (os.getenv("GOOGLE_CSE_API_KEY") or "").strip()
    cx = (os.getenv("GOOGLE_CSE_CX") or "").strip()

    if not api_key or not cx or not query.strip():
        return []

    queries = []
    if shop_name and shop_name.strip():
        queries.append(f"{query.strip()} {shop_name.strip()} shopee")
    queries.append(f"{query.strip()} shopee")
    queries.append(query.strip())

    candidates: list[dict] = []
    seen_urls: set[str] = set()

    for q in queries:
        params = {
            "key": api_key,
            "cx": cx,
            "q": q,
            "searchType": "image",
            "num": min(10, max(1, num)),
            "safe": "active",
            "imgType": "photo",
            "gl": "id",
            "hl": "id",
        }
        try:
            with httpx.Client(timeout=8.0) as client:
                response = client.get(GOOGLE_CSE_ENDPOINT, params=params)
                if response.status_code in (403, 429):
                    _GOOGLE_CSE_DISABLED_UNTIL = time.time() + 300
                    print("Google CSE gagal:", response.status_code)
                    break
                if response.status_code != 200:
                    print("Google CSE gagal:", response.status_code)
                    break
                payload = response.json()
        except Exception as exc:
            print("Google CSE request gagal:", str(exc)[:200])
            break

        for item in payload.get("items") or []:
            link = str(item.get("link") or "").strip()
            if not _valid_image_url(link, restrict_hosts=False) or link in seen_urls:
                continue
            domain = (urlparse(link).hostname or "").lower()
            if any(
                domain == blocked or domain.endswith("." + blocked)
                for blocked in _BLOCKED_STOCK_DOMAINS
            ):
                continue
            image_meta = item.get("image") or {}
            w = int(image_meta.get("width") or 0)
            h = int(image_meta.get("height") or 0)
            if (w and w < 200) or (h and h < 200):
                continue
            seen_urls.add(link)
            candidates.append(item)

        if len(candidates) >= num:
            break

    def _score(item: dict) -> float:
        link = str(item.get("link") or "").lower()
        domain = (urlparse(link).hostname or "").lower()
        meta = item.get("image") or {}
        w = int(meta.get("width") or 0)
        h = int(meta.get("height") or 0)
        score = 0.0
        if "susercontent" in domain or "shopee" in domain:
            score += 4.0
        elif any(cdn in domain for cdn in ("tokopedia", "lazada", "blibli", "shopify")):
            score += 2.0
        if w >= 500 and h >= 500:
            score += 2.0
        return score

    candidates.sort(key=_score, reverse=True)
    return [str(item["link"]).strip() for item in candidates]


def search_bing_images(
    query: str,
    num: int = 8,
    shop_name: str | None = None,
) -> list[str]:
    """
    Mencari URL foto produk publik (memprioritaskan CDN Shopee susercontent.com) melalui Bing Images
    tanpa membutuhkan API key tambahan atau bypass anti-bot.
    """
    if not query or not query.strip():
        return []

    queries: list[str] = []
    if shop_name and shop_name.strip():
        queries.append(f"{query.strip()} {shop_name.strip()} shopee")
    queries.append(f"{query.strip()} shopee")
    queries.append(query.strip())

    headers = {
        "User-Agent": USER_AGENT,
        "Accept-Language": "id-ID,id;q=0.9,en-US;q=0.8,en;q=0.7",
    }

    collected: list[str] = []
    seen: set[str] = set()

    for q in queries:
        try:
            with httpx.Client(timeout=8.0, follow_redirects=True) as client:
                resp = client.get(
                    BING_IMAGE_ASYNC_ENDPOINT,
                    params={"q": q, "async": "content", "first": "1"},
                    headers=headers,
                )
                if resp.status_code >= 400:
                    continue
                body = resp.text
        except Exception as exc:
            print("Bing image search gagal:", str(exc)[:180])
            continue

        raw_matches = re.findall(r'murl&quot;:&quot;(https?://[^&]+?)&quot;', body)
        raw_matches.extend(re.findall(r'"murl":"(https?://[^"]+)"', body))

        for raw in raw_matches:
            link = html.unescape(raw).strip()
            if not _valid_image_url(link, restrict_hosts=False) or link in seen:
                continue
            domain = (urlparse(link).hostname or "").lower()
            if any(
                domain == blocked or domain.endswith("." + blocked)
                for blocked in _BLOCKED_STOCK_DOMAINS
            ):
                continue
            seen.add(link)
            collected.append(link)
            if len(collected) >= max(num * 2, 12):
                break

        if collected:
            break

    def _bing_score(url: str) -> int:
        host = (urlparse(url).hostname or "").lower()
        if "susercontent" in host or "shopee" in host:
            return 0
        if any(cdn in host for cdn in ("tokopedia", "lazada", "blibli", "shopify")):
            return 1
        return 2

    collected.sort(key=_bing_score)
    return collected[:num]


def download_and_validate_image(
    image_url: str | None,
    max_side: int = 1280,
    restrict_hosts: bool = False,
) -> bytes | None:
    """Mengunduh dan memvalidasi gambar sebelum disimpan ke products.image_url / renderer."""

    if not _valid_image_url(image_url, restrict_hosts=restrict_hosts):
        print("IMAGE DEBUG: URL tidak lolos validasi awal.")
        return None

    parsed = urlparse(str(image_url))
    print("IMAGE DEBUG: candidate host:", parsed.hostname)
    print("IMAGE DEBUG: candidate path:", parsed.path[:150])

    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
    }
    if _host_is_allowed(parsed.hostname):
        headers["Referer"] = "https://shopee.co.id/"

    try:
        with httpx.Client(
            timeout=20.0,
            follow_redirects=True,
        ) as client:
            with client.stream(
                "GET",
                str(image_url),
                headers=headers,
            ) as response:

                print("IMAGE DEBUG: HTTP status:", response.status_code)
                print("IMAGE DEBUG: final host:", response.url.host)

                content_type = (
                    response.headers.get("content-type") or ""
                ).lower()

                print("IMAGE DEBUG: content type:", content_type)

                if response.status_code >= 400:
                    print(
                        "IMAGE DEBUG: HTTP error:",
                        response.status_code,
                    )
                    return None

                final_host = response.url.host

                if _is_unsafe_or_private_host(final_host) or (
                    restrict_hosts and not _host_is_allowed(final_host)
                ):
                    print("IMAGE DEBUG: redirect host tidak diizinkan.")
                    return None

                if (
                    content_type
                    and (
                        not content_type.startswith("image/")
                        or "svg" in content_type
                    )
                ):
                    print("IMAGE DEBUG: respons bukan gambar.")
                    return None

                chunks = []
                total_size = 0
                max_bytes = 10 * 1024 * 1024

                for chunk in response.iter_bytes():
                    total_size += len(chunk)

                    if total_size > max_bytes:
                        print("IMAGE DEBUG: ukuran melebihi 10 MB.")
                        return None

                    chunks.append(chunk)

                raw = b"".join(chunks)

                print("IMAGE DEBUG: downloaded bytes:", len(raw))

                if len(raw) < 4096:
                    print("IMAGE DEBUG: file terlalu kecil.")
                    return None

        with Image.open(BytesIO(raw)) as img:
            print("IMAGE DEBUG: format:", img.format)
            print("IMAGE DEBUG: dimensions:", img.size)

            img.load()

            width, height = img.size

            if (
                width < 200
                or height < 200
                or max(width / height, height / width) > 3.2
            ):
                print("IMAGE DEBUG: dimensi/aspect ratio ditolak.")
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

            rgb.save(
                output,
                format="JPEG",
                quality=90,
            )

            print("IMAGE DEBUG: validasi BERHASIL.")

            return output.getvalue()

    except Exception as exc:
        print(
            "IMAGE DEBUG: validasi gagal:",
            type(exc).__name__,
            str(exc)[:300],
        )
        return None


def resolve_product_image_reference(
    client,
    product_id: str | None,
    product_name: str,
    affiliate_url: str | None = None,
    existing_image_url: str | None = None,
    category: str | None = None,
    shop_name: str | None = None,
    catalog_id: str | None = None,
) -> dict:
    """
    Urutan pencarian:
    1. Gambar existing di database.
    2. Link Shopee Affiliate (HTTP metadata / Browserless /content).
    3. Google Custom Search JSON API (otomatis aktif bila key & cx terkonfigurasi).
    Menyimpan URL gambar valid ke `products.image_url` (dan `affiliate_product_catalog.image_url` bila ada).
    """

    query = build_image_search_query(
        product_name,
        category=category,
    )

    if existing_image_url:
        existing_bytes = download_and_validate_image(
            existing_image_url,
            restrict_hosts=False,
        )

        if existing_bytes:
            print("Gambar produk ditemukan: existing")

            return {
                "image_url": existing_image_url,
                "image_bytes": existing_bytes,
                "source": "existing",
                "search_query": None,
            }

        print(
            "Gambar existing tidak valid. "
            "Melanjutkan pencarian."
        )

    def _try_candidates(candidate_list: list[tuple[str, str]]) -> dict | None:
        seen_local: set[str] = set()
        for candidate_url, source in candidate_list:
            if candidate_url in seen_local:
                continue
            seen_local.add(candidate_url)

            image_bytes = download_and_validate_image(
                candidate_url,
                restrict_hosts=(source == "affiliate_html"),
            )
            if not image_bytes:
                print("Kandidat gambar tidak valid:", source)
                continue

            if client is not None:
                if product_id:
                    try:
                        client.table("products").update(
                            {"image_url": candidate_url}
                        ).eq("id", str(product_id)).execute()
                    except Exception as exc:
                        print("Gagal menyimpan products.image_url:", str(exc)[:200])

                if catalog_id:
                    try:
                        client.table("affiliate_product_catalog").update(
                            {"image_url": candidate_url}
                        ).eq("id", str(catalog_id)).execute()
                    except Exception as exc:
                        print("Gagal menyimpan catalog.image_url:", str(exc)[:200])

            print("Gambar produk ditemukan:", source)
            return {
                "image_url": candidate_url,
                "image_bytes": image_bytes,
                "source": source,
                "search_query": query,
            }
        return None

    # 1. Cek cepat link Shopee via HTTP standar (4.5s, tanpa menunggu Browserless)
    resolved_affiliate_url = None
    if affiliate_url and _valid_image_url(affiliate_url, restrict_hosts=True):
        resolved_affiliate_url, quick_imgs = _quick_http_shopee_meta(str(affiliate_url))
        if quick_imgs:
            found = _try_candidates([(u, "affiliate_html") for u in quick_imgs])
            if found:
                return found

    # 2. Pencarian cepat Google CSE (jika aktif & tidak terkena 403/429) + Bing Images (Shopee CDN)
    fast_candidates: list[tuple[str, str]] = []
    for image_url in search_google_cse_images(query, num=5, shop_name=shop_name):
        fast_candidates.append((image_url, "google_cse"))
    for image_url in search_bing_images(query, num=8, shop_name=shop_name):
        fast_candidates.append((image_url, "bing_images"))

    if fast_candidates:
        found = _try_candidates(fast_candidates)
        if found:
            return found

    # 3. Fallback terakhir via Browserless /content hanya jika langkah cepat belum menemukan gambar
    if affiliate_url and get_browserless_token():
        target = (
            resolved_affiliate_url
            if resolved_affiliate_url and _host_is_allowed(urlparse(resolved_affiliate_url).hostname)
            else str(affiliate_url)
        )
        if _valid_image_url(target, restrict_hosts=True):
            browserless_imgs = _extract_product_images_via_browserless(target)
            if browserless_imgs:
                found = _try_candidates([(u, "affiliate_html") for u in browserless_imgs])
                if found:
                    return found

    print("Gambar produk belum ditemukan:", product_name)

    return {
        "image_url": None,
        "image_bytes": None,
        "source": "none",
        "search_query": query,
    }


def backfill_missing_product_images(
    limit: int = 10,
    include_catalog: bool = True,
) -> dict:
    """
    Mengisi otomatis kolom `image_url` yang masih NULL pada tabel `products`
    (dan opsional `affiliate_product_catalog`) berdasarkan `affiliate_url` & nama produk.
    """
    from app.services.database import db

    client = db()
    updated_products = []
    updated_catalog = []
    failed = []

    prod_rows = (
        client.table("products")
        .select("*")
        .is_("image_url", "null")
        .limit(max(1, limit))
        .execute()
    ).data or []

    for prod in prod_rows:
        res = resolve_product_image_reference(
            client=client,
            product_id=str(prod["id"]),
            product_name=prod.get("name") or "",
            affiliate_url=prod.get("affiliate_url"),
            existing_image_url=None,
            category=prod.get("category"),
        )
        if res.get("image_url"):
            updated_products.append({
                "id": prod["id"],
                "name": prod.get("name"),
                "image_url": res["image_url"],
                "source": res.get("source"),
            })
            if prod.get("affiliate_url"):
                try:
                    client.table("affiliate_product_catalog").update(
                        {"image_url": res["image_url"]}
                    ).eq("affiliate_url", prod["affiliate_url"]).execute()
                except Exception:
                    pass
        else:
            failed.append({"table": "products", "id": prod["id"], "name": prod.get("name")})

    if include_catalog and len(updated_products) < limit:
        remaining = max(1, limit - len(updated_products))
        cat_rows = (
            client.table("affiliate_product_catalog")
            .select("*")
            .is_("image_url", "null")
            .limit(remaining)
            .execute()
        ).data or []

        for cat in cat_rows:
            res = resolve_product_image_reference(
                client=client,
                product_id=str(cat["imported_product_id"]) if cat.get("imported_product_id") else None,
                product_name=cat.get("name") or "",
                affiliate_url=cat.get("affiliate_url"),
                existing_image_url=None,
                category=cat.get("category"),
                shop_name=cat.get("shop_name"),
                catalog_id=str(cat["id"]),
            )
            if res.get("image_url"):
                updated_catalog.append({
                    "id": cat["id"],
                    "name": cat.get("name"),
                    "image_url": res["image_url"],
                    "source": res.get("source"),
                })
            else:
                failed.append({"table": "affiliate_product_catalog", "id": cat["id"], "name": cat.get("name")})

    return {
        "success": True,
        "updated_products_count": len(updated_products),
        "updated_catalog_count": len(updated_catalog),
        "failed_count": len(failed),
        "updated_products": updated_products,
        "updated_catalog": updated_catalog,
        "failed": failed,
    }
