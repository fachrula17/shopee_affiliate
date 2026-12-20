import asyncio
import os
from datetime import datetime, timedelta, timezone
from uuid import UUID

from app.agents.manager_agent import create_agent_run
from app.agents.research_agent import select_daily_recommended_products
from app.agents.social_admin_agent import (
    is_within_active_hours,
    run_threads_social_admin_cycle,
)
from app.integrations.telegram_service import (
    send_product_approval_message_sync,
    send_telegram_message,
)
from app.integrations.facebook_publisher import publish_approved_facebook_jobs
from app.integrations.threads_publisher import publish_approved_threads_jobs
from app.services.affiliate_catalog_service import select_catalog_batch
from app.services.database import db
from app.services.product_image_finder import resolve_product_image_reference
from app.services.orchestrator import (
    run_sequential_workflow,
    run_sequential_workflow_background,
)


WIB_TZ = timezone(timedelta(hours=7))
DEFAULT_SLOTS = ["08:00", "12:00", "16:00", "18:00", "20:00"]


def get_configured_slots() -> list[str]:
    raw = os.getenv("DAILY_AUTOMATION_SLOTS", ",".join(DEFAULT_SLOTS))
    slots = [s.strip() for s in raw.split(",") if s.strip()]
    return slots or DEFAULT_SLOTS


def _resolve_active_slot(now_wib: datetime, slots: list[str]) -> str | None:
    current_hour = now_wib.hour
    for slot in slots:
        try:
            slot_hour = int(slot.split(":")[0])
        except ValueError:
            continue
        # Window 1 jam untuk setiap slot (misal 08:00 -> 08:00..08:59)
        if current_hour == slot_hour:
            return slot
    return None


def run_research_approval_slot(
    slot: str = "manual",
    max_products: int = 3,
) -> dict:
    """
    Menjalankan Research Agent untuk memilih maksimal `max_products` (3) produk
    dari `affiliate_product_catalog` (terjual paling banyak, komisi paling besar)
    dan mengirimkannya ke Telegram untuk approval user terlebih dahulu.
    Copywriter baru berjalan setelah user menyetujui produk di Telegram.
    """

    if slot == "auto":
        now_wib = datetime.now(WIB_TZ)
        slot = _resolve_active_slot(now_wib, get_configured_slots()) or now_wib.strftime("%H:00")

    batch = select_catalog_batch(slot=slot, limit=max_products)
    selected = batch.get("selected") or []

    if batch.get("already_processed"):
        return {
            "success": True,
            "status": "slot_already_processed",
            "slot": slot,
            "batch_date": batch.get("batch_date"),
            "selected_count": 0,
            "notifications_sent": 0,
            "items": [],
        }

    if not selected:
        return {
            "success": True,
            "status": "no_qualifying_products",
            "message": (
                "Tidak ada produk di affiliate_product_catalog berstatus 'available' "
                "yang memenuhi syarat (rating 5, terjual > 100, komisi ekstra)."
            ),
            "slot": slot,
            "selected_count": 0,
            "notifications_sent": 0,
            "items": [],
        }

    chat_id = os.getenv("TELEGRAM_CHAT_ID")
    notifications_sent = 0
    notification_errors = []

    # Pre-resolve image_url per link Shopee affiliate untuk 3 produk terpilih sebelum dikirim ke Telegram
    client = db()
    for item in selected:
        if not item.get("image_url"):
            try:
                ref = resolve_product_image_reference(
                    client=client,
                    product_id=item.get("imported_product_id"),
                    product_name=item.get("name") or "",
                    affiliate_url=item.get("affiliate_url"),
                    existing_image_url=None,
                    category=item.get("category"),
                    shop_name=item.get("shop_name"),
                    catalog_id=str(item["id"]) if item.get("id") else None,
                )
                if ref.get("image_url"):
                    item["image_url"] = ref["image_url"]
            except Exception as exc:
                print(f"Pre-resolve gambar slot gagal untuk '{item.get('name')}': {exc}")

    if chat_id:
        for item in selected:
            try:
                send_product_approval_message_sync(
                    chat_id=chat_id,
                    item=item,
                    slot=slot,
                )
                notifications_sent += 1
            except Exception as exc:
                notification_errors.append({
                    "catalog_id": str(item.get("id")),
                    "error": str(exc),
                })

    return {
        "success": True,
        "status": "pending_product_approval",
        "slot": slot,
        "batch_date": batch.get("batch_date"),
        "selected_count": len(selected),
        "notifications_sent": notifications_sent,
        "notification_errors": notification_errors,
        "items": selected,
    }


