
import json
import re
import html
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from urllib.parse import quote_plus
from xml.etree import ElementTree
from uuid import UUID

import httpx

from app.agents.task_helpers import (
    mark_task_done,
    mark_task_failed,
    mark_task_running,
)
from app.services.database import db
from app.services.gemini_service import generate_json


SUPPORTED_PLATFORMS = [
    "threads",
    "instagram",
    "instagram_story",
    "instagram_reels",
    "facebook",
]

# Carousel sengaja tidak disertakan karena sistem
# image_assets saat ini hanya menyediakan satu gambar
# untuk setiap platform.
ALLOWED_FORMATS = {
    "text",
    "image",
    "video",
    "video_design",
}

PLATFORM_ALLOWED_FORMATS = {
    "threads": {"text", "image"},
    "instagram": {"image", "video_design"},
    "instagram_story": {"image", "video_design"},
    "instagram_reels": {"video", "video_design"},
    "facebook": {"image", "video", "video_design"},
}

DEFAULT_PLATFORM_FORMATS = {
    "threads": "text",
    "instagram": "image",
    "instagram_story": "image",
    "instagram_reels": "video",
    "facebook": "image",
}

TREND_TIMEOUT = 6.0
MAX_TREND_ITEMS = 8

USER_AGENT = (
    "Mozilla/5.0 (compatible; ShopeeAffiliateTrendResearch/1.0)"
)


# =========================================================
# GENERAL HELPERS
# =========================================================

def _to_dict(value) -> dict:
    if isinstance(value, dict):
        return value

    if isinstance(value, str):
        try:
            parsed = json.loads(value)
            if isinstance(parsed, dict):
                return parsed
        except (TypeError, ValueError):
            pass

    return {}


def _clean_text(value, max_length=500) -> str:
    if value is None:
        return ""

    text = html.unescape(str(value))
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text).strip()

    return text[:max_length]


def _normalize_platform_strategy(data: dict) -> dict:
    strategies = data.get("platform_strategy")

    if not isinstance(strategies, dict):
        raise RuntimeError(
            "Content Analyze tidak menghasilkan platform_strategy."
        )

    normalized = {}

    for platform in SUPPORTED_PLATFORMS:
        plan = strategies.get(platform)

        if not isinstance(plan, dict):
            raise RuntimeError(
                f"Strategi untuk platform {platform} tidak tersedia."
            )

        content_format = str(
            plan.get("content_format")
            or DEFAULT_PLATFORM_FORMATS[platform]
        ).strip().lower()

        # Tolak format yang tidak dikenal atau tidak sesuai
        # dengan kemampuan platform.
        if (
            content_format not in ALLOWED_FORMATS
            or content_format not in PLATFORM_ALLOWED_FORMATS[platform]
        ):
            content_format = DEFAULT_PLATFORM_FORMATS[platform]

        design_required = content_format in {
            "image",
            "video_design",
        }

        video_required = content_format in {
            "video",
            "video_design",
        }

        normalized[platform] = {
            "content_format": content_format,
            "content_angle": str(
                plan.get("content_angle") or ""
            ).strip(),
            "target_audience": str(
                plan.get("target_audience") or ""
            ).strip(),
            "hook_direction": str(
                plan.get("hook_direction") or ""
            ).strip(),
            "story_structure": str(
                plan.get("story_structure") or ""
            ).strip(),
            "design_required": design_required,
            "video_required": video_required,

            # Satu platform hanya menghasilkan satu aset gambar.
            "slide_count": 0,

            "visual_direction": str(
                plan.get("visual_direction") or ""
            ).strip(),
            "reason": str(
                plan.get("reason") or ""
            ).strip(),
        }

    data["platform_strategy"] = normalized

    data["production_requirements"] = {
        "design_platforms": [
            platform
            for platform, plan in normalized.items()
            if plan["design_required"]
        ],
        "video_platforms": [
            platform
            for platform, plan in normalized.items()
            if plan["video_required"]
        ],
        "text_only_platforms": [
            platform
            for platform, plan in normalized.items()
            if plan["content_format"] == "text"
        ],
    }

    return data


# =========================================================
# TREND KEYWORD GENERATION
# =========================================================

