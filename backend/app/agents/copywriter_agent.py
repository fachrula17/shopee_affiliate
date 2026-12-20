
import json
import re
import time
from datetime import datetime, timedelta, timezone
from uuid import UUID
from xml.etree import ElementTree

import httpx

from app.agents.task_helpers import (
    mark_task_done,
    mark_task_failed,
    mark_task_running,
)
from app.services.database import db
from app.services.gemini_service import generate_json

WIB_TZ = timezone(timedelta(hours=7))
MAX_THREADS_COMMENT_LENGTH = 500
_INDONESIAN_DAYS = (
    "Senin",
    "Selasa",
    "Rabu",
    "Kamis",
    "Jumat",
    "Sabtu",
    "Minggu",
)

STORY_ANGLES = {
    "viral_moment_relatable": (
        "Buka dari topik/kejadian yang sedang ramai dibahas netizen atau suasana hari ini, "
        "lalu sambungkan ke situasi nyata sehari-hari yang natural mengarah ke produk."
    ),
    "micro_dilemma_debate": (
        "Buka dengan dilema ringan dua kubu kebiasaan sehari-hari (mis. kubu praktis vs kubu estetik, "
        "beli sekali awet vs sering ganti) agar pembaca terpancing ikut berpendapat."
    ),
    "quiet_realization": (
        "Pengamatan kecil tentang rutinitas pasangan/keluarga/diri sendiri yang diam-diam relate ke banyak orang "
        "(dilarang mengulang frasa klise seperti 'Ternyata hal kecil' atau 'Aku baru sadar')."
    ),
    "daily_friction_hack": (
        "Angkat kerepotan kecil harian (cuaca, macet, kerja mobile, rumah berantakan, bepergian) "
        "yang sering dialami orang saat ini sebelum mengalir ke konteks barang yang relevan."
    ),
    "unexpected_curiosity": (
        "Buka dengan fakta unik atau detail kecil yang sering luput diperhatikan orang pada barang harian, "
        "memancing rasa penasaran tanpa langsung menyebut produk."
    ),
    "value_over_hype": (
        "Obrolan jujur soal bedanya barang yang benar-benar kepake tiap hari dibanding barang yang cuma "
        "lucu sesaat lalu nganggur di lemari."
    ),
}

COMMON_CLICHE_OPENINGS = [
    "Ternyata hal kecil",
    "Aku baru sadar",
    "Kemarin aku sempat",
    "Akhirnya nemu",
    "Kalau ada yang lagi cari",
    "Siapa di sini yang sering",
]


SUPPORTED_PLATFORMS = [
    "threads",
    "instagram",
    "instagram_story",
    "instagram_reels",
    "facebook",
]

ALLOWED_FORMATS = {
    "text",
    "image",
    "carousel",
    "video",
    "video_design",
}

ALLOWED_AUDIENCES = {
    "wanita_dewasa",
    "anak_perempuan",
    "anak_laki_laki",
    "pria_dewasa",
    "unisex",
}


def _to_dict(value) -> dict:
    if isinstance(value, dict):
        return value

    if isinstance(value, str):
        try:
            result = json.loads(value)
            if isinstance(result, dict):
                return result
        except (TypeError, ValueError):
            pass

    return {}


def _normalize_target_audience(value) -> str:
    """
    Memastikan target_audience menggunakan salah satu
    kategori yang diperbolehkan.
    """

    audience = str(value or "").strip().lower()

    aliases = {
        "wanita": "wanita_dewasa",
        "perempuan": "wanita_dewasa",
        "wanita dewasa": "wanita_dewasa",
        "adult_women": "wanita_dewasa",
        "adult_female": "wanita_dewasa",

        "anak perempuan": "anak_perempuan",
        "perempuan anak": "anak_perempuan",
        "girl": "anak_perempuan",
        "girls": "anak_perempuan",

        "anak laki-laki": "anak_laki_laki",
        "laki-laki anak": "anak_laki_laki",
        "boy": "anak_laki_laki",
        "boys": "anak_laki_laki",

        "pria": "pria_dewasa",
        "laki-laki": "pria_dewasa",
        "pria dewasa": "pria_dewasa",
        "adult_men": "pria_dewasa",
        "adult_male": "pria_dewasa",

        "umum": "unisex",
        "semua gender": "unisex",
        "all gender": "unisex",
        "general": "unisex",
    }

    audience = aliases.get(audience, audience)

    if audience not in ALLOWED_AUDIENCES:
        return "unisex"

    return audience


def _get_persona_instruction(target_audience: str) -> str:
    """
    Mengembalikan instruksi POV berdasarkan target produk.
    """

    audience = _normalize_target_audience(target_audience)

    instructions = {
        "wanita_dewasa": (
            'Gunakan "istriku". '
            "Narator adalah seorang suami."
        ),
        "anak_perempuan": (
            'Gunakan "anakku". '
            "Narator adalah seorang ayah."
        ),
        "anak_laki_laki": (
            'Gunakan "anakku". '
            "Narator adalah seorang ayah."
        ),
        "pria_dewasa": (
            'Gunakan "aku". '
            "Narator pria adalah pengguna produk."
        ),
        "unisex": (
            'Gunakan "aku". '
            "Narator pria menceritakan produk umum."
        ),
    }

    return instructions[audience]


