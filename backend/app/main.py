import os
import json
import asyncio
from urllib.parse import urlencode
from uuid import UUID
import httpx

from app.integrations.telegram_handler import process_callback, telegram_polling
from app.integrations.threads_oauth import (
    build_threads_authorization_url,
    verify_oauth_state,
    exchange_threads_code,
    refresh_threads_long_lived_token,
)
from app.integrations.threads_publisher import (
    publish_threads_job,
    publish_approved_threads_jobs,
)
from google.genai import types
from google import genai
from uuid import uuid4
from datetime import date, datetime, timezone
from typing import Optional, Literal
from fastapi import BackgroundTasks, Body, FastAPI, Header, HTTPException, Request, UploadFile, File
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, HttpUrl
from dotenv import load_dotenv
from supabase import create_client, Client

from uuid import UUID
from app.agents.manager_agent import create_agent_run
from app.schemas.agent_schema import AgentRunCreate
from app.agents.research_agent import save_research_result
from app.agents.copywriter_agent import run_copywriter_agent
from app.agents.design_agent import run_design_agent
from app.agents.video_agent import run_video_agent
from app.agents.quality_agent import run_quality_agent
from app.agents.publishing_agent import run_publishing_agent
from app.services.affiliate_catalog_service import (
    approve_catalog_product,
    cleanup_rejected_publishing_job,
    delete_catalog_item,
    import_catalog_items,
    list_catalog_items,
    parse_shopee_affiliate_csv,
    purge_product_and_catalog_assets,
    reject_catalog_product,
)
from app.services.database import db as get_db_client
from app.services.gemini_service import get_gemini_model
from app.services.scheduler_service import (
    daily_automation_loop,
    process_waiting_products,
    product_worker_loop,
    run_daily_automation,
    run_research_approval_slot,
)
from app.services.orchestrator import (
    get_agent_run_detail,
    list_agent_runs,
    run_sequential_workflow,
    run_sequential_workflow_background,
)
from app.integrations.telegram_service import send_telegram_message
from app.integrations.telegram_service import get_telegram_updates
from app.integrations.telegram_service import send_approval_message
from app.integrations.telegram_service import send_test_callback_message

from app.services.social_account_service import (
    get_social_accounts,
    get_social_account_by_id,
    disconnect_social_account,
)

load_dotenv()


def _get_cors_origins() -> list[str]:
    defaults = [
        "https://shopeeaffiliatefrontend.vercel.app",
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:5174",
        "http://127.0.0.1:5174",
    ]
    frontend_url = os.getenv("FRONTEND_URL")
    if frontend_url:
        defaults.append(frontend_url.rstrip("/"))

    extra = os.getenv("CORS_ORIGINS", "")
    for item in extra.split(","):
        cleaned = item.strip().rstrip("/")
        if cleaned:
            defaults.append(cleaned)

    return list(dict.fromkeys(defaults))


app = FastAPI(title="Shopee Affiliate Automation API", version="1.0.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=_get_cors_origins(),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

telegram_polling_task = None
daily_scheduler_task = None
product_worker_task = None

@app.on_event("startup")
async def start_telegram_polling():
    global telegram_polling_task, daily_scheduler_task, product_worker_task

    is_serverless = bool(os.getenv("VERCEL") or os.getenv("VERCEL_ENV"))
    if is_serverless:
        print("[Startup] Serverless environment detected: polling & background loops disabled.")
        return

    enable_polling = os.getenv(
        "ENABLE_TELEGRAM_POLLING", "true"
    ).lower() == "true"

    if enable_polling and telegram_polling_task is None:
        telegram_polling_task = asyncio.create_task(
            telegram_polling()
        )

    enable_scheduler = os.getenv(
        "ENABLE_DAILY_SCHEDULER", "false"
    ).lower() == "true"

    if enable_scheduler and daily_scheduler_task is None:
        daily_scheduler_task = asyncio.create_task(
            daily_automation_loop()
        )

    enable_worker = os.getenv(
        "ENABLE_PRODUCT_WORKER", "false"
    ).lower() == "true"

    if enable_worker and product_worker_task is None:
        product_worker_task = asyncio.create_task(
            product_worker_loop()
        )

@app.on_event("shutdown")
async def stop_telegram_polling():
    global telegram_polling_task, daily_scheduler_task, product_worker_task

    if telegram_polling_task is not None:
        telegram_polling_task.cancel()

        try:
            await telegram_polling_task
        except asyncio.CancelledError:
            pass

        telegram_polling_task = None

    if daily_scheduler_task is not None:
        daily_scheduler_task.cancel()

        try:
            await daily_scheduler_task
        except asyncio.CancelledError:
            pass

        daily_scheduler_task = None

    if product_worker_task is not None:
        product_worker_task.cancel()

        try:
            await product_worker_task
        except asyncio.CancelledError:
            pass

        product_worker_task = None

def db() -> Client:
    try:
        return get_db_client()
    except RuntimeError as exc:
        raise HTTPException(503, str(exc)) from exc

def image_storage():
    """
    Mengakses bucket private untuk AI Image Studio.
    """
    client = db()
    return client.storage.from_("image-assets")

@app.post("/telegram/test-callback")
async def test_telegram_callback():
    chat_id = os.getenv("TELEGRAM_CHAT_ID")

    if not chat_id:
        raise HTTPException(
            status_code=400,
            detail="TELEGRAM_CHAT_ID belum dikonfigurasi."
        )

    try:
        await send_test_callback_message(chat_id)

        return {
            "success": True,
            "message": "Pesan callback test berhasil dikirim."
        }
    except Exception:
        raise HTTPException(
            status_code=500,
            detail="Gagal mengirim pesan callback test."
        )


@app.get("/oauth/threads/start")
def threads_oauth_start():
    try:
        result = build_threads_authorization_url()

        return {
            "success": True,
            "authorization_url": result["authorization_url"],
        }

    except HTTPException:
        raise

    except Exception:
        raise HTTPException(
            status_code=500,
            detail="Gagal membuat URL otorisasi Threads."
        )

@app.get("/oauth/threads/callback")
def threads_oauth_callback(
    code: Optional[str] = None,
    state: Optional[str] = None,
    error: Optional[str] = None,
    error_description: Optional[str] = None,
    response_mode: Optional[str] = None,
):
    frontend_url = os.getenv("FRONTEND_URL", "http://localhost:5173").rstrip("/")
    redirect_base = f"{frontend_url}/social-accounts"

    def error_response(status_code: int, message: str):
        if response_mode == "json":
            raise HTTPException(status_code=status_code, detail=message)
        query = urlencode({
            "threads_oauth": "error",
            "message": message,
        })
        return RedirectResponse(url=f"{redirect_base}?{query}", status_code=302)

    if error:
        return error_response(
            400,
            error_description or "Otorisasi Threads dibatalkan atau ditolak.",
        )

    try:
        verify_oauth_state(state)
    except HTTPException as exc:
        return error_response(exc.status_code, str(exc.detail))

    if not code:
        return error_response(400, "Authorization code tidak tersedia.")

    try:
        result = exchange_threads_code(code)
    except HTTPException as exc:
        return error_response(exc.status_code, str(exc.detail))
    except Exception:
        return error_response(500, "Gagal menyelesaikan otorisasi Threads.")

    if response_mode == "json":
        return result

    account_label = (result.get("account") or {}).get("account_label") or "Threads"
    query = urlencode({
        "threads_oauth": "success",
        "account": account_label,
    })
    return RedirectResponse(url=f"{redirect_base}?{query}", status_code=302)

@app.post("/agents/runs")
def start_agent_run(payload: AgentRunCreate):
    try:
        result = create_agent_run(payload.product_id)

        return {
            "success": True,
            "message": "Agent workflow berhasil dibuat.",
            "data": result,
        }

    except HTTPException:
        raise

    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=str(e)
        )