def _collect_product_keywords(
    product_data: dict,
    research_data: dict,
) -> list[str]:
    """
    Mengambil kata kunci produk dan hasil riset.
    Tidak meminta AI mengarang keyword tren.
    """

    keywords = []

    product_fields = [
        product_data.get("name"),
        product_data.get("category"),
    ]

    for value in product_fields:
        cleaned = _clean_text(value, 100)

        if cleaned and cleaned.lower() not in {
            item.lower() for item in keywords
        }:
            keywords.append(cleaned)

    research_fields = [
        research_data.get("product_category"),
        research_data.get("category"),
        research_data.get("main_keyword"),
        research_data.get("primary_keyword"),
        research_data.get("product_name"),
    ]

    for value in research_fields:
        cleaned = _clean_text(value, 100)

        if cleaned and cleaned.lower() not in {
            item.lower() for item in keywords
        }:
            keywords.append(cleaned)

    for field in [
        "keywords",
        "related_keywords",
        "search_keywords",
    ]:
        values = research_data.get(field)

        if isinstance(values, list):
            for value in values[:5]:
                cleaned = _clean_text(value, 80)

                if cleaned and cleaned.lower() not in {
                    item.lower() for item in keywords
                }:
                    keywords.append(cleaned)

    return keywords[:5]


# =========================================================
# RSS READER
# =========================================================

def _parse_rss(xml_content: str, source_name: str) -> list[dict]:
    results = []

    try:
        root = ElementTree.fromstring(xml_content)
    except ElementTree.ParseError:
        return results

    for item in root.findall(".//item")[:MAX_TREND_ITEMS]:
        title = _clean_text(
            item.findtext("title"),
            250,
        )

        link = _clean_text(
            item.findtext("link"),
            1000,
        )

        description = _clean_text(
            item.findtext("description"),
            500,
        )

        published = _clean_text(
            item.findtext("pubDate"),
            100,
        )

        source_element = item.find("source")

        source_title = (
            _clean_text(source_element.text, 100)
            if source_element is not None
            else source_name
        )

        if not title:
            continue

        results.append({
            "title": title,
            "description": description,
            "url": link,
            "published_at": published,
            "source": source_title or source_name,
            "source_type": source_name,
        })

    return results


# =========================================================
# GOOGLE TRENDS RSS
# =========================================================

def _fetch_google_trends(
    client: httpx.Client,
    geo: str,
    market: str,
) -> list[dict]:
    """
    Mengambil daftar tren pencarian Google Trends.

    ID = Indonesia.
    US = sinyal pasar internasional sebagai proxy global,
    bukan representasi seluruh negara di dunia.
    """

    url = (
        "https://trends.google.com/trending/rss"
        f"?geo={geo}"
    )

    try:
        response = client.get(url)

        if response.status_code != 200:
            return []

        items = _parse_rss(
            response.text,
            "Google Trends",
        )

        for item in items:
            item["market"] = market
            item["geo"] = geo

        return items

    except Exception:
        return []


# =========================================================
# GOOGLE NEWS RSS
# =========================================================

def _fetch_google_news(
    client: httpx.Client,
    keyword: str,
    market: str,
) -> list[dict]:
    """
    Mencari artikel berita terbaru berdasarkan keyword.

    Indonesia menggunakan bahasa Indonesia.
    Global menggunakan pencarian bahasa Inggris.
    """

    if market == "Indonesia":
        params = "hl=id&gl=ID&ceid=ID:id"
    else:
        params = "hl=en-US&gl=US&ceid=US:en"

    query = quote_plus(keyword)

    url = (
        "https://news.google.com/rss/search"
        f"?q={query}&{params}"
    )

    try:
        response = client.get(url)

        if response.status_code != 200:
            return []

        items = _parse_rss(
            response.text,
            "Google News",
        )

        for item in items:
            item["market"] = market
            item["keyword"] = keyword

        return items

    except Exception:
        return []


# =========================================================
# TREND RESEARCH
# =========================================================

