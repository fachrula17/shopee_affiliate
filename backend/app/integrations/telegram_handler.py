
import asyncio
import os

import httpx

from app.integrations.approval_service import process_approval
from app.integrations.telegram_service import (
    answer_telegram_callback,
    edit_telegram_message,
)

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")

API_URL = (
    f"https://api.telegram.org/bot{BOT_TOKEN}"
    if BOT_TOKEN else None
)

async def process_callback(callback: dict):
    callback_id = callback.get("id")
    callback_data = callback.get("data", "")
    sender = callback.get("from", {})
    message = callback.get("message", {})

    user_id = str(sender.get("id", ""))
    username = sender.get("username")

    chat = message.get("chat", {})
    chat_id = str(chat.get("id", ""))
    message_id = message.get("message_id")

    allowed_chat_id = os.getenv("TELEGRAM_CHAT_ID")

    # Batasi ke chat pribadi yang sudah dikonfigurasi.
    if chat.get("type") != "private" or chat_id != allowed_chat_id:
        await answer_telegram_callback(
            callback_id,
            "Chat tidak diizinkan."
        )
        return

    try:
        result = await asyncio.to_thread(
            process_approval,
            callback_data,
            user_id,
            username
        )

        if result.get("success"):
            decision = result.get("decision", "")
            label = (
                "DISETUJUI" if decision == "approved"
                else "DITOLAK"
            )

            await answer_telegram_callback(
                callback_id,
                f"Konten {label}."
            )

            if message_id is not None:
                await edit_telegram_message(
                    chat_id,
                    message_id,
                    f"📋 SHOPEE AFFILIATE OFFICE\n\n"
                    f"Status: {label}\n"
                    f"Job ID: {result.get('job_id')}"
                )
        else:
            await answer_telegram_callback(
                callback_id,
                result.get("message", "Approval gagal.")
            )

    except Exception:
        await answer_telegram_callback(
            callback_id,
            "Terjadi kesalahan saat memproses approval."
        )


async def telegram_polling():
    if not API_URL:
        print("Telegram polling tidak aktif: token belum tersedia.")
        return

    offset = 0

    async with httpx.AsyncClient(timeout=35) as client:
        while True:
            try:
                response = await client.get(
                    f"{API_URL}/getUpdates",
                    params={
                        "offset": offset,
                        "timeout": 25,
                        "allowed_updates": '["callback_query"]'
                    }
                )
                response.raise_for_status()

                result = response.json()

                if not result.get("ok"):
                    await asyncio.sleep(3)
                    continue

                for update in result.get("result", []):
                    offset = update["update_id"] + 1

                    callback = update.get("callback_query")
                    if callback:
                        await process_callback(callback)

            except asyncio.CancelledError:
                raise
            except Exception as error:
                import traceback

                print(f"Telegram polling error: {type(error).__name__}: {repr(error)}")
                traceback.print_exc()
                await asyncio.sleep(5)
