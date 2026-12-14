
from typing import Any, Literal, Optional
from uuid import UUID

from pydantic import BaseModel, Field


# Nama seluruh agent
AgentName = Literal[
    "manager",
    "research",
    "content_analyze",
    "copywriter",
    "design",
    "video",
    "quality",
    "publishing"
]


# Status sesi pekerjaan
RunStatus = Literal[
    "queued",
    "running",
    "waiting_approval",
    "completed",
    "failed",
    "rejected",
    "cancelled"
]


# Status tugas agent
TaskStatus = Literal[
    "queued",
    "running",
    "done",
    "failed",
    "skipped"
]


# Permintaan memulai sesi agent
class AgentRunCreate(BaseModel):
    product_id: UUID


# Format data tugas agent
class AgentTaskData(BaseModel):
    agent_name: AgentName
    sequence: int = Field(ge=1)

    input_data: dict[str, Any] = Field(
        default_factory=dict
    )

    output_data: dict[str, Any] = Field(
        default_factory=dict
    )


# Format hasil pekerjaan agent
class AgentResult(BaseModel):
    agent_name: AgentName

    status: TaskStatus

    output_data: dict[str, Any] = Field(
        default_factory=dict
    )

    error_message: Optional[str] = None


# Format hasil akhir seluruh tim
class AgentFinalOutput(BaseModel):
    run_id: UUID

    status: RunStatus

    results: list[AgentResult] = Field(
        default_factory=list
    )