def _normalize_hashtags(
    value,
    fallback: list[str] | None = None,
    limit: int = 4,
) -> list[str]:
    candidates = (
        value
        if isinstance(value, list)
        else (fallback or [])
    )

    tags = []
    seen = set()

    for item in candidates:
        raw = str(item or "").strip()

        if not raw:
            continue

        words = re.findall(
            r"[\w]+",
            raw.replace("#", ""),
            flags=re.UNICODE,
        )

        if not words:
            continue

        tag = "#" + "".join(words)
        key = tag.casefold()

        if key in seen:
            continue

        seen.add(key)
        tags.append(tag)

        if len(tags) >= limit:
            break

    return tags


def _clamp_threads_comment(
    text: str,
    affiliate_url: str | None = None,
    max_len: int = MAX_THREADS_COMMENT_LENGTH,
) -> str:
    """Menjaga setiap komentar Threads <= 500 karakter tanpa memotong link affiliate."""
    cleaned = str(text or "").strip()
    if len(cleaned) <= max_len:
        return cleaned

    if affiliate_url and affiliate_url in cleaned:
        idx = cleaned.find(affiliate_url)
        before = cleaned[:idx].rstrip()
        after = cleaned[idx + len(affiliate_url):].strip()
        tail = f"{affiliate_url}\n{after}".strip() if after else affiliate_url
        if len(tail) >= max_len - 10:
            # Sisakan ruang minimal bagi URL resmi tanpa terpotong
            tags_only = " ".join(re.findall(r"#\w+", after))
            tail = f"{affiliate_url}\n\n{tags_only}".strip() if tags_only else affiliate_url
            if len(tail) > max_len:
                return affiliate_url[:max_len]
        budget_before = max_len - len(tail) - 2
        if budget_before > 20:
            trimmed_before = before[: max(0, budget_before - 3)].rstrip()
            return f"{trimmed_before}...\n\n{tail}".strip()
        return tail[:max_len]

    return cleaned[: max_len - 3].rstrip() + "..."


def _first_sentence_snippet(text: str, max_len: int = 90) -> str:
    cleaned = re.sub(r"\s+", " ", str(text or "")).strip()
    if not cleaned:
        return ""
    parts = re.split(r"(?<=[.!?])\s+|\n", cleaned, maxsplit=1)
    snippet = parts[0].strip()
    return snippet[:max_len]


def _extract_recent_copywriter_history(
    client,
    current_run_id: UUID,
    limit: int = 6,
) -> dict:
    """
    Mengambil riwayat copywriting terakhir untuk mencegah pengulangan pembuka,
    pola kalimat, sudut cerita, atau pertanyaan penutup pada postingan berikutnya.
    """
    try:
        resp = (
            client.table("agent_tasks")
            .select("run_id, output_data, created_at")
            .eq("agent_name", "copywriter")
            .eq("status", "done")
            .order("created_at", desc=True)
            .limit(limit + 3)
            .execute()
        )
        rows = resp.data or []
    except Exception:
        return {
            "recent_posts": [],
            "recently_used_angles": [],
            "available_angles": list(STORY_ANGLES.keys()),
            "forbidden_openings": list(COMMON_CLICHE_OPENINGS),
        }

    recent_posts = []
    recently_used_angles: list[str] = []
    forbidden_openings: list[str] = list(COMMON_CLICHE_OPENINGS)
    seen_openings = {item.casefold() for item in forbidden_openings}

    for row in rows:
        if str(row.get("run_id") or "") == str(current_run_id):
            continue
        out = _to_dict(row.get("output_data"))
        if not out:
            continue

        threads = out.get("threads") if isinstance(out.get("threads"), dict) else {}
        angle = str(out.get("story_angle") or "").strip()
        if angle and angle not in recently_used_angles:
            recently_used_angles.append(angle)

        main_post = str(threads.get("main_post") or threads.get("caption") or "").strip()
        comments = threads.get("comments") if isinstance(threads.get("comments"), list) else []
        comment_openings = []
        for idx, c in enumerate(comments[:5], start=1):
            ctext = c.get("text") if isinstance(c, dict) else str(c or "")
            snip = _first_sentence_snippet(ctext, 75)
            if snip:
                comment_openings.append(f"C{idx}: {snip}")
                if snip.casefold() not in seen_openings:
                    seen_openings.add(snip.casefold())
                    forbidden_openings.append(snip)

        main_snip = _first_sentence_snippet(main_post, 95)
        if main_snip and main_snip.casefold() not in seen_openings:
            seen_openings.add(main_snip.casefold())
            forbidden_openings.append(main_snip)

        ig_block = out.get("instagram") if isinstance(out.get("instagram"), dict) else {}
        fb_block = out.get("facebook") if isinstance(out.get("facebook"), dict) else {}

        recent_posts.append({
            "story_angle": angle or None,
            "campaign_theme": str(out.get("campaign_theme") or "")[:90],
            "topic": str(threads.get("topic") or "")[:50],
            "viral_hook_used": str(out.get("viral_hook_used") or "")[:100],
            "threads_main_opening": main_snip,
            "threads_comment_openings": comment_openings,
            "ig_opening": _first_sentence_snippet(ig_block.get("caption") or "", 70),
            "fb_opening": _first_sentence_snippet(fb_block.get("caption") or "", 70),
        })
        if len(recent_posts) >= limit:
            break

    available_angles = [
        k for k in STORY_ANGLES if k not in recently_used_angles[:4]
    ] or list(STORY_ANGLES.keys())

    return {
        "recent_posts": recent_posts,
        "recently_used_angles": recently_used_angles,
        "available_angles": available_angles,
        "forbidden_openings": forbidden_openings[:24],
    }