def run_daily_automation(
    max_products: int = 3,
    background: bool = False,
    background_tasks=None,
) -> dict:
    """
    Menjalankan automasi langsung dari tabel `products` (opsional / manual batch).
    """

    selected = select_daily_recommended_products(limit=max_products)

    if not selected:
        return {
            "success": True,
            "status": "no_qualifying_products",
            "message": (
                "Tidak ada produk baru di tabel products yang memenuhi kriteria harian "
                "(rating 5, terjual > 100, ada komisi) atau kuota hari ini sudah diproses."
            ),
            "selected_count": 0,
            "runs": [],
        }

    runs_summary = []

    for prod in selected:
        product_id = UUID(prod["id"])
        created = create_agent_run(product_id)
        run_id = UUID(created["run"]["id"])

        if background and background_tasks is not None:
            background_tasks.add_task(run_sequential_workflow_background, run_id)
            runs_summary.append({
                "product_id": str(product_id),
                "product_name": prod.get("name"),
                "run_id": str(run_id),
                "status": "running_background",
            })
        else:
            try:
                wf_result = run_sequential_workflow(run_id)
                runs_summary.append({
                    "product_id": str(product_id),
                    "product_name": prod.get("name"),
                    "run_id": str(run_id),
                    "status": wf_result.get("status"),
                })
            except Exception as exc:
                runs_summary.append({
                    "product_id": str(product_id),
                    "product_name": prod.get("name"),
                    "run_id": str(run_id),
                    "status": "failed",
                    "error": str(exc),
                })

    return {
        "success": True,
        "status": "triggered",
        "selected_count": len(selected),
        "runs": runs_summary,
    }


async def daily_automation_loop() -> None:
    """
    Loop scheduler 5 slot harian (08:00, 12:00, 16:00, 18:00, 20:00 WIB):
    1. Research memilih maks 3 produk dari katalog dan mengirim approval produk ke Telegram.
    2. Mempublish job Threads yang SUDAH berstatus 'approved' dari Telegram approval.
    Aktif jika ENABLE_DAILY_SCHEDULER=true.
    """

    slots = get_configured_slots()
    triggered_slots: set[tuple[str, str]] = set()

    while True:
        try:
            now_wib = datetime.now(WIB_TZ)
            today_str = now_wib.strftime("%Y-%m-%d")
            active_slot = _resolve_active_slot(now_wib, slots)

            if active_slot and (today_str, active_slot) not in triggered_slots:
                triggered_slots.add((today_str, active_slot))
                result = await asyncio.to_thread(
                    run_research_approval_slot,
                    active_slot,
                    3,
                )
                pub_result = await asyncio.to_thread(
                    publish_approved_threads_jobs,
                    10,
                )
                fb_pub_result = await asyncio.to_thread(
                    publish_approved_facebook_jobs,
                    10,
                )
                chat_id = os.getenv("TELEGRAM_CHAT_ID")
                if chat_id and result.get("selected_count", 0) > 0:
                    await send_telegram_message(
                        chat_id=chat_id,
                        message=(
                            f"🕗 <b>Slot {active_slot} WIB</b>\n"
                            f"{result['selected_count']} produk rekomendasi dikirim untuk approval Anda."
                        ),
                    )
                if chat_id and pub_result.get("published_count", 0) > 0:
                    await send_telegram_message(
                        chat_id=chat_id,
                        message=(
                            f"🚀 <b>Publish Slot {active_slot} WIB</b>\n"
                            f"{pub_result['published_count']} konten Threads yang sudah di-approve berhasil dipublikasikan."
                        ),
                    )
                if chat_id and fb_pub_result.get("published_count", 0) > 0:
                    await send_telegram_message(
                        chat_id=chat_id,
                        message=(
                            f"🚀 <b>Publish Facebook Slot {active_slot} WIB</b>\n"
                            f"{fb_pub_result['published_count']} konten Facebook yang sudah di-approve berhasil dipublikasikan."
                        ),
                    )

            # Bersihkan cache hari sebelumnya
            triggered_slots = {k for k in triggered_slots if k[0] == today_str}
            await asyncio.sleep(45)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            print(f"Daily scheduler error: {exc}")
            await asyncio.sleep(60)


