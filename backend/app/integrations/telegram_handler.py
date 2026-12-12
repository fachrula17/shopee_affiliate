
import asyncio
import os

from uuid import UUID

import httpx

from app.integrations.approval_service import (
    process_approval,
    process_product_approval,
)
from app.integrations.telegram_service import (
    answer_telegram_callback,
    edit_telegram_message,
    send_telegram_message,
)
from app.integrations.threads_publisher import publish_threads_job
from app.services.database import db
from app.services.scheduler_service import process_waiting_products

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")

API_URL = (
    f"https://api.telegram.org/bot{BOT_TOKEN}"
    if BOT_TOKEN else None
)

async def _auto_publish_after_approval(chat_id: str, job_id: str) -> None:
    try:
        def _get_platform():
            resp = (
                db()
                .table("publishing_jobs")
                .select("platform")
                .eq("id", job_id)
                .limit(1)
                .execute()
            )
            return resp.data[0].get("platform") if resp.data else None

        platform = await asyncio.to_thread(_get_platform)
        if not platform:
            return

        if platform == "threads":
            pub_result = await asyncio.to_thread(publish_threads_job, job_id)
            permalink = pub_result.get("permalink") or pub_result.get("platform_post_id")
            await send_telegram_message(
                chat_id=chat_id,
                message=(
                    "✅ <b>Auto-Publish Threads Berhasil!</b>\n"
                    f"Job ID: <code>{job_id}</code>\n"
                    f"Post: {permalink}"
                ),
            )
        else:
            await send_telegram_message(
                chat_id=chat_id,
                message=(
                    f"ℹ️ <b>Konten {platform.upper()} Disetujui</b>\n"
                    f"Job ID: <code>{job_id}</code>\n"
                    f"Auto-publish API untuk {platform.upper()} belum terhubung; silakan gunakan halaman Approval untuk copy caption/gambar."
                ),
            )
    except Exception as exc:
        detail = getattr(exc, "detail", None) or str(exc)
        try:
            await send_telegram_message(
                chat_id=chat_id,
                message=(
                    "⚠️ <b>Auto-Publish Gagal</b>\n"
                    f"Job ID: <code>{job_id}</code>\n"
                    f"Detail: {detail}"
                ),
            )
        except Exception:
            pass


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
        if callback_data.startswith(("prod_approve:", "prod_reject:")):
            result = await asyncio.to_thread(
                process_product_approval,
                callback_data,
                user_id,
            )

            if result.get("success"):
                decision = result.get("decision", "")
                if decision == "approved":
                    product_name = (result.get("product") or {}).get("name", "Produk")
                    await answer_telegram_callback(
                        callback_id,
                        "Produk disetujui! Masuk antrean waiting untuk Copywriter.",
                    )
                    if message_id is not None:
                        await edit_telegram_message(
                            chat_id,
                            message_id,
                            f"✅ PRODUK DISETUJUI\n\n"
                            f"Produk: {product_name}\n"
                            "Status Produk: waiting → Copywriter & tim AI sedang memproses otomatis...",
                        )
                    asyncio.create_task(
                        asyncio.to_thread(process_waiting_products, 3)
                    )
                else:
                    product_name = result.get("product_name") or result.get("catalog_id")
                    await answer_telegram_callback(
                        callback_id,
                        "Produk ditolak & datanya dihapus.",
                    )
                    if message_id is not None:
                        await edit_telegram_message(
                            chat_id,
                            message_id,
                            f"❌ PRODUK DITOLAK & DIHAPUS\n"
                            f"Produk: {product_name}\n"
                            "Data di katalog, tabel produk, dan file gambar terkait telah dihapus.",
                        )
            else:
                await answer_telegram_callback(
                    callback_id,
                    result.get("message", "Approval produk gagal."),
                )
            return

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

            if decision == "approved" and result.get("job_id"):
                asyncio.create_task(
                    _auto_publish_after_approval(
                        chat_id=chat_id,
                        job_id=str(result["job_id"]),
                    )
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