def collect_trend_data(
    product_data: dict,
    research_data: dict,
) -> dict:
    """
    Mengumpulkan sinyal tren Indonesia dan global.

    Request Google Trends dan Google News dijalankan
    secara paralel agar waktu tunggu tidak menumpuk.
    """

    started = time.perf_counter()
    keywords = _collect_product_keywords(
        product_data,
        research_data,
    )

    indonesia_trends = []
    global_trends = []

    collected_at = datetime.now(
        timezone.utc
    ).isoformat()

    errors = []

    try:
        with httpx.Client(
            timeout=TREND_TIMEOUT,
            headers={"User-Agent": USER_AGENT},
            follow_redirects=True,
        ) as client:
            jobs = [
                ("indonesia", "Google Trends ID",
                 lambda: _fetch_google_trends(client, "ID", "Indonesia")),
                ("global", "Google Trends US",
                 lambda: _fetch_google_trends(
                     client, "US", "Global proxy - United States"
                 )),
            ]

            for keyword in keywords[:3]:
                jobs.append((
                    "indonesia",
                    f"Google News ID: {keyword}",
                    lambda keyword=keyword: _fetch_google_news(
                        client, keyword, "Indonesia"
                    ),
                ))
                jobs.append((
                    "global",
                    f"Google News Global: {keyword}",
                    lambda keyword=keyword: _fetch_google_news(
                        client, keyword, "Global"
                    ),
                ))

            with ThreadPoolExecutor(
                max_workers=min(8, len(jobs) or 1)
            ) as executor:
                future_map = {
                    executor.submit(job): (market, label)
                    for market, label, job in jobs
                }

                for future in as_completed(future_map):
                    market, label = future_map[future]
                    try:
                        result = future.result()
                        if market == "indonesia":
                            indonesia_trends.extend(result or [])
                        else:
                            global_trends.extend(result or [])
                    except Exception as exc:
                        errors.append(
                            f"{label}: {str(exc)[:160]}"
                        )

    except Exception as exc:
        errors.append(
            f"Pengumpulan data tren: {str(exc)[:200]}"
        )

    def deduplicate(items):
        seen = set()
        output = []

        for item in items:
            key = (
                item.get("title", "")
                .strip()
                .lower()
            )

            if not key or key in seen:
                continue

            seen.add(key)
            output.append(item)

        return output[:30]

    indonesia_trends = deduplicate(indonesia_trends)
    global_trends = deduplicate(global_trends)

    has_data = bool(indonesia_trends or global_trends)
    elapsed = time.perf_counter() - started
    print(
        "Trend collection selesai: "
        f"keywords={len(keywords[:3])}, "
        f"indonesia={len(indonesia_trends)}, "
        f"global={len(global_trends)}, "
        f"errors={len(errors)}, "
        f"seconds={elapsed:.2f}"
    )

    return {
        "collected_at": collected_at,
        "keywords": keywords,
        "data_available": has_data,
        "indonesia": indonesia_trends,
        "global": global_trends,
        "source_status": {
            "google_trends_indonesia": any(
                item.get("source_type") == "Google Trends"
                for item in indonesia_trends
            ),
            "google_trends_global_proxy": any(
                item.get("source_type") == "Google Trends"
                for item in global_trends
            ),
            "google_news_indonesia": any(
                item.get("source_type") == "Google News"
                for item in indonesia_trends
            ),
            "google_news_global": any(
                item.get("source_type") == "Google News"
                for item in global_trends
            ),
            "x_twitter": "not_connected",
            "threads": "not_connected",
        },
        "limitations": (
            "Google Trends US digunakan sebagai sinyal pasar "
            "internasional, bukan representasi seluruh negara. "
            "Google News menunjukkan artikel yang terindeks, "
            "bukan jumlah likes atau komentar media sosial. "
            "Data X dan Threads belum diambil."
        ),
        "errors": errors,
    }


def _compact_trend_evidence(collected_trends: dict) -> dict:
    """
    Membatasi data tren yang dikirim ke Gemini.
    Data lengkap tetap disimpan di trend_sources.
    """

    def compact(items):
        output = []
        for item in (items or [])[:8]:
            if not isinstance(item, dict):
                continue
            output.append({
                "title": str(item.get("title") or "")[:180],
                "description": str(item.get("description") or "")[:180],
                "source": str(item.get("source") or "")[:70],
                "source_type": str(item.get("source_type") or "")[:40],
                "published_at": str(item.get("published_at") or "")[:80],
                "keyword": str(item.get("keyword") or "")[:80],
            })
        return output

    return {
        "collected_at": collected_trends.get("collected_at"),
        "keywords": (collected_trends.get("keywords") or [])[:3],
        "data_available": bool(collected_trends.get("data_available")),
        "source_status": collected_trends.get("source_status") or {},
        "indonesia": compact(collected_trends.get("indonesia")),
        "global": compact(collected_trends.get("global")),
        "limitations": collected_trends.get("limitations", ""),
        "errors": (collected_trends.get("errors") or [])[:5],
    }