@app.post("/agents/runs/{run_id}/research")
def execute_research_agent(
    run_id: UUID,
    payload: AgentRunCreate
):
    try:
        result = save_research_result(
            run_id=run_id,
            product_id=payload.product_id
        )

        return {
            "success": True,
            "message": "Research Agent berhasil dijalankan.",
            "data": result
        }

    except HTTPException:
        raise

    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=str(e)
        )


@app.post("/agents/runs/{run_id}/copywriter")
def execute_copywriter_agent(run_id: UUID):
    try:
        result = run_copywriter_agent(run_id)

        return {
            "success": True,
            "message": "Copywriter Agent berhasil dijalankan.",
            "data": result
        }

    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=str(e)
        )

@app.post("/agents/runs/{run_id}/design")
def execute_design_agent(run_id: UUID):
    try:
        result = run_design_agent(run_id)

        return {
            "success": True,
            "message": "Design Agent berhasil dijalankan.",
            "data": result
        }

    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=str(e)
        )


@app.post("/agents/runs/{run_id}/video")
def execute_video_agent(run_id: UUID):
    try:
        result = run_video_agent(run_id)

        return {
            "success": True,
            "message": "Video Agent berhasil dijalankan.",
            "data": result
        }

    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=str(e)
        )


@app.post("/agents/runs/{run_id}/quality")
def execute_quality_agent(run_id: UUID):
    try:
        result = run_quality_agent(run_id)

        return {
            "success": True,
            "message": "Quality Agent berhasil dijalankan.",
            "data": result
        }

    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=str(e)
        )


@app.post("/agents/runs/{run_id}/publishing")
def execute_publishing_agent(run_id: UUID):
    try:
        result = run_publishing_agent(run_id)

        return {
            "success": True,
            "message": "Publishing Agent berhasil dijalankan.",
            "data": result
        }

    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=str(e)
        )


@app.get("/agents/runs")
def get_runs(limit: int = 20):
    try:
        runs = list_agent_runs(limit=max(1, min(limit, 50)))
        return {
            "success": True,
            "total": len(runs),
            "runs": runs,
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/agents/runs/{run_id}")
def get_run_detail(run_id: UUID):
    try:
        detail = get_agent_run_detail(run_id)
        return {
            "success": True,
            "data": detail,
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/agents/runs/launch")
def launch_agent_run(
    payload: AgentRunCreate,
    background_tasks: BackgroundTasks,
):
    try:
        created = create_agent_run(payload.product_id)
        run_id = UUID(created["run"]["id"])
        background_tasks.add_task(run_sequential_workflow_background, run_id)

        return {
            "success": True,
            "message": "AI Worker Office mulai memproses produk di background.",
            "data": created,
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/agents/runs/{run_id}/execute")
def execute_sequential_workflow(
    run_id: UUID,
    background_tasks: BackgroundTasks,
    background: bool = False,
):
    try:
        if background:
            background_tasks.add_task(run_sequential_workflow_background, run_id)
            return {
                "success": True,
                "message": "Sequential workflow dijalankan di background.",
                "data": {"run_id": str(run_id), "status": "running"},
            }

        result = run_sequential_workflow(run_id)

        return {
            "success": True,
            "message": "Sequential workflow selesai diproses.",
            "data": result
        }

    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=str(e)
        )


@app.post("/telegram/webhook")
async def telegram_webhook(
    request: Request,
    x_telegram_bot_api_secret_token: Optional[str] = Header(default=None),
):
    expected_secret = os.getenv("TELEGRAM_WEBHOOK_SECRET")
    if expected_secret and x_telegram_bot_api_secret_token != expected_secret:
        raise HTTPException(status_code=403, detail="Webhook secret tidak valid.")

    update = await request.json()
    callback = update.get("callback_query")
    if callback:
        await process_callback(callback, await_tasks=True)

    return {"ok": True}

@app.post("/telegram/test")
async def test_telegram():
    chat_id = os.getenv("TELEGRAM_CHAT_ID")

    if not chat_id:
        raise HTTPException(
            status_code=400,
            detail="TELEGRAM_CHAT_ID belum dikonfigurasi."
        )

    try:
        result = await send_telegram_message(
            chat_id=chat_id,
            message=(
                "🤖 <b>Shopee Affiliate Office</b>\n\n"
                "Telegram berhasil terhubung dengan FastAPI!\n"
                "Approval Bot siap dikembangkan."
            )
        )

        return {
            "success": True,
            "message": "Pesan Telegram berhasil dikirim."
        }

    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=f"Gagal mengirim pesan Telegram: {str(e)}"
        )


@app.get("/telegram/chat-id")
async def get_telegram_chat_id():
    try:
        result = await get_telegram_updates()

        identities = {}

        for update in result.get("result", []):
            message = update.get("message", {})
            sender = message.get("from", {})
            chat = message.get("chat", {})

            if chat.get("type") != "private":
                continue

            user_id = sender.get("id")
            chat_id = chat.get("id")

            if user_id is not None and chat_id is not None:
                identities[str(user_id)] = {
                    "user_id": str(user_id),
                    "chat_id": str(chat_id),
                    "username": sender.get("username")
                }

        return {
            "success": True,
            "users": list(identities.values())
        }

    except Exception:
        raise HTTPException(
            status_code=500,
            detail="Gagal mengambil identitas Telegram."
        )


@app.post("/telegram/approval/{run_id}")
async def send_run_approval(run_id: str):
    chat_id = os.getenv("TELEGRAM_CHAT_ID")

    if not chat_id:
        raise HTTPException(
            status_code=400,
            detail="TELEGRAM_CHAT_ID belum dikonfigurasi."
        )

    try:
        client = db()

        response = (
            client.table("publishing_jobs")
            .select("*")
            .eq("run_id", run_id)
            .eq("status", "pending_approval")
            .execute()
        )

        jobs = response.data or []

        if not jobs:
            return {
                "success": True,
                "sent": 0,
                "message": "Tidak ada job yang menunggu approval."
            }

        sent = 0

        for job in jobs:
            await send_approval_message(
                chat_id=chat_id,
                job=job
            )
            sent += 1

        return {
            "success": True,
            "sent": sent,
            "message": "Pesan approval berhasil dikirim."
        }

    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=f"Gagal mengirim approval: {str(e)}"
        )


