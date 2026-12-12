import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

from app.agents.research_agent import select_daily_recommended_products
from app.agents.task_helpers import (
    mark_task_done,
    mark_task_failed,
    mark_task_running,
)
from app.integrations.telegram_handler import _auto_publish_after_approval
from app.schemas.agent_schema import AgentTaskData
from app.services.gemini_service import generate_json
from app.services.orchestrator import get_agent_run_detail, list_agent_runs
from test_threads_integration import FakeDB


class AgentPipelineTests(unittest.TestCase):
    def test_agent_schema_accepts_video_agent(self):
        task = AgentTaskData(agent_name="video", sequence=4)
        self.assertEqual(task.agent_name, "video")

    def test_generate_json_strips_markdown_fences(self):
        fenced = '```json\n{"decision": "approved", "score": 92}\n```'
        with patch("app.services.gemini_service.generate_text", return_value=fenced):
            parsed = generate_json("prompt")
        self.assertEqual(parsed, {"decision": "approved", "score": 92})

    def test_task_lifecycle_helpers_update_timestamps_and_status(self):
        run_id = str(uuid4())
        task_id = str(uuid4())
        store = {
            "agent_runs": [{"id": run_id, "status": "queued", "current_agent": None}],
            "agent_tasks": [{
                "id": task_id,
                "run_id": run_id,
                "agent_name": "copywriter",
                "sequence": 2,
                "status": "queued",
            }],
        }
        fake_db = FakeDB(store)

        mark_task_running(fake_db, run_id, task_id, "copywriter")
        self.assertEqual(store["agent_tasks"][0]["status"], "running")
        self.assertIsNotNone(store["agent_tasks"][0]["started_at"])
        self.assertEqual(store["agent_runs"][0]["current_agent"], "copywriter")

        mark_task_done(fake_db, task_id, {"threads": {"caption": "ok"}})
        self.assertEqual(store["agent_tasks"][0]["status"], "done")
        self.assertIsNotNone(store["agent_tasks"][0]["completed_at"])

        mark_task_failed(fake_db, run_id, "copywriter", "Timeout", task_id=task_id)
        self.assertEqual(store["agent_tasks"][0]["status"], "failed")
        self.assertEqual(store["agent_tasks"][0]["error_message"], "Timeout")

    def test_list_and_detail_runs_enrich_product_and_assets(self):
        run_id = uuid4()
        product_id = str(uuid4())
        store = {
            "products": [{"id": product_id, "name": "Tumbler Stainless", "category": "Dapur", "price": 99000, "affiliate_url": "https://shopee.co.id/x"}],
            "agent_runs": [{"id": str(run_id), "product_id": product_id, "status": "waiting_approval", "current_agent": "publishing"}],
            "agent_tasks": [{"id": str(uuid4()), "run_id": str(run_id), "agent_name": "research", "sequence": 1, "status": "done"}],
            "image_assets": [{"id": str(uuid4()), "run_id": str(run_id), "platform": "threads", "aspect_ratio": "1:1", "image_path": "img/1.png", "status": "ready"}],
            "publishing_jobs": [{"id": str(uuid4()), "run_id": str(run_id), "platform": "threads", "status": "pending_approval"}],
        }
        fake_db = FakeDB(store)

        # FakeDB doesn't implement in_(), so patch .in_ cleanly via subclass or method
        for q_cls in [fake_db.table("x").__class__]:
            q_cls.in_ = lambda self, key, values: (self.filters.append((key, values[0] if values else None)) or self)

        with patch("app.services.orchestrator.db", return_value=fake_db):
            runs = list_agent_runs(limit=10)
            detail = get_agent_run_detail(run_id)

        self.assertEqual(len(runs), 1)
        self.assertEqual(runs[0]["product"]["name"], "Tumbler Stainless")
        self.assertEqual(len(detail["tasks"]), 1)
        self.assertTrue(detail["image_assets"][0]["image_url"].startswith("https://"))
        self.assertEqual(len(detail["publishing_jobs"]), 1)

    def test_select_daily_recommended_products_filters_and_caps_at_3(self):
        p_already = str(uuid4())
        store = {
            "products": [
                {"id": p_already, "name": "Sudah Run", "rating": 5.0, "sold_count": 500, "commission": 20000},
                {"id": str(uuid4()), "name": "Rating Kurang", "rating": 4.8, "sold_count": 500, "commission": 20000},
                {"id": str(uuid4()), "name": "Terjual Kurang", "rating": 5.0, "sold_count": 80, "commission": 20000},
                {"id": str(uuid4()), "name": "Tanpa Komisi", "rating": 5.0, "sold_count": 200, "commission": 0},
                {"id": str(uuid4()), "name": "Lolos 1", "rating": 5.0, "sold_count": 120, "commission": 5000},
                {"id": str(uuid4()), "name": "Lolos 2", "rating": 5.0, "sold_count": 300, "commission": 15000},
                {"id": str(uuid4()), "name": "Lolos 3", "rating": 5.0, "sold_count": 250, "commission": 25000},
                {"id": str(uuid4()), "name": "Lolos 4", "rating": 5.0, "sold_count": 150, "commission": 3000},
            ],
            "agent_runs": [{"id": str(uuid4()), "product_id": p_already, "created_at": "2099-01-01T00:00:00+00:00"}],
        }
        fake_db = FakeDB(store)
        for q_cls in [fake_db.table("x").__class__]:
            q_cls.gte = lambda self, _k, _v: self

        with patch("app.agents.research_agent.db", return_value=fake_db):
            picks = select_daily_recommended_products(limit=3)

        self.assertEqual(len(picks), 3)
        self.assertEqual([p["name"] for p in picks], ["Lolos 3", "Lolos 2", "Lolos 1"])

    def test_telegram_auto_publish_threads_on_approve(self):
        job_id = str(uuid4())
        store = {
            "publishing_jobs": [{"id": job_id, "platform": "threads", "status": "approved"}],
        }
        fake_db = FakeDB(store)

        async def _inline_to_thread(fn, *args, **kwargs):
            return fn(*args, **kwargs)

        with (
            patch("app.integrations.telegram_handler.db", return_value=fake_db),
            patch("app.integrations.telegram_handler.asyncio.to_thread", side_effect=_inline_to_thread),
            patch("app.integrations.telegram_handler.publish_threads_job", return_value={"permalink": "https://www.threads.net/@toko/post/1"}) as mock_pub,
            patch("app.integrations.telegram_handler.send_telegram_message", new=AsyncMock()) as mock_send,
        ):
            coro = _auto_publish_after_approval("12345", job_id)
            try:
                coro.send(None)
            except StopIteration:
                pass

        mock_pub.assert_called_once_with(job_id)
        mock_send.assert_awaited_once()
        self.assertIn("https://www.threads.net/@toko/post/1", mock_send.call_args.kwargs["message"])


if __name__ == "__main__":
    unittest.main()
