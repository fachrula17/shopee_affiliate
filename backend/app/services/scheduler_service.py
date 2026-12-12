import asyncio
import os
from datetime import datetime, timedelta, timezone
from uuid import UUID

from app.agents.manager_agent import create_agent_run
from app.agents.research_agent import select_daily_recommended_products
from app.integrations.telegram_service import (
    send_product_approval_message_sync,
    send_telegram_message,
)
from app.services.affiliate_catalog_service import select_catalog_batch
from app.services.orchestrator import (
    run_sequential_workflow,
    run_sequential_workflow_background,
)


WIB_TZ = timezone(timedelta(hours=7))
DEFAULT_SLOTS = ["08:00", "11:00", "19:00"]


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
    dari `affiliate_product_catalog` (rating 5, terjual > 100, ada komisi ekstra)
    dan mengirimkannya ke Telegram untuk approval user terlebih dahulu.
    Copywriter baru berjalan setelah user menyetujui produk di Telegram.
    """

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
    Loop scheduler 3 slot harian (08:00, 11:00, 19:00 WIB) untuk Research + Telegram Product Approval.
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
                chat_id = os.getenv("TELEGRAM_CHAT_ID")
                if chat_id and result.get("selected_count", 0) > 0:
                    await send_telegram_message(
                        chat_id=chat_id,
                        message=(
                            f"🕗 <b>Research Slot {active_slot} WIB</b>\n"
                            f"{result['selected_count']} produk rekomendasi dikirim untuk approval Anda."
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