@app.get("/image-studio/storage-test")
def test_image_storage():
    try:
        storage = image_storage()
        buckets = db().storage.list_buckets()

        bucket_exists = any(
            bucket.name == "image-assets"
            for bucket in buckets
        )

        if not bucket_exists:
            raise HTTPException(
                status_code=404,
                detail="Bucket image-assets tidak ditemukan."
            )

        return {
            "ok": True,
            "message": "Supabase Storage terhubung.",
            "bucket": "image-assets"
        }

    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=f"Gagal mengakses Supabase Storage: {str(e)}"
        )

@app.post("/image-studio/{asset_id}/upload")
async def upload_image_asset(
    asset_id: str,
    file: UploadFile = File(...)
):
    try:
        content_type = file.content_type

        allowed_types = {
            "image/png": "png",
            "image/jpeg": "jpg",
            "image/webp": "webp"
        }

        if content_type not in allowed_types:
            raise HTTPException(
                status_code=400,
                detail="Format gambar harus PNG, JPG, atau WEBP."
            )

        file_bytes = await file.read()

        if len(file_bytes) > 10 * 1024 * 1024:
            raise HTTPException(
                status_code=400,
                detail="Ukuran gambar maksimal 10 MB."
            )

        client = db()

        asset = (
            client.table("image_assets")
            .select("id")
            .eq("id", asset_id)
            .execute()
        )

        if not asset.data:
            raise HTTPException(
                status_code=404,
                detail="Desain tidak ditemukan."
            )

        extension = allowed_types[content_type]
        image_path = f"{asset_id}/{uuid4()}.{extension}"

        image_storage().upload(
            image_path,
            file_bytes,
            {
                "content-type": content_type,
                "upsert": "false"
            }
        )

        client.table("image_assets").update({
            "image_path": image_path
        }).eq("id", asset_id).execute()

        return {
            "ok": True,
            "message": "Gambar berhasil diunggah.",
            "image_path": image_path
        }

    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=f"Gagal mengunggah gambar: {str(e)}"
        )
    
class ImageAssetCreate(BaseModel):
    product_id: Optional[str] = None
    platform: Literal["facebook", "instagram_story", "threads"]
    aspect_ratio: Literal["1:1", "4:5", "9:16"]
    title: Optional[str] = None
    ai_prompt: Optional[str] = None
    design_data: dict = {}

@app.post("/image-studio")
def create_image_asset(payload: ImageAssetCreate):
    try:
        client = db()

        data = {
            "product_id": payload.product_id,
            "platform": payload.platform,
            "aspect_ratio": payload.aspect_ratio,
            "title": payload.title,
            "ai_prompt": payload.ai_prompt,
            "design_data": payload.design_data,
            "status": "draft"
        }

        result = (
            client.table("image_assets")
            .insert(data)
            .execute()
        )

        return {
            "ok": True,
            "message": "Metadata desain berhasil disimpan.",
            "data": result.data[0] if result.data else None
        }

    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=f"Gagal menyimpan metadata desain: {str(e)}"
        )

@app.get("/image-studio")
def get_image_assets():
    try:
        client = db()

        result = (
            client.table("image_assets")
            .select("*")
            .order("created_at", desc=True)
            .execute()
        )

        return {
            "ok": True,
            "data": result.data
        }

    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=f"Gagal mengambil daftar desain: {str(e)}"
        )

@app.get("/image-studio/{asset_id}/preview")
def preview_image_asset(asset_id: str):
    try:
        client = db()

        result = (
            client.table("image_assets")
            .select("id, image_path, title")
            .eq("id", asset_id)
            .execute()
        )

        if not result.data:
            raise HTTPException(
                status_code=404,
                detail="Desain tidak ditemukan."
            )

        asset = result.data[0]
        image_path = asset.get("image_path")

        if not image_path:
            raise HTTPException(
                status_code=404,
                detail="Desain belum memiliki gambar."
            )

        signed_result = image_storage().create_signed_url(
            image_path,
            3600
        )

        signed_url = (
            signed_result.get("signedURL")
            or signed_result.get("signed_url")
        )

        if not signed_url:
            raise HTTPException(
                status_code=500,
                detail="Gagal menghasilkan Signed URL."
            )

        return {
            "ok": True,
            "title": asset.get("title"),
            "image_url": signed_url,
            "expires_in": 3600
        }

    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=f"Gagal membuat preview gambar: {str(e)}"
        )
   
class ProductIn(BaseModel):
    name: str
    affiliate_url: HttpUrl
    price: Optional[float] = None
    category: Optional[str] = None
    image_url: Optional[HttpUrl] = None
    rating: Optional[float] = None
    sold_count: Optional[int] = None
    commission: Optional[float] = None
    source: str = "manual"
    status: Literal["waiting", "processing", "done", "failed"] = "waiting"

class ProductUpdate(BaseModel):
    name: Optional[str] = None
    affiliate_url: Optional[HttpUrl] = None
    price: Optional[float] = None
    category: Optional[str] = None
    image_url: Optional[HttpUrl] = None
    rating: Optional[float] = None
    sold_count: Optional[int] = None
    commission: Optional[float] = None
    status: Optional[Literal["waiting", "processing", "done", "failed"]] = None


class DailyAutomationIn(BaseModel):
    max_products: int = 3
    background: bool = True


class ResearchSlotIn(BaseModel):
    slot: str = "manual"
    max_products: int = 3


class CatalogProductIn(BaseModel):
    name: str
    affiliate_url: HttpUrl
    external_item_id: Optional[str] = None
    shop_name: Optional[str] = None
    price: Optional[float] = None
    category: Optional[str] = None
    image_url: Optional[HttpUrl] = None
    rating: Optional[float] = None
    sold_count: Optional[int] = None
    commission: Optional[float] = None
    commission_rate: Optional[float] = None
    extra_commission: bool = False

class GenerateIn(BaseModel):
    product_id: str
    tone: Literal["persuasive", "casual", "informative"] = "persuasive"

