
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


MAX_REVISION_ROUNDS = 3

DEPENDENTS = {
    "research": ("copywriter", "design", "video"),
    "copywriter": ("design", "video"),
    "design": ("video",),
    "video": (),
}

AGENT_ORDER = ("research", "copywriter", "design", "video")


def _build_revision_plan(
    quality_data: dict,
    revision_round: int,
) -> dict:
    """Membuat rencana revisi dan memasukkan agent hilir yang terdampak."""

    direct_targets = {}

    for target in quality_data.get("revision_targets", []):
        agent = target["agent"]

        direct_targets.setdefault(agent, []).append({
            "reason": target["reason"],
            "affected_sections": target.get("affected_sections", []),
        })

    scheduled = set(direct_targets)
    changed_upstream = set(direct_targets)

    for agent in AGENT_ORDER:
        if agent in changed_upstream:
            for dependent in DEPENDENTS[agent]:
                scheduled.add(dependent)

    plan = {}

    for agent in AGENT_ORDER:
        if agent not in scheduled:
            continue

        direct = direct_targets.get(agent, [])

        upstream = [
            source
            for source in AGENT_ORDER
            if source in direct_targets
            and agent in _all_dependents(source)
        ]

        plan[agent] = {
            "revision_round": revision_round,
            "requested_by_quality": direct,
            "upstream_agents_revised": upstream,
            "instruction": (
                "Perbaiki masalah yang ditentukan Quality Agent. "
                "Jika agent ini dijalankan ulang karena perubahan agent hulu, "
                "perbarui output agar konsisten dengan hasil terbaru dan "
                "pertahankan bagian yang masih benar."
            ),
        }

    return plan


def _all_dependents(agent: str) -> set[str]:
    result = set()
    pending = list(DEPENDENTS.get(agent, ()))

    while pending:
        item = pending.pop()

        if item in result:
            continue

        result.add(item)
        pending.extend(DEPENDENTS.get(item, ()))

    return result


def _run_agent(
    agent_name: str,
    run_id: UUID,
    product_id: UUID,
    context: dict,
) -> dict:

    if agent_name == "research":
        return save_research_result(
            run_id=run_id,
            product_id=product_id,
            revision_context=context,
        )

    if agent_name == "copywriter":
        return run_copywriter_agent(
            run_id,
            revision_context=context,
        )

    if agent_name == "design":
        return run_design_agent(
            run_id,
            revision_context=context,
        )

    if agent_name == "video":
        return run_video_agent(
            run_id,
            revision_context=context,
        )

    raise RuntimeError(
        f"Agent tidak dikenal: {agent_name}"
    )


def _get_video_signed_url(
    client,
    run_id: UUID,
) -> str | None:
    """
    Mengambil hasil Video Agent dan membuat signed URL
    agar Telegram dapat mengakses video dari private bucket.
    """

    response = (
        client.table("agent_tasks")
        .select("output_data,status")
        .eq("run_id", str(run_id))
        .eq("agent_name", "video")
        .limit(1)
        .execute()
    )

    if not response.data:
        print("Video Agent task tidak ditemukan.")
        return None

    task = response.data[0]

    if task.get("status") != "done":
        print("Video Agent belum selesai.")
        return None

    output = task.get("output_data") or {}

    if not output.get("video_rendered"):
        print("Video belum berhasil dirender.")
        return None

    # Mendukung beberapa nama field path untuk kompatibilitas.
    video_path = (
        output.get("video_path")
        or output.get("video_storage_path")
        or output.get("storage_path")
    )

    if not video_path:
        print("Path video tidak ditemukan di output_data.")
        return None

    bucket_name = (
        output.get("video_bucket")
        or BUCKET_NAME
    )

    storage = client.storage.from_(bucket_name)

    # Signed URL berlaku 1 jam.
    signed = storage.create_signed_url(
        video_path,
        3600,
    )

    video_url = (
        signed.get("signedURL")
        or signed.get("signed_url")
        or signed.get("signedUrl")
    )

    if not video_url:
        print("Supabase tidak mengembalikan signed URL.")
        return None

    return video_url


