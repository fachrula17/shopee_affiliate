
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


async def send_telegram_message(
    chat_id: str,
    message: str
) -> dict:
    if not TELEGRAM_API_URL:
        raise RuntimeError(
            "TELEGRAM_BOT_TOKEN belum dikonfigurasi."
        )

    url = f"{TELEGRAM_API_URL}/sendMessage"

    payload = {
        "chat_id": chat_id,
        "text": message,
        "parse_mode": "HTML"
    }

    async with httpx.AsyncClient(timeout=20) as client:
        response = await client.post(
            url,
            json=payload
        )

        response.raise_for_status()

        result = response.json()

        if not result.get("ok"):
            raise RuntimeError(
                "Telegram gagal mengirim pesan."
            )

        return result


async def get_telegram_updates() -> dict:
    if not TELEGRAM_API_URL:
        raise RuntimeError(
            "TELEGRAM_BOT_TOKEN belum dikonfigurasi."
        )

    url = f"{TELEGRAM_API_URL}/getUpdates"

    async with httpx.AsyncClient(timeout=20) as client:
        response = await client.get(url)
        response.raise_for_status()

        result = response.json()

        if not result.get("ok"):
            raise RuntimeError(
                "Gagal mengambil Telegram updates."
            )

        return result


async def send_approval_message(
    chat_id: str,
    job: dict,
    product_name: str | None = None,
) -> dict:
    if not TELEGRAM_API_URL:
        raise RuntimeError(
            "TELEGRAM_BOT_TOKEN belum dikonfigurasi."
        )

    job_id = str(job["id"])
    platform = str(job.get("platform", "unknown")).upper()
    caption = str(job.get("caption") or "")

    # Batasi panjang caption agar pesan tetap ringkas.
    if len(caption) > 2500:
        caption = caption[:2500] + "..."

    product_line = f"Produk: {product_name}\n" if product_name else ""
    message = (
        "📋 SHOPEE AFFILIATE OFFICE\n\n"
        f"{product_line}"
        f"Platform: {platform}\n"
        f"Job ID: {job_id}\n\n"
        "CAPTION:\n"
        f"{caption}\n\n"
        "Silakan pilih keputusan:"
    )

    payload = {
        "chat_id": chat_id,
        "text": message,
        "reply_markup": {
            "inline_keyboard": [
                [
                    {
                        "text": "✅ APPROVE",
                        "callback_data": f"approve:{job_id}"
                    },
                    {
                        "text": "❌ REJECT",
                        "callback_data": f"reject:{job_id}"
                    }
                ]
            ]
        }
    }

    async with httpx.AsyncClient(timeout=20) as client:
        response = await client.post(
            f"{TELEGRAM_API_URL}/sendMessage",
            json=payload
        )

        response.raise_for_status()
        result = response.json()

        if not result.get("ok"):
            raise RuntimeError(
                "Gagal mengirim pesan approval Telegram."
            )

        return result


def _build_product_approval_payload(
    chat_id: str,
    item: dict,
    slot: str | None = None,
) -> dict:
    item_id = str(item["id"])
    name = html.escape(str(item.get("name") or "Produk Shopee Affiliate"))
    price = item.get("price")
    price_text = f"Rp{int(price):,}".replace(",", ".") if price is not None else "-"
    rating = html.escape(str(item.get("rating") if item.get("rating") is not None else "-"))
    sold = html.escape(str(item.get("sold_count") if item.get("sold_count") is not None else "-"))
    commission = item.get("commission")
    comm_text = f"Rp{int(commission):,}".replace(",", ".") if commission is not None else "-"
    extra_badge = " (Komisi Ekstra)" if item.get("extra_commission") else ""
    slot_label = html.escape(f"Slot {slot} WIB" if slot else "Rekomendasi Research")
    url = html.escape(str(item.get("affiliate_url") or "-"))

    message = (
        f"🛍️ <b>APPROVAL PRODUK RESEARCH ({slot_label})</b>\n\n"
        f"<b>Produk:</b> {name}\n"
        f"<b>Harga:</b> {price_text}\n"
        f"<b>Rating:</b> ⭐ {rating} | <b>Terjual:</b> {sold}\n"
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
    if not TELEGRAM_API_URL:
        raise RuntimeError("TELEGRAM_BOT_TOKEN belum dikonfigurasi.")

    payload = _build_product_approval_payload(chat_id=chat_id, item=item, slot=slot)
    with httpx.Client(timeout=20) as client:
        response = client.post(f"{TELEGRAM_API_URL}/sendMessage", json=payload)
        response.raise_for_status()
        result = response.json()
        if not result.get("ok"):
            raise RuntimeError("Gagal mengirim pesan approval produk Telegram.")
        return result


async def send_product_approval_message(
    chat_id: str,
    item: dict,
    slot: str | None = None,
) -> dict:
    if not TELEGRAM_API_URL:
        raise RuntimeError("TELEGRAM_BOT_TOKEN belum dikonfigurasi.")

    payload = _build_product_approval_payload(chat_id=chat_id, item=item, slot=slot)
    async with httpx.AsyncClient(timeout=20) as client:
        response = await client.post(f"{TELEGRAM_API_URL}/sendMessage", json=payload)
        response.raise_for_status()
        result = response.json()
        if not result.get("ok"):
            raise RuntimeError("Gagal mengirim pesan approval produk Telegram.")
        return result


async def answer_telegram_callback(
    callback_query_id: str,
    text: str
) -> dict:
    if not TELEGRAM_API_URL:
        raise RuntimeError(
            "TELEGRAM_BOT_TOKEN belum dikonfigurasi."
        )

    payload = {
        "callback_query_id": callback_query_id,
        "text": text,
        "show_alert": True
    }

    async with httpx.AsyncClient(timeout=20) as client:
        response = await client.post(
            f"{TELEGRAM_API_URL}/answerCallbackQuery",
            json=payload
        )

        response.raise_for_status()
        result = response.json()

        if not result.get("ok"):
            raise RuntimeError(
                "Gagal menjawab callback Telegram."
            )

        return result


async def edit_telegram_message(
    chat_id: str,
    message_id: int,
    text: str
) -> dict:
    if not TELEGRAM_API_URL:
        raise RuntimeError(
            "TELEGRAM_BOT_TOKEN belum dikonfigurasi."
        )

    payload = {
        "chat_id": chat_id,
        "message_id": message_id,
        "text": text,
        "reply_markup": {
            "inline_keyboard": []
        }
    }

    async with httpx.AsyncClient(timeout=20) as client:
        response = await client.post(
            f"{TELEGRAM_API_URL}/editMessageText",
            json=payload
        )

        response.raise_for_status()
        return response.json()


async def send_test_callback_message(chat_id: str) -> dict:
    if not TELEGRAM_API_URL:
        raise RuntimeError("TELEGRAM_BOT_TOKEN belum dikonfigurasi.")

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
                    "callback_data": f"approve:{test_id}"
                },
                {
                    "text": "TEST REJECT",
                    "callback_data": f"reject:{test_id}"
                }
            ]]
        }
    }

    async with httpx.AsyncClient(timeout=20) as client:
        response = await client.post(
            f"{TELEGRAM_API_URL}/sendMessage",
            json=payload
        )
        response.raise_for_status()
        return response.json()


