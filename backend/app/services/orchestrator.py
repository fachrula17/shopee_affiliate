import os
from uuid import UUID

from fastapi import HTTPException

from app.integrations.telegram_service import send_approval_message_sync
from app.services.database import db
from app.services.image_storage import BUCKET_NAME
from app.agents.research_agent import save_research_result
from app.agents.copywriter_agent import run_copywriter_agent
from app.agents.design_agent import run_design_agent
from app.agents.video_agent import run_video_agent
from app.agents.quality_agent import run_quality_agent
from app.agents.publishing_agent import run_publishing_agent


def run_sequential_workflow(run_id: UUID) -> dict:
    """
    Menjalankan seluruh agent secara berurutan.
    """

    client = db()

    try:
        # 1. Validasi agent run
        run_response = (
            client.table("agent_runs")
            .select("*")
            .eq("id", str(run_id))
            .limit(1)
            .execute()
        )

        if not run_response.data:
            raise RuntimeError("Agent run tidak ditemukan.")

        run = run_response.data[0]

        if run["status"] != "queued":
            raise RuntimeError(
                "Workflow hanya bisa dimulai dari status queued. "
                "Buat run baru untuk pengujian."
            )

        product_id = UUID(run["product_id"])

        # 2. Validasi semua task masih queued
        task_response = (
            client.table("agent_tasks")
            .select("*")
            .eq("run_id", str(run_id))
            .execute()
        )

        tasks = task_response.data or []

        required_agents = [
            "research",
            "copywriter",
            "design",
            "video",
            "quality",
            "publishing"
        ]

        for agent_name in required_agents:
            task = next(
                (
                    item for item in tasks
                    if item["agent_name"] == agent_name
                ),
                None
            )

            if not task or task["status"] != "queued":
                raise RuntimeError(
                    f"Task {agent_name} tidak tersedia "
                    "atau sudah pernah dijalankan."
                )

        results = []

        client.table("agent_runs").update({
            "status": "running",
            "current_agent": "research"
        }).eq("id", str(run_id)).execute()

        # 3. Research
        result = save_research_result(
            run_id=run_id,
            product_id=product_id
        )
        results.append(result)

        # 4. Copywriter
        result = run_copywriter_agent(run_id)
        results.append(result)

        # 5. Design
        result = run_design_agent(run_id)
        results.append(result)

        # 6. Video
        result = run_video_agent(run_id)
        results.append(result)

        # 7. Quality
        quality_result = run_quality_agent(run_id)
        results.append(quality_result)

        quality_data = quality_result["output_data"]

        # 8. Hentikan workflow jika perlu revisi
        if quality_data.get("decision") != "approved":

            publishing_task = next(
                item for item in tasks
                if item["agent_name"] == "publishing"
            )

            client.table("agent_tasks").update({
                "status": "skipped",
                "output_data": {
                    "reason": "Quality Agent meminta revisi."
                }
            }).eq("id", publishing_task["id"]).execute()

            client.table("agent_runs").update({
                "status": "rejected",
                "current_agent": "quality",
                "final_output": {
                    "decision": "needs_revision",
                    "quality_result": quality_data
                }
            }).eq("id", str(run_id)).execute()

            return {
                "run_id": str(run_id),
                "status": "needs_revision",
                "results": results
            }

        # 9. Publishing
        
        result = run_publishing_agent(run_id)
        results.append(result)

        # Kirim notifikasi approval Telegram
        chat_id = os.getenv("TELEGRAM_CHAT_ID")
        notifications_sent = 0
        notification_errors = []

        if chat_id:
            product_name = None
            try:
                prod_resp = (
                    client.table("products")
                    .select("name")
                    .eq("id", str(product_id))
                    .limit(1)
                    .execute()
                )
                if prod_resp.data:
                    product_name = prod_resp.data[0].get("name")
            except Exception:
                product_name = None

            jobs_response = (
                client.table("publishing_jobs")
                .select("*")
                .eq("run_id", str(run_id))
                .eq("status", "pending_approval")
                .execute()
            )

            jobs = jobs_response.data or []

            for job in jobs:
                try:
                    send_approval_message_sync(
                        chat_id=chat_id,
                        job=job,
                        product_name=product_name,
                    )
                    notifications_sent += 1

                except Exception as notification_error:
                    notification_errors.append({
                        "job_id": str(job["id"]),
                        "error": str(notification_error)
                    })

        return {
            "run_id": str(run_id),
            "status": "waiting_approval",
            "results": results,
            "telegram_notifications": notifications_sent,
            "telegram_notification_errors": notification_errors
        }


    except Exception as e:
        client.table("agent_runs").update({
            "status": "failed",
            "final_output": {
                "error": str(e)
            }
        }).eq("id", str(run_id)).execute()

        raise RuntimeError(
            f"Sequential workflow gagal: {str(e)}"
        ) from e


