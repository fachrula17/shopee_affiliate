from datetime import datetime, timezone
from uuid import UUID


def now_utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def mark_task_running(
    client,
    run_id: UUID | str,
    task_id: str,
    agent_name: str,
) -> None:
    client.table("agent_tasks").update({
        "status": "running",
        "started_at": now_utc_iso(),
        "completed_at": None,
        "error_message": None,
    }).eq("id", task_id).execute()

    client.table("agent_runs").update({
        "status": "running",
        "current_agent": agent_name,
    }).eq("id", str(run_id)).execute()


def mark_task_done(
    client,
    task_id: str,
    output_data: dict,
) -> None:
    client.table("agent_tasks").update({
        "status": "done",
        "output_data": output_data,
        "error_message": None,
        "completed_at": now_utc_iso(),
    }).eq("id", task_id).execute()


def mark_task_failed(
    client,
    run_id: UUID | str,
    agent_name: str,
    error_message: str,
    task_id: str | None = None,
) -> None:
    try:
        payload = {
            "status": "failed",
            "error_message": str(error_message)[:1000],
            "completed_at": now_utc_iso(),
        }
        query = client.table("agent_tasks").update(payload)
        if task_id:
            query = query.eq("id", task_id)
        else:
            query = query.eq("run_id", str(run_id)).eq("agent_name", agent_name)
        query.execute()
    except Exception:
        pass