def _fetch_live_google_trends_id_fallback() -> list[str]:
    """Fallback ringan jika trend_analysis dari Content Analyze belum memuat headline tren."""
    try:
        with httpx.Client(timeout=3.5, follow_redirects=True) as http_client:
            resp = http_client.get(
                "https://trends.google.com/trending/rss?geo=ID",
                headers={"User-Agent": "Mozilla/5.0 (compatible; ShopeeAffiliateBot/1.0)"},
            )
            if resp.status_code != 200:
                return []
            root = ElementTree.fromstring(resp.text)
            titles = []
            for item in root.findall(".//item")[:6]:
                title = str(item.findtext("title") or "").strip()
                if title:
                    titles.append(title[:120])
            return titles
    except Exception:
        return []


def _extract_viral_context(analyze_data: dict) -> dict:
    """Menyusun ringkasan kejadian/topik yang sedang ramai agar Copywriter mudah membuat jembatan cerita."""
    now_wib = datetime.now(WIB_TZ)
    day_name = _INDONESIAN_DAYS[now_wib.weekday()]
    hour = now_wib.hour
    time_mood = (
        "pagi menjelang aktivitas" if 5 <= hour < 11
        else "siang jam istirahat" if 11 <= hour < 15
        else "sore menjelang pulang" if 15 <= hour < 18
        else "malam waktu santai scroll medsos"
    )

    trend = _to_dict(analyze_data.get("trend_analysis"))
    sources = _to_dict(trend.get("trend_sources"))

    indonesia_signals: list[str] = []
    seen: set[str] = set()

    def _add_signal(val: object) -> None:
        if isinstance(val, dict):
            text = str(val.get("title") or val.get("topic") or val.get("name") or "").strip()
        else:
            text = str(val or "").strip()
        if not text:
            return
        key = text.casefold()
        if key in seen:
            return
        seen.add(key)
        indonesia_signals.append(text[:150])

    for bucket in (
        trend.get("trending_topics"),
        trend.get("indonesia_trends"),
        sources.get("indonesia"),
    ):
        if isinstance(bucket, list):
            for entry in bucket[:8]:
                _add_signal(entry)

    if not indonesia_signals:
        for fallback_title in _fetch_live_google_trends_id_fallback():
            _add_signal(fallback_title)

    global_signals: list[str] = []
    for bucket in (trend.get("global_trends"), sources.get("global")):
        if isinstance(bucket, list):
            for entry in bucket[:5]:
                text = (
                    str(entry.get("title") or "").strip()
                    if isinstance(entry, dict)
                    else str(entry or "").strip()
                )
                if text:
                    global_signals.append(text[:140])

    viral_patterns = [
        str(p).strip()[:120]
        for p in (trend.get("viral_content_patterns") or [])[:5]
        if str(p).strip()
    ]

    return {
        "current_wib_date": now_wib.strftime("%Y-%m-%d"),
        "current_day": day_name,
        "time_slot_mood": time_mood,
        "is_weekend": now_wib.weekday() >= 5,
        "live_indonesia_trends": indonesia_signals[:10],
        "global_trend_signals": global_signals[:5],
        "viral_content_patterns": viral_patterns,
    }


def _ensure_affiliate_link(
    content_data: dict,
    affiliate_url: str | None,
) -> dict:
    """
    Memastikan link affiliate tersedia pada setiap konten
    yang benar-benar dipublikasikan.
    """

    if not affiliate_url:
        return content_data

    for platform in SUPPORTED_PLATFORMS:
        block = content_data.get(platform)

        if not isinstance(block, dict):
            continue

        if platform == "threads":
            comments = block.get("comments")

            if isinstance(comments, list) and comments:
                last_comment = comments[-1]

                if isinstance(last_comment, dict):
                    text = str(
                        last_comment.get("text") or ""
                    )

                    if affiliate_url not in text:
                        text = (
                            f"{text.strip()}\n\n"
                            "Kalau lagi cari juga, bisa cek di sini: "
                            f"{affiliate_url}"
                        )

                    last_comment["text"] = _clamp_threads_comment(
                        text,
                        affiliate_url=affiliate_url,
                    )
                    block["comments"] = comments

                else:
                    raise RuntimeError(
                        "Format komentar Threads tidak valid."
                    )
            else:
                raise RuntimeError(
                    "Threads harus memiliki lima komentar."
                )

        else:
            caption = str(block.get("caption") or "")
            cta = str(block.get("cta") or "")

            if affiliate_url not in f"{caption}\n{cta}":
                block["cta"] = (
                    f"{cta.strip()}\n\n"
                    "Detail produk bisa dilihat di sini: "
                    f"{affiliate_url}"
                ).strip()

    return content_data


