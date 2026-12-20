import math
import os
import re
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse
from xml.etree import ElementTree

import httpx

from app.services.database import db
from app.services.gemini_service import generate_json
from app.services.social_account_service import get_connected_social_account

WIB_TZ = timezone(timedelta(hours=7))
THREADS_GRAPH_BASE = "https://graph.threads.net/v1.0"
MAX_THREADS_TEXT_LENGTH = 500
COMMENT_COOLDOWN_MINUTES = max(1, int(os.getenv("SOCIAL_ADMIN_COMMENT_COOLDOWN_MINUTES", "15")))

# Jadwal aktif harian (WIB):
# Senin - Jumat: 08:00 - 10:00, 12:00 - 13:00, 18:00 - 21:00
# Sabtu - Minggu: 08:00 - 10:00, 12:00 - 13:00, 18:00 - 00:00
ACTIVE_WINDOWS_WIB: tuple[tuple[tuple[int, int], tuple[int, int]], ...] = (
    ((8, 0), (10, 0)),
    ((12, 0), (13, 0)),
    ((18, 0), (21, 0)),
)
WEEKEND_ACTIVE_WINDOWS_WIB: tuple[tuple[tuple[int, int], tuple[int, int]], ...] = (
    ((8, 0), (10, 0)),
    ((12, 0), (13, 0)),
    ((18, 0), (24, 0)),
)

# Filter deterministik anti-kata kasar, anti-SARA, anti-rasisme, anti-penghinaan, anti-hasutan
_PROFANITY_PATTERNS: tuple[str, ...] = (
    r"\banjing\b",
    r"\banjir+\b",
    r"\bbabi\b",
    r"\bbangsat\b",
    r"\bbajingan\b",
    r"\bkontol\b",
    r"\bmemek\b",
    r"\bngentot\b",
    r"\bpepek\b",
    r"\bpentil\b",
    r"\bjanc[ou]k\b",
    r"\bco[ck]\b",
    r"\basu\b",
    r"\bgoblok\b",
    r"\btolol\b",
    r"\bbego\b",
    r"\bidiot\b",
    r"\bbrengsek\b",
    r"\bsialan\b",
    r"\bkeparat\b",
    r"\blonte\b",
    r"\bpelacur\b",
    r"\bjalang\b",
    r"\bsundal\b",
    r"\btai\b",
    r"\bfuck(?:ing|er|ed)?\b",
    r"\bshit\b",
    r"\bbitch(?:es)?\b",
    r"\basshole\b",
    r"\bbastard\b",
    r"\bcunt\b",
    r"\bslut\b",
    r"\bwhore\b",
)

_SARA_RACISM_PATTERNS: tuple[str, ...] = (
    r"\bkafir\b",
    r"\bmurtad\b",
    r"\bsesat\b",
    r"\bpribumi\b",
    r"\bnon[\s-]?pribumi\b",
    r"\baseng\b",
    r"\bcina\s+(?:babi|anjing|bangsat|serakah|penjajah)\b",
    r"\bchindo\s+(?:babi|anjing|bangsat|serakah)\b",
    r"\bnegro\b",
    r"\bnigg(?:er|a)\b",
    r"\bras\s+(?:hina|rendah|busuk)\b",
    r"\bagama\s+(?:palsu|sesat|bodoh)\b",
    r"\bsuku\s+(?:kampungan|rendah|bodoh)\b",
    r"\bpenistaan\b",
    r"\banti[\s-]?(?:islam|kristen|katolik|hindu|buddha|konghucu|cina|jawa|sunda|batak|papua)\b",
)

_INSULT_INCITEMENT_PATTERNS: tuple[str, ...] = (
    r"\bdasar\s+(?:bodoh|tolol|goblok|miskin|penipu|sampah|banci)\b",
    r"\botak\s+(?:udang|kosong|dangkal)\b",
    r"\bsampah\s+masyarakat\b",
    r"\bmati\s+aja\b",
    r"\bbunuh\s+(?:aja|saja|dia|mereka)\b",
    r"\bserang\s+(?:rame|bersama|akun|toko)\b",
    r"\bboikot\s+massal\b",
    r"\bhancurkan\b",
    r"\bpenipu\s+ulung\b",
    r"\bpecundang\b",
    r"\bburik\b",
    r"\bnajis\b",
    r"\bharam\s+jadah\b",
    r"\bmuka\s+(?:jelek|ancur|hancur)\b",
    r"\bkampungan\b",
)

_SAFETY_REGEXES: list[tuple[str, re.Pattern[str]]] = (
    [("kata_kasar", re.compile(pat, re.IGNORECASE)) for pat in _PROFANITY_PATTERNS]
    + [("sara_rasis", re.compile(pat, re.IGNORECASE)) for pat in _SARA_RACISM_PATTERNS]
    + [("menghina_menghasut", re.compile(pat, re.IGNORECASE)) for pat in _INSULT_INCITEMENT_PATTERNS]
)

_DEFAULT_TREND_KEYWORDS = [
    "work from cafe",
    "outfit harian",
    "barang rumah tangga",
    "skincare routine",
    "kopi pagi",
    "tas kerja",
]

# State runtime ringan untuk sinkronisasi live status ke Virtual Office 3D
_RUNTIME_STATE: dict = {
    "is_running": False,
    "current_activity": None,
    "last_run_at": None,
    "last_result": None,
    "permission_warnings": [],
}