class StudioGenerateIn(BaseModel):
    product_id: str

class UpdateAssetStatusIn(BaseModel):
    status: Literal["draft", "ready", "done"]

class ScheduleCreateIn(BaseModel):
    asset_id: Optional[str] = None
    product_id: Optional[str] = None
    scheduled_date: date
    platform: Literal[
        "instagram",
        "facebook",
        "threads",
        "x"
    ]
    notes: Optional[str] = None

class ScheduleUpdateIn(BaseModel):
    scheduled_date: Optional[date] = None
    platform: Optional[
        Literal["instagram", "facebook", "threads", "x"]
    ] = None
    notes: Optional[str] = None
    status: Optional[
        Literal["planned", "published", "cancelled"]
    ] = None

class UpdateAssetIn(BaseModel):
    title: Optional[str] = None
    body: Optional[str] = None

class GeminiTestIn(BaseModel):
    prompt: str

@app.post("/ai/test")
def test_gemini(payload: GeminiTestIn):
    api_key = os.getenv("GEMINI_API_KEY")

    if not api_key:
        raise HTTPException(
            status_code=500,
            detail="GEMINI_API_KEY belum dikonfigurasi"
        )

    try:
        client = genai.Client(api_key=api_key)

        response = client.models.generate_content(
            model=get_gemini_model(),
            contents=payload.prompt
        )

        return {
            "ok": True,
            "result": response.text
        }

    except Exception as e:
        raise HTTPException(
            status_code=502,
            detail=f"Gagal menghubungi Gemini: {str(e)}"
        )

@app.get("/health")
def health():
    return {"ok": True, "service": "shopee-affiliate-api"}

@app.get("/products")
def list_products():
    return db().table("products").select("*").order("created_at", desc=True).execute().data

@app.post("/products")
def create_product(payload: ProductIn, background_tasks: BackgroundTasks):
    row = payload.model_dump(mode="json")
    result = db().table("products").insert(row).execute()
    created = result.data[0] if result.data else {}
    if created.get("status") == "waiting":
        background_tasks.add_task(process_waiting_products, 3)
    return created


@app.post("/products/import")
def import_products(items: list[ProductIn], background_tasks: BackgroundTasks):
    if not items:
        raise HTTPException(400, "Daftar produk kosong.")
    rows = [item.model_dump(mode="json") for item in items[:50]]
    result = db().table("products").insert(rows).execute()
    inserted = result.data or []
    if inserted:
        background_tasks.add_task(process_waiting_products, 3)
    return {
        "success": True,
        "imported": len(inserted),
        "items": inserted,
    }


@app.post("/automation/run-daily")
def trigger_daily_automation(
    background_tasks: BackgroundTasks,
    payload: Optional[DailyAutomationIn] = Body(default=None),
    x_cron_secret: Optional[str] = Header(default=None),
):
    expected_secret = os.getenv("CRON_SECRET")
    if expected_secret and x_cron_secret != expected_secret:
        raise HTTPException(status_code=403, detail="Cron secret tidak valid.")

    max_products = payload.max_products if payload else 3
    background = payload.background if payload else True

    return run_daily_automation(
        max_products=max(1, min(max_products, 10)),
        background=background,
        background_tasks=background_tasks,
    )


def _verify_cron_auth(
    x_cron_secret: Optional[str],
    authorization: Optional[str],
) -> None:
    expected_secret = os.getenv("CRON_SECRET")
    if not expected_secret:
        return
    bearer = None
    if authorization and authorization.lower().startswith("bearer "):
        bearer = authorization[7:].strip()
    if x_cron_secret != expected_secret and bearer != expected_secret:
        raise HTTPException(status_code=403, detail="Cron secret tidak valid.")


@app.api_route("/automation/run-research-slot", methods=["GET", "POST"])
def trigger_research_slot(
    payload: Optional[ResearchSlotIn] = Body(default=None),
    slot: Optional[str] = None,
    max_products: int = 3,
    x_cron_secret: Optional[str] = Header(default=None),
    authorization: Optional[str] = Header(default=None),
):
    _verify_cron_auth(x_cron_secret, authorization)

    chosen_slot = payload.slot if payload else (slot or "auto")
    chosen_max = payload.max_products if payload else max_products

    return run_research_approval_slot(
        slot=chosen_slot,
        max_products=max(1, min(chosen_max, 10)),
    )


@app.api_route("/automation/process-waiting-products", methods=["GET", "POST"])
def trigger_waiting_products_worker(
    limit: int = 3,
    x_cron_secret: Optional[str] = Header(default=None),
    authorization: Optional[str] = Header(default=None),
):
    _verify_cron_auth(x_cron_secret, authorization)
    return process_waiting_products(limit=max(1, min(limit, 10)))


@app.get("/affiliate-catalog")
def get_affiliate_catalog(status: str = "all", limit: int = 100):
    items = list_catalog_items(status=status, limit=max(1, min(limit, 500)))
    return {
        "success": True,
        "total": len(items),
        "items": items,
    }


@app.post("/affiliate-catalog/import")
def import_affiliate_catalog(items: list[CatalogProductIn]):
    rows = [item.model_dump(mode="json") for item in items]
    return import_catalog_items(rows)


@app.post("/affiliate-catalog/import-csv")
async def import_affiliate_catalog_csv(file: UploadFile = File(...)):
    content = await file.read()
    if len(content) > 5 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="Ukuran file CSV maksimal 5 MB.")
    items = parse_shopee_affiliate_csv(content)
    return import_catalog_items(items)


@app.post("/affiliate-catalog/{catalog_id}/approve")
def approve_affiliate_catalog_item(
    catalog_id: str,
    background_tasks: BackgroundTasks,
):
    result = approve_catalog_product(catalog_id)
    if not result.get("success"):
        raise HTTPException(status_code=400, detail=result.get("message", "Gagal menyetujui produk."))

    background_tasks.add_task(process_waiting_products, 3)

    return {
        "success": True,
        "message": "Produk disetujui (status waiting) dan otomatis diproses oleh Copywriter & tim AI.",
        "data": result,
    }


@app.post("/affiliate-catalog/{catalog_id}/reject")
def reject_affiliate_catalog_item(catalog_id: str):
    result = reject_catalog_product(catalog_id)
    if not result.get("success"):
        raise HTTPException(status_code=400, detail=result.get("message", "Gagal menolak produk."))
    return {
        "success": True,
        "message": "Produk ditolak dan datanya beserta file gambar terkait berhasil dihapus.",
        "data": result,
    }


@app.delete("/affiliate-catalog/{catalog_id}")
def remove_affiliate_catalog_item(catalog_id: str):
    return delete_catalog_item(catalog_id)