def _normalize_threads(
    content_data: dict,
    affiliate_url: str | None = None,
) -> dict:
    """
    Memvalidasi format storytelling Threads.
    Satu status utama dan tepat lima komentar.
    """

    threads = content_data.get("threads")

    if not isinstance(threads, dict):
        raise RuntimeError(
            "Konten Threads tidak tersedia."
        )

    main_post = str(
        threads.get("main_post") or ""
    ).strip()

    if not main_post:
        raise RuntimeError(
            "Threads main_post tidak boleh kosong."
        )

    comments = threads.get("comments")

    if not isinstance(comments, list):
        comments = []

    normalized_comments = []

    for index, comment in enumerate(comments[:5]):
        if isinstance(comment, dict):
            text = str(
                comment.get("text") or ""
            ).strip()
        else:
            text = str(comment or "").strip()

        normalized_comments.append({
            "sequence": index + 1,
            "text": text,
        })

    if len(normalized_comments) != 5:
        raise RuntimeError(
            "Threads harus menghasilkan tepat lima komentar."
        )

    for index, comment in enumerate(normalized_comments):
        if not comment["text"]:
            raise RuntimeError(
                f"Komentar Threads ke-{index + 1} kosong."
            )

    tags = _normalize_hashtags(
        threads.get("hashtags"),
        fallback=content_data.get("hashtags", []),
    )

    if not tags:
        topic = str(
            threads.get("topic") or "Lifestyle"
        )

        topic_tag = re.sub(
            r"[^\w]",
            "",
            topic,
            flags=re.UNICODE,
        )

        if topic_tag:
            tags = [f"#{topic_tag}"]

    if tags:
        final_comment = normalized_comments[-1]["text"]

        for tag in tags:
            final_comment = re.sub(
                rf"(?<!\w){re.escape(tag)}(?!\w)",
                "",
                final_comment,
                flags=re.IGNORECASE,
            )

        normalized_comments[-1]["text"] = _clamp_threads_comment(
            (final_comment.strip() + "\n\n" + " ".join(tags)).strip(),
            affiliate_url=affiliate_url,
        )

    for idx in range(len(normalized_comments) - 1):
        normalized_comments[idx]["text"] = _clamp_threads_comment(
            normalized_comments[idx]["text"]
        )

    threads["main_post"] = main_post
    threads["comments"] = normalized_comments
    threads["hashtags"] = tags

    threads["topic"] = str(
        threads.get("topic") or "Lifestyle"
    ).strip()[:40]

    threads["caption"] = main_post

    return content_data


def _validate_platform_content(
    content_data: dict,
    platform_strategy: dict,
) -> dict:
    """
    Memastikan hasil Copywriter sesuai strategi Content Analyze.

    Copywriter hanya menyiapkan bahan awal video.
    Video Agent membuat video_brief final.
    """

    for platform in SUPPORTED_PLATFORMS:
        strategy = platform_strategy.get(platform, {})
        block = content_data.get(platform)

        if not isinstance(block, dict):
            raise RuntimeError(
                f"Konten {platform} tidak tersedia."
            )

        selected_format = str(
            strategy.get("content_format") or "text"
        ).lower()

        if selected_format not in ALLOWED_FORMATS:
            raise RuntimeError(
                f"Format {platform} tidak valid."
            )

        block["content_format"] = selected_format

        block["content_angle"] = strategy.get(
            "content_angle", ""
        )

        block["design_required"] = selected_format in {
            "image",
            "carousel",
            "video_design",
        }

        block["video_required"] = selected_format in {
            "video",
            "video_design",
        }

        if selected_format == "carousel":
            slides = block.get("slides")

            if not isinstance(slides, list) or not slides:
                raise RuntimeError(
                    f"Carousel {platform} tidak memiliki slides."
                )

        if block["video_required"]:
            block["video_brief"] = None

            block["video_script"] = str(
                block.get("video_script")
                or block.get("script")
                or block.get("narration")
                or block.get("caption")
                or ""
            ).strip()

            block["video_hook"] = str(
                block.get("video_hook")
                or block.get("hook")
                or ""
            ).strip()

            block["video_concept"] = str(
                block.get("video_concept")
                or block.get("concept")
                or ""
            ).strip()

            block["video_overlay"] = str(
                block.get("video_overlay")
                or block.get("text_overlay")
                or ""
            ).strip()

            if (
                not block["video_script"]
                and not block["video_hook"]
            ):
                raise RuntimeError(
                    f"Bahan awal video {platform} kosong. "
                    "Copywriter harus menghasilkan hook "
                    "atau narasi untuk Video Agent."
                )

        else:
            block["video_brief"] = None

    return content_data


