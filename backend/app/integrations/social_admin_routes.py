from typing import Optional

from fastapi import APIRouter, Body, HTTPException
from pydantic import BaseModel

from app.agents.social_admin_agent import (
    add_viral_target_post,
    get_social_admin_status,
    run_threads_social_admin_cycle,
)

router = APIRouter(prefix="/social-admin", tags=["Social Admin"])


class SocialAdminRunIn(BaseModel):
    force: bool = False
    max_viral_comments: int = 2
    max_auto_replies: int = 3


class SocialAdminTargetIn(BaseModel):
    target_input: str
    topic_keyword: Optional[str] = None
    source_text: Optional[str] = None


@router.get("/threads/status")
def threads_social_admin_status(limit: int = 20):
    try:
        return get_social_admin_status(limit_logs=max(1, min(limit, 50)))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@router.post("/threads/run-cycle")
def threads_social_admin_run(payload: Optional[SocialAdminRunIn] = Body(default=None)):
    force = payload.force if payload else False
    max_viral = payload.max_viral_comments if payload else 2
    max_replies = payload.max_auto_replies if payload else 3
    try:
        return run_threads_social_admin_cycle(
            force=force,
            max_viral_comments=max(1, min(max_viral, 5)),
            max_auto_replies=max(1, min(max_replies, 10)),
        )
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@router.post("/threads/targets")
def threads_social_admin_add_target(payload: SocialAdminTargetIn):
    try:
        return add_viral_target_post(
            target_input=payload.target_input,
            topic_keyword=payload.topic_keyword,
            source_text=payload.source_text,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))