@app.patch("/products/{product_id}")
def update_product(product_id: str, payload: ProductUpdate):
    updates = payload.model_dump(exclude_unset=True, mode="json")
    if not updates:
        raise HTTPException(400, "Tidak ada data yang diperbarui")
    result = db().table("products").update(updates).eq("id", product_id).execute()
    if not result.data:
        raise HTTPException(404, "Produk tidak ditemukan")
    return result.data[0]

@app.delete("/products/{product_id}")
def delete_product(product_id: str):
    existing = db().table("products").select("id").eq("id", product_id).limit(1).execute()
    if not existing.data:
        raise HTTPException(404, "Produk tidak ditemukan")
    cleanup = purge_product_and_catalog_assets(product_id=product_id)
    return {"ok": True, "deleted_id": product_id, "cleanup": cleanup}

@app.get("/contents")
def list_contents():
    return db().table("generated_contents").select("*").order("created_at", desc=True).execute().data

@app.post("/contents/generate")
def generate_content(payload: GenerateIn):
    client = db()

    # Ambil produk dari Supabase
    found = (
        client.table("products")
        .select("*")
        .eq("id", payload.product_id)
        .limit(1)
        .execute()
        .data
    )

    if not found:
        raise HTTPException(404, "Produk tidak ditemukan")

    p = found[0]

    name = p["name"]
    affiliate_url = str(p["affiliate_url"])
    category = p.get("category") or "Produk pilihan"

    if p.get("price") is not None:
        price = f"Rp{int(p['price']):,}".replace(",", ".")
    else:
        price = "Cek harga terbaru di halaman produk"

    # Pilihan gaya konten
    if payload.tone == "persuasive":
        caption = (
            f"Lagi mencari {name}?\n\n"
            f"Yuk, cek produk ini sebelum memutuskan!\n"
            f"Harga referensi: {price}.\n\n"
            f"Lihat detail produk dan informasi terbarunya di sini:\n"
            f"{affiliate_url}\n\n"
            f"Jangan lupa cek ulasan dan detail produk sebelum membeli."
        )

    elif payload.tone == "casual":
        caption = (
            f"Rekomendasi produk buat kamu nih!\n\n"
            f"{name}\n"
            f"Harga referensi: {price}.\n\n"
            f"Kalau penasaran, langsung cek detailnya di sini:\n"
            f"{affiliate_url}\n\n"
            f"Siapa tahu cocok dengan kebutuhanmu!"
        )

    else:
        caption = (
            f"INFORMASI PRODUK\n\n"
            f"Nama: {name}\n"
            f"Kategori: {category}\n"
            f"Harga referensi: {price}\n\n"
            f"Untuk mengetahui spesifikasi, ulasan, "
            f"dan harga terbaru, kunjungi:\n"
            f"{affiliate_url}"
        )

    # Hashtag berdasarkan kategori
    hashtags = "#ShopeeAffiliate #RekomendasiProduk"

    if category:
        clean_category = "".join(
            word.capitalize()
            for word in category.split()
            if word.isalnum()
        )
        if clean_category:
            hashtags += f" #{clean_category}"

    caption += f"\n\n{hashtags}"

    # Simpan ke database
    row = {
        "product_id": payload.product_id,
        "title": name,
        "caption": caption,
        "status": "draft",
        "tone": payload.tone
    }

    result = (
        client.table("generated_contents")
        .insert(row)
        .execute()
    )

    return result.data[0] if result.data else {}

@app.delete("/content-studio/{asset_id}")
def delete_studio_asset(asset_id: str):
    response = (
        db()
        .table("content_assets")
        .delete()
        .eq("id", asset_id)
        .execute()
    )

    if not response.data:
        raise HTTPException(
            status_code=404,
            detail="Konten tidak ditemukan."
        )

    return {
        "ok": True,
        "message": "Konten berhasil dihapus."
    }

@app.get("/content-studio")
def list_content_assets():
    return (
        db()
        .table("content_assets")
        .select("*")
        .order("created_at", desc=True)
        .execute()
        .data
    )