def run_copywriter_agent(
    run_id: UUID,
    revision_context: dict | None = None,
) -> dict:
    """
    Copywriter Agent:
    1. Mengambil hasil Research Agent.
    2. Mengambil strategi Content Analyze Agent.
    3. Menentukan target audiens dan POV pria.
    4. Membuat konten sesuai strategi setiap platform.
    5. Membuat Threads storytelling berantai.
    6. Memastikan link affiliate tersedia.
    7. Menyimpan hasil ke agent_tasks.
    8. Mendukung revisi Quality Agent.

    Video brief final dibuat oleh Video Agent.
    """

    client = db()

    task_id = None
    product_id = None

    try:
        # ---------------------------------------------
        # 1. Ambil hasil Research
        # ---------------------------------------------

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
                "Hasil Research Agent belum tersedia."
            )

        research_data = _to_dict(
            research_response.data[0].get("output_data")
        )

        # ---------------------------------------------
        # 2. Ambil hasil Content Analyze
        # ---------------------------------------------

        analyze_response = (
            client.table("agent_tasks")
            .select("*")
            .eq("run_id", str(run_id))
            .eq("agent_name", "content_analyze")
            .eq("status", "done")
            .limit(1)
            .execute()
        )

        if not analyze_response.data:
            raise RuntimeError(
                "Content Analyze Agent belum selesai."
            )

        analyze_data = _to_dict(
            analyze_response.data[0].get("output_data")
        )

        platform_strategy = analyze_data.get(
            "platform_strategy"
        )

        if not isinstance(platform_strategy, dict):
            raise RuntimeError(
                "Strategi platform dari Content Analyze tidak valid."
            )

        # ---------------------------------------------
        # 3. Ambil task Copywriter
        # ---------------------------------------------

        copywriter_response = (
            client.table("agent_tasks")
            .select("*")
            .eq("run_id", str(run_id))
            .eq("agent_name", "copywriter")
            .limit(1)
            .execute()
        )

        if not copywriter_response.data:
            raise RuntimeError(
                "Copywriter task tidak ditemukan."
            )

        task = copywriter_response.data[0]
        task_id = task["id"]

        mark_task_running(
            client,
            run_id,
            task_id,
            "copywriter",
        )

        # ---------------------------------------------
        # 4. Ambil produk dan affiliate URL
        # ---------------------------------------------

        run_response = (
            client.table("agent_runs")
            .select("product_id")
            .eq("id", str(run_id))
            .limit(1)
            .execute()
        )

        if run_response.data:
            product_id = run_response.data[0].get(
                "product_id"
            )

        affiliate_url = None

        if product_id:
            product_response = (
                client.table("products")
                .select(
                    "affiliate_url, price, rating, "
                    "sold_count, status"
                )
                .eq("id", str(product_id))
                .limit(1)
                .execute()
            )

            if product_response.data:
                product = product_response.data[0]

                affiliate_url = product.get(
                    "affiliate_url"
                )

                if (
                    product.get("status") == "done"
                    and not revision_context
                ):
                    raise RuntimeError(
                        "Produk sudah berstatus done. "
                        "Copywriter hanya dapat mengulanginya "
                        "jika ada instruksi revisi."
                    )

        if not affiliate_url:
            raise RuntimeError(
                "Affiliate URL produk tidak tersedia."
            )

        # ---------------------------------------------
        # 5. Siapkan instruksi revisi
        # ---------------------------------------------

        revision_text = (
            json.dumps(
                revision_context,
                ensure_ascii=False,
            )
            if revision_context
            else "Tidak ada revisi. Buat konten awal."
        )

        # ---------------------------------------------
        # 6. Siapkan data analisis
        # ---------------------------------------------

        copywriter_analysis = {
            "overall_recommendation": analyze_data.get(
                "overall_recommendation", {}
            ),
            "copywriter_instructions": analyze_data.get(
                "copywriter_instructions", {}
            ),
            "trend_analysis": analyze_data.get(
                "trend_analysis", {}
            ),
            "platform_strategy": platform_strategy,
        }

        recent_history = _extract_recent_copywriter_history(
            client,
            current_run_id=run_id,
            limit=6,
        )
        viral_context = _extract_viral_context(analyze_data)
        angle_guide = {
            key: STORY_ANGLES[key]
            for key in recent_history["available_angles"]
        }

        # ---------------------------------------------
        # 7. Prompt Copywriter
        # ---------------------------------------------

        prompt = f"""
Kamu adalah Copywriter Agent profesional
untuk konten Shopee Affiliate berbahasa Indonesia.

HASIL RESEARCH:
{json.dumps(research_data, ensure_ascii=False, default=str)}

HASIL CONTENT ANALYZE:
{json.dumps(copywriter_analysis, ensure_ascii=False, separators=(",", ":"), default=str)}

KONTEKS WAKTU & TREN VIRAL SAAT INI:
{json.dumps(viral_context, ensure_ascii=False, default=str)}

RIWAYAT POSTINGAN TERAKHIR (DILARANG KERAS MENGULANG KATA, PEMBUKA, SUDUT CERITA, ATAU POLA KALIMAT INI):
{json.dumps(recent_history, ensure_ascii=False, default=str)}

PILIHAN SUDUT CERITA SEGAR YANG BELUM DIPAKAI TERAKHIR (pilih SALAH SATU untuk field "story_angle"):
{json.dumps(angle_guide, ensure_ascii=False, default=str)}

LINK AFFILIATE RESMI:
{affiliate_url}

INSTRUKSI REVISI QUALITY:
{revision_text}

TUGAS UTAMA:

Buat konten untuk seluruh platform sesuai strategi
yang sudah diputuskan Content Analyze.

JANGAN mengubah format yang telah dipilih Content Analyze.

JANGAN membuat desain atau video jika strategi platform
tidak membutuhkan desain atau video.

==================================================
ATURAN UMUM
==================================================

1. Gunakan bahasa Indonesia yang natural.
2. Gunakan storytelling dan soft-selling.
3. Jangan mengarang pengalaman membeli atau memakai produk.
4. Jangan mengarang spesifikasi atau manfaat.
5. Gunakan fakta dari Research Agent.
6. Pertahankan link affiliate secara persis.
7. Jangan membuat klaim stok, diskon, atau harga yang tidak tersedia.
8. Hindari bahasa promosi agresif.
9. Setiap platform harus memiliki gaya dan pendekatan sendiri.

==================================================
PERSONA DAN POV NARATOR — WAJIB
==================================================

NARATOR SELALU PRIA.

Sebelum menulis konten, identifikasi target pengguna produk
berdasarkan nama produk, kategori, fungsi, dan hasil Research Agent.

Pilih SATU target_audience berikut:

- wanita_dewasa
- anak_perempuan
- anak_laki_laki
- pria_dewasa
- unisex

ATURAN POV:

1. WANITA DEWASA:
   - Wajib menggunakan kata "istriku".
   - Narator adalah seorang suami.
   - Gunakan konteks cerita seorang suami.
   - Jangan menggunakan "anakku" untuk produk wanita dewasa.
   - Jangan menggunakan POV perempuan.

2. ANAK PEREMPUAN:
   - Wajib menggunakan kata "anakku".
   - Narator adalah seorang ayah.
   - Jangan menggunakan "istriku" sebagai pengguna produk.

3. ANAK LAKI-LAKI:
   - Wajib menggunakan kata "anakku".
   - Narator adalah seorang ayah.
   - Jangan menggunakan "istriku" sebagai pengguna produk.

4. PRIA DEWASA:
   - Wajib menggunakan kata "aku".
   - Narator pria adalah pengguna produk.
   - Jangan menggunakan "saya".

5. UNISEX:
   - Wajib menggunakan kata "aku".
   - Gunakan konteks produk umum yang dapat dipakai pria
     maupun wanita.
   - Jangan memaksakan cerita tentang istri atau anak.

KLASIFIKASI TARGET:

- Produk khusus wanita dewasa:
  target_audience = "wanita_dewasa"

- Produk khusus anak perempuan:
  target_audience = "anak_perempuan"

- Produk khusus anak laki-laki:
  target_audience = "anak_laki_laki"

- Produk khusus pria dewasa:
  target_audience = "pria_dewasa"

- Produk yang dapat digunakan semua gender:
  target_audience = "unisex"

Jangan menentukan gender hanya berdasarkan warna produk.
Perhatikan fungsi, kategori, ukuran, dan target pengguna.

Jika target pengguna tidak dapat dipastikan dari informasi
produk, pilih "unisex".

KONSISTENSI:

- Gunakan POV yang sama di semua platform.
- Jangan berganti-ganti antara "istriku", "anakku", dan "aku".
- Jangan menggunakan "saya".
- Jangan menggunakan POV perempuan.
- Jangan membuat testimoni atau pengalaman pribadi palsu.
- Jangan mengklaim pernah membeli atau memakai produk
  jika tidak ada bukti pengalaman nyata.
- Jika tidak ada pengalaman nyata, gunakan pengamatan,
  kebutuhan sehari-hari, atau situasi yang relatable.

Nilai target_audience wajib menggunakan salah satu
dari lima kategori yang ditentukan di atas.

==================================================
PEMBAGIAN TUGAS VIDEO AGENT
==================================================

Copywriter hanya bertanggung jawab membuat bahan awal:

- Hook awal.
- Ide atau konsep cerita video.
- Narasi awal.
- Teks overlay awal.
- Soft CTA.

Jangan membuat video_brief final.
Jangan menganggap video_brief sudah tersedia.

Video Agent bertanggung jawab:

- Membuat video_brief lengkap.
- Menentukan adegan dan urutannya.
- Menentukan durasi setiap adegan.
- Menentukan visual dan gerakan kamera.
- Menentukan narasi dan teks overlay.
- Memvalidasi kelengkapan brief.
- Menyimpan brief sebelum generate video.

Generate video hanya boleh dilakukan setelah
video_brief berhasil dibuat dan lolos validasi.

==================================================
ANTI-REPETISI & KREATIVITAS — WAJIB
==================================================

- Cek RIWAYAT POSTINGAN TERAKHIR dan daftar "forbidden_openings" di atas.
- DILARANG mengulang kalimat pembuka, metafora, transisi, atau pertanyaan penutup yang mirip dengan postingan sebelumnya.
- Jangan memakai pembuka template seperti "Ternyata hal kecil...", "Aku baru sadar...", "Kemarin aku sempat...", "Akhirnya nemu...", atau "Kalau ada yang lagi cari..." secara berulang; racik kalimat segar yang terdengar organik dan manusiawi.
- Pilih "story_angle" yang BERBEDA dari postingan terakhir ("recently_used_angles").
- Setiap kalimat harus mengalir secara alami seperti curhat/obrolan santai seseorang di linimasa, BUKAN template copywriting kaku.

==================================================
KHUSUS THREADS — STORYTELLING RELATABLE + JEMBATAN VIRAL
==================================================

TUJUAN:

Buat utas 1 Main Post + 5 Komentar berantai yang ritme dan keakrabannya
seperti curhatan Threads sungguhan (storytelling relatable yang lembut,
mengalir dari obrolan kehidupan sehari-hari atau kejadian yang sedang viral
hingga berbagi rekomendasi di akhir — tanpa pernah terasa seperti iklan).

PEMILIHAN TOPIK & KAITAN VIRAL SAAT INI:

- Cek "live_indonesia_trends", "global_trend_signals", dan suasana hari/waktu
  pada KONTEKS WAKTU & TREN VIRAL SAAT INI.
- PRIORITASKAN membuka atau mengaitkan Main Post dengan kejadian, obrolan netizen,
  berita hangat, atau fenomena harian yang sedang ramai saat ini jika relevan
  secara wajar dengan kehidupan audiens produk.
- Tuliskan ringkasan kaitannya pada field "viral_hook_used" (atau tulis
  "evergreen_daily_moment" bila topik tren hari itu memang tidak relevan dipaksakan).
- DILARANG mengarang kejadian viral, angka, kutipan tokoh, atau fakta produk yang tidak tersedia.

ALUR 6 LANGKAH YANG MENGALIR (1 MAIN POST + 5 KOMENTAR):

1. MAIN POST (Hook Relatable / Momen Viral + Pertanyaan Terbuka, maks ~320 karakter):
   - Buka dengan observasi hangat, dilema ringan, atau obrolan yang nyambung dengan situasi/tren saat ini.
   - Tulis dalam 2-3 paragraf sangat singkat agar nyaman dibaca di feed.
   - DILARANG menyebut nama produk, merek, harga, diskon, link, atau ajakan membeli.
   - Tutup dengan pertanyaan terbuka dua kubu/opini (mis. pilihan A vs pilihan B, atau pengalaman pembaca) untuk memancing balasan.

2. KOMENTAR 1 (Insight / Sambungan Emosi, maks ~320 karakter):
   - Sambung langsung dari pikiran Main Post (seperti orang yang menimpali utasnya sendiri dengan refleksi ringan atau realita harian).
   - Belum menyebut produk, kategori spesifik produk, atau harga.

3. KOMENTAR 2 (Konteks Aktivitas Nyata / Jembatan Halus, maks ~320 karakter):
   - Kerucutkan cerita ke momen atau aktivitas spesifik sehari-hari (mis. dibawa kerja, perjalanan, cuaca, urusan rumah/keluarga) supaya kebutuhannya terasa wajar.
   - Masih murni obrolan; belum jualan dan belum ada link.

4. KOMENTAR 3 (Masuk Konteks Kategori Barang sesuai POV Wajib, maks ~340 karakter):
   - Buat transisi mulus ke topik barang sesuai POV ("istriku" / "anakku" / "aku"), misal bercerita soal momen mencari-cari atau menimbang banyaknya pilihan model/ukuran/varian di luar sana.
   - Jangan mengarang cerita sudah membeli/memakai jika tidak ada bukti pengalaman nyata; gunakan framing mengamati/mencari opsi.
   - Jangan menyebut harga.

5. KOMENTAR 4 (Kurasi Detail Fakta Menarik, maks ~360 karakter):
   - Lanjutkan konteks Komentar 3 dengan menyebutkan alasan model/opsi tertentu terasa pas (ambil hanya dari fakta terverifikasi Research Agent seperti bahan, fitur, fungsi, desain).
   - Tetap pakai bahasa lisan yang santai, BUKAN daftar spesifikasi katalog.

6. KOMENTAR 5 (Soft Share Link + Pertanyaan Preferensi + Hashtag, maks ~440 karakter TOTAL):
   - Tutup dengan nada berbagi santai tanpa memaksa (variasikan kalimatnya setiap postingan, jangan selalu memakai kalimat yang sama).
   - Sisipkan LINK AFFILIATE RESMI secara persis di bagian tengah/akhir.
   - Akhiri dengan pertanyaan preferensi ringan dua pilihan (mis. desain minimalis vs warna mencolok, versi ringkas vs kapasitas besar) + 1-3 hashtag singkat agar total komentar ke-5 tidak melebihi batas 500 karakter Threads.

KETERHUBUNGAN WAJIB:

- Main Post + Komentar 1 sampai 5 harus terasa seperti SATU NAPAS cerita yang bersambung rapi.
- Jangan mengulang hook, ide, atau kosakata pembuka yang sudah dipakai di komentar sebelumnya atau di postingan masa lalu.
- Tepat 1 Main Post dan tepat 5 Komentar berurutan (sequence 1..5).

==================================================
INSTAGRAM FEED
==================================================

Ikuti format Content Analyze.

Jika text:
- Buat caption storytelling.

Jika image:
- Buat caption dan visual message.

Jika carousel:
- Buat jumlah slide sesuai rekomendasi.
- Setiap slide harus memiliki:
  slide_number, headline, body, visual_direction.
- Slide pertama harus memiliki hook.
- Slide terakhir memiliki soft CTA.
- Jangan membuat slide berisi spesifikasi yang tidak terverifikasi.

Jika video atau video_design:
- Buat caption.
- Buat hook awal.
- Buat konsep adegan awal.
- Buat narasi awal atau teks overlay.
- Jangan membuat video_brief final.

==================================================
INSTAGRAM STORY
==================================================

Ikuti format Content Analyze.

Jika image atau carousel:
- Buat teks pendek per slide.
- Utamakan kalimat singkat dan mudah dibaca.
- Berikan visual direction.

Jika video atau video_design:
- Buat hook awal.
- Buat konsep adegan awal.
- Buat narasi awal atau teks overlay.
- Jangan membuat video_brief final.

==================================================
INSTAGRAM REELS
==================================================

Ikuti format Content Analyze.

Jika video atau video_design:
- Buat hook 3 detik.
- Buat konsep cerita dan urutan adegan awal.
- Buat narasi atau teks overlay awal.
- Buat soft CTA.
- Jangan membuat demonstrasi fitur yang tidak diketahui.
- Jangan membuat video_brief final.

==================================================
FACEBOOK
==================================================

Ikuti format Content Analyze.
Gunakan storytelling seperti berbagi cerita dengan teman.
Hindari bahasa iklan yang terlalu formal.

==================================================
HASIL JSON
==================================================

Keluarkan JSON valid tanpa markdown.

Struktur wajib:

{{
  "target_audience": "",
  "campaign_theme": "",
  "story_angle": "",
  "viral_hook_used": "",
  "threads": {{
    "content_format": "text",
    "topic": "",
    "main_post": "",
    "comments": [
      {{"sequence": 1, "text": ""}},
      {{"sequence": 2, "text": ""}},
      {{"sequence": 3, "text": ""}},
      {{"sequence": 4, "text": ""}},
      {{"sequence": 5, "text": ""}}
    ],
    "hashtags": []
  }},
  "instagram": {{
    "content_format": "",
    "title": "",
    "caption": "",
    "cta": "",
    "slides": [],
    "visual_direction": "",
    "video_brief": null,
    "video_hook": "",
    "video_concept": "",
    "video_script": "",
    "video_overlay": ""
  }},
  "instagram_story": {{
    "content_format": "",
    "title": "",
    "caption": "",
    "cta": "",
    "slides": [],
    "visual_direction": "",
    "video_brief": null,
    "video_hook": "",
    "video_concept": "",
    "video_script": "",
    "video_overlay": ""
  }},
  "instagram_reels": {{
    "content_format": "",
    "title": "",
    "caption": "",
    "cta": "",
    "video_brief": null,
    "video_hook": "",
    "video_concept": "",
    "video_script": "",
    "video_overlay": ""
  }},
  "facebook": {{
    "content_format": "",
    "title": "",
    "caption": "",
    "cta": "",
    "slides": [],
    "visual_direction": "",
    "video_brief": null,
    "video_hook": "",
    "video_concept": "",
    "video_script": "",
    "video_overlay": ""
  }},
  "hashtags": []
}}

Pastikan content_format setiap platform sama persis
dengan hasil Content Analyze.

Jika platform menggunakan carousel, slides harus berisi
objek dengan slide_number, headline, body, visual_direction.

Jika platform tidak menggunakan carousel,
slides boleh berupa array kosong.

Jika platform tidak membutuhkan video,
video_brief harus null.

Jangan menghilangkan salah satu platform.
"""

        system_instruction = """
Kamu adalah copywriter sosial media Indonesia
yang berpengalaman dalam storytelling dan soft-selling.

NARATOR SELALU PRIA.

ATURAN POV WAJIB:

- Produk wanita dewasa: gunakan "istriku".
- Produk anak perempuan: gunakan "anakku".
- Produk anak laki-laki: gunakan "anakku".
- Produk pria dewasa: gunakan "aku".
- Produk unisex: gunakan "aku".

Jangan menggunakan "saya".
Jangan menggunakan POV perempuan.

Tentukan target_audience berdasarkan hasil Research Agent.
Jangan salah mengklasifikasikan target pengguna produk.

Gunakan POV yang konsisten di seluruh platform.
Jangan mengarang pengalaman pribadi atau testimoni.

Content Analyze adalah sumber keputusan strategi.
Ikuti format setiap platform secara konsisten.

Jangan mengarang fakta, spesifikasi, manfaat,
tren, atau pengalaman pribadi.

Link affiliate wajib dipertahankan secara persis.

Untuk Threads, hasil harus berupa satu status utama
dan tepat lima komentar berantai yang mengalir seperti obrolan nyata:
Main Post (hook hangat/viral + pertanyaan terbuka) -> C1 (refleksi) -> C2 (konteks aktivitas) ->
C3 (jembatan ke kategori barang sesuai POV) -> C4 (detail fakta menarik) ->
C5 (soft share santai + link affiliate + pertanyaan preferensi + hashtag, total <= 460 karakter).

Wajib kreatif, variatif, dan anti-repetisi: jangan pernah mengulang kalimat pembuka,
pola transisi, sudut cerita, atau pertanyaan penutup dari riwayat postingan sebelumnya.
Kaitkan dengan topik/kejadian yang sedang ramai saat ini bila relevan secara wajar.

Untuk konten video, buat bahan awal saja.
Video Agent akan menyusun video_brief final
sebelum proses generate video.

Output hanya JSON valid tanpa markdown.
"""

        # ---------------------------------------------
        # 8. Generate konten
        # ---------------------------------------------

        generation_started = time.perf_counter()

        content_data = generate_json(
            prompt=prompt,
            system_instruction=system_instruction,
            max_output_tokens=8192,
            agent="copywriter",
        )

        print(
            "Copywriter Gemini selesai: "
            f"seconds={time.perf_counter() - generation_started:.2f}, "
            f"prompt_chars={len(prompt)}"
        )

        if not isinstance(content_data, dict):
            raise RuntimeError(
                "Output Copywriter harus berupa objek JSON."
            )

        # ---------------------------------------------
        # 9. Validasi target audiens
        # ---------------------------------------------

        target_audience = _normalize_target_audience(
            content_data.get("target_audience")
        )

        content_data["target_audience"] = target_audience

        persona_instruction = _get_persona_instruction(
            target_audience
        )

        print(
            "[copywriter] Target audience: "
            f"{target_audience} | POV: {persona_instruction}"
        )

        content_data["story_angle"] = str(
            content_data.get("story_angle")
            or recent_history["available_angles"][0]
        ).strip()
        content_data["viral_hook_used"] = str(
            content_data.get("viral_hook_used") or ""
        ).strip()

        # ---------------------------------------------
        # 10. Normalisasi dan validasi hasil
        # ---------------------------------------------

        content_data = _normalize_threads(
            content_data,
            affiliate_url=affiliate_url,
        )

        content_data = _validate_platform_content(
            content_data,
            platform_strategy,
        )

        content_data = _ensure_affiliate_link(
            content_data,
            affiliate_url,
        )

        # ---------------------------------------------
        # 11. Simpan hasil
        # ---------------------------------------------

        mark_task_done(
            client,
            task_id,
            content_data,
        )

        if product_id:
            client.table("products").update(
                {"status": "done"}
            ).eq("id", product_id).execute()

        return {
            "agent_name": "copywriter",
            "status": "done",
            "output_data": content_data,
        }

    except Exception as e:
        mark_task_failed(
            client,
            run_id,
            "copywriter",
            str(e),
            task_id=task_id,
        )

        raise RuntimeError(
            f"Copywriter Agent gagal: {str(e)}"
        ) from e