def _now_wib(now: datetime | None = None) -> datetime:
    if now is None:
        return datetime.now(WIB_TZ)
    if now.tzinfo is None:
        return now.replace(tzinfo=WIB_TZ)
    return now.astimezone(WIB_TZ)


def _format_window(start: tuple[int, int], end: tuple[int, int]) -> str:
    end_h = 0 if end[0] == 24 else end[0]
    return f"{start[0]:02d}:{start[1]:02d} - {end_h:02d}:{end[1]:02d}"


def get_active_windows_for_day(
    now: datetime | None = None,
) -> tuple[tuple[tuple[int, int], tuple[int, int]], ...]:
    current = _now_wib(now)
    # weekday(): Senin=0 ... Jumat=4, Sabtu=5, Minggu=6
    if current.weekday() >= 5:
        return WEEKEND_ACTIVE_WINDOWS_WIB
    return ACTIVE_WINDOWS_WIB


def get_active_windows_labels(now: datetime | None = None) -> list[str]:
    return [_format_window(start, end) for start, end in get_active_windows_for_day(now)]


def is_within_active_hours(now: datetime | None = None) -> bool:
    current = _now_wib(now)
    minutes = current.hour * 60 + current.minute
    for (sh, sm), (eh, em) in get_active_windows_for_day(current):
        start_min = sh * 60 + sm
        end_min = eh * 60 + em
        if start_min <= minutes < end_min:
            return True
    return False


def get_social_admin_shift_info(now: datetime | None = None) -> dict:
    current = _now_wib(now)
    minutes = current.hour * 60 + current.minute
    windows = get_active_windows_for_day(current)
    is_weekend = current.weekday() >= 5
    current_window = None
    next_window = None

    for (sh, sm), (eh, em) in windows:
        start_min = sh * 60 + sm
        end_min = eh * 60 + em
        label = _format_window((sh, sm), (eh, em))
        if start_min <= minutes < end_min:
            current_window = label
        elif minutes < start_min and next_window is None:
            next_window = label

    if next_window is None and current_window is None:
        tomorrow_windows = get_active_windows_for_day(current + timedelta(days=1))
        next_window = f"{_format_window(*tomorrow_windows[0])} (besok)"

    is_active = current_window is not None
    if _RUNTIME_STATE["is_running"]:
        office_status = "running"
    elif is_active:
        office_status = "active_shift"
    else:
        office_status = "dancing"

    return {
        "now_wib": current.isoformat(),
        "now_wib_clock": current.strftime("%H:%M WIB"),
        "is_weekend": is_weekend,
        "is_active_window": is_active,
        "office_status": office_status,
        "current_window": current_window,
        "next_window": next_window,
        "active_windows": get_active_windows_labels(current),
    }


def check_text_safety(text: str | None) -> tuple[bool, str | None]:
    """
    Memastikan teks komentar maupun topik sumber bebas dari:
    kata kasar, SARA, rasisme, penghinaan, dan hasutan.
    """
    cleaned = str(text or "").strip()
    if not cleaned:
        return False, "Teks komentar kosong."

    for category, pattern in _SAFETY_REGEXES:
        match = pattern.search(cleaned)
        if match:
            return False, f"Diblokir filter {category}: terdeteksi '{match.group(0)}'"

    return True, None


def _clamp_threads_text(
    text: str,
    affiliate_url: str | None = None,
    max_len: int = MAX_THREADS_TEXT_LENGTH,
) -> str:
    cleaned = re.sub(r"\n{3,}", "\n\n", str(text or "").strip())
    if len(cleaned) <= max_len:
        return cleaned

    if affiliate_url and affiliate_url in cleaned:
        idx = cleaned.find(affiliate_url)
        before = cleaned[:idx].rstrip()
        after = cleaned[idx + len(affiliate_url):].strip()
        tail = f"{affiliate_url}\n{after}".strip() if after else affiliate_url
        if len(tail) > max_len:
            return affiliate_url[:max_len]
        budget = max_len - len(tail) - 2
        if budget > 20:
            return f"{before[: max(0, budget - 3)].rstrip()}...\n\n{tail}".strip()
        return tail

    return cleaned[: max_len - 3].rstrip() + "..."


def _fetch_live_viral_topics(limit: int = 8) -> list[str]:
    topics: list[str] = []
    seen: set[str] = set()

    def _push(raw: str | None) -> None:
        val = str(raw or "").strip()
        if not val:
            return
        safe, _ = check_text_safety(val)
        if not safe:
            return
        key = val.casefold()
        if key in seen:
            return
        seen.add(key)
        topics.append(val[:100])

    try:
        with httpx.Client(timeout=4.0, follow_redirects=True) as http_client:
            resp = http_client.get(
                "https://trends.google.com/trending/rss?geo=ID",
                headers={"User-Agent": "Mozilla/5.0 (compatible; ShopeeAffiliateAdmin/1.0)"},
            )
            if resp.status_code == 200:
                root = ElementTree.fromstring(resp.text)
                for item in root.findall(".//item")[:limit]:
                    _push(item.findtext("title"))
    except Exception:
        pass

    for fallback in _DEFAULT_TREND_KEYWORDS:
        if len(topics) >= limit:
            break
        _push(fallback)

    return topics[:limit]


def _list_available_products(client, limit: int = 40) -> list[dict]:
    try:
        resp = (
            client.table("products")
            .select("id, name, category, description, shop_name, affiliate_url, rating, sold_count, status")
            .order("created_at", desc=True)
            .limit(limit)
            .execute()
        )
        rows = resp.data or []
        return [row for row in rows if row.get("affiliate_url")]
    except Exception:
        return []