@app.post("/content-studio/generate")
def generate_content_studio(payload: StudioGenerateIn):
    client = db()

    # Ambil produk
    found = (
        client.table("products")
        .select("*")
        .eq("id", payload.product_id)
        .limit(1)
        .execute()
        .data
    )

    if not found:
        raise HTTPException(404, "Produk tidak ditemukan")

    p = found[0]

    name = p["name"]
    affiliate_url = str(p["affiliate_url"])
    category = p.get("category") or "Produk pilihan"

    price = (
        f"Rp{int(p['price']):,}".replace(",", ".")
        if p.get("price") is not None
        else "Cek harga terbaru"
    )

    # 1. Tiga variasi caption
    captions = [
        {
            "title": f"Caption Persuasif - {name}",
            "body": (
                f"Lagi mencari {name}?\n\n"
                f"Produk kategori {category} ini bisa kamu "
                f"pertimbangkan sesuai kebutuhan.\n\n"
                f"Harga referensi: {price}.\n"
                f"Cek detail dan ulasannya di sini:\n"
                f"{affiliate_url}\n\n"
                f"#ShopeeAffiliate #RekomendasiProduk"
            )
        },
        {
            "title": f"Caption Santai - {name}",
            "body": (
                f"Kenalan dulu dengan {name}!\n\n"
                f"Siapa tahu produk ini cocok dengan kebutuhanmu.\n"
                f"Harga referensi: {price}.\n\n"
                f"Lihat detail produknya di sini:\n"
                f"{affiliate_url}\n\n"
                f"#ShopeeAffiliate #TemuanMenarik"
            )
        },
        {
            "title": f"Caption Informatif - {name}",
            "body": (
                f"INFO PRODUK\n\n"
                f"Nama: {name}\n"
                f"Kategori: {category}\n"
                f"Harga referensi: {price}\n\n"
                f"Periksa spesifikasi, ulasan, dan harga terbaru "
                f"melalui halaman produk:\n{affiliate_url}\n\n"
                f"#InfoProduk #ShopeeAffiliate"
            )
        }
    ]

    # 2. Tiga ide video pendek
    videos = [
        {
            "title": f"Video: Kenalan dengan {name}",
            "body": (
                "Durasi: 20-30 detik\n\n"
                "Adegan 1 (0-5 detik): "
                "Tampilkan nama produk dan pertanyaan pembuka.\n\n"
                "Adegan 2 (5-15 detik): "
                "Tampilkan foto atau video produk dan informasi "
                "yang sudah diverifikasi.\n\n"
                "Adegan 3 (15-25 detik): "
                "Ajak penonton melihat detail dan ulasan produk.\n\n"
                f"Produk: {name}\n"
                f"CTA: Cek detail produk di {affiliate_url}"
            )
        },
        {
            "title": f"Video: Informasi {name}",
            "body": (
                "Durasi: 20-30 detik\n\n"
                "Adegan 1: Tampilkan nama dan kategori produk.\n"
                "Adegan 2: Jelaskan 2-3 informasi produk "
                "berdasarkan deskripsi resmi.\n"
                "Adegan 3: Ajak penonton memeriksa spesifikasi "
                "dan ulasan.\n\n"
                f"Produk: {name}\n"
                f"Kategori: {category}\n"
                f"CTA: Lihat informasi lengkap di {affiliate_url}"
            )
        },
        {
            "title": f"Video: Detail Produk {name}",
            "body": (
                "Durasi: 15-25 detik\n\n"
                "Adegan 1: Pembuka dengan tampilan produk.\n"
                "Adegan 2: Tampilkan detail visual produk.\n"
                "Adegan 3: Tampilkan informasi harga referensi "
                "dan ajakan mengecek harga terbaru.\n\n"
                f"Produk: {name}\n"
                f"Harga referensi: {price}\n"
                f"CTA: Cek produk melalui {affiliate_url}"
            )
        }
    ]

    # 3. Tiga konsep visual promosi
    visuals = [
        {
            "title": f"Visual Minimalis - {name}",
            "body": (
                "Gaya desain: Minimalis dan bersih.\n"
                "Layout: Produk sebagai fokus utama.\n"
                "Headline: Kenali Produk Pilihanmu.\n"
                "Subheadline: Informasi produk dalam satu tempat.\n"
                "Warna: Putih, abu-abu, dan satu warna aksen.\n"
                "CTA: Lihat Detail Produk.\n\n"
                f"Nama produk: {name}"
            )
        },
        {
            "title": f"Visual Modern - {name}",
            "body": (
                "Gaya desain: Modern dan dinamis.\n"
                "Layout: Foto produk di tengah dengan elemen "
                "grafis sederhana.\n"
                "Headline: Temukan Detailnya!\n"
                f"Subheadline: {category}.\n"
                "CTA: Cek Informasi Produk.\n\n"
                f"Nama produk: {name}"
            )
        },
        {
            "title": f"Visual Katalog - {name}",
            "body": (
                "Gaya desain: Katalog e-commerce.\n"
                "Layout: Foto produk, nama, kategori, dan harga.\n"
                f"Headline: {name}.\n"
                f"Kategori: {category}.\n"
                f"Harga referensi: {price}.\n"
                "CTA: Periksa Harga Terbaru.\n\n"
                "Catatan: Gunakan foto produk yang memiliki "
                "izin penggunaan."
            )
        }
    ]

    # Gabungkan semua konten
    assets = []

    for item in captions:
        assets.append({
            "product_id": payload.product_id,
            "content_type": "caption",
            "title": item["title"],
            "body": item["body"],
            "status": "draft",
            "generation_source": "template"
        })

    for item in videos:
        assets.append({
            "product_id": payload.product_id,
            "content_type": "video_idea",
            "title": item["title"],
            "body": item["body"],
            "status": "draft",
            "generation_source": "template"
        })

    for item in visuals:
        assets.append({
            "product_id": payload.product_id,
            "content_type": "visual_concept",
            "title": item["title"],
            "body": item["body"],
            "status": "draft",
            "generation_source": "template"
        })

    # Simpan semua hasil ke Supabase
    result = (
        client.table("content_assets")
        .insert(assets)
        .execute()
    )

    return {
        "ok": True,
        "message": "Content Studio berhasil menghasilkan 9 konten.",
        "total": len(result.data),
        "items": result.data
    }


@app.post("/content-studio/generate-ai")
def generate_content_studio_ai(payload: StudioGenerateIn):
    client = db()

    # Ambil produk dari Supabase
    found = (
        client.table("products")
        .select("*")
        .eq("id", payload.product_id)
        .limit(1)
        .execute()
        .data
    )

    if not found:
        raise HTTPException(404, "Produk tidak ditemukan")

    p = found[0]

    # Hanya kirim informasi produk yang tersedia
    product_info = {
        "name": p["name"],
        "category": p.get("category"),
        "price": p.get("price"),
        "affiliate_url": str(p.get("affiliate_url", ""))
    }

    api_key = os.getenv("GEMINI_API_KEY")

    if not api_key:
        raise HTTPException(
            status_code=500,
            detail="GEMINI_API_KEY belum dikonfigurasi"
        )

    prompt = f"""
    Kamu adalah asisten pembuat konten affiliate berbahasa Indonesia.

    Buat tepat 9 konten berdasarkan data produk berikut:
    {json.dumps(product_info, ensure_ascii=False)}

    Pembagian:
    - 3 caption dengan gaya berbeda.
    - 3 ide video pendek.
    - 3 konsep visual promosi.

    Aturan penting:
    - Gunakan hanya fakta yang tersedia pada data produk.
    - Jangan mengarang bahan, ukuran, fitur, stok, diskon,
    rating, ulasan, atau manfaat produk.
    - Jika informasi tidak tersedia, jangan membuat klaim.
    - Gunakan bahasa Indonesia yang natural.
    - Konten harus jujur dan tidak menyesatkan.
    - Masukkan affiliate_url sebagai CTA jika relevan.

    Kembalikan JSON valid berupa array dengan 9 objek.
    Setiap objek wajib memiliki:
    - content_type: caption, video_idea, atau visual_concept
    - title: judul konten
    - body: isi konten

    Jangan sertakan markdown atau penjelasan di luar JSON.
    """

    try:
        gemini = genai.Client(
            api_key=api_key,
            http_options=types.HttpOptions(
                retry_options=types.HttpRetryOptions(
                    attempts=5,
                    initial_delay=2.0,
                    max_delay=20.0,
                    exp_base=2.0,
                    jitter=1.0
                )
            )
        )

        response = gemini.models.generate_content(
            model=get_gemini_model(),
            contents=prompt,
            config={
                "response_mime_type": "application/json"
            }
        )

        assets = json.loads(response.text)

        if not isinstance(assets, list) or len(assets) != 9:
            raise ValueError("Gemini tidak menghasilkan tepat 9 konten.")

        allowed_types = {
            "caption",
            "video_idea",
            "visual_concept"
        }

        for item in assets:
            if (
                not isinstance(item, dict)
                or item.get("content_type") not in allowed_types
                or not isinstance(item.get("title"), str)
                or not item["title"].strip()
                or not isinstance(item.get("body"), str)
                or not item["body"].strip()
            ):
                raise ValueError("Format konten dari Gemini tidak valid.")

        # Pastikan masing-masing jenis berjumlah 3
        for content_type in allowed_types:
            total = sum(
                1 for item in assets
                if item["content_type"] == content_type
            )

            if total != 3:
                raise ValueError(
                    f"Jumlah {content_type} tidak sesuai."
                )

        # Siapkan data untuk Supabase
        rows = [
            {
                "product_id": payload.product_id,
                "content_type": item["content_type"],
                "title": item["title"],
                "body": item["body"],
                "status": "draft",
                "generation_source": "gemini_ai"
            }
            for item in assets
        ]

        result = (
            client.table("content_assets")
            .insert(rows)
            .execute()
        )

        return {
            "ok": True,
            "message": "Gemini berhasil menghasilkan 9 konten.",
            "total": len(result.data),
            "items": result.data
        }

    except HTTPException:
        raise

    except Exception as e:
        raise HTTPException(
            status_code=502,
            detail=f"Gagal menghasilkan konten AI: {str(e)}"
        )


