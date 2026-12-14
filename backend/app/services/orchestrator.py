
import os
from uuid import UUID

from fastapi import HTTPException

from app.integrations.telegram_service import (
    send_approval_message_sync,
)
from app.services.database import db
from app.services.image_storage import BUCKET_NAME

from app.agents.research_agent import save_research_result
from app.agents.content_analyze_agent import (
    run_content_analyze_agent,
)
from app.agents.copywriter_agent import run_copywriter_agent
from app.agents.design_agent import run_design_agent
from app.agents.video_agent import run_video_agent
from app.agents.quality_agent import run_quality_agent
from app.agents.publishing_agent import run_publishing_agent


MAX_REVISION_ROUNDS = 3

# Agent hulu dan agent yang terdampak jika agent hulu direvisi.
DEPENDENTS = {
    "research": ("content_analyze",),
    "content_analyze": ("copywriter", "design", "video"),
    "copywriter": ("design", "video"),
    "design": ("video",),
    "video": (),
}

AGENT_ORDER = (
    "research",
    "content_analyze",
    "copywriter",
    "design",
    "video",
)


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


def _build_revision_plan(
    quality_data: dict,
    revision_round: int,
) -> dict:
    """Membuat rencana revisi berdasarkan keputusan Quality."""

    direct_targets = {}

    for target in quality_data.get("revision_targets", []):
        if not isinstance(target, dict):
            continue

        agent = target.get("agent")

        if agent not in AGENT_ORDER:
            continue

        direct_targets.setdefault(agent, []).append({
            "reason": target.get("reason", ""),
            "affected_sections": target.get(
                "affected_sections", []
            ),
        })

    scheduled = set(direct_targets)

    for agent in list(direct_targets):
        scheduled.update(_all_dependents(agent))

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
                "Jika dijalankan ulang karena perubahan agent hulu, "
                "sesuaikan output dengan hasil terbaru dan "
                "pertahankan bagian yang masih benar."
            ),
        }

    return plan


def _get_platform_strategy(
    client,
    run_id: UUID,
) -> dict:
    """Mengambil strategi platform dari Content Analyze."""

    response = (
        client.table("agent_tasks")
        .select("status,output_data")
        .eq("run_id", str(run_id))
        .eq("agent_name", "content_analyze")
        .limit(1)
        .execute()
    )

    if not response.data:
        raise RuntimeError(
            "Task Content Analyze tidak ditemukan."
        )

    task = response.data[0]

    if task.get("status") != "done":
        raise RuntimeError(
            "Content Analyze belum selesai."
        )

    output = task.get("output_data") or {}

    if isinstance(output, str):
        import json
        output = json.loads(output)

    strategy = output.get("platform_strategy")

    if not isinstance(strategy, dict):
        raise RuntimeError(
            "Strategi platform Content Analyze tidak valid."
        )

    return strategy


def _get_production_requirements(
    client,
    run_id: UUID,
) -> dict:
    """
    Menentukan apakah Design dan Video diperlukan
    berdasarkan strategi seluruh platform.
    """

    strategy = _get_platform_strategy(
        client,
        run_id,
    )

    design_platforms = []
    video_platforms = []

    for platform, plan in strategy.items():
        if not isinstance(plan, dict):
            continue

        content_format = str(
            plan.get("content_format") or "text"
        ).lower()

        if content_format in {
            "image",
            "carousel",
            "video_design",
        }:
            design_platforms.append(platform)

        if content_format in {
            "video",
            "video_design",
        }:
            video_platforms.append(platform)

    return {
        "design_required": bool(design_platforms),
        "video_required": bool(video_platforms),
        "design_platforms": design_platforms,
        "video_platforms": video_platforms,
    }


def _set_task_skipped(
    client,
    run_id: UUID,
    agent_name: str,
    reason: str,
) -> dict:
    """Menandai task sebagai skipped jika tidak dibutuhkan."""

    response = (
        client.table("agent_tasks")
        .update({
            "status": "skipped",
            "output_data": {
                "reason": reason,
            },
            "error_message": None,
        })
        .eq("run_id", str(run_id))
        .eq("agent_name", agent_name)
        .execute()
    )

    return {
        "agent_name": agent_name,
        "status": "skipped",
        "output_data": {
            "reason": reason,
        },
    }