def _tokenize(text: str) -> set[str]:
    return {
        tok
        for tok in re.findall(r"[a-z0-9]{3,}", str(text or "").lower())
        if tok not in {"yang", "dan", "untuk", "dengan", "dari", "atau", "buat", "lagi", "bisa", "ini", "itu", "ada"}
    }


def match_relevant_product(
    source_text: str,
    products: list[dict],
    recently_used_product_ids: set[str] | None = None,
) -> dict | None:
    if not products:
        return None

    source_tokens = _tokenize(source_text)
    recent_ids = recently_used_product_ids or set()
    best_product = None
    best_score = -1.0

    for prod in products:
        prod_text = " ".join(
            str(prod.get(field) or "")
            for field in ("name", "category", "description", "shop_name")
        )
        prod_tokens = _tokenize(prod_text)
        overlap = len(source_tokens & prod_tokens)
        score = overlap * 3.0
        if prod.get("status") == "done":
            score += 0.5
        if str(prod.get("id")) in recent_ids:
            score -= 1.5
        sold = float(prod.get("sold_count") or 0)
        score += min(sold / 1000.0, 1.0) * 0.25
        if score > best_score:
            best_score = score
            best_product = prod

    # Hanya pilih jika memang ada kecocokan atau setidaknya relevan secara kategori/harian
    return best_product if best_score >= 2.0 else None


def _pick_product_for_engagement(
    source_text: str,
    products: list[dict],
    recently_used_product_ids: set[str] | None = None,
    allow_general_fallback: bool = True,
) -> tuple[dict | None, bool]:
    matched = match_relevant_product(
        source_text=source_text,
        products=products,
        recently_used_product_ids=recently_used_product_ids,
    )
    if matched:
        return matched, True

    if not allow_general_fallback or not products:
        return None, False

    recent_ids = recently_used_product_ids or set()
    fresh = [p for p in products if str(p.get("id")) not in recent_ids]
    pool = fresh or products
    return pool[0], False


def _generate_safe_threads_comment(
    mode: str,
    target_text: str,
    target_username: str | None = None,
    topic_keyword: str | None = None,
    product: dict | None = None,
    is_exact_product_match: bool = False,
) -> dict:
    """
    Menghasilkan komentar Threads yang ramah, relevan, anti-SARA/kasar/hasut/hina,
    dan opsional menyisipkan link affiliate produk dari tabel `products`.
    """
    product_name = product.get("name") if product else None
    affiliate_url = product.get("affiliate_url") if product else None
    should_include_link = bool(
        affiliate_url
        and (
            is_exact_product_match
            or mode == "viral_comment"
            or any(
                kw in str(target_text or "").lower()
                for kw in ("beli", "link", "rekomendasi", "merk", "produk", "spill", "cari", "bagus", "harga", "shopee")
            )
        )
    )

    product_instruction = (
        f"Jika nyambung secara natural, sisipkan 1 rekomendasi soft-selling produk '{product_name}' "
        f"beserta link affiliate persis seperti ini tanpa diubah: {affiliate_url}"
        if should_include_link and product_name and affiliate_url
        else "Jangan memaksakan link jualan; fokus merespons dengan hangat, ramah, dan membantu."
    )

    mode_label = (
        "membalas komentar netizen di postingan Threads kita"
        if mode == "auto_reply"
        else "ikut berkomentar sopan pada topik/postingan Threads yang sedang ramai"
    )

    prompt = f"""
Kamu adalah Admin Sosial Media Threads yang ramah, santun, cerdas, dan natural berbahasa Indonesia kasual.
Tugasmu saat ini: {mode_label}.

KONTEKS POSTINGAN / KOMENTAR TARGET:
- Username lawan bicara: @{target_username or 'netizen'}
- Topik: {topic_keyword or 'obrolan harian'}
- Teks sumber: "{str(target_text or '')[:450]}"

ATURAN WAJIB KEAMANAN & ETIKA (MUTLAK):
1. DILARANG KERAS menggunakan kata kasar, makian, umpatan, bahasa kotor, atau slang merendahkan.
2. DILARANG KERAS menyinggung SARA (Suku, Agama, Ras, Antargolongan), rasisme, diskriminasi, atau politik memecah belah.
3. DILARANG KERAS menghina, body-shaming, merendahkan orang lain, atau memicu kebencian/hasutan.
4. Nada bicara harus positif, suportif, tidak menggurui, tidak kaku seperti robot, maksimal 420 karakter.
5. {product_instruction}

Output JSON valid:
{{
  "comment": "isi komentar Threads siap kirim",
  "include_affiliate_link": true/false,
  "tone": "ramah/informatif/santai"
}}
"""
    raw = generate_json(prompt) or {}
    candidate = str(raw.get("comment") or "").strip()

    if not candidate:
        if mode == "auto_reply":
            candidate = (
                f"Makasih banyak sudah mampir komen! 😊 Semoga infonya bermanfaat ya."
            )
        else:
            candidate = (
                "Setuju banget, obrolan soal ini memang lagi relate banget di keseharian sekarang. "
                "Semoga aktivitas hari ini lancar terus ya!"
            )

    if should_include_link and affiliate_url and affiliate_url not in candidate:
        candidate = f"{candidate}\n\nKalau butuh referensi yang praktis, bisa cek ini juga: {affiliate_url}"

    candidate = _clamp_threads_text(
        candidate,
        affiliate_url=affiliate_url if (should_include_link and affiliate_url) else None,
        max_len=MAX_THREADS_TEXT_LENGTH,
    )

    safe, safety_reason = check_text_safety(candidate)
    if not safe:
        return {
            "safe": False,
            "reason": safety_reason,
            "comment": candidate,
            "affiliate_url": affiliate_url if should_include_link else None,
            "product_id": product.get("id") if (should_include_link and product) else None,
        }

    return {
        "safe": True,
        "reason": None,
        "comment": candidate,
        "affiliate_url": affiliate_url if (should_include_link and affiliate_url and affiliate_url in candidate) else None,
        "product_id": product.get("id") if (should_include_link and product and affiliate_url in candidate) else None,
    }