@app.patch("/content-studio/{asset_id}")
def update_studio_asset(
    asset_id: str,
    payload: UpdateAssetStatusIn
):
    response = (
        db()
        .table("content_assets")
        .update({"status": payload.status})
        .eq("id", asset_id)
        .execute()
    )

    if not response.data:
        raise HTTPException(
            status_code=404,
            detail="Konten tidak ditemukan."
        )

    return {
        "ok": True,
        "message": "Status berhasil diperbarui.",
        "item": response.data[0]
    }

@app.get("/schedules")
def get_schedules():
    response = (
        db()
        .table("content_schedules")
        .select("*")
        .order("scheduled_date")
        .execute()
    )

    return response.data

@app.post("/schedules")
def create_schedule(payload: ScheduleCreateIn):
    response = (
        db()
        .table("content_schedules")
        .insert(payload.model_dump(mode="json"))
        .execute()
    )

    if not response.data:
        raise HTTPException(
            status_code=400,
            detail="Gagal membuat jadwal."
        )

    return response.data[0]

@app.patch("/schedules/{schedule_id}")
def update_schedule(
    schedule_id: str,
    payload: ScheduleUpdateIn
):
    update_data = payload.model_dump(
        exclude_unset=True,
        exclude_none=True,
        mode="json"
    )

    if not update_data:
        raise HTTPException(
            status_code=400,
            detail="Tidak ada data yang diperbarui."
        )

    response = (
        db()
        .table("content_schedules")
        .update(update_data)
        .eq("id", schedule_id)
        .execute()
    )

    if not response.data:
        raise HTTPException(
            status_code=404,
            detail="Jadwal tidak ditemukan."
        )

    return {
        "ok": True,
        "item": response.data[0]
    }

@app.delete("/schedules/{schedule_id}")
def delete_schedule(schedule_id: str):
    response = (
        db()
        .table("content_schedules")
        .delete()
        .eq("id", schedule_id)
        .execute()
    )

    if not response.data:
        raise HTTPException(
            status_code=404,
            detail="Jadwal tidak ditemukan."
        )

    return {
        "ok": True,
        "message": "Jadwal berhasil dihapus."
    }

@app.patch("/content-studio/{asset_id}/edit")
def edit_studio_asset(
    asset_id: str,
    payload: UpdateAssetIn
):
    update_data = payload.model_dump(
        exclude_unset=True,
        exclude_none=True
    )

    if not update_data:
        raise HTTPException(
            status_code=400,
            detail="Tidak ada perubahan."
        )

    response = (
        db()
        .table("content_assets")
        .update(update_data)
        .eq("id", asset_id)
        .execute()
    )

    if not response.data:
        raise HTTPException(
            status_code=404,
            detail="Konten tidak ditemukan."
        )

    return {
        "ok": True,
        "item": response.data[0]
    }

@app.get("/scheduler/health")
def scheduler_health():
    return {"status": "not_configured", "message": "Cron dispatcher and authenticated publishing adapters are future MVP milestones."}

@app.post("/telegram/approval-job/{job_id}")
async def send_single_approval(job_id: str):
    chat_id = os.getenv("TELEGRAM_CHAT_ID")

    if not chat_id:
        raise HTTPException(
            status_code=400,
            detail="TELEGRAM_CHAT_ID belum dikonfigurasi."
        )

    try:
        client = db()

        response = (
            client.table("publishing_jobs")
            .select("*")
            .eq("id", job_id)
            .eq("status", "pending_approval")
            .limit(1)
            .execute()
        )

        if not response.data:
            raise HTTPException(
                status_code=404,
                detail="Job tidak ditemukan atau sudah diproses."
            )

        job = response.data[0]

        await send_approval_message(
            chat_id=chat_id,
            job=job
        )

        return {
            "success": True,
            "message": "Approval test berhasil dikirim."
        }

    except HTTPException:
        raise

    except Exception:
        raise HTTPException(
            status_code=500,
            detail="Gagal mengirim approval test."
        )


@app.get("/publishing/approvals")
def get_publishing_approvals():
    try:
        client = db()

        response = (
            client.table("publishing_jobs")
            .select("*")
            .order("created_at", desc=True)
            .execute()
        )

        jobs = response.data or []
        storage = image_storage()

        for job in jobs:
            image_path = job.get("media_path")
            job["image_url"] = None

            if job.get("media_type") == "image" and image_path:
                try:
                    signed_result = storage.create_signed_url(
                        image_path,
                        3600
                    )

                    job["image_url"] = (
                        signed_result.get("signedURL")
                        or signed_result.get("signed_url")
                    )

                except Exception:
                    job["image_url"] = None

        return {
            "success": True,
            "total": len(jobs),
            "jobs": jobs
        }

    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=f"Gagal mengambil daftar approval: {str(e)}"
        )


@app.post("/publishing/approvals/{job_id}/approve")
def approve_publishing_job(job_id: str):
    try:
        client = db()

        response = (
            client.table("publishing_jobs")
            .select("id, status")
            .eq("id", job_id)
            .eq("status", "pending_approval")
            .limit(1)
            .execute()
        )

        if not response.data:
            raise HTTPException(
                status_code=404,
                detail="Job tidak ditemukan atau sudah diproses."
            )

        updated = (
            client.table("publishing_jobs")
            .update({
                "status": "approved",
                "approved_at": datetime.now(timezone.utc).isoformat()
            })
            .eq("id", job_id)
            .eq("status", "pending_approval")
            .execute()
        )

        if not updated.data:
            raise HTTPException(
                status_code=409,
                detail="Job sudah diproses oleh pengguna lain."
            )

        return {
            "success": True,
            "message": "Job berhasil disetujui.",
            "job": updated.data[0]
        }

    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=f"Gagal menyetujui job: {str(e)}"
        )