def _should_run_agent(
    client,
    run_id: UUID,
    agent_name: str,
) -> tuple[bool, str]:
    """Memeriksa apakah Design atau Video diperlukan."""

    requirements = _get_production_requirements(
        client,
        run_id,
    )

    if agent_name == "design":
        if not requirements["design_required"]:
            return (
                False,
                "Tidak ada platform yang membutuhkan desain visual.",
            )

    if agent_name == "video":
        if not requirements["video_required"]:
            return (
                False,
                "Tidak ada platform yang membutuhkan video.",
            )

    return True, ""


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

    if agent_name == "content_analyze":
        return run_content_analyze_agent(
            run_id=run_id,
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


def _execute_agent(
    client,
    agent_name: str,
    run_id: UUID,
    product_id: UUID,
    context: dict,
) -> dict:
    """
    Menjalankan agent dengan mempertimbangkan
    kebutuhan produksi berdasarkan Content Analyze.
    """

    if agent_name in ("design", "video"):
        should_run, reason = _should_run_agent(
            client,
            run_id,
            agent_name,
        )

        if not should_run:
            return _set_task_skipped(
                client,
                run_id,
                agent_name,
                reason,
            )

    # Jika sebelumnya skipped dan sekarang dibutuhkan
    # akibat revisi strategi, aktifkan kembali task.
    (
        client.table("agent_tasks")
        .update({
            "status": "queued",
            "error_message": None,
        })
        .eq("run_id", str(run_id))
        .eq("agent_name", agent_name)
        .eq("status", "skipped")
        .execute()
    )

    return _run_agent(
        agent_name,
        run_id,
        product_id,
        context,
    )


def _get_video_signed_url(
    client,
    run_id: UUID,
) -> str | None:
    """Membuat signed URL video untuk Telegram."""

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

    video_path = (
        output.get("video_path")
        or output.get("video_storage_path")
        or output.get("storage_path")
    )

    if not video_path:
        print("Path video tidak ditemukan.")
        return None

    bucket_name = (
        output.get("video_bucket")
        or BUCKET_NAME
    )

    storage = client.storage.from_(bucket_name)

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
        print("Signed URL video tidak tersedia.")
        return None

    return video_url


def run_sequential_workflow(run_id: UUID) -> dict:
    """
    Workflow:
    Research
    -> Content Analyze
    -> Copywriter
    -> Design (conditional)
    -> Video (conditional)
    -> Quality
    -> Auto Revision
    -> Publishing
    -> Telegram Approval
    """

    client = db()

    try:
        # ==============================================
        # 1. VALIDASI AGENT RUN
        # ==============================================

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
                "Workflow hanya bisa dimulai dari status queued."
            )

        product_id = UUID(run["product_id"])

        # ==============================================
        # 2. VALIDASI TASK
        # ==============================================

        task_response = (
            client.table("agent_tasks")
            .select("*")
            .eq("run_id", str(run_id))
            .execute()
        )

        tasks = task_response.data or []

        required_agents = (
            "research",
            "content_analyze",
            "copywriter",
            "design",
            "video",
            "quality",
            "publishing",
        )

        task_by_agent = {
            item["agent_name"]: item
            for item in tasks
        }

        for agent_name in required_agents:
            task = task_by_agent.get(agent_name)

            if not task:
                raise RuntimeError(
                    f"Task {agent_name} tidak ditemukan. "
                    "Buat run baru menggunakan manager_agent.py terbaru."
                )

            if task.get("status") != "queued":
                raise RuntimeError(
                    f"Task {agent_name} harus berstatus queued."
                )

        results = []
        revision_history = []

        client.table("agent_runs").update({
            "status": "running",
            "current_agent": "research",
        }).eq("id", str(run_id)).execute()

        # ==============================================
        # 3. AGENT PRODUKSI
        # ==============================================

        for agent_name in AGENT_ORDER:
            client.table("agent_runs").update({
                "current_agent": agent_name,
            }).eq("id", str(run_id)).execute()

            result = _execute_agent(
                client=client,
                agent_name=agent_name,
                run_id=run_id,
                product_id=product_id,
                context={},
            )

            results.append(result)

        # ==============================================
        # 4. QUALITY CHECK DAN AUTO REVISION
        # ==============================================

        approved = False
        quality_data = None

        for qa_attempt in range(MAX_REVISION_ROUNDS + 1):

            client.table("agent_runs").update({
                "current_agent": "quality",
            }).eq("id", str(run_id)).execute()

            quality_result = run_quality_agent(run_id)

            results.append(quality_result)

            quality_data = quality_result.get(
                "output_data",
                {},
            )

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

            if not plan:
                print(
                    "Quality meminta revisi tetapi tidak ada "
                    "revision_targets yang valid."
                )
                break

            revision_history.append({
                "revision_round": revision_round,
                "quality_summary": quality_data.get(
                    "summary", ""
                ),
                "revision_targets": quality_data.get(
                    "revision_targets", []
                ),
                "agents_reexecuted": list(plan.keys()),
            })

            for agent_name, context in plan.items():

                client.table("agent_runs").update({
                    "current_agent": agent_name,
                }).eq("id", str(run_id)).execute()

                result = _execute_agent(
                    client=client,
                    agent_name=agent_name,
                    run_id=run_id,
                    product_id=product_id,
                    context=context,
                )

                results.append(result)

        # ==============================================
        # 5. QUALITY BELUM APPROVED
        # ==============================================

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

        # ==============================================
        # 6. PUBLISHING SETELAH QUALITY APPROVED
        # ==============================================

        client.table("agent_runs").update({
            "current_agent": "publishing",
        }).eq("id", str(run_id)).execute()

        publishing_result = run_publishing_agent(run_id)

        results.append(publishing_result)

        # ==============================================
        # 7. TELEGRAM APPROVAL
        # ==============================================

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
                    product_name = prod_resp.data[0].get(
                        "name"
                    )

            except Exception as exc:
                print(
                    f"Gagal mengambil nama produk: {exc}"
                )

            # Video hanya disiapkan jika task benar-benar done.
            video_url = None

            try:
                video_url = _get_video_signed_url(
                    client,
                    run_id,
                )

            except Exception as exc:
                notification_errors.append({
                    "type": "video_preview",
                    "error": str(exc),
                })

                print(
                    f"Gagal membuat signed URL video: {exc}"
                )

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

                except Exception as exc:
                    notification_errors.append({
                        "job_id": str(job["id"]),
                        "error": str(exc),
                    })

                    print(
                        f"Gagal mengirim Telegram untuk "
                        f"job {job['id']}: {exc}"
                    )

        # ==============================================
        # 8. HASIL AKHIR
        # ==============================================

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
            .select(
                "id, name, category, price, affiliate_url"
            )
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

    for task in tasks_resp.data or []:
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

    # ==============================================
    # IMAGE ASSETS SIGNED URL
    # ==============================================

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

    # ==============================================
    # VIDEO SIGNED URL
    # ==============================================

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

    # ==============================================
    # PUBLISHING JOBS
    # ==============================================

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
