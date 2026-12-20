
import html
import os

import httpx
from dotenv import load_dotenv

load_dotenv()

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")

TELEGRAM_API_URL = (
    f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}"
    if TELEGRAM_BOT_TOKEN
    else None
)


def _require_telegram_token():
    if not TELEGRAM_API_URL:
        raise RuntimeError(
            "TELEGRAM_BOT_TOKEN belum dikonfigurasi."
        )


def _build_job_approval_payload(
    chat_id: str,
    job: dict,
    product_name: str | None = None,
    video_url: str | None = None,
) -> tuple[str, dict]:
    job_id = str(job["id"])
    platform = str(job.get("platform", "unknown")).upper()
    caption = str(job.get("caption") or "")

    product_line = (
        f"Produk: {product_name}\n"
        if product_name
        else ""
    )

    message = (
        "📋 SHOPEE AFFILIATE OFFICE\n\n"
        f"{product_line}"
        f"Platform: {platform}\n"
        f"Job ID: {job_id}\n\n"
        "CAPTION:\n"
        f"{caption}"
    )

    keyboard = {
        "inline_keyboard": [[
            {
                "text": "✅ APPROVE",
                "callback_data": f"approve:{job_id}",
            },
            {
                "text": "❌ REJECT",
                "callback_data": f"reject:{job_id}",
            },
        ]]
    }

    if video_url:
        # Batas caption Telegram untuk sendVideo adalah 1024 karakter.
        video_caption = message + "\n\nSilakan pilih keputusan:"

        if len(video_caption) > 950:
            video_caption = video_caption[:947] + "..."

        return "sendVideo", {
            "chat_id": chat_id,
            "video": video_url,
            "caption": video_caption,
            "reply_markup": keyboard,
        }

    if len(message) > 3500:
        message = message[:3497] + "..."

    message += "\n\nSilakan pilih keputusan:"

    return "sendMessage", {
        "chat_id": chat_id,
        "text": message,
        "reply_markup": keyboard,
    }


async def send_telegram_message(
    chat_id: str,
    message: str,
) -> dict:
    _require_telegram_token()

    payload = {
        "chat_id": chat_id,
        "text": message,
        "parse_mode": "HTML",
    }

    async with httpx.AsyncClient(timeout=30) as client:
        response = await client.post(
            f"{TELEGRAM_API_URL}/sendMessage",
            json=payload,
        )
        response.raise_for_status()

        result = response.json()

        if not result.get("ok"):
            raise RuntimeError(
                f"Telegram gagal mengirim pesan: {result}"
            )

        return result


async def get_telegram_updates() -> dict:
    _require_telegram_token()

    async with httpx.AsyncClient(timeout=30) as client:
        response = await client.get(
            f"{TELEGRAM_API_URL}/getUpdates"
        )
        response.raise_for_status()

        result = response.json()

        if not result.get("ok"):
            raise RuntimeError(
                f"Gagal mengambil Telegram updates: {result}"
            )

        return result


async def send_approval_message(
    chat_id: str,
    job: dict,
    product_name: str | None = None,
    video_url: str | None = None,
) -> dict:
    _require_telegram_token()

    method, payload = _build_job_approval_payload(
        chat_id=chat_id,
        job=job,
        product_name=product_name,
        video_url=video_url,
    )

    async with httpx.AsyncClient(timeout=60) as client:
        response = await client.post(
            f"{TELEGRAM_API_URL}/{method}",
            json=payload,
        )
        response.raise_for_status()

        result = response.json()

        if not result.get("ok"):
            raise RuntimeError(
                f"Gagal mengirim approval Telegram: {result}"
            )

        return result


def send_approval_message_sync(
    chat_id: str,
    job: dict,
    product_name: str | None = None,
    video_url: str | None = None,
) -> dict:
    _require_telegram_token()

    method, payload = _build_job_approval_payload(
        chat_id=chat_id,
        job=job,
        product_name=product_name,
        video_url=video_url,
    )

    with httpx.Client(timeout=60) as client:
        response = client.post(
            f"{TELEGRAM_API_URL}/{method}",
            json=payload,
        )
        response.raise_for_status()

        result = response.json()

        if not result.get("ok"):
            raise RuntimeError(
                f"Gagal mengirim approval Telegram: {result}"
            )

        return result