@app.post("/publishing/approvals/{job_id}/reject")
def reject_publishing_job(job_id: str):
    try:
        client = db()

        updated = (
            client.table("publishing_jobs")
            .update({"status": "rejected"})
            .eq("id", job_id)
            .eq("status", "pending_approval")
            .execute()
        )

        if not updated.data:
            raise HTTPException(
                status_code=404,
                detail="Job tidak ditemukan atau sudah diproses."
            )

        cleanup = {}
        try:
            cleanup = cleanup_rejected_publishing_job(job_id)
        except Exception:
            cleanup = {}

        return {
            "success": True,
            "message": "Job berhasil ditolak dan aset terkait dibersihkan.",
            "job": updated.data[0],
            "cleanup": cleanup,
        }

    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=f"Gagal menolak job: {str(e)}"
        )

@app.get("/social-accounts")
def list_social_accounts():
    try:
        accounts = get_social_accounts()

        return {
            "success": True,
            "total": len(accounts),
            "accounts": accounts
        }

    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=f"Gagal mengambil akun sosial media: {str(e)}"
        )

@app.get("/social-accounts/status")
def social_accounts_status():
    try:
        accounts = get_social_accounts()

        platforms = ["threads", "instagram", "facebook"]

        status = {}

        for platform in platforms:
            matching = [
                account for account in accounts
                if account["platform"] == platform
            ]

            status[platform] = {
                "connected": any(
                    account["connection_status"] == "connected"
                    for account in matching
                ),
                "total_accounts": len(matching)
            }

        return {
            "success": True,
            "platforms": status
        }

    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=f"Gagal mengambil status koneksi: {str(e)}"
        )

class PublishJobIn(BaseModel):
    account_id: Optional[str] = None
    allow_retry: bool = False


class ProcessThreadsApprovedIn(BaseModel):
    limit: int = 10
    account_id: Optional[str] = None


@app.post("/publishing/jobs/{job_id}/publish")
def publish_single_job(
    job_id: str,
    payload: Optional[PublishJobIn] = Body(default=None),
):
    client = db()
    job_resp = (
        client.table("publishing_jobs")
        .select("id, platform")
        .eq("id", job_id)
        .limit(1)
        .execute()
    )

    if not job_resp.data:
        raise HTTPException(
            status_code=404,
            detail="Publishing job tidak ditemukan.",
        )

    platform = job_resp.data[0].get("platform")
    if platform != "threads":
        raise HTTPException(
            status_code=501,
            detail=f"Publisher otomatis untuk platform {platform} belum tersedia. Saat ini baru Threads yang aktif.",
        )

    account_id = payload.account_id if payload else None
    allow_retry = payload.allow_retry if payload else False

    return publish_threads_job(
        job_id=job_id,
        account_id=account_id,
        allow_retry=allow_retry,
    )


@app.post("/publishing/threads/process-approved")
def process_approved_threads(
    payload: Optional[ProcessThreadsApprovedIn] = Body(default=None),
):
    limit = payload.limit if payload else 10
    account_id = payload.account_id if payload else None

    return publish_approved_threads_jobs(
        limit=max(1, min(limit, 50)),
        account_id=account_id,
    )


@app.post("/social-accounts/{account_id}/refresh")
def refresh_social_account(account_id: str):
    return refresh_threads_long_lived_token(account_id)


@app.post("/social-accounts/{account_id}/disconnect")
def disconnect_account(account_id: str):
    account = disconnect_social_account(account_id)
    return {
        "success": True,
        "message": "Koneksi akun berhasil diputuskan.",
        "account": account,
    }


@app.get("/social-accounts/{account_id}")
def social_account_detail(account_id: str):
    try:
        account = get_social_account_by_id(account_id)

        return {
            "success": True,
            "account": account
        }

    except HTTPException:
        raise

    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=f"Gagal mengambil detail akun: {str(e)}"
        )

@app.get("/browserless-test")
def browserless_test():
    token = os.getenv("BROWSERLESS_TOKEN")

    if not token:
        raise HTTPException(
            status_code=500,
            detail="BROWSERLESS_TOKEN belum dikonfigurasi."
        )

    endpoint = (
        "https://production-sfo.browserless.io/content"
    )

    try:
        response = httpx.post(
            endpoint,
            params={"token": token},
            json={
                "url": "https://example.com/"
            },
            headers={
                "Cache-Control": "no-cache",
                "Content-Type": "application/json"
            },
            timeout=60.0
        )

        response.raise_for_status()

        html_content = response.text

        return {
            "success": True,
            "message": "Browserless Content API berhasil.",
            "html_length": len(html_content),
            "contains_example_domain": (
                "Example Domain" in html_content
            )
        }

    except httpx.HTTPStatusError as exc:
        print(
            "BROWSERLESS HTTP ERROR:",
            exc.response.status_code,
            exc.response.text[:1000]
        )

        raise HTTPException(
            status_code=502,
            detail=f"Browserless HTTP error: {exc.response.status_code}"
        )

    except Exception as exc:
        print(
            "BROWSERLESS ERROR:",
            type(exc).__name__,
            str(exc)[:1000]
        )

        raise HTTPException(
            status_code=502,
            detail="Browserless Content API gagal."
        )
    token = os.getenv("BROWSERLESS_TOKEN")

    if not token:
        raise HTTPException(
            status_code=500,
            detail="BROWSERLESS_TOKEN belum dikonfigurasi."
        )

    ws_endpoint = (
        f"wss://production-sfo.browserless.io?token={token}"
    )

    stage = "memulai koneksi"

    try:
        stage = "menghubungkan ke Browserless"

        with sync_playwright() as p:
            browser = p.chromium.connect_over_cdp(
                ws_endpoint,
                timeout=30000
            )

            try:
                stage = "membuat halaman browser"

                page = browser.new_page()

                stage = "membuka halaman pengujian"

                page.goto(
                    "https://example.com",
                    wait_until="domcontentloaded",
                    timeout=30000
                )

                title = page.title()

                page.close()

                return {
                    "success": True,
                    "message": "Browserless berhasil terhubung.",
                    "browser": "Chromium",
                    "page_title": title
                }

            finally:
                browser.close()

    except Exception as exc:
        error_message = str(exc).replace(token, "[REDACTED]")

        print(
            f"BROWSERLESS ERROR [{stage}]: "
            f"{type(exc).__name__}: {error_message[:1000]}"
        )

        raise HTTPException(
            status_code=502,
            detail=f"Browserless gagal pada tahap: {stage}. Periksa Vercel Logs."
        )

    except Exception:
        print("Browserless connection test failed.")
        raise HTTPException(
            status_code=502,
            detail="Koneksi Browserless gagal. Periksa token dan konfigurasi."
        )