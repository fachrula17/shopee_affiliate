
import asyncio
import html
import os
import traceback
from uuid import UUID

import httpx
from dotenv import load_dotenv

from app.integrations.approval_service import (
    process_approval,
    process_product_approval,
)
from app.integrations.telegram_service import (
    answer_telegram_callback,
    edit_telegram_message,
    send_telegram_message,
)
from app.integrations.facebook_publisher import publish_facebook_job
from app.integrations.threads_publisher import publish_threads_job
from app.services.database import db
from app.services.scheduler_service import process_waiting_products

load_dotenv()


def _get_api_url() -> str | None:
    token = os.getenv("TELEGRAM_BOT_TOKEN")
    return f"https://api.telegram.org/bot{token}" if token else None


BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
API_URL = _get_api_url()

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
                    f"Job ID: <code>{html.escape(str(job_id))}</code>\n"
                    f"Post: {html.escape(str(permalink))}"
                ),
            )
        elif platform == "facebook":
            pub_result = await asyncio.to_thread(publish_facebook_job, job_id)
            permalink = pub_result.get("permalink") or pub_result.get("platform_post_id")
            await send_telegram_message(
                chat_id=chat_id,
                message=(
                    "✅ <b>Auto-Publish Facebook Berhasil!</b>\n"
                    f"Job ID: <code>{html.escape(str(job_id))}</code>\n"
                    f"Post: {html.escape(str(permalink))}"
                ),
            )
        else:
            await send_telegram_message(
                chat_id=chat_id,
                message=(
                    f"ℹ️ <b>Konten {html.escape(platform.upper())} Disetujui</b>\n"
                    f"Job ID: <code>{html.escape(str(job_id))}</code>\n"
                    f"Auto-publish API untuk {html.escape(platform.upper())} belum terhubung; silakan gunakan halaman Approval untuk copy caption/gambar."
                ),
            )
    except Exception as exc:
        detail = getattr(exc, "detail", None) or str(exc)
        try:
            await send_telegram_message(
                chat_id=chat_id,
                message=(
                    "⚠️ <b>Auto-Publish Gagal</b>\n"
                    f"Job ID: <code>{html.escape(str(job_id))}</code>\n"
                    f"Detail: {html.escape(str(detail))}"
                ),
            )
        except Exception:
            pass


async def _safe_answer_callback(callback_id: str | None, text: str) -> bool:
    if not callback_id:
        return False
    try:
        await answer_telegram_callback(callback_id, text)
        return True
    except Exception as exc:
        print(f"[Telegram] Gagal menjawab callback ({callback_id}): {exc}")
        return False


async def _safe_edit_message(chat_id: str, message_id: int | None, text: str) -> None:
    if message_id is None:
        return
    try:
        await edit_telegram_message(chat_id, message_id, text)
    except Exception as exc:
        print(f"[Telegram] Gagal edit pesan ({message_id}): {exc}")


def _get_job_snapshot(job_id: str) -> dict | None:
    try:
        normalized_id = str(UUID(job_id))
    except (ValueError, TypeError):
        return None
    resp = (
        db()
        .table("publishing_jobs")
        .select("id, platform, status, platform_post_id")
        .eq("id", normalized_id)
        .limit(1)
        .execute()
    )
    return resp.data[0] if resp.data else None


