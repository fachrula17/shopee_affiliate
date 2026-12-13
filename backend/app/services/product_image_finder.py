
import html
import json
import os
import re
from html.parser import HTMLParser
from io import BytesIO
from urllib.parse import urljoin, urlparse

import httpx
from PIL import Image


GOOGLE_CSE_ENDPOINT = "https://www.googleapis.com/customsearch/v1"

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
    Domain gambar yang diizinkan.

    Tambahkan domain CDN resmi penjual melalui:
    IMAGE_ALLOWED_HOSTS=cdn.toko.com,gambar.toko.com
    """
    defaults = (
        "susercontent.com",
        "shopee.co.id",
        "shopee.com",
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


def _valid_image_url(url: str | None) -> bool:
    if not url:
        return False

    try:
        parsed = urlparse(str(url))

        return (
            parsed.scheme == "https"
            and bool(parsed.hostname)
            and _host_is_allowed(parsed.hostname)
            and "favicon" not in parsed.path.lower()
            and not parsed.path.lower().endswith(".svg")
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


def _extract_product_images_from_url(
    page_url: str | None,
) -> list[str]:
    """
    Mengambil kandidat gambar dari halaman produk publik.

    Sumber:
    - og:image
    - twitter:image
    - JSON-LD
    - img src / data-src / data-original
    - srcset

    Tidak melewati login, CAPTCHA, atau anti-bot.
    """

    if not page_url:
        return []

    parsed = urlparse(str(page_url))

    if (
        parsed.scheme != "https"
        or not _host_is_allowed(parsed.hostname)
    ):
        print("Domain halaman produk tidak diizinkan.")
        return []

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
                    "Halaman produk gagal dibaca:",
                    response.status_code,
                )
                return []

            final_url = str(response.url)
            final_host = urlparse(final_url).hostname

            if not _host_is_allowed(final_host):
                print("Redirect halaman ke domain tidak diizinkan.")
                return []

            content_type = (
                response.headers.get("content-type") or ""
            ).lower()

            if "html" not in content_type:
                return []

            body = response.text[:500_000]


            body = response.text[:500_000]

            # DIAGNOSTIK HALAMAN SHOPEE
            from html.parser import HTMLParser

            class _PageTitleParser(HTMLParser):
                def __init__(self):
                    super().__init__()
                    self.in_title = False
                    self.title = []

                def handle_starttag(self, tag, attrs):
                    if tag.lower() == "title":
                        self.in_title = True

                def handle_data(self, data):
                    if self.in_title:
                        self.title.append(data)

                def handle_endtag(self, tag):
                    if tag.lower() == "title":
                        self.in_title = False

            title_parser = _PageTitleParser()
            title_parser.feed(body)

            print(
                "SHOPEE PAGE TITLE:",
                " ".join(title_parser.title)
            )

            for keyword in (
                "enable javascript",
                "__NEXT_DATA__",
                "window.__",
                "application/json",
                "product detail",
                "captcha",
                "challenge",
            ):
                print(
                    f"SHOPEE MARKER {keyword}:",
                    keyword.lower() in body.lower(),
                )


            # Diagnostik struktur data gambar Shopee
            for keyword in (
                "susercontent",
                "image_id",
                "imageId",
                "imageUrl",
                "image_url",
                "item_images",
                "itemid",
                "item_id",
                "image_list",
            ):
                print(
                    f"SHOPEE DEBUG {keyword}:",
                    body.lower().count(keyword.lower()),
                )

            # Tampilkan beberapa URL CDN yang ditemukan di HTML.
            cdn_pattern = re.compile(
                r'https?://[^"\'\s<>]*susercontent\.com[^"\'\s<>]*'
                r'|//[^"\'\s<>]*susercontent\.com[^"\'\s<>]*',
                re.IGNORECASE,
            )

            cdn_matches = cdn_pattern.findall(body)

            print("SHOPEE CDN URL COUNT:", len(cdn_matches))

            for index, value in enumerate(cdn_matches[:10], start=1):
                print(
                    f"SHOPEE CDN SAMPLE {index}:",
                    value[:300],
                )
            print("Shopee HTTP status:", response.status_code)
            print("Shopee final URL:", final_url)
            print("Shopee content type:", content_type)
            print("Shopee HTML length:", len(body))
            print("Shopee HTML preview:", body[:500])

    except Exception as exc:
        print(
            "Gagal membaca halaman produk:",
            str(exc)[:200],
        )
        return []

    parser = _ProductImageParser()

    try:
        parser.feed(body)
    except Exception as exc:
        print("Gagal parsing HTML:", str(exc)[:150])
        return []

    candidates = []

    # URL gambar yang tertanam dalam JavaScript.
    for image_url in _extract_embedded_image_urls(body):
        if image_url not in candidates:
            candidates.append(image_url)
            
    # Metadata dan referensi gambar HTML.
    for raw_url in parser.images:
        image_url = urljoin(final_url, raw_url)

        if _valid_image_url(image_url):
            if image_url not in candidates:
                candidates.append(image_url)

    # JSON-LD.
    if parser.jsonld_content:
        try:
            jsonld = json.loads(parser.jsonld_content)
            jsonld_images = []

            _extract_jsonld_images(
                jsonld,
                jsonld_images,
            )

            for raw_url in jsonld_images:
                image_url = urljoin(final_url, raw_url)

                if (
                    _looks_like_shopee_image_url(image_url)
                    and image_url not in candidates
                ):
                    candidates.append(image_url)

        except Exception:
            print("JSON-LD tidak dapat diproses.")

    for index, candidate in enumerate(candidates, start=1):
        print(
            f"IMAGE CANDIDATE {index}:",
            candidate[:300],
        )

    print(
        "Jumlah kandidat gambar dari halaman:",
        len(candidates),
    )

    return candidates[:30]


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
) -> list[str]:
    """
    Google CSE opsional.
    Tidak aktif secara default.
    """

    enabled = (
        os.getenv("ENABLE_GOOGLE_CSE", "false").lower()
        == "true"
    )

    if not enabled:
        return []

    api_key = (
        os.getenv("GOOGLE_CSE_API_KEY") or ""
    ).strip()

    cx = (
        os.getenv("GOOGLE_CSE_CX") or ""
    ).strip()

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
                )
                return []

            payload = response.json()

    except Exception as exc:
        print(
            "Google CSE request gagal:",
            str(exc)[:200],
        )
        return []

    results = []

    for item in payload.get("items") or []:
        link = str(item.get("link") or "").strip()

        if not _valid_image_url(link):
            continue

        domain = (urlparse(link).hostname or "").lower()

        if any(
            domain == blocked or domain.endswith("." + blocked)
            for blocked in _BLOCKED_STOCK_DOMAINS
        ):
            continue

        if link not in results:
            results.append(link)

    return results



def download_and_validate_image(
    image_url: str | None,
    max_side: int = 1280,
) -> bytes | None:
    """Mengunduh dan memvalidasi gambar sebelum digunakan renderer."""

    if not _valid_image_url(image_url):
        print("IMAGE DEBUG: URL tidak lolos validasi awal.")
        return None

    parsed = urlparse(str(image_url))
    print("IMAGE DEBUG: candidate host:", parsed.hostname)
    print("IMAGE DEBUG: candidate path:", parsed.path[:150])

    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
        "Referer": "https://shopee.co.id/",
    }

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

                if not _host_is_allowed(final_host):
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
) -> dict:
    """
    Urutan pencarian:
    1. Gambar existing di Supabase.
    2. Metadata dan referensi gambar HTML Shopee.
    3. JSON-LD halaman produk.
    4. Google CSE jika secara eksplisit diaktifkan.
    5. Upload manual / katalog resmi sebagai fallback pengguna.

    Format hasil tetap kompatibel dengan Design Agent.
    """

    query = build_image_search_query(
        product_name,
        category=category,
    )

    # Prioritas 1: gambar existing.
    if existing_image_url:
        existing_bytes = download_and_validate_image(
            existing_image_url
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

    candidates: list[tuple[str, str]] = []

    # Prioritas 2 dan 3: metadata, HTML, JSON-LD.
    for image_url in _extract_product_images_from_url(
        affiliate_url
    ):
        candidates.append(
            (image_url, "affiliate_html")
        )

    # Prioritas 4: Google CSE opsional.
    for image_url in search_google_cse_images(
        query,
        num=5,
    ):
        candidates.append(
            (image_url, "google_cse")
        )

    # Validasi setiap kandidat.
    seen = set()

    for candidate_url, source in candidates:
        if candidate_url in seen:
            continue

        seen.add(candidate_url)

        image_bytes = download_and_validate_image(
            candidate_url
        )

        if not image_bytes:
            print(
                "Kandidat gambar tidak valid:",
                source,
            )
            continue

        # Simpan gambar valid ke Supabase.
        if client is not None and product_id:
            try:
                client.table("products").update(
                    {"image_url": candidate_url}
                ).eq(
                    "id",
                    str(product_id),
                ).execute()

            except Exception as exc:
                print(
                    "Gagal menyimpan products.image_url:",
                    str(exc)[:200],
                )

        print(
            "Gambar produk ditemukan:",
            source,
        )

        return {
            "image_url": candidate_url,
            "image_bytes": image_bytes,
            "source": source,
            "search_query": query,
        }

    print(
        "Gambar produk belum ditemukan:",
        product_name,
    )

    return {
        "image_url": None,
        "image_bytes": None,
        "source": "none",
        "search_query": query,
    }