def _extract_fb_or_threads_error(resp: httpx.Response) -> tuple[str, int | None]:
    try:
        data = resp.json()
        err = data.get("error")
        if isinstance(err, dict):
            return str(err.get("message") or f"HTTP {resp.status_code}"), err.get("code")
    except Exception:
        pass
    return f"HTTP {resp.status_code}", None


def _publish_threads_reply(
    http_client: httpx.Client,
    user_id: str,
    access_token: str,
    text: str,
    reply_to_id: str,
) -> dict:
    create_resp = http_client.post(
        f"{THREADS_GRAPH_BASE}/{user_id}/threads",
        data={
            "media_type": "TEXT",
            "text": text,
            "reply_to_id": reply_to_id,
            "access_token": access_token,
        },
    )
    if create_resp.is_error:
        msg, _ = _extract_fb_or_threads_error(create_resp)
        raise RuntimeError(f"Gagal membuat container reply Threads: {msg}")

    creation_id = create_resp.json().get("id")
    if not creation_id:
        raise RuntimeError("Threads API tidak mengembalikan creation_id untuk reply.")

    time.sleep(2.5)
    pub_resp = http_client.post(
        f"{THREADS_GRAPH_BASE}/{user_id}/threads_publish",
        data={
            "creation_id": creation_id,
            "access_token": access_token,
        },
    )
    if pub_resp.is_error:
        msg, _ = _extract_fb_or_threads_error(pub_resp)
        raise RuntimeError(f"Gagal publish reply Threads: {msg}")

    reply_id = str(pub_resp.json().get("id") or "")
    permalink = None
    if reply_id:
        try:
            meta_resp = http_client.get(
                f"{THREADS_GRAPH_BASE}/{reply_id}",
                params={"fields": "id,permalink", "access_token": access_token},
            )
            if meta_resp.is_success:
                permalink = meta_resp.json().get("permalink")
        except Exception:
            pass

    return {"id": reply_id, "permalink": permalink}


def _safe_insert_log(client, row: dict) -> None:
    try:
        client.table("social_admin_logs").insert(row).execute()
    except Exception:
        pass


def _get_existing_logged_ids(client) -> tuple[set[str], set[str], set[str]]:
    post_ids: set[str] = set()
    comment_ids: set[str] = set()
    recent_product_ids: set[str] = set()
    try:
        resp = (
            client.table("social_admin_logs")
            .select("action_type, target_post_id, target_comment_id, product_id, status")
            .order("created_at", desc=True)
            .limit(200)
            .execute()
        )
        for row in resp.data or []:
            if (
                row.get("action_type") == "viral_comment"
                and row.get("target_post_id")
                and row.get("status") in ("posted", "blocked_safety", "skipped")
            ):
                post_ids.add(str(row["target_post_id"]))
            if (
                row.get("action_type") == "auto_reply"
                and row.get("target_comment_id")
                and row.get("status") in ("posted", "blocked_safety", "skipped")
            ):
                comment_ids.add(str(row["target_comment_id"]))
            if row.get("product_id") and len(recent_product_ids) < 5:
                recent_product_ids.add(str(row["product_id"]))
    except Exception:
        pass
    return post_ids, comment_ids, recent_product_ids


def _extract_numeric_media_id(raw_value: str | None) -> str | None:
    val = str(raw_value or "").strip()
    if not val:
        return None
    if val.isdigit():
        return val
    # Cek jika URL mengandung numeric ID
    parsed = urlparse(val)
    for part in parsed.path.split("/"):
        if part.isdigit() and len(part) >= 10:
            return part
    return None


def add_viral_target_post(
    target_input: str,
    topic_keyword: str | None = None,
    source_text: str | None = None,
) -> dict:
    raw = str(target_input or "").strip()
    if not raw:
        raise ValueError("URL atau ID postingan Threads target wajib diisi.")

    numeric_id = _extract_numeric_media_id(raw)
    target_url = raw if raw.startswith("http") else None

    if source_text:
        safe, reason = check_text_safety(source_text)
        if not safe:
            raise ValueError(f"Target ditolak filter keamanan: {reason}")

    client = db()
    payload = {
        "platform": "threads",
        "target_post_id": numeric_id,
        "target_url": target_url,
        "topic_keyword": (topic_keyword or "viral_manual").strip()[:100],
        "source_text": (source_text or "").strip()[:1000] or None,
        "status": "pending",
    }
    resp = client.table("social_admin_targets").insert(payload).execute()
    return {
        "success": True,
        "requires_numeric_id": numeric_id is None,
        "target": (resp.data or [payload])[0],
    }


def _fetch_pending_manual_targets(client, limit: int = 5) -> list[dict]:
    try:
        resp = (
            client.table("social_admin_targets")
            .select("*")
            .eq("platform", "threads")
            .eq("status", "pending")
            .order("created_at", desc=False)
            .limit(limit)
            .execute()
        )
        return resp.data or []
    except Exception:
        return []