def process_waiting_products(limit: int = 3) -> dict:
    """
    Worker otomatis yang mencari produk baru di tabel `products` dengan status='waiting',
    lalu langsung menjalankan Research -> Copywriter (mengubah status menjadi 'done')
    -> Design -> Video -> QA -> Publishing + Telegram Approval.
    """

    client = db()

    waiting_resp = (
        client.table("products")
        .select("id, name, status")
        .eq("status", "waiting")
        .order("created_at", desc=False)
        .limit(limit)
        .execute()
    )
    waiting_rows = waiting_resp.data or []

    if not waiting_rows:
        return {
            "success": True,
            "processed": 0,
            "runs": [],
        }

    runs_summary = []

    for prod in waiting_rows:
        product_id = prod["id"]

        claim_resp = (
            client.table("products")
            .update({"status": "processing"})
            .eq("id", product_id)
            .eq("status", "waiting")
            .execute()
        )
        if not claim_resp.data:
            continue

        run_id = None
        try:
            created = create_agent_run(UUID(str(product_id)))
            run_id = created["run"]["id"]
            wf_result = run_sequential_workflow(UUID(str(run_id)))
            runs_summary.append({
                "product_id": product_id,
                "product_name": prod.get("name"),
                "run_id": run_id,
                "status": wf_result.get("status"),
            })
        except Exception as exc:
            try:
                client.table("products").update({"status": "failed"}).eq("id", product_id).neq("status", "done").execute()
            except Exception:
                pass
            runs_summary.append({
                "product_id": product_id,
                "product_name": prod.get("name"),
                "run_id": run_id,
                "status": "failed",
                "error": str(exc),
            })

    return {
        "success": True,
        "processed": len(runs_summary),
        "runs": runs_summary,
    }


async def product_worker_loop() -> None:
    """
    Background worker yang memantau tabel `products` (status='waiting') secara otomatis
    tanpa perlu klik tombol Run AI manual. Aktif jika ENABLE_PRODUCT_WORKER=true.
    """

    interval = max(5, int(os.getenv("PRODUCT_WORKER_INTERVAL_SECONDS", "15")))

    while True:
        try:
            await asyncio.to_thread(process_waiting_products, 3)
            await asyncio.sleep(interval)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            print(f"Product worker loop error: {exc}")
            await asyncio.sleep(interval)


async def social_admin_loop() -> None:
    """
    Background worker untuk Admin Sosial Media Threads.
    Aktif Senin-Jumat 08:00-10:00, 12:00-13:00, 18:00-21:00 WIB & Sabtu-Minggu sampai 00:00 WIB.
    Jeda minimal antar komentar: 15 menit (default interval 900 detik).
    """
    interval = max(60, int(os.getenv("SOCIAL_ADMIN_INTERVAL_SECONDS", "900")))

    while True:
        try:
            if is_within_active_hours():
                await asyncio.to_thread(
                    run_threads_social_admin_cycle,
                    False,
                    2,
                    3,
                )
                await asyncio.sleep(interval)
            else:
                await asyncio.sleep(60)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            print(f"Social admin loop error: {exc}")
            await asyncio.sleep(60)