def _build_product_approval_payload(
    chat_id: str,
    item: dict,
    slot: str | None = None,
) -> dict:
    item_id = str(item["id"])

    name = html.escape(
        str(item.get("name") or "Produk Shopee Affiliate")
    )

    price = item.get("price")
    rating = item.get("rating")
    sold = item.get("sold_count")
    commission = item.get("commission")

    try:
        price_text = (
            f"Rp{int(float(price)):,}".replace(",", ".")
            if price is not None
            else "-"
        )
    except (TypeError, ValueError):
        price_text = "-"

    try:
        comm_text = (
            f"Rp{int(float(commission)):,}".replace(",", ".")
            if commission is not None
            else "-"
        )
    except (TypeError, ValueError):
        comm_text = "-"

    rating_text = html.escape(
        str(rating if rating is not None else "-")
    )

    sold_text = html.escape(
        str(sold if sold is not None else "-")
    )

    extra_badge = (
        " (Komisi Ekstra)"
        if item.get("extra_commission")
        else ""
    )

    slot_label = html.escape(
        f"Slot {slot} WIB"
        if slot
        else "Rekomendasi Research"
    )

    url = html.escape(
        str(item.get("affiliate_url") or "-")
    )

    message = (
        f"🛍️ <b>APPROVAL PRODUK RESEARCH ({slot_label})</b>\n\n"
        f"<b>Produk:</b> {name}\n"
        f"<b>Harga:</b> {price_text}\n"
        f"<b>Rating:</b> ⭐ {rating_text} | "
        f"<b>Terjual:</b> {sold_text}\n"
        f"<b>Komisi:</b> {comm_text}{extra_badge}\n"
        f"<b>Link:</b> {url}\n\n"
        "Setujui produk ini agar Copywriter &amp; tim AI mulai bekerja?"
    )

    return {
        "chat_id": chat_id,
        "text": message,
        "parse_mode": "HTML",
        "reply_markup": {
            "inline_keyboard": [[
                {
                    "text": "✅ APPROVE PRODUK",
                    "callback_data": f"prod_approve:{item_id}",
                },
                {
                    "text": "❌ REJECT PRODUK",
                    "callback_data": f"prod_reject:{item_id}",
                },
            ]]
        },
    }


def send_product_approval_message_sync(
    chat_id: str,
    item: dict,
    slot: str | None = None,
) -> dict:
    _require_telegram_token()

    payload = _build_product_approval_payload(
        chat_id=chat_id,
        item=item,
        slot=slot,
    )

    with httpx.Client(timeout=30) as client:
        response = client.post(
            f"{TELEGRAM_API_URL}/sendMessage",
            json=payload,
        )
        response.raise_for_status()

        result = response.json()

        if not result.get("ok"):
            raise RuntimeError(
                f"Gagal mengirim approval produk Telegram: {result}"
            )

        return result


async def send_product_approval_message(
    chat_id: str,
    item: dict,
    slot: str | None = None,
) -> dict:
    _require_telegram_token()

    payload = _build_product_approval_payload(
        chat_id=chat_id,
        item=item,
        slot=slot,
    )

    async with httpx.AsyncClient(timeout=30) as client:
        response = await client.post(
            f"{TELEGRAM_API_URL}/sendMessage",
            json=payload,
        )
        response.raise_for_status()

        result = response.json()

        if not result.get("ok"):
            raise RuntimeError(
                f"Gagal mengirim approval produk Telegram: {result}"
            )

        return result


async def answer_telegram_callback(
    callback_query_id: str,
    text: str,
) -> dict:
    _require_telegram_token()

    payload = {
        "callback_query_id": callback_query_id,
        "text": text,
        "show_alert": True,
    }

    async with httpx.AsyncClient(timeout=30) as client:
        response = await client.post(
            f"{TELEGRAM_API_URL}/answerCallbackQuery",
            json=payload,
        )
        response.raise_for_status()

        result = response.json()

        if not result.get("ok"):
            raise RuntimeError(
                f"Gagal menjawab callback Telegram: {result}"
            )

        return result


async def edit_telegram_message(
    chat_id: str,
    message_id: int,
    text: str,
) -> dict:
    _require_telegram_token()

    reply_markup = {"inline_keyboard": []}
    payload = {
        "chat_id": chat_id,
        "message_id": message_id,
        "text": text,
        "reply_markup": reply_markup,
    }

    async with httpx.AsyncClient(timeout=30) as client:
        response = await client.post(
            f"{TELEGRAM_API_URL}/editMessageText",
            json=payload,
        )

        # Pesan approval berbasis video/foto memakai caption, bukan text.
        if response.status_code == 400 and "no text in the message to edit" in response.text.lower():
            caption_text = text if len(text) <= 1024 else f"{text[:1021]}..."
            response = await client.post(
                f"{TELEGRAM_API_URL}/editMessageCaption",
                json={
                    "chat_id": chat_id,
                    "message_id": message_id,
                    "caption": caption_text,
                    "reply_markup": reply_markup,
                },
            )

        if response.status_code == 400 and "message is not modified" in response.text.lower():
            return {"ok": True, "not_modified": True}

        response.raise_for_status()

        result = response.json()

        if not result.get("ok"):
            raise RuntimeError(
                f"Gagal mengubah pesan Telegram: {result}"
            )

        return result


async def send_test_callback_message(
    chat_id: str,
) -> dict:
    _require_telegram_token()

    test_id = "00000000-0000-0000-0000-000000000000"

    payload = {
        "chat_id": chat_id,
        "text": (
            "🧪 TEST APPROVAL BOT\n\n"
            "Tekan salah satu tombol untuk menguji callback.\n"
            "Tidak ada publishing job sungguhan yang akan diubah."
        ),
        "reply_markup": {
            "inline_keyboard": [[
                {
                    "text": "TEST APPROVE",
                    "callback_data": f"approve:{test_id}",
                },
                {
                    "text": "TEST REJECT",
                    "callback_data": f"reject:{test_id}",
                },
            ]]
        },
    }

    async with httpx.AsyncClient(timeout=30) as client:
        response = await client.post(
            f"{TELEGRAM_API_URL}/sendMessage",
            json=payload,
        )
        response.raise_for_status()

        result = response.json()

        if not result.get("ok"):
            raise RuntimeError(
                f"Gagal mengirim test callback: {result}"
            )

        return result