def _parse_iso_utc(raw_value: str | None) -> datetime | None:
    if not raw_value:
        return None
    try:
        dt = datetime.fromisoformat(str(raw_value).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def _get_last_posted_comment_time(client) -> datetime | None:
    try:
        resp = (
            client.table("social_admin_logs")
            .select("created_at, status, platform")
            .order("created_at", desc=True)
            .limit(20)
            .execute()
        )
        for row in resp.data or []:
            if row.get("platform") not in (None, "threads"):
                continue
            if row.get("status") != "posted":
                continue
            parsed = _parse_iso_utc(row.get("created_at"))
            if parsed is not None:
                return parsed
    except Exception:
        pass
    return None


def get_comment_cooldown_info(
    last_posted_at: datetime | None,
    now: datetime | None = None,
    cooldown_minutes: int | None = None,
) -> dict:
    wait_minutes = max(1, int(cooldown_minutes if cooldown_minutes is not None else COMMENT_COOLDOWN_MINUTES))
    current_utc = _now_wib(now).astimezone(timezone.utc)

    if last_posted_at is None:
        return {
            "cooldown_minutes": wait_minutes,
            "can_comment": True,
            "last_posted_at": None,
            "next_allowed_at": None,
            "remaining_seconds": 0,
            "remaining_minutes": 0,
        }

    last_utc = last_posted_at.astimezone(timezone.utc)
    next_allowed = last_utc + timedelta(minutes=wait_minutes)
    remaining_seconds = max(0, int((next_allowed - current_utc).total_seconds()))
    can_comment = remaining_seconds == 0

    return {
        "cooldown_minutes": wait_minutes,
        "can_comment": can_comment,
        "last_posted_at": last_utc.isoformat(),
        "next_allowed_at": next_allowed.astimezone(WIB_TZ).strftime("%H:%M WIB") if not can_comment else None,
        "remaining_seconds": remaining_seconds,
        "remaining_minutes": math.ceil(remaining_seconds / 60) if remaining_seconds > 0 else 0,
    }


def _mark_manual_target(client, target_id: str | None, status: str, error_message: str | None = None) -> None:
    if not target_id:
        return
    try:
        client.table("social_admin_targets").update({
            "status": status,
            "error_message": error_message[:500] if error_message else None,
            "processed_at": datetime.now(timezone.utc).isoformat(),
        }).eq("id", target_id).execute()
    except Exception:
        pass


def run_threads_social_admin_cycle(
    force: bool = False,
    max_viral_comments: int = 2,
    max_auto_replies: int = 3,
    now: datetime | None = None,
) -> dict:
    """
    Menjalankan 1 siklus Admin Sosial Media Threads:
    1. Memeriksa jam aktif (08:00-10:00, 12:00-13:00, 18:00-21:00 WIB), kecuali force=True.
    2. Membalas komentar yang masuk di postingan akun Threads secara otomatis (jika izin baca balasan aktif).
    3. Mencari topik/postingan viral via target antrean & keyword_search, menyisipkan link affiliate produk
       yang relevan dari tabel `products`, dan memvalidasi keamanan komentar (anti-kasar/SARA/rasis/hina/hasut).
    """
    shift = get_social_admin_shift_info(now)
    if not force and not shift["is_active_window"]:
        return {
            "success": True,
            "status": "sleeping",
            "message": (
                f"Admin Sosial Media sedang off-shift sambil joget ({shift['now_wib_clock']}). "
                f"Jadwal aktif hari ini: {', '.join(shift['active_windows'])} WIB (Sabtu-Minggu sampai 00:00 WIB)."
            ),
            "shift": shift,
            "viral_comments_posted": 0,
            "auto_replies_posted": 0,
            "permission_warnings": [],
        }

    if _RUNTIME_STATE["is_running"]:
        return {
            "success": True,
            "status": "already_running",
            "message": "Admin Sosial Media sedang menjalankan siklus lain.",
            "shift": shift,
        }

    _RUNTIME_STATE["is_running"] = True
    _RUNTIME_STATE["current_activity"] = "Memeriksa komentar masuk & topik viral Threads..."
    permission_warnings: list[str] = []
    viral_posted: list[dict] = []
    replies_posted: list[dict] = []
    blocked_safety: list[dict] = []
    errors: list[str] = []

    try:
        connection = get_connected_social_account(platform="threads")
        access_token = connection["access_token"]
        client = db()

        # Jaga jeda minimal 15 menit antar komentar yang dipublikasikan
        last_posted_at = _get_last_posted_comment_time(client)
        cooldown = get_comment_cooldown_info(last_posted_at, now=now)
        if not cooldown["can_comment"]:
            return {
                "success": True,
                "status": "cooldown",
                "message": (
                    f"Jeda komentar aktif: tunggu {cooldown['remaining_minutes']} menit lagi "
                    f"(boleh komentar berikutnya pukul {cooldown['next_allowed_at']})."
                ),
                "shift": shift,
                "cooldown": cooldown,
                "viral_comments_posted": 0,
                "auto_replies_posted": 0,
                "blocked_safety_count": 0,
                "viral_comments": [],
                "auto_replies": [],
                "blocked_safety": [],
                "permission_warnings": [],
                "errors": [],
            }

        products = _list_available_products(client)
        logged_posts, logged_comments, recent_prod_ids = _get_existing_logged_ids(client)
        comment_sent_this_cycle = False

        with httpx.Client(timeout=20.0) as http_client:
            me_resp = http_client.get(
                f"{THREADS_GRAPH_BASE}/me",
                params={"fields": "id,username,name", "access_token": access_token},
            )
            if me_resp.is_error:
                msg, _ = _extract_fb_or_threads_error(me_resp)
                raise RuntimeError(f"Gagal memverifikasi profil Threads: {msg}")
            me_data = me_resp.json()
            own_user_id = str(me_data.get("id") or "")
            own_username = str(me_data.get("username") or "").lstrip("@").lower()

            # ------------------------------------------------------------------
            # 1. AUTO-REPLY KOMENTAR MASUK PADA POSTINGAN AKUN SENDIRI
            # ------------------------------------------------------------------
            _RUNTIME_STATE["current_activity"] = "Mengecek komentar masuk untuk dibalas otomatis..."
            own_posts_resp = http_client.get(
                f"{THREADS_GRAPH_BASE}/me/threads",
                params={"fields": "id,text,permalink,timestamp", "limit": 8, "access_token": access_token},
            )
            if own_posts_resp.is_success:
                own_posts = own_posts_resp.json().get("data") or []
                for own_post in own_posts:
                    if comment_sent_this_cycle or len(replies_posted) >= max_auto_replies:
                        break
                    post_id = str(own_post.get("id") or "")
                    if not post_id:
                        continue

                    replies_resp = http_client.get(
                        f"{THREADS_GRAPH_BASE}/{post_id}/replies",
                        params={
                            "fields": "id,text,username,timestamp,permalink",
                            "limit": 10,
                            "access_token": access_token,
                        },
                    )
                    if replies_resp.is_error:
                        msg, code = _extract_fb_or_threads_error(replies_resp)
                        if replies_resp.status_code == 403 or code == 10:
                            warn = (
                                "Izin 'threads_read_replies' belum aktif di aplikasi Meta Threads. "
                                "Tambahkan scope threads_read_replies lalu hubungkan ulang Threads agar auto-reply komentar dapat membaca balasan masuk."
                            )
                            if warn not in permission_warnings:
                                permission_warnings.append(warn)
                            break
                        continue

                    for reply_item in replies_resp.json().get("data") or []:
                        if comment_sent_this_cycle or len(replies_posted) >= max_auto_replies:
                            break
                        comment_id = str(reply_item.get("id") or "")
                        commenter = str(reply_item.get("username") or "").lstrip("@").lower()
                        comment_body = str(reply_item.get("text") or "").strip()
                        if not comment_id or not comment_body:
                            continue
                        if commenter and own_username and commenter == own_username:
                            continue
                        if comment_id in logged_comments:
                            continue

                        src_safe, src_reason = check_text_safety(comment_body)
                        if not src_safe:
                            logged_comments.add(comment_id)
                            _safe_insert_log(client, {
                                "platform": "threads",
                                "action_type": "auto_reply",
                                "status": "skipped",
                                "target_post_id": post_id,
                                "target_comment_id": comment_id,
                                "target_username": commenter,
                                "source_excerpt": comment_body[:300],
                                "safety_reason": f"Komentar sumber dilewati: {src_reason}",
                            })
                            continue

                        matched_prod, is_exact = _pick_product_for_engagement(
                            source_text=f"{own_post.get('text') or ''} {comment_body}",
                            products=products,
                            recently_used_product_ids=recent_prod_ids,
                            allow_general_fallback=False,
                        )
                        gen = _generate_safe_threads_comment(
                            mode="auto_reply",
                            target_text=comment_body,
                            target_username=commenter,
                            topic_keyword=str(own_post.get("text") or "")[:60],
                            product=matched_prod,
                            is_exact_product_match=is_exact,
                        )
                        if not gen["safe"]:
                            blocked_safety.append({"comment_id": comment_id, "reason": gen["reason"]})
                            _safe_insert_log(client, {
                                "platform": "threads",
                                "action_type": "auto_reply",
                                "status": "blocked_safety",
                                "target_post_id": post_id,
                                "target_comment_id": comment_id,
                                "target_username": commenter,
                                "source_excerpt": comment_body[:300],
                                "comment_text": gen["comment"][:500],
                                "safety_reason": gen["reason"],
                            })
                            continue

                        pub = _publish_threads_reply(
                            http_client=http_client,
                            user_id=own_user_id,
                            access_token=access_token,
                            text=gen["comment"],
                            reply_to_id=comment_id,
                        )
                        logged_comments.add(comment_id)
                        if gen.get("product_id"):
                            recent_prod_ids.add(str(gen["product_id"]))

                        log_row = {
                            "platform": "threads",
                            "action_type": "auto_reply",
                            "status": "posted",
                            "target_post_id": post_id,
                            "target_comment_id": comment_id,
                            "target_username": commenter,
                            "target_permalink": reply_item.get("permalink") or own_post.get("permalink"),
                            "source_excerpt": comment_body[:300],
                            "comment_text": gen["comment"],
                            "published_reply_id": pub.get("id"),
                            "published_permalink": pub.get("permalink"),
                            "product_id": gen.get("product_id"),
                            "affiliate_url": gen.get("affiliate_url"),
                        }
                        _safe_insert_log(client, log_row)
                        replies_posted.append(log_row)
                        # Maksimal 1 komentar per siklus agar jeda 15 menit selalu terjaga
                        comment_sent_this_cycle = True

            # ------------------------------------------------------------------
            # 2. KOMENTAR TOPIK / POSTINGAN YANG LAGI RAMAI / VIRAL
            # ------------------------------------------------------------------
            if comment_sent_this_cycle:
                viral_candidates = []
            else:
                _RUNTIME_STATE["current_activity"] = "Mencari topik & postingan viral Threads..."
                viral_candidates = []

            # 2a. Target manual dari tabel social_admin_targets
            if not comment_sent_this_cycle:
                for target in _fetch_pending_manual_targets(client, limit=max_viral_comments * 2):
                    pid = target.get("target_post_id")
                    if not pid:
                        _mark_manual_target(
                            client,
                            target.get("id"),
                            "failed",
                            "Target memerlukan ID media Threads numerik untuk reply_to_id.",
                        )
                        continue
                    if str(pid) in logged_posts:
                        _mark_manual_target(client, target.get("id"), "skipped", "Sudah pernah dikomentari.")
                        continue
                    viral_candidates.append({
                        "target_row_id": target.get("id"),
                        "post_id": str(pid),
                        "username": None,
                        "text": target.get("source_text") or target.get("topic_keyword") or "Topik viral",
                        "permalink": target.get("target_url"),
                        "topic_keyword": target.get("topic_keyword") or "viral_manual",
                    })

            # 2b. Pencarian postingan viral via keyword_search + tren Indonesia + fallback produk/lifestyle
            viral_topics = [] if comment_sent_this_cycle else _fetch_live_viral_topics(limit=6)
            if not comment_sent_this_cycle:
                for kw in _DEFAULT_TREND_KEYWORDS:
                    if kw.casefold() not in {t.casefold() for t in viral_topics}:
                        viral_topics.append(kw)
                for kw in ("rekomendasi", "shopee", "viral", "indonesia"):
                    if kw.casefold() not in {t.casefold() for t in viral_topics}:
                        viral_topics.append(kw)

            own_only_hits = 0
            for topic in viral_topics:
                if len(viral_candidates) >= max_viral_comments * 2:
                    break
                kw_resp = http_client.get(
                    f"{THREADS_GRAPH_BASE}/keyword_search",
                    params={
                        "q": topic,
                        "search_type": "TOP",
                        "fields": "id,text,username,permalink,timestamp,is_reply",
                        "limit": 5,
                        "access_token": access_token,
                    },
                )
                if kw_resp.is_error:
                    _, code = _extract_fb_or_threads_error(kw_resp)
                    if kw_resp.status_code == 403 or code == 10:
                        warn = (
                            "Izin 'threads_keyword_search' belum aktif di aplikasi Meta Threads. "
                            "Tambahkan scope threads_keyword_search lalu hubungkan ulang Threads, atau masukkan ID/postingan target viral di tab Admin Sosmed."
                        )
                        if warn not in permission_warnings:
                            permission_warnings.append(warn)
                        break
                    continue

                for post in kw_resp.json().get("data") or []:
                    pid = str(post.get("id") or "")
                    author = str(post.get("username") or "").lstrip("@").lower()
                    body = str(post.get("text") or "").strip()
                    if not pid or not body or pid in logged_posts:
                        continue
                    if author and own_username and author == own_username:
                        own_only_hits += 1
                        continue
                    viral_candidates.append({
                        "target_row_id": None,
                        "post_id": pid,
                        "username": author,
                        "text": body,
                        "permalink": post.get("permalink"),
                        "topic_keyword": topic,
                    })

            if not comment_sent_this_cycle and not viral_candidates and own_only_hits > 0:
                warn = (
                    f"Izin 'threads_keyword_search' sudah aktif (200 OK), namun Meta hanya mengembalikan {own_only_hits} postingan milik akun sendiri (@{own_username}). "
                    "Untuk mencari postingan publik akun lain secara otomatis, pastikan mode aplikasi Meta sudah Live dan ajukan Advanced Access / App Review untuk threads_keyword_search — "
                    "atau tambahkan ID media Threads publik di form Target Postingan Viral."
                )
                if warn not in permission_warnings:
                    permission_warnings.append(warn)

            for cand in viral_candidates:
                if comment_sent_this_cycle or len(viral_posted) >= max_viral_comments:
                    break
                pid = cand["post_id"]
                if pid in logged_posts:
                    continue

                src_safe, src_reason = check_text_safety(cand["text"])
                if not src_safe:
                    logged_posts.add(pid)
                    _mark_manual_target(client, cand.get("target_row_id"), "skipped", src_reason)
                    _safe_insert_log(client, {
                        "platform": "threads",
                        "action_type": "viral_comment",
                        "status": "skipped",
                        "target_post_id": pid,
                        "target_username": cand.get("username"),
                        "target_permalink": cand.get("permalink"),
                        "topic_keyword": cand.get("topic_keyword"),
                        "source_excerpt": str(cand.get("text") or "")[:300],
                        "safety_reason": f"Topik sumber dilewati: {src_reason}",
                    })
                    continue

                matched_prod, is_exact = _pick_product_for_engagement(
                    source_text=f"{cand.get('topic_keyword') or ''} {cand.get('text') or ''}",
                    products=products,
                    recently_used_product_ids=recent_prod_ids,
                    allow_general_fallback=True,
                )
                gen = _generate_safe_threads_comment(
                    mode="viral_comment",
                    target_text=cand["text"],
                    target_username=cand.get("username"),
                    topic_keyword=cand.get("topic_keyword"),
                    product=matched_prod,
                    is_exact_product_match=is_exact,
                )
                if not gen["safe"]:
                    blocked_safety.append({"post_id": pid, "reason": gen["reason"]})
                    _mark_manual_target(client, cand.get("target_row_id"), "skipped", gen["reason"])
                    _safe_insert_log(client, {
                        "platform": "threads",
                        "action_type": "viral_comment",
                        "status": "blocked_safety",
                        "target_post_id": pid,
                        "target_username": cand.get("username"),
                        "target_permalink": cand.get("permalink"),
                        "topic_keyword": cand.get("topic_keyword"),
                        "source_excerpt": str(cand.get("text") or "")[:300],
                        "comment_text": gen["comment"][:500],
                        "safety_reason": gen["reason"],
                    })
                    continue

                pub = _publish_threads_reply(
                    http_client=http_client,
                    user_id=own_user_id,
                    access_token=access_token,
                    text=gen["comment"],
                    reply_to_id=pid,
                )
                logged_posts.add(pid)
                if gen.get("product_id"):
                    recent_prod_ids.add(str(gen["product_id"]))
                _mark_manual_target(client, cand.get("target_row_id"), "commented")

                log_row = {
                    "platform": "threads",
                    "action_type": "viral_comment",
                    "status": "posted",
                    "target_post_id": pid,
                    "target_username": cand.get("username"),
                    "target_permalink": cand.get("permalink"),
                    "topic_keyword": cand.get("topic_keyword"),
                    "source_excerpt": str(cand.get("text") or "")[:300],
                    "comment_text": gen["comment"],
                    "published_reply_id": pub.get("id"),
                    "published_permalink": pub.get("permalink"),
                    "product_id": gen.get("product_id"),
                    "affiliate_url": gen.get("affiliate_url"),
                }
                _safe_insert_log(client, log_row)
                viral_posted.append(log_row)
                # Maksimal 1 komentar per siklus agar jeda 15 menit selalu terjaga
                comment_sent_this_cycle = True

    except Exception as exc:
        errors.append(str(exc))
    finally:
        _RUNTIME_STATE["is_running"] = False
        _RUNTIME_STATE["current_activity"] = None
        _RUNTIME_STATE["last_run_at"] = datetime.now(timezone.utc).isoformat()
        _RUNTIME_STATE["permission_warnings"] = permission_warnings

    result = {
        "success": len(errors) == 0,
        "status": "completed" if not errors else "error",
        "shift": get_social_admin_shift_info(now),
        "viral_comments_posted": len(viral_posted),
        "auto_replies_posted": len(replies_posted),
        "blocked_safety_count": len(blocked_safety),
        "viral_comments": viral_posted,
        "auto_replies": replies_posted,
        "blocked_safety": blocked_safety,
        "permission_warnings": permission_warnings,
        "errors": errors,
    }
    _RUNTIME_STATE["last_result"] = result
    return result


def get_social_admin_status(limit_logs: int = 20) -> dict:
    shift = get_social_admin_shift_info()
    client = db()

    threads_connected = False
    account_label = None
    try:
        conn = get_connected_social_account(platform="threads")
        threads_connected = True
        account_label = (conn.get("account") or {}).get("account_label")
    except Exception:
        pass

    logs = []
    targets = []
    migration_ready = True
    try:
        logs_resp = (
            client.table("social_admin_logs")
            .select("*")
            .order("created_at", desc=True)
            .limit(limit_logs)
            .execute()
        )
        logs = logs_resp.data or []
    except Exception:
        migration_ready = False

    try:
        targets_resp = (
            client.table("social_admin_targets")
            .select("*")
            .order("created_at", desc=True)
            .limit(15)
            .execute()
        )
        targets = targets_resp.data or []
    except Exception:
        migration_ready = False

    today_wib_date = _now_wib().date()
    posted_today = 0
    replies_today = 0
    viral_today = 0
    blocked_today = 0
    for row in logs:
        created_raw = row.get("created_at")
        is_today = False
        if created_raw:
            try:
                dt = datetime.fromisoformat(str(created_raw).replace("Z", "+00:00"))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                is_today = dt.astimezone(WIB_TZ).date() == today_wib_date
            except ValueError:
                is_today = False
        if is_today:
            if row.get("status") == "posted":
                posted_today += 1
                if row.get("action_type") == "auto_reply":
                    replies_today += 1
                elif row.get("action_type") == "viral_comment":
                    viral_today += 1
            elif row.get("status") == "blocked_safety":
                blocked_today += 1

    cooldown_info = get_comment_cooldown_info(_get_last_posted_comment_time(client))

    return {
        "success": True,
        "agent": "social_admin",
        "platform": "threads",
        "threads_connected": threads_connected,
        "account_label": account_label,
        "migration_ready": migration_ready,
        "shift": shift,
        "cooldown": cooldown_info,
        "is_running": _RUNTIME_STATE["is_running"],
        "current_activity": _RUNTIME_STATE["current_activity"],
        "last_run_at": _RUNTIME_STATE["last_run_at"],
        "permission_warnings": _RUNTIME_STATE["permission_warnings"],
        "stats": {
            "posted_today": posted_today,
            "viral_today": viral_today,
            "replies_today": replies_today,
            "blocked_safety_today": blocked_today,
        },
        "safety_rules": [
            "Dilarang kata kasar / umpatan",
            "Dilarang SARA & rasisme",
            "Dilarang menghina & menghasut",
        ],
        "recent_logs": logs,
        "pending_targets": [t for t in targets if t.get("status") == "pending"],
        "live_viral_topics": _fetch_live_viral_topics(limit=5),
    }