def run_sequential_workflow(run_id: UUID) -> dict:
    """
    Menjalankan workflow:
    Research -> Copywriter -> Design -> Video -> Quality
    -> revisi otomatis -> Publishing -> Telegram Approval.
    """

    client = db()

    try:
        run_response = (
            client.table("agent_runs")
            .select("*")
            .eq("id", str(run_id))
            .limit(1)
            .execute()
        )

        if not run_response.data:
            raise RuntimeError(
                "Agent run tidak ditemukan."
            )

        run = run_response.data[0]

        if run["status"] != "queued":
            raise RuntimeError(
                "Workflow hanya bisa dimulai dari status queued. "
                "Buat run baru untuk pengujian."
            )

        product_id = UUID(run["product_id"])

        task_response = (
            client.table("agent_tasks")
            .select("*")
            .eq("run_id", str(run_id))
            .execute()
        )

        tasks = task_response.data or []

        required_agents = (
            "research",
            "copywriter",
            "design",
            "video",
            "quality",
            "publishing",
        )

        for agent_name in required_agents:
            task = next(
                (
                    item
                    for item in tasks
                    if item.get("agent_name") == agent_name
                ),
                None,
            )

            if not task or task.get("status") != "queued":
                raise RuntimeError(
                    f"Task {agent_name} tidak tersedia "
                    "atau bukan berstatus queued."
                )

        task_by_agent = {
            item["agent_name"]: item
            for item in tasks
        }

        results = []
        revision_history = []

        client.table("agent_runs").update({
            "status": "running",
            "current_agent": "research",
        }).eq("id", str(run_id)).execute()

        # ==================================================
        # 1. JALANKAN AGENT PRODUKSI
        # ==================================================

        for agent_name in AGENT_ORDER:
            client.table("agent_runs").update({
                "current_agent": agent_name,
            }).eq("id", str(run_id)).execute()

            result = _run_agent(
                agent_name,
                run_id,
                product_id,
                context={},
            )

            results.append(result)

        # ==================================================
        # 2. QUALITY CHECK DAN AUTO REVISION
        # ==================================================

        approved = False
        quality_data = None

        for qa_attempt in range(MAX_REVISION_ROUNDS + 1):

            client.table("agent_runs").update({
                "current_agent": "quality",
            }).eq("id", str(run_id)).execute()

            quality_result = run_quality_agent(run_id)

            results.append(quality_result)

            quality_data = quality_result["output_data"]

            if quality_data.get("decision") == "approved":
                approved = True
                break

            if qa_attempt >= MAX_REVISION_ROUNDS:
                break

            revision_round = qa_attempt + 1

            plan = _build_revision_plan(
                quality_data,
                revision_round,
            )

            revision_history.append({
                "revision_round": revision_round,
                "quality_summary": quality_data.get("summary", ""),
                "revision_targets": quality_data.get(
                    "revision_targets",
                    [],
                ),
                "agents_reexecuted": list(plan.keys()),
            })

            for agent_name, context in plan.items():

                client.table("agent_runs").update({
                    "current_agent": agent_name,
                }).eq("id", str(run_id)).execute()

                result = _run_agent(
                    agent_name,
                    run_id,
                    product_id,
                    context=context,
                )

                results.append(result)

        # ==================================================
        # 3. JIKA QUALITY BELUM APPROVED
        # ==================================================

        if not approved:

            publishing_task = task_by_agent["publishing"]

            client.table("agent_tasks").update({
                "status": "skipped",
                "error_message": None,
                "output_data": {
                    "reason": (
                        "Quality Agent belum menyetujui hasil "
                        "setelah batas revisi otomatis."
                    ),
                },
            }).eq("id", publishing_task["id"]).execute()

            final_output = {
                "decision": "needs_revision",
                "quality_result": quality_data,
                "revision_history": revision_history,
                "max_revision_rounds": MAX_REVISION_ROUNDS,
            }

            client.table("agent_runs").update({
                "status": "rejected",
                "current_agent": "quality",
                "final_output": final_output,
            }).eq("id", str(run_id)).execute()

            return {
                "run_id": str(run_id),
                "status": "needs_revision",
                "results": results,
                "revision_history": revision_history,
            }

        # ==================================================
        # 4. PUBLISHING SETELAH QUALITY APPROVED
        # ==================================================

        client.table("agent_runs").update({
            "current_agent": "publishing",
        }).eq("id", str(run_id)).execute()

        publishing_result = run_publishing_agent(run_id)

        results.append(publishing_result)

        # ==================================================
        # 5. TELEGRAM APPROVAL + VIDEO PREVIEW
        # ==================================================

        chat_id = os.getenv("TELEGRAM_CHAT_ID")

        notifications_sent = 0
        notification_errors = []

        if chat_id:

            # Ambil nama produk.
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

            except Exception as exc:
                print(
                    f"Gagal mengambil nama produk: {exc}"
                )

            # Ambil signed URL video.
            video_url = None

            try:
                video_url = _get_video_signed_url(
                    client,
                    run_id,
                )

                if video_url:
                    print(
                        "Video preview berhasil disiapkan untuk Telegram."
                    )
                else:
                    print(
                        "Video preview tidak tersedia. "
                        "Telegram akan mengirim approval teks."
                    )

            except Exception as video_error:
                notification_errors.append({
                    "type": "video_preview",
                    "error": str(video_error),
                })

                print(
                    f"Gagal membuat signed URL video: {video_error}"
                )

            # Ambil publishing jobs yang menunggu approval.
            jobs_response = (
                client.table("publishing_jobs")
                .select("*")
                .eq("run_id", str(run_id))
                .eq("status", "pending_approval")
                .execute()
            )

            for job in jobs_response.data or []:

                try:
                    send_approval_message_sync(
                        chat_id=chat_id,
                        job=job,
                        product_name=product_name,
                        video_url=video_url,
                    )

                    notifications_sent += 1

                except Exception as notification_error:

                    notification_errors.append({
                        "job_id": str(job["id"]),
                        "error": str(notification_error),
                    })

                    print(
                        f"Gagal mengirim Telegram untuk job "
                        f"{job['id']}: {notification_error}"
                    )

        # ==================================================
        # 6. HASIL AKHIR
        # ==================================================

        return {
            "run_id": str(run_id),
            "status": "waiting_approval",
            "results": results,
            "revision_history": revision_history,
            "telegram_notifications": notifications_sent,
            "telegram_notification_errors": notification_errors,
        }

    except Exception as e:

        client.table("agent_runs").update({
            "status": "failed",
            "final_output": {
                "error": str(e),
            },
        }).eq("id", str(run_id)).execute()

        raise RuntimeError(
            f"Sequential workflow gagal: {str(e)}"
        ) from e