def send_approval_message_sync(
    chat_id: str,
    job: dict,
    product_name: str | None = None,
) -> dict:
    if not TELEGRAM_API_URL:
        raise RuntimeError(
            "TELEGRAM_BOT_TOKEN belum dikonfigurasi."
        )

    job_id = str(job["id"])
    platform = str(job.get("platform", "unknown")).upper()
    caption = str(job.get("caption") or "")

    if len(caption) > 2500:
        caption = caption[:2500] + "..."

    product_line = f"Produk: {product_name}\n" if product_name else ""
    message = (
        "📋 SHOPEE AFFILIATE OFFICE\n\n"
        f"{product_line}"
        f"Platform: {platform}\n"
        f"Job ID: {job_id}\n\n"
        "CAPTION:\n"
        f"{caption}\n\n"
        "Silakan pilih keputusan:"
    )

    payload = {
        "chat_id": chat_id,
        "text": message,
        "reply_markup": {
            "inline_keyboard": [[
                {
                    "text": "✅ APPROVE",
                    "callback_data": f"approve:{job_id}"
                },
                {
                    "text": "❌ REJECT",
                    "callback_data": f"reject:{job_id}"
                }
            ]]
        }
    }

    with httpx.Client(timeout=20) as client:
        response = client.post(
            f"{TELEGRAM_API_URL}/sendMessage",
            json=payload
        )

        response.raise_for_status()
        result = response.json()

        if not result.get("ok"):
            raise RuntimeError(
                "Gagal mengirim pesan approval Telegram."
            )

        return result


def _build_product_approval_payload(
    chat_id: str,
    item: dict,
    slot: str | None = None,
) -> dict:
    item_id = str(item["id"])
    name = html.escape(str(item.get("name") or "Produk Shopee Affiliate"))
    price = item.get("price")
    price_text = f"Rp{int(price):,}".replace(",", ".") if price is not None else "-"
    rating = html.escape(str(item.get("rating") if item.get("rating") is not None else "-"))
    sold = html.escape(str(item.get("sold_count") if item.get("sold_count") is not None else "-"))
    commission = item.get("commission")
    comm_text = f"Rp{int(commission):,}".replace(",", ".") if commission is not None else "-"
    extra_badge = " (Komisi Ekstra)" if item.get("extra_commission") else ""
    slot_label = html.escape(f"Slot {slot} WIB" if slot else "Rekomendasi Research")
    url = html.escape(str(item.get("affiliate_url") or "-"))

    message = (
        f"🛍️ <b>APPROVAL PRODUK RESEARCH ({slot_label})</b>\n\n"
        f"<b>Produk:</b> {name}\n"
        f"<b>Harga:</b> {price_text}\n"
        f"<b>Rating:</b> ⭐ {rating} | <b>Terjual:</b> {sold}\n"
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
    if not TELEGRAM_API_URL:
        raise RuntimeError("TELEGRAM_BOT_TOKEN belum dikonfigurasi.")

    payload = _build_product_approval_payload(chat_id=chat_id, item=item, slot=slot)
    with httpx.Client(timeout=20) as client:
        response = client.post(f"{TELEGRAM_API_URL}/sendMessage", json=payload)
        response.raise_for_status()
        result = response.json()
        if not result.get("ok"):
            raise RuntimeError("Gagal mengirim pesan approval produk Telegram.")
        return result


async def send_product_approval_message(
    chat_id: str,
    item: dict,
    slot: str | None = None,
) -> dict:
    if not TELEGRAM_API_URL:
        raise RuntimeError("TELEGRAM_BOT_TOKEN belum dikonfigurasi.")

    payload = _build_product_approval_payload(chat_id=chat_id, item=item, slot=slot)
    async with httpx.AsyncClient(timeout=20) as client:
        response = await client.post(f"{TELEGRAM_API_URL}/sendMessage", json=payload)
        response.raise_for_status()
        result = response.json()
        if not result.get("ok"):
            raise RuntimeError("Gagal mengirim pesan approval produk Telegram.")
        return result