# =========================================================
# TREND OUTPUT NORMALIZATION
# =========================================================

def _normalize_trend_analysis(
    content_data: dict,
    collected_trends: dict,
) -> dict:
    trend = content_data.get("trend_analysis")

    if not isinstance(trend, dict):
        trend = {}

    indonesia_data = collected_trends.get(
        "indonesia",
        [],
    )

    global_data = collected_trends.get(
        "global",
        [],
    )

    trend["trend_data_available"] = bool(
        indonesia_data or global_data
    )

    trend["indonesia_trends"] = (
        trend.get("indonesia_trends")
        if isinstance(
            trend.get("indonesia_trends"),
            list,
        )
        else []
    )

    trend["global_trends"] = (
        trend.get("global_trends")
        if isinstance(
            trend.get("global_trends"),
            list,
        )
        else []
    )

    trend["cross_market_comparison"] = (
        trend.get("cross_market_comparison")
        or ""
    )

    trend["trending_topics"] = (
        trend.get("trending_topics")
        if isinstance(
            trend.get("trending_topics"),
            list,
        )
        else []
    )

    trend["viral_content_patterns"] = (
        trend.get("viral_content_patterns")
        if isinstance(
            trend.get("viral_content_patterns"),
            list,
        )
        else []
    )

    trend["evergreen_topics"] = (
        trend.get("evergreen_topics")
        if isinstance(
            trend.get("evergreen_topics"),
            list,
        )
        else []
    )

    trend["trend_limitations"] = (
        collected_trends.get("limitations", "")
    )

    trend["trend_sources"] = {
        "collected_at": collected_trends.get(
            "collected_at"
        ),
        "keywords": collected_trends.get(
            "keywords",
            [],
        ),
        "source_status": collected_trends.get(
            "source_status",
            {},
        ),
        "indonesia": indonesia_data,
        "global": global_data,
        "errors": collected_trends.get(
            "errors",
            [],
        ),
    }

    content_data["trend_analysis"] = trend

    return content_data


# =========================================================
# CONTENT ANALYZE AGENT
# =========================================================