def run_sequential_workflow_background(run_id: UUID) -> None:
    try:
        run_sequential_workflow(run_id)
    except Exception as exc:
        print(f"Background workflow error ({run_id}): {exc}")


def list_agent_runs(limit: int = 20) -> list[dict]:
    client = db()
    runs_resp = (
        client.table("agent_runs")
        .select("*")
        .order("created_at", desc=True)
        .limit(limit)
        .execute()
    )
    runs = runs_resp.data or []
    if not runs:
        return []

    run_ids = [r["id"] for r in runs]
    product_ids = list({r["product_id"] for r in runs if r.get("product_id")})

    products_by_id = {}
    if product_ids:
        prod_resp = (
            client.table("products")
            .select("id, name, category, price, affiliate_url")
            .in_("id", product_ids)
            .execute()
        )
        products_by_id = {p["id"]: p for p in (prod_resp.data or [])}

    tasks_resp = (
        client.table("agent_tasks")
        .select("id, run_id, agent_name, sequence, status, error_message, started_at, completed_at")
        .in_("run_id", run_ids)
        .order("sequence")
        .execute()
    )
    tasks_by_run: dict[str, list[dict]] = {}
    for task in (tasks_resp.data or []):
        tasks_by_run.setdefault(task["run_id"], []).append(task)

    enriched = []
    for run in runs:
        enriched.append({
            **run,
            "product": products_by_id.get(run.get("product_id")),
            "tasks": tasks_by_run.get(run["id"], []),
        })
    return enriched


def get_agent_run_detail(run_id: UUID) -> dict:
    client = db()

    run_resp = (
        client.table("agent_runs")
        .select("*")
        .eq("id", str(run_id))
        .limit(1)
        .execute()
    )
    if not run_resp.data:
        raise HTTPException(status_code=404, detail="Agent run tidak ditemukan.")

    run = run_resp.data[0]

    product = None
    if run.get("product_id"):
        prod_resp = (
            client.table("products")
            .select("*")
            .eq("id", run["product_id"])
            .limit(1)
            .execute()
        )
        if prod_resp.data:
            product = prod_resp.data[0]

    tasks_resp = (
        client.table("agent_tasks")
        .select("*")
        .eq("run_id", str(run_id))
        .order("sequence")
        .execute()
    )
    tasks = tasks_resp.data or []

    assets_resp = (
        client.table("image_assets")
        .select("*")
        .eq("run_id", str(run_id))
        .execute()
    )
    assets = assets_resp.data or []
    storage = client.storage.from_(BUCKET_NAME)
    for asset in assets:
        asset["image_url"] = None
        if asset.get("image_path"):
            try:
                signed = storage.create_signed_url(asset["image_path"], 3600)
                asset["image_url"] = signed.get("signedURL") or signed.get("signed_url")
            except Exception:
                asset["image_url"] = None

    jobs_resp = (
        client.table("publishing_jobs")
        .select("*")
        .eq("run_id", str(run_id))
        .order("created_at")
        .execute()
    )

    return {
        "run": run,
        "product": product,
        "tasks": tasks,
        "image_assets": assets,
        "publishing_jobs": jobs_resp.data or [],
    }