async def process_callback(callback: dict, await_tasks: bool = False):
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
    print(f"[Telegram] Callback diterima: data={callback_data} user={user_id} chat={chat_id}")

    # Batasi ke chat pribadi yang sudah dikonfigurasi.
    if chat.get("type") != "private" or chat_id != allowed_chat_id:
        await _safe_answer_callback(
            callback_id,
            "Chat tidak diizinkan."
        )
        return

    answered = False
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
                    answered = await _safe_answer_callback(
                        callback_id,
                        "Produk disetujui! Masuk antrean waiting untuk Copywriter.",
                    )
                    await _safe_edit_message(
                        chat_id,
                        message_id,
                        f"✅ PRODUK DISETUJUI\n\n"
                        f"Produk: {product_name}\n"
                        "Status Produk: waiting → Copywriter & tim AI sedang memproses otomatis...",
                    )
                    if await_tasks:
                        await asyncio.to_thread(process_waiting_products, 1)
                    else:
                        asyncio.create_task(
                            asyncio.to_thread(process_waiting_products, 1)
                        )
                else:
                    product_name = result.get("product_name") or result.get("catalog_id")
                    answered = await _safe_answer_callback(
                        callback_id,
                        "Produk ditolak & datanya dihapus.",
                    )
                    await _safe_edit_message(
                        chat_id,
                        message_id,
                        f"❌ PRODUK DITOLAK & DIHAPUS\n"
                        f"Produk: {product_name}\n"
                        "Data di katalog, tabel produk, dan file gambar terkait telah dihapus.",
                    )
            else:
                answered = await _safe_answer_callback(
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

            answered = await _safe_answer_callback(
                callback_id,
                f"Konten {label}."
            )

            await _safe_edit_message(
                chat_id,
                message_id,
                f"📋 SHOPEE AFFILIATE OFFICE\n\n"
                f"Status: {label}\n"
                f"Job ID: {result.get('job_id')}"
            )

            if decision == "approved" and result.get("job_id"):
                if await_tasks:
                    await _auto_publish_after_approval(
                        chat_id=chat_id,
                        job_id=str(result["job_id"]),
                    )
                else:
                    asyncio.create_task(
                        _auto_publish_after_approval(
                            chat_id=chat_id,
                            job_id=str(result["job_id"]),
                        )
                    )
        else:
            # Recovery idempoten untuk retry webhook atau job yang sudah berstatus 'approved' tapi belum terpublikasi
            if callback_data.startswith("approve:"):
                raw_job_id = callback_data.split(":", 1)[1]
                snapshot = await asyncio.to_thread(_get_job_snapshot, raw_job_id)
                if snapshot:
                    snap_status = snapshot.get("status")
                    snap_platform = snapshot.get("platform")
                    if snap_status == "approved" and snap_platform in ("threads", "facebook"):
                        answered = await _safe_answer_callback(
                            callback_id,
                            "Konten sudah disetujui, melanjutkan auto-publish...",
                        )
                        await _safe_edit_message(
                            chat_id,
                            message_id,
                            f"📋 SHOPEE AFFILIATE OFFICE\n\n"
                            f"Status: DISETUJUI\n"
                            f"Job ID: {snapshot.get('id')}"
                        )
                        if await_tasks:
                            await _auto_publish_after_approval(
                                chat_id=chat_id,
                                job_id=str(snapshot["id"]),
                            )
                        else:
                            asyncio.create_task(
                                _auto_publish_after_approval(
                                    chat_id=chat_id,
                                    job_id=str(snapshot["id"]),
                                )
                            )
                        return
                    if snap_status == "publishing":
                        answered = await _safe_answer_callback(
                            callback_id,
                            "Konten sedang diproses untuk dipublikasikan.",
                        )
                        return
                    if snap_status == "published":
                        answered = await _safe_answer_callback(
                            callback_id,
                            "Konten ini sudah dipublikasikan.",
                        )
                        await _safe_edit_message(
                            chat_id,
                            message_id,
                            f"📋 SHOPEE AFFILIATE OFFICE\n\n"
                            f"Status: PUBLISHED\n"
                            f"Job ID: {snapshot.get('id')}"
                        )
                        return

            answered = await _safe_answer_callback(
                callback_id,
                result.get("message", "Approval gagal.")
            )

    except Exception as exc:
        print(f"[Telegram] Error memproses callback {callback_data}: {exc}")
        traceback.print_exc()
        if not answered:
            await _safe_answer_callback(
                callback_id,
                f"Gagal memproses approval: {str(exc)[:120]}"
            )


async def telegram_polling():
    api_url = _get_api_url()
    if not api_url:
        print("Telegram polling tidak aktif: token belum tersedia.")
        return

    print("[Telegram] Polling callback aktif...")
    offset = 0

    async with httpx.AsyncClient(timeout=35) as client:
        while True:
            try:
                response = await client.get(
                    f"{api_url}/getUpdates",
                    params={
                        "offset": offset,
                        "timeout": 25,
                        "allowed_updates": '["callback_query"]'
                    }
                )
                if response.status_code == 409:
                    print(
                        "[Telegram] 409 Conflict: ada instance lain yang sedang polling getUpdates "
                        "(misalnya Vercel atau terminal uvicorn lain) atau webhook sedang aktif. Menunggu 10 detik..."
                    )
                    await asyncio.sleep(10)
                    continue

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