def run_sequential_workflow_background(
    run_id: UUID,
) -> None:

    try:
        run_sequential_workflow(run_id)

    except Exception as exc:
        print(
            f"Background workflow error ({run_id}): {exc}"
        )


def list_agent_runs(
    limit: int = 20,
) -> list[dict]:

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

    product_ids = list({
        r["product_id"]
        for r in runs
        if r.get("product_id")
    })

    products_by_id = {}

    if product_ids:

        prod_resp = (
            client.table("products")
            .select("id, name, category, price, affiliate_url")
            .in_("id", product_ids)
            .execute()
        )

        products_by_id = {
            p["id"]: p
            for p in (prod_resp.data or [])
        }

    tasks_resp = (
        client.table("agent_tasks")
        .select(
            "id, run_id, agent_name, sequence, status, "
            "error_message, started_at, completed_at"
        )
        .in_("run_id", run_ids)
        .order("sequence")
        .execute()
    )

    tasks_by_run: dict[str, list[dict]] = {}

    for task in (tasks_resp.data or []):

        tasks_by_run.setdefault(
            task["run_id"],
            [],
        ).append(task)

    return [
        {
            **run,
            "product": products_by_id.get(
                run.get("product_id")
            ),
            "tasks": tasks_by_run.get(
                run["id"],
                [],
            ),
        }
        for run in runs
    ]


def get_agent_run_detail(
    run_id: UUID,
) -> dict:

    client = db()

    run_resp = (
        client.table("agent_runs")
        .select("*")
        .eq("id", str(run_id))
        .limit(1)
        .execute()
    )

    if not run_resp.data:
        raise HTTPException(
            status_code=404,
            detail="Agent run tidak ditemukan.",
        )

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

    # ==================================================
    # IMAGE ASSETS SIGNED URL
    # ==================================================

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
                signed = storage.create_signed_url(
                    asset["image_path"],
                    3600,
                )

                asset["image_url"] = (
                    signed.get("signedURL")
                    or signed.get("signed_url")
                )

            except Exception:
                asset["image_url"] = None

    # ==================================================
    # VIDEO SIGNED URL UNTUK DETAIL RUN
    # ==================================================

    video_url = None

    try:
        video_url = _get_video_signed_url(
            client,
            run_id,
        )

    except Exception as exc:
        print(
            f"Gagal membuat signed URL video detail: {exc}"
        )

    # ==================================================
    # PUBLISHING JOBS
    # ==================================================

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
        "video_url": video_url,
        "publishing_jobs": jobs_resp.data or [],
    }
