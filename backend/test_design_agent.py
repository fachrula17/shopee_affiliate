
import asyncio
from uuid import UUID

from app.agents.design_agent import run_design_agent


async def main():
    run_id = UUID(
        "cde56ea7-c78a-4f2a-be34-0dbbf89da0db"
    )

    result = await asyncio.to_thread(
        run_design_agent,
        run_id
    )

    print("\nDESIGN AGENT RESULT")
    print("Status:", result["status"])
    print("Total assets:", len(result["saved_assets"]))

    for asset in result["saved_assets"]:
        print("\nPlatform:", asset["platform"])
        print("Asset ID:", asset["id"])
        print("Image path:", asset["image_path"])
        print("Status:", asset["status"])


if __name__ == "__main__":
    asyncio.run(main())
