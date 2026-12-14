
import os
import json
import time
import random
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


MAX_AGENT_ATTEMPTS = 3
MAX_REVISION_ROUNDS = 3

AGENT_ORDER = (
    "research",
    "content_analyze",
    "copywriter",
    "design",
    "video",
)

DEPENDENTS = {
    "research": ("content_analyze",),
    "content_analyze": ("copywriter", "design", "video"),
    "copywriter": ("design", "video"),
    "design": ("video",),
    "video": (),
}


def _parse_output(value):
    if isinstance(value, str):
        try:
            return json.loads(value)
        except Exception:
            return {}
    return value if isinstance(value, dict) else {}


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


def _get_platform_strategy(client, run_id: UUID) -> dict:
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

    output = _parse_output(task.get("output_data"))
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
    strategy = _get_platform_strategy(client, run_id)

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


def _get_task(
    client,
    run_id: UUID,
    agent_name: str,
) -> dict | None:
    response = (
        client.table("agent_tasks")
        .select("*")
        .eq("run_id", str(run_id))
        .eq("agent_name", agent_name)
        .limit(1)
        .execute()
    )

    return response.data[0] if response.data else None


def _set_task_skipped(
    client,
    run_id: UUID,
    agent_name: str,
    reason: str,
) -> dict:
    output = {"reason": reason}

    response = (
        client.table("agent_tasks")
        .update({
            "status": "skipped",
            "output_data": output,
            "error_message": None,
        })
        .eq("run_id", str(run_id))
        .eq("agent_name", agent_name)
        .execute()
    )

    return {
        "agent_name": agent_name,
        "status": "skipped",
        "output_data": output,
    }


def _should_run_agent(
    client,
    run_id: UUID,
    agent_name: str,
) -> tuple[bool, str]:
    requirements = _get_production_requirements(
        client,
        run_id,
    )

    if (
        agent_name == "design"
        and not requirements["design_required"]
    ):
        return (
            False,
            "Tidak ada platform yang membutuhkan desain visual.",
        )

    if (
        agent_name == "video"
        and not requirements["video_required"]
    ):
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

    task = _get_task(
        client,
        run_id,
        agent_name,
    )

    if not task:
        raise RuntimeError(
            f"Task {agent_name} tidak ditemukan."
        )

    status = task.get("status")

    # Task selesai tidak perlu dijalankan lagi.
    if status == "done":
        return {
            "agent_name": agent_name,
            "status": "done",
            "output_data": _parse_output(
                task.get("output_data")
            ),
            "reused_existing_result": True,
        }

    if status == "skipped":
        return {
            "agent_name": agent_name,
            "status": "skipped",
            "output_data": _parse_output(
                task.get("output_data")
            ),
        }

    last_error = None

    for attempt in range(1, MAX_AGENT_ATTEMPTS + 1):
        try:
            client.table("agent_tasks").update({
                "status": "queued",
                "error_message": None,
            }).eq("id", task["id"]).execute()

            client.table("agent_runs").update({
                "status": "running",
                "current_agent": agent_name,
            }).eq("id", str(run_id)).execute()

            result = _run_agent(
                agent_name,
                run_id,
                product_id,
                context,
            )

            # Agent wajib menghasilkan status done
            # agar orchestrator tidak menganggap gagal sebagai sukses.
            updated_task = _get_task(
                client,
                run_id,
                agent_name,
            )

            if (
                updated_task
                and updated_task.get("status") in {
                    "done",
                    "skipped",
                }
            ):
                return result or {
                    "agent_name": agent_name,
                    "status": updated_task["status"],
                    "output_data": _parse_output(
                        updated_task.get("output_data")
                    ),
                }

            raise RuntimeError(
                f"Agent {agent_name} selesai dipanggil "
                "tetapi status task belum done."
            )

        except Exception as exc:
            last_error = str(exc)

            print(
                f"[RETRY] {agent_name}: "
                f"percobaan {attempt}/{MAX_AGENT_ATTEMPTS} "
                f"gagal: {last_error}"
            )

            if attempt < MAX_AGENT_ATTEMPTS:
                time.sleep(
                    min(2 ** attempt + random.random(), 8)
                )

    # Semua percobaan gagal.
    task = _get_task(client, run_id, agent_name)

    client.table("agent_tasks").update({
        "status": "failed",
        "error_message": str(last_error)[:1000],
    }).eq("id", task["id"]).execute()

    raise RuntimeError(
        f"Agent {agent_name} gagal setelah "
        f"{MAX_AGENT_ATTEMPTS} percobaan: {last_error}"
    )