def run_content_analyze_agent(
    run_id: UUID,
    revision_context: dict | None = None,
) -> dict:
    """
    Content Analyze Agent:

    1. Membaca hasil Research Agent.
    2. Mengumpulkan tren Indonesia dan global.
    3. Menganalisis peluang konten.
    4. Menentukan strategi masing-masing platform.
    5. Menentukan kebutuhan desain dan video.
    6. Menyimpan hasil analisis.
    7. Mendukung revisi Quality Agent.
    """

    client = db()
    task_id = None

    try:
        # -------------------------------------------------
        # AMBIL AGENT RUN
        # -------------------------------------------------

        run_response = (
            client.table("agent_runs")
            .select("id, product_id")
            .eq("id", str(run_id))
            .limit(1)
            .execute()
        )

        if not run_response.data:
            raise RuntimeError(
                "Agent run tidak ditemukan."
            )

        run_data = run_response.data[0]
        product_id = run_data.get("product_id")

        if not product_id:
            raise RuntimeError(
                "Product ID tidak ditemukan pada agent run."
            )

        # -------------------------------------------------
        # AMBIL RESEARCH
        # -------------------------------------------------

        research_response = (
            client.table("agent_tasks")
            .select("*")
            .eq("run_id", str(run_id))
            .eq("agent_name", "research")
            .eq("status", "done")
            .limit(1)
            .execute()
        )

        if not research_response.data:
            raise RuntimeError(
                "Research Agent belum menyelesaikan pekerjaannya."
            )

        research_data = _to_dict(
            research_response.data[0].get("output_data")
        )

        if not research_data:
            raise RuntimeError(
                "Hasil Research Agent kosong atau tidak valid."
            )

        # -------------------------------------------------
        # AMBIL PRODUK
        # -------------------------------------------------

        product_response = (
            client.table("products")
            .select("*")
            .eq("id", str(product_id))
            .limit(1)
            .execute()
        )

        if not product_response.data:
            raise RuntimeError(
                "Data produk tidak ditemukan."
            )

        product_data = product_response.data[0]

        # -------------------------------------------------
        # AMBIL TASK CONTENT ANALYZE
        # -------------------------------------------------

        task_response = (
            client.table("agent_tasks")
            .select("*")
            .eq("run_id", str(run_id))
            .eq("agent_name", "content_analyze")
            .limit(1)
            .execute()
        )

        if not task_response.data:
            raise RuntimeError(
                "Content Analyze task tidak ditemukan. "
                "Pastikan manager_agent.py sudah diperbarui."
            )

        task = task_response.data[0]
        task_id = task["id"]

        mark_task_running(
            client,
            run_id,
            task_id,
            "content_analyze",
        )

        # -------------------------------------------------
        # KUMPULKAN DATA TREN AKTUAL
        # -------------------------------------------------

        collected_trends = collect_trend_data(
            product_data,
            research_data,
        )

        revision_text = (
            json.dumps(
                revision_context,
                ensure_ascii=False,
            )
            if revision_context
            else (
                "Tidak ada instruksi revisi. "
                "Buat analisis strategi konten awal."
            )
        )

        trend_evidence = json.dumps(
            _compact_trend_evidence(collected_trends),
            ensure_ascii=False,
            separators=(",", ":"),
            default=str,
        )

        # -------------------------------------------------
        # PROMPT GEMINI
        # -------------------------------------------------

        prompt = f"""
Kamu adalah Content Analyze Agent profesional
untuk sistem Shopee Affiliate Automation.

Tugasmu adalah menganalisis produk, tren Indonesia,
tren internasional, dan peluang konten media sosial.

DATA PRODUK:
{json.dumps(product_data, ensure_ascii=False, default=str)}

HASIL RESEARCH AGENT:
{json.dumps(research_data, ensure_ascii=False, default=str)}

DATA TREN AKTUAL YANG DIKUMPULKAN:
{trend_evidence}

INSTRUKSI REVISI QUALITY AGENT:
{revision_text}

==================================================
A. ANALISIS PRODUK
==================================================

Analisis:
- kategori produk,
- nilai utama produk,
- target audiens,
- masalah pembeli,
- peluang konten.

Jangan mengarang spesifikasi produk.

==================================================
B. TREND RESEARCH INDONESIA DAN GLOBAL
==================================================

Gunakan data tren aktual yang diberikan.

Analisis secara terpisah:

1. INDONESIA
- Topik yang muncul dalam Google Trends.
- Berita atau artikel yang relevan.
- Kata kunci yang memiliki keterkaitan dengan produk.
- Peluang topik untuk audiens Indonesia.

2. GLOBAL
- Tren pasar internasional.
- Topik dan berita yang relevan.
- Ide yang berpotensi diadaptasi untuk Indonesia.
- Perbedaan kebutuhan pasar global dan Indonesia.

3. PERBANDINGAN
- Apakah tren Indonesia dan global memiliki kesamaan?
- Apakah tren global relevan untuk pasar Indonesia?
- Tren mana yang lebih cocok untuk produk ini?
- Mana yang hanya cocok dijadikan inspirasi?

ATURAN PENTING:

- Jangan mengarang jumlah pencarian.
- Jangan mengarang jumlah likes, views, komentar,
  engagement, atau jumlah postingan.
- Jangan mengklaim sebuah topik viral tanpa bukti.
- Google News bukan bukti bahwa sebuah postingan viral.
- Google Trends merupakan sinyal pencarian,
  bukan bukti popularitas media sosial.
- Google Trends US adalah proxy internasional,
  bukan representasi seluruh dunia.
- Jika data tidak tersedia, nyatakan dengan jelas.
- Bedakan tren aktual, indikasi tren, dan ide evergreen.
- Jangan menyebut hasil pencarian berita sebagai tweet.
- Jangan mengarang postingan X atau Threads.
- Jangan menganggap berita lama sebagai tren terkini.

Buat rekomendasi berdasarkan bukti yang tersedia,
bukan asumsi.

==================================================
C. POLA KONTEN POPULER
==================================================

Berdasarkan pola konten yang dapat disimpulkan
dari topik dan sumber yang tersedia, berikan inspirasi:

- storytelling,
- pengalaman sehari-hari,
- tips praktis,
- problem-solution,
- perbandingan,
- edukasi ringan,
- pertanyaan yang mengundang diskusi.

Jangan mengklaim pola tersebut sedang viral
jika tidak ada data interaksi yang mendukung.

==================================================
D. STRATEGI PLATFORM
==================================================

Analisis setiap platform secara independen.

PLATFORM:

1. Threads
2. Instagram Feed
3. Instagram Story
4. Instagram Reels
5. Facebook

FORMAT YANG DIDUKUNG SISTEM:

- text
- image
- video
- video_design

DILARANG MEMILIH FORMAT carousel.

Sistem saat ini hanya menyediakan satu image_asset
untuk setiap platform. Jangan membuat strategi yang
membutuhkan beberapa gambar dalam satu platform.

KOMPATIBILITAS FORMAT:

Threads:
- text
- image

Instagram Feed:
- image
- video_design

Instagram Story:
- image
- video_design

Instagram Reels:
- video
- video_design

Facebook:
- image
- video
- video_design

PANDUAN PEMILIHAN:

- Utamakan format paling sederhana yang efektif.
- Jangan memilih video jika gambar atau teks sudah cukup.
- Jangan memilih video_design hanya untuk menambahkan
  animasi yang tidak diperlukan.
- Pilih image jika produk lebih efektif ditampilkan
  melalui satu visual.
- Pilih text untuk Threads jika storytelling lebih
  efektif tanpa visual.
- Pilih video jika membutuhkan rangkaian adegan bergerak.
- Pilih video_design jika video membutuhkan visual
  produk dan desain pendukung.

PENTING:

- Satu platform hanya boleh memiliki satu format.
- Jangan membuat carousel.
- Jangan membuat kebutuhan multiple slides.
- slide_count harus selalu 0.
- Jangan memaksakan desain jika teks sudah cukup.
- Jangan memaksakan video jika tidak diperlukan.

==================================================
E. STRATEGI THREADS
==================================================

Threads harus menggunakan storytelling berantai:

- Satu status utama.
- Lima komentar lanjutan.
- Komentar kelima berisi CTA dan link affiliate.
- Cerita harus saling terhubung.
- Jangan membuat enam iklan terpisah.

Copywriter akan menulis keseluruhan rangkaian.

==================================================
F. STRATEGI COPYWRITER
==================================================

Berikan arahan:
- target audiens,
- sudut cerita,
- hook,
- alur konten,
- gaya bahasa,
- CTA,
- fakta produk yang boleh digunakan,
- klaim yang harus dihindari.

Gunakan tren hanya jika relevan dengan produk.

==================================================
G. STRATEGI DESIGN
==================================================

Jika membutuhkan desain, berikan:
- visual direction,
- konsep desain,
- mood,
- komposisi,
- pesan utama visual.

Sistem saat ini hanya menghasilkan satu gambar
untuk setiap platform. Buat konsep satu gambar utuh,
bukan rangkaian slide carousel.

==================================================
H. STRATEGI VIDEO
==================================================

Jika membutuhkan video, berikan:
- konsep video,
- hook tiga detik,
- urutan adegan,
- arahan visual,
- durasi rekomendasi 15 sampai 20 detik,
- soft CTA.

==================================================
OUTPUT JSON
==================================================

Output harus JSON valid tanpa Markdown.

Gunakan struktur:

{{
  "product_analysis": {{
    "product_name": "",
    "product_category": "",
    "main_value": "",
    "target_audience": "",
    "buyer_problem": "",
    "content_opportunity": ""
  }},
  "trend_analysis": {{
    "trend_data_available": false,
    "indonesia_trends": [],
    "global_trends": [],
    "cross_market_comparison": "",
    "trending_topics": [],
    "viral_content_patterns": [],
    "evergreen_topics": [],
    "trend_signals": [],
    "trend_limitations": ""
  }},
  "overall_recommendation": {{
    "main_content_angle": "",
    "campaign_theme": "",
    "primary_message": ""
  }},
  "platform_strategy": {{
    "threads": {{
      "content_format": "text",
      "content_angle": "",
      "target_audience": "",
      "hook_direction": "",
      "story_structure": "",
      "slide_count": 0,
      "visual_direction": "",
      "reason": ""
    }},
    "instagram": {{
      "content_format": "image",
      "content_angle": "",
      "target_audience": "",
      "hook_direction": "",
      "story_structure": "",
      "slide_count": 0,
      "visual_direction": "",
      "reason": ""
    }},
    "instagram_story": {{
      "content_format": "image",
      "content_angle": "",
      "target_audience": "",
      "hook_direction": "",
      "story_structure": "",
      "slide_count": 0,
      "visual_direction": "",
      "reason": ""
    }},
    "instagram_reels": {{
      "content_format": "video",
      "content_angle": "",
      "target_audience": "",
      "hook_direction": "",
      "story_structure": "",
      "slide_count": 0,
      "visual_direction": "",
      "reason": ""
    }},
    "facebook": {{
      "content_format": "image",
      "content_angle": "",
      "target_audience": "",
      "hook_direction": "",
      "story_structure": "",
      "slide_count": 0,
      "visual_direction": "",
      "reason": ""
    }}
  }},
  "copywriter_instructions": {{
    "tone": "",
    "persona": "",
    "factual_claims_allowed": [],
    "claims_to_avoid": [],
    "platform_notes": {{}}
  }},
  "design_brief": {{
    "creative_direction": "",
    "visual_style": "",
    "color_mood": "",
    "composition": "",
    "platform_requirements": {{}}
  }},
  "video_brief": {{
    "main_concept": "",
    "hook_3s": "",
    "scene_sequence": [],
    "recommended_duration_seconds": 17,
    "visual_direction": "",
    "soft_cta": ""
  }}
}}

PENTING:

- Semua platform harus memiliki strategi sendiri.
- content_format hanya boleh:
  text, image, video, video_design.
- DILARANG menggunakan carousel.
- slide_count harus selalu 0.
- Threads hanya boleh text atau image.
- Instagram Feed hanya boleh image atau video_design.
- Instagram Story hanya boleh image atau video_design.
- Instagram Reels hanya boleh video atau video_design.
- Facebook hanya boleh image, video, atau video_design.
- Jangan mengisi brief video sebagai kewajiban jika
  tidak ada platform yang membutuhkan video.
- Durasi video harus 15 sampai 20 detik.
- Jangan mengarang fakta produk.
- Jangan mengarang data tren.
- Jangan mengarang engagement media sosial.
- Gunakan tren Indonesia dan global secara terpisah.
- Rekomendasi konten harus relevan dengan produk.
"""

        system_instruction = """
Kamu adalah analis strategi konten dan trend researcher.

Prioritaskan bukti aktual dari data sumber yang diberikan.

Jangan mengarang tren, popularitas, engagement,
jumlah pencarian, atau aktivitas media sosial.

Bedakan fakta, indikasi, dan rekomendasi kreatif.

Analisis pasar Indonesia dan internasional secara terpisah.

Tentukan strategi setiap platform secara independen.

Gunakan hanya format yang didukung:
text, image, video, video_design.

Jangan pernah memilih carousel.

Output hanya JSON valid tanpa Markdown.
"""

        # -------------------------------------------------
        # GENERATE ANALYSIS
        # -------------------------------------------------

        generation_started = time.perf_counter()
        content_data = generate_json(
            prompt=prompt,
            system_instruction=system_instruction,
            max_output_tokens=8192,
        )
        print(
            "Content Analyze Gemini selesai: "
            f"seconds={time.perf_counter() - generation_started:.2f}, "
            f"prompt_chars={len(prompt)}"
        )

        if not isinstance(content_data, dict):
            raise RuntimeError(
                "Output Content Analyze harus berupa objek JSON."
            )

        # -------------------------------------------------
        # NORMALISASI HASIL
        # -------------------------------------------------

        content_data = _normalize_platform_strategy(
            content_data
        )

        content_data = _normalize_trend_analysis(
            content_data,
            collected_trends,
        )

        # -------------------------------------------------
        # SIMPAN HASIL
        # -------------------------------------------------

        mark_task_done(
            client,
            task_id,
            content_data,
        )

        return {
            "agent_name": "content_analyze",
            "status": "done",
            "output_data": content_data,
        }

    except Exception as e:
        mark_task_failed(
            client,
            run_id,
            "content_analyze",
            str(e),
            task_id=task_id,
        )

        raise RuntimeError(
            f"Content Analyze Agent gagal: {str(e)}"
        ) from e
