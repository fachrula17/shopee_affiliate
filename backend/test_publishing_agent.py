
import asyncio
from uuid import UUID

from app.agents.publishing_agent import run_publishing_agent


async def main():
    run_id = UUID(
        "9775fbb2-ba81-4e1f-a2e4-fb716d625a0d"
    )

    result = await asyncio.to_thread(
        run_publishing_agent,
        run_id
    )

    print("\nPUBLISHING AGENT RESULT")
    print("Status:", result["status"])

    jobs = result["output_data"]["jobs"]

    print("Total jobs:", len(jobs))

    for job in jobs:
        print("\nPlatform:", job["platform"])
        print("Job ID:", job["id"])
        print("Media type:", job["media_type"])
        print("Media path:", job["media_path"])
        print("Status:", job["status"])


if __name__ == "__main__":
    asyncio.run(main())