def _get_video_signed_url(
    client,
    run_id: UUID,
) -> str | None:
    task = _get_task(client, run_id, "video")

    if not task or task.get("status") != "done":
        return None

    output = _parse_output(task.get("output_data"))

    if not output.get("video_rendered"):
        return None

    video_path = (
        output.get("video_path")
        or output.get("video_storage_path")
        or output.get("storage_path")
    )

    if not video_path:
        return None

    bucket_name = output.get("video_bucket") or BUCKET_NAME

    signed = client.storage.from_(
        bucket_name
    ).create_signed_url(
        video_path,
        3600,
    )

    return (
        signed.get("signedURL")
        or signed.get("signed_url")
        or signed.get("signedUrl")
    )


def _send_telegram_approvals(
    client,
    run_id: UUID,
    product_id: UUID,
) -> dict:
    chat_id = os.getenv("TELEGRAM_CHAT_ID")

    if not chat_id:
        return {
            "sent": 0,
            "errors": [],
        }

    errors = []
    sent = 0

    product_name = None

    try:
        response = (
            client.table("products")
            .select("name")
            .eq("id", str(product_id))
            .limit(1)
            .execute()
        )

        if response.data:
            product_name = response.data[0].get("name")

    except Exception as exc:
        errors.append({
            "type": "product_lookup",
            "error": str(exc),
        })

    try:
        video_url = _get_video_signed_url(
            client,
            run_id,
        )
    except Exception as exc:
        video_url = None
        errors.append({
            "type": "video_preview",
            "error": str(exc),
        })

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
            sent += 1

        except Exception as exc:
            errors.append({
                "job_id": str(job["id"]),
                "error": str(exc),
            })

    return {
        "sent": sent,
        "errors": errors,
    }


def _run_production_agents(
    client,
    run_id: UUID,
    product_id: UUID,
) -> list[dict]:
    results = []

    for agent_name in AGENT_ORDER:
        result = _execute_agent(
            client=client,
            agent_name=agent_name,
            run_id=run_id,
            product_id=product_id,
            context={},
        )

        results.append(result)

    return results


def _run_quality_and_revisions(
    client,
    run_id: UUID,
    product_id: UUID,
) -> tuple[bool, dict, list, list]:
    results = []
    revision_history = []

    quality_task = _get_task(
        client,
        run_id,
        "quality",
    )

    quality_data = {}

    # Bila Quality sudah approved, tidak perlu menjalankan ulang.
    if (
        quality_task
        and quality_task.get("status") == "done"
    ):
        quality_data = _parse_output(
            quality_task.get("output_data")
        )

        if quality_data.get("decision") == "approved":
            return True, quality_data, results, revision_history

    for qa_attempt in range(MAX_REVISION_ROUNDS + 1):

        quality_task = _get_task(
            client,
            run_id,
            "quality",
        )

        if not quality_task:
            raise RuntimeError(
                "Quality task tidak ditemukan."
            )

        if quality_task.get("status") != "done":
            quality_result = None
            last_error = None

            for attempt in range(1, MAX_AGENT_ATTEMPTS + 1):
                try:
                    client.table("agent_runs").update({
                        "status": "running",
                        "current_agent": "quality",
                    }).eq("id", str(run_id)).execute()

                    quality_result = run_quality_agent(run_id)

                    refreshed = _get_task(
                        client,
                        run_id,
                        "quality",
                    )

                    if (
                        refreshed
                        and refreshed.get("status") == "done"
                    ):
                        break

                    raise RuntimeError(
                        "Quality Agent belum menandai task done."
                    )

                except Exception as exc:
                    last_error = str(exc)

                    print(
                        f"[RETRY] quality "
                        f"{attempt}/{MAX_AGENT_ATTEMPTS}: "
                        f"{last_error}"
                    )

                    if attempt < MAX_AGENT_ATTEMPTS:
                        time.sleep(2 ** attempt)

            else:
                client.table("agent_tasks").update({
                    "status": "failed",
                    "error_message": str(last_error)[:1000],
                }).eq("id", quality_task["id"]).execute()

                raise RuntimeError(
                    f"Quality Agent gagal: {last_error}"
                )

            if quality_result:
                results.append(quality_result)

        quality_task = _get_task(
            client,
            run_id,
            "quality",
        )

        quality_data = _parse_output(
            quality_task.get("output_data")
        )

        if quality_data.get("decision") == "approved":
            return True, quality_data, results, revision_history

        if qa_attempt >= MAX_REVISION_ROUNDS:
            break

        plan = _build_revision_plan(
            quality_data,
            qa_attempt + 1,
        )

        if not plan:
            break

        revision_history.append({
            "revision_round": qa_attempt + 1,
            "quality_summary": quality_data.get("summary", ""),
            "revision_targets": quality_data.get(
                "revision_targets", []
            ),
            "agents_reexecuted": list(plan.keys()),
        })

        for agent_name, context in plan.items():
            result = _execute_agent(
                client=client,
                agent_name=agent_name,
                run_id=run_id,
                product_id=product_id,
                context=context,
            )
            results.append(result)

        # Quality perlu diperiksa ulang setelah revisi.
        client.table("agent_tasks").update({
            "status": "queued",
            "error_message": None,
        }).eq("run_id", str(run_id)).eq(
            "agent_name", "quality"
        ).execute()

    return False, quality_data, results, revision_history


def run_sequential_workflow(run_id: UUID) -> dict:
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

        if run.get("status") in {
            "waiting_approval",
            "completed",
            "rejected",
        }:
            return {
                "run_id": str(run_id),
                "status": run["status"],
                "message": (
                    "Workflow sudah mencapai status akhir."
                ),
            }

        product_id = UUID(run["product_id"])

        required_agents = (
            "research",
            "content_analyze",
            "copywriter",
            "design",
            "video",
            "quality",
            "publishing",
        )

        tasks_response = (
            client.table("agent_tasks")
            .select("*")
            .eq("run_id", str(run_id))
            .execute()
        )

        task_by_agent = {
            task["agent_name"]: task
            for task in (tasks_response.data or [])
        }

        for agent_name in required_agents:
            if agent_name not in task_by_agent:
                raise RuntimeError(
                    f"Task {agent_name} tidak ditemukan."
                )

        # Pulihkan run yang gagal atau queued.
        client.table("agent_runs").update({
            "status": "running",
        }).eq("id", str(run_id)).execute()

        # ==========================================
        # 1. PRODUCTION AGENTS
        # ==========================================

        results = _run_production_agents(
            client,
            run_id,
            product_id,
        )

        # ==========================================
        # 2. QUALITY DAN AUTO REVISION
        # ==========================================

        approved, quality_data, qa_results, revision_history = (
            _run_quality_and_revisions(
                client,
                run_id,
                product_id,
            )
        )

        results.extend(qa_results)

        # ==========================================
        # 3. QUALITY BELUM APPROVED
        # ==========================================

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

        # ==========================================
        # 4. PUBLISHING
        # ==========================================

        publishing_result = _execute_publishing(
            client,
            run_id,
        )

        results.append(publishing_result)

        # ==========================================
        # 5. TELEGRAM
        # ==========================================

        telegram_result = _send_telegram_approvals(
            client,
            run_id,
            product_id,
        )

        # ==========================================
        # 6. SELESAI
        # ==========================================

        client.table("agent_runs").update({
            "status": "waiting_approval",
            "current_agent": "publishing",
            "final_output": {
                "decision": "waiting_approval",
                "revision_history": revision_history,
                "telegram_notifications": telegram_result,
            },
        }).eq("id", str(run_id)).execute()

        return {
            "run_id": str(run_id),
            "status": "waiting_approval",
            "results": results,
            "revision_history": revision_history,
            "telegram_notifications": telegram_result["sent"],
            "telegram_notification_errors": telegram_result["errors"],
        }

    except Exception as exc:
        client.table("agent_runs").update({
            "status": "failed",
            "final_output": {
                "error": str(exc),
            },
        }).eq("id", str(run_id)).execute()

        raise RuntimeError(
            f"Sequential workflow gagal: {str(exc)}"
        ) from exc


def _execute_publishing(
    client,
    run_id: UUID,
) -> dict:
    task = _get_task(
        client,
        run_id,
        "publishing",
    )

    if not task:
        raise RuntimeError(
            "Publishing task tidak ditemukan."
        )

    if task.get("status") == "done":
        return {
            "agent_name": "publishing",
            "status": "done",
            "output_data": _parse_output(
                task.get("output_data")
            ),
            "reused_existing_result": True,
        }

    last_error = None

    for attempt in range(1, MAX_AGENT_ATTEMPTS + 1):
        try:
            result = run_publishing_agent(run_id)

            refreshed = _get_task(
                client,
                run_id,
                "publishing",
            )

            if refreshed and refreshed.get("status") == "done":
                return result

            raise RuntimeError(
                "Publishing Agent belum menandai task done."
            )

        except Exception as exc:
            last_error = str(exc)

            print(
                f"[RETRY] publishing "
                f"{attempt}/{MAX_AGENT_ATTEMPTS}: {last_error}"
            )

            if attempt < MAX_AGENT_ATTEMPTS:
                time.sleep(2 ** attempt)

    refreshed = _get_task(
        client,
        run_id,
        "publishing",
    )

    if refreshed:
        client.table("agent_tasks").update({
            "status": "failed",
            "error_message": str(last_error)[:1000],
        }).eq("id", refreshed["id"]).execute()

    raise RuntimeError(
        f"Publishing gagal setelah {MAX_AGENT_ATTEMPTS} percobaan: "
        f"{last_error}"
    )


def run_sequential_workflow_background(
    run_id: UUID,
) -> None:
    try:
        run_sequential_workflow(run_id)

    except Exception as exc:
        print(
            f"Background workflow error ({run_id}): {exc}"
        )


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

    tasks_by_run = {}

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
