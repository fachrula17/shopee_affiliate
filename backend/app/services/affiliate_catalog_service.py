import csv
import io
import re
from datetime import datetime, timedelta, timezone
from uuid import UUID

from fastapi import HTTPException

from app.services.database import db
from app.services.image_storage import delete_storage_files
from app.services.product_image_finder import resolve_product_image_reference

WIB_TZ = timezone(timedelta(hours=7))


def _now_utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _today_wib_date() -> str:
    return datetime.now(WIB_TZ).strftime("%Y-%m-%d")


def _parse_number(raw) -> float | None:
    if raw is None:
        return None
    if isinstance(raw, (int, float)):
        return float(raw)

    text = str(raw).strip()
    if not text:
        return None

    lowered = text.lower().replace("rp", "").replace("idr", "").strip()
    multiplier = 1.0
    if "rb" in lowered or lowered.endswith("k"):
        multiplier = 1000.0
        lowered = lowered.replace("rb", "").rstrip("k").strip()
    elif "jt" in lowered or lowered.endswith("m"):
        multiplier = 1_000_000.0
        lowered = lowered.replace("jt", "").rstrip("m").strip()

    cleaned = re.sub(r"[^0-9.,]", "", lowered)
    if not cleaned:
        return None

    # Handle Indonesian thousand dots vs decimals
    if "," in cleaned and "." in cleaned:
        if cleaned.rfind(",") > cleaned.rfind("."):
            cleaned = cleaned.replace(".", "").replace(",", ".")
        else:
            cleaned = cleaned.replace(",", "")
    elif "." in cleaned:
        parts = cleaned.split(".")
        if len(parts[-1]) == 3 and len(parts[0]) >= 1 and multiplier == 1.0:
            cleaned = cleaned.replace(".", "")
    elif "," in cleaned:
        parts = cleaned.split(",")
        if len(parts[-1]) == 3 and multiplier == 1.0:
            cleaned = cleaned.replace(",", "")
        else:
            cleaned = cleaned.replace(",", ".")

    try:
        return float(cleaned) * multiplier
    except ValueError:
        return None


def _parse_int(raw) -> int | None:
    val = _parse_number(raw)
    if val is None:
        return None
    return int(round(val))


def _parse_bool(raw) -> bool:
    if isinstance(raw, bool):
        return raw
    if raw is None:
        return False
    text = str(raw).strip().lower()
    return text in {"1", "true", "ya", "yes", "y", "ekstra", "extra", "ada"}


def _pick_column(row: dict, aliases: list[str]):
    normalized = {
        str(k).lstrip("\ufeff").strip().lower(): v
        for k, v in row.items()
        if k is not None
    }
    for alias in aliases:
        if alias in normalized and str(normalized[alias]).strip() != "":
            return normalized[alias]
    return None

def _resolve_required_product_image(
    client,
    item: dict,
) -> dict | None:
    """
    Memastikan produk memiliki gambar yang berhasil diunduh dan divalidasi.
    Produk tanpa gambar tidak boleh diteruskan ke database.
    """
    try:
        result = resolve_product_image_reference(
            client=client,
            product_id=None,
            product_name=item.get("name") or "",
            affiliate_url=item.get("affiliate_url") or "",
            existing_image_url=item.get("image_url"),
            category=item.get("category"),
        )

        if not result:
            return None

        image_url = result.get("image_url")
        image_bytes = result.get("image_bytes")

        if not image_url or not image_bytes:
            return None

        return {
            "image_url": image_url,
            "image_bytes": image_bytes,
            "source": result.get("source"),
        }

    except Exception as exc:
        print(
            f"Gagal mencari gambar produk "
            f"'{item.get('name')}': {exc}"
        )
        return None

def parse_shopee_affiliate_csv(file_bytes: bytes) -> list[dict]:
    text = None
    for enc in ("utf-8-sig", "utf-8", "latin-1"):
        try:
            text = file_bytes.decode(enc)
            break
        except UnicodeDecodeError:
            continue

    if not text or not text.strip():
        raise HTTPException(status_code=400, detail="File CSV kosong atau tidak terbaca.")

    sample = text[:2048]
    delimiter = ","
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
        delimiter = dialect.delimiter
    except csv.Error:
        if ";" in sample and "," not in sample:
            delimiter = ";"

    reader = csv.DictReader(io.StringIO(text), delimiter=delimiter)
    if not reader.fieldnames:
        raise HTTPException(status_code=400, detail="Header kolom CSV tidak ditemukan.")

    items = []
    for row in reader:
        name = _pick_column(row, [
            "nama produk", "name", "product name", "product_name", "item name", "item_name", "judul",
        ])
        extra_link = _pick_column(row, [
            "link komisi ekstra", "extra commission link", "affiliate_url",
            "affiliate link", "link affiliate", "offer link", "offer_link",
        ])
        product_link = _pick_column(row, [
            "link produk", "product link", "product_link", "tracking link", "link", "url",
        ])
        affiliate_url = extra_link or product_link
        if not name or not affiliate_url:
            continue

        url_clean = str(affiliate_url).strip()
        if not url_clean.startswith(("http://", "https://")):
            continue

        price = _parse_number(_pick_column(row, ["harga", "price", "harga produk", "product price"]))
        category = _pick_column(row, ["kategori", "category", "kategori produk"])
        image_url = _pick_column(row, ["image_url", "image url", "url gambar", "foto produk", "image"])
        rating = _parse_number(_pick_column(row, ["rating", "ratingstar", "rating_star", "penilaian", "bintang"]))
        sold_count = _parse_int(_pick_column(row, [
            "penjualan", "sold_count", "sold", "sales", "terjual", "jumlah pembelian", "pembelian",
        ]))
        commission = _parse_number(_pick_column(row, [
            "komisi", "commission", "estimasi komisi", "estimated commission",
        ]))
        commission_rate = _parse_number(_pick_column(row, [
            "komisi hingga", "commission_rate", "commission rate", "persentase komisi", "rate",
        ]))
        extra_raw = _pick_column(row, ["extra_commission", "extra commission", "komisi ekstra"])
        extra_commission = (
            bool(extra_link)
            or _parse_bool(extra_raw)
            or (commission is not None and commission > 0)
            or (commission_rate is not None and commission_rate > 0)
        )

        ext_id = _pick_column(row, ["id produk", "external_item_id", "item_id", "item id", "itemid", "product id"])

        items.append({
            "name": str(name).strip(),
            "affiliate_url": url_clean,
            "external_item_id": str(ext_id).strip() if ext_id is not None else None,
            "shop_name": _pick_column(row, ["nama toko", "shop_name", "shop name", "toko"]),
            "price": price,
            "category": str(category).strip() if category else None,
            "image_url": str(image_url).strip() if image_url else None,
            "rating": rating,
            "sold_count": sold_count,
            "commission": commission,
            "commission_rate": commission_rate,
            "extra_commission": extra_commission,
        })

    if not items:
        raise HTTPException(
            status_code=400,
            detail=(
                "Tidak ada baris produk valid di CSV. Pastikan terdapat kolom "
                "nama produk (name/nama produk) dan link affiliate (affiliate_url/link affiliate)."
            ),
        )

    return items


def import_catalog_items(items: list[dict]) -> dict:
    if not items:
        raise HTTPException(
            status_code=400,
            detail="Daftar produk import kosong."
        )

    client = db()
    raw_items = {}

    for item in items:
        url = str(item.get("affiliate_url") or "").strip()
        name = str(item.get("name") or "").strip()

        if not url or not name:
            continue

        raw_items[url] = item

    if not raw_items:
        raise HTTPException(
            status_code=400,
            detail="Tidak ada item valid untuk diimport."
        )

    # Cari dan validasi gambar SEBELUM menyimpan ke katalog.
    deduped = {}
    image_failed = []

    for url, item in raw_items.items():
        image_result = _resolve_required_product_image(client, item)

        if not image_result:
            image_failed.append(item.get("name"))
            print(
                f"Produk dilewati karena gambar tidak ditemukan: "
                f"{item.get('name')}"
            )
            continue

        commission = item.get("commission")

        deduped[url] = {
            "name": str(item.get("name") or "").strip(),
            "affiliate_url": url,
            "external_item_id": item.get("external_item_id"),
            "shop_name": item.get("shop_name"),
            "price": item.get("price"),
            "category": item.get("category"),

            # Hanya URL gambar yang disimpan ke database.
            # image_bytes digunakan untuk memastikan gambar berhasil diunduh.
            "image_url": image_result["image_url"],

            "rating": item.get("rating"),
            "sold_count": item.get("sold_count"),
            "commission": commission,
            "commission_rate": item.get("commission_rate"),
            "extra_commission": bool(
                item.get("extra_commission")
                or (commission is not None and float(commission) > 0)
            ),
            "updated_at": _now_utc_iso(),
        }

    if not deduped:
        raise HTTPException(
            status_code=422,
            detail={
                "message": (
                    "Tidak ada produk yang berhasil diimport "
                    "karena gambar produk tidak ditemukan atau tidak valid."
                ),
                "image_failed": image_failed,
            },
        )

    urls = list(deduped.keys())

    existing_resp = (
        client.table("affiliate_product_catalog")
        .select("id, affiliate_url, status")
        .in_("affiliate_url", urls)
        .execute()
    )

    existing_by_url = {
        r["affiliate_url"]: r
        for r in (existing_resp.data or [])
    }

    inserted_count = 0
    updated_count = 0
    skipped_count = len(image_failed)

    to_insert = []

    for url, payload in deduped.items():
        existing = existing_by_url.get(url)

        if not existing:
            to_insert.append({
                **payload,
                "status": "available",
            })

        elif existing.get("status") in ("available", "rejected"):
            client.table("affiliate_product_catalog").update(
                payload
            ).eq("id", existing["id"]).execute()

            updated_count += 1

        else:
            skipped_count += 1

    if to_insert:
        res = (
            client.table("affiliate_product_catalog")
            .insert(to_insert)
            .execute()
        )
        inserted_count = len(res.data or [])

    return {
        "success": True,
        "total_received": len(raw_items),
        "image_failed": len(image_failed),
        "inserted": inserted_count,
        "updated": updated_count,
        "skipped": skipped_count,
        "failed_products": image_failed,
    }

def list_catalog_items(status: str | None = None, limit: int = 100) -> list[dict]:
    client = db()
    query = (
        client.table("affiliate_product_catalog")
        .select("*")
        .order("created_at", desc=True)
        .limit(limit)
    )
    if status and status != "all":
        query = query.eq("status", status)
    return query.execute().data or []


def delete_catalog_item(catalog_id: str) -> dict:
    try:
        normalized = str(UUID(catalog_id))
    except ValueError:
        raise HTTPException(status_code=400, detail="ID katalog tidak valid.")

    res = (
        db()
        .table("affiliate_product_catalog")
        .delete()
        .eq("id", normalized)
        .execute()
    )
    if not res.data:
        raise HTTPException(status_code=404, detail="Produk katalog tidak ditemukan.")
    return {"success": True, "deleted_id": normalized}


def select_catalog_batch(
    slot: str,
    limit: int = 3,
    min_rating: float = 5.0,
    min_sold_count: int = 101,
) -> dict:
    """
    Memilih maksimal `limit` (3) produk dari `affiliate_product_catalog` berstatus 'available'
    dengan rating >= 5.0, sold_count > 100, dan ada komisi/ekstra komisi.
    Menandai produk tersebut menjadi 'pending_approval' untuk slot hari ini.
    """

    client = db()
    today_date = _today_wib_date()

    if slot != "manual":
        existing_slot_resp = (
            client.table("affiliate_product_catalog")
            .select("id")
            .eq("batch_date", today_date)
            .eq("batch_slot", slot)
            .execute()
        )
        if existing_slot_resp.data:
            return {
                "already_processed": True,
                "batch_date": today_date,
                "batch_slot": slot,
                "selected": [],
            }

    avail_resp = (
        client.table("affiliate_product_catalog")
        .select("*")
        .eq("status", "available")
        .execute()
    )
    rows = avail_resp.data or []

    qualifying = []
    for item in rows:
        try:
            raw_rating = item.get("rating")
            # Export CSV resmi Shopee Affiliate tidak menyertakan kolom rating;
            # jika rating tidak tersedia (None), tetap izinkan lolos selama penjualan > 100 & ada komisi.
            rating_ok = True if raw_rating is None else (float(raw_rating) >= min_rating)
            sold = int(item.get("sold_count")) if item.get("sold_count") is not None else 0
            commission = float(item.get("commission")) if item.get("commission") is not None else 0.0
            has_extra = bool(item.get("extra_commission")) or commission > 0
        except (TypeError, ValueError):
            continue

        if rating_ok and sold >= min_sold_count and has_extra:
            qualifying.append(item)

    qualifying.sort(
        key=lambda p: (
            int(p.get("sold_count") or 0),
            float(p.get("commission") or 0),
            1 if p.get("extra_commission") else 0,
        ),
        reverse=True,
    )

    picks = qualifying[:limit]
    if not picks:
        return {
            "already_processed": False,
            "batch_date": today_date,
            "batch_slot": slot,
            "selected": [],
        }

    pick_ids = [p["id"] for p in picks]
    updated_resp = (
        client.table("affiliate_product_catalog")
        .update({
            "status": "pending_approval",
            "batch_date": today_date,
            "batch_slot": slot,
            "updated_at": _now_utc_iso(),
        })
        .in_("id", pick_ids)
        .eq("status", "available")
        .execute()
    )

    updated_rows = updated_resp.data or picks
    by_id = {row["id"]: row for row in updated_rows}
    ordered_selected = [by_id[p["id"]] for p in picks if p["id"] in by_id]

    return {
        "already_processed": False,
        "batch_date": today_date,
        "batch_slot": slot,
        "selected": ordered_selected,
    }


def approve_catalog_product(catalog_id: str) -> dict:
    try:
        normalized = str(UUID(catalog_id))
    except ValueError:
        return {"success": False, "message": "ID produk katalog tidak valid."}

    client = db()

    item_resp = (
        client.table("affiliate_product_catalog")
        .select("*")
        .eq("id", normalized)
        .limit(1)
        .execute()
    )
    if not item_resp.data:
        return {"success": False, "message": "Produk katalog tidak ditemukan."}

    item = item_resp.data[0]
    current_status = item.get("status")

        # Pastikan gambar tersedia sebelum produk disetujui.
    image_result = _resolve_required_product_image(client, item)

    if not image_result:
        return {
            "success": False,
            "message": (
                "Produk tidak dapat disetujui karena gambar "
                "tidak ditemukan atau tidak valid."
            ),
            "product_name": item.get("name"),
        }

    item["image_url"] = image_result["image_url"]

    # Perbarui URL gambar katalog dengan hasil validasi terbaru.
    client.table("affiliate_product_catalog").update({
        "image_url": image_result["image_url"],
        "updated_at": _now_utc_iso(),
    }).eq("id", normalized).execute()

    item = item_resp.data[0]
    current_status = item.get("status")

    if current_status not in ("pending_approval", "available"):
        return {
            "success": False,
            "message": f"Produk sudah diproses (status: {current_status}).",
        }

    # Pastikan gambar tersedia sebelum produk disetujui.
    image_result = _resolve_required_product_image(client, item)

    if not image_result:
        return {
            "success": False,
            "message": (
                "Produk tidak dapat disetujui karena gambar "
                "tidak ditemukan atau tidak valid."
            ),
            "product_name": item.get("name"),
        }

    item["image_url"] = image_result["image_url"]

    # Perbarui URL gambar katalog.
    client.table("affiliate_product_catalog").update({
        "image_url": image_result["image_url"],
        "updated_at": _now_utc_iso(),
    }).eq("id", normalized).execute()

    claim_resp = (
        client.table("affiliate_product_catalog")
        .update({
            "status": "approved",
            "approved_at": _now_utc_iso(),
            "updated_at": _now_utc_iso(),
        })
        .eq("id", normalized)
        .eq("status", current_status)
        .execute()
    )
    if not claim_resp.data:
        return {"success": False, "message": "Produk sudah diproses oleh permintaan lain."}

    existing_prod = (
        client.table("products")
        .select("*")
        .eq("affiliate_url", item["affiliate_url"])
        .limit(1)
        .execute()
    )

    product_payload = {
        "name": item["name"],
        "affiliate_url": item["affiliate_url"],
        "price": item.get("price"),
        "category": item.get("category"),
        "image_url": item.get("image_url"),
        "rating": item.get("rating"),
        "sold_count": item.get("sold_count"),
        "commission": item.get("commission"),
        "source": "affiliate_catalog",
        "status": "waiting",
    }

    try:
        if existing_prod.data:
            product = existing_prod.data[0]
            upd_prod = client.table("products").update(product_payload).eq("id", product["id"]).execute()
            if upd_prod.data:
                product = upd_prod.data[0]
        else:
            ins_prod = client.table("products").insert(product_payload).execute()
            if not ins_prod.data:
                raise RuntimeError("Gagal menyimpan produk yang disetujui ke tabel products.")
            product = ins_prod.data[0]

        client.table("affiliate_product_catalog").update({
            "status": "approved",
            "imported_product_id": product["id"],
            "updated_at": _now_utc_iso(),
        }).eq("id", normalized).execute()
    except Exception:
        client.table("affiliate_product_catalog").update({
            "status": current_status,
            "updated_at": _now_utc_iso(),
        }).eq("id", normalized).execute()
        raise

    return {
        "success": True,
        "decision": "approved",
        "catalog_id": normalized,
        "product": product,
        "product_id": product["id"],
    }


def purge_product_and_catalog_assets(
    product_id: str | None = None,
    catalog_id: str | None = None,
    affiliate_url: str | None = None,
) -> dict:
    """
    Menghapus data produk yang ditolak dari `products`, `affiliate_product_catalog`,
    `agent_runs`/`image_assets`, serta menghapus file gambar terkait di Supabase Storage.
    """

    client = db()
    product_ids: set[str] = set()
    catalog_ids: set[str] = set()
    urls: set[str] = set()

    if product_id:
        product_ids.add(str(product_id))
    if catalog_id:
        catalog_ids.add(str(catalog_id))
    if affiliate_url:
        urls.add(str(affiliate_url))

    if catalog_id:
        cat_resp = (
            client.table("affiliate_product_catalog")
            .select("id, imported_product_id, affiliate_url")
            .eq("id", str(catalog_id))
            .limit(1)
            .execute()
        )
        for row in (cat_resp.data or []):
            if row.get("imported_product_id"):
                product_ids.add(str(row["imported_product_id"]))
            if row.get("affiliate_url"):
                urls.add(str(row["affiliate_url"]))

    if product_id:
        prod_resp = (
            client.table("products")
            .select("id, affiliate_url")
            .eq("id", str(product_id))
            .limit(1)
            .execute()
        )
        for row in (prod_resp.data or []):
            if row.get("affiliate_url"):
                urls.add(str(row["affiliate_url"]))

    for url in list(urls):
        by_url_prod = (
            client.table("products")
            .select("id")
            .eq("affiliate_url", url)
            .execute()
        )
        for row in (by_url_prod.data or []):
            product_ids.add(str(row["id"]))

        by_url_cat = (
            client.table("affiliate_product_catalog")
            .select("id")
            .eq("affiliate_url", url)
            .execute()
        )
        for row in (by_url_cat.data or []):
            catalog_ids.add(str(row["id"]))

    for pid in list(product_ids):
        by_imp_cat = (
            client.table("affiliate_product_catalog")
            .select("id")
            .eq("imported_product_id", pid)
            .execute()
        )
        for row in (by_imp_cat.data or []):
            catalog_ids.add(str(row["id"]))

    run_ids: set[str] = set()
    for pid in product_ids:
        runs_resp = (
            client.table("agent_runs")
            .select("id")
            .eq("product_id", pid)
            .execute()
        )
        for row in (runs_resp.data or []):
            run_ids.add(str(row["id"]))

    storage_paths: list[str] = []

    for pid in product_ids:
        assets_resp = (
            client.table("image_assets")
            .select("id, image_path")
            .eq("product_id", pid)
            .execute()
        )
        for row in (assets_resp.data or []):
            if row.get("image_path"):
                storage_paths.append(row["image_path"])

    for rid in run_ids:
        run_assets_resp = (
            client.table("image_assets")
            .select("id, image_path")
            .eq("run_id", rid)
            .execute()
        )
        for row in (run_assets_resp.data or []):
            if row.get("image_path"):
                storage_paths.append(row["image_path"])

        jobs_resp = (
            client.table("publishing_jobs")
            .select("id, media_path")
            .eq("run_id", rid)
            .execute()
        )
        for row in (jobs_resp.data or []):
            if row.get("media_path"):
                storage_paths.append(row["media_path"])

    deleted_files = delete_storage_files(storage_paths)

    for pid in product_ids:
        client.table("image_assets").delete().eq("product_id", pid).execute()
    for rid in run_ids:
        client.table("image_assets").delete().eq("run_id", rid).execute()
        client.table("agent_runs").delete().eq("id", rid).execute()

    for pid in product_ids:
        client.table("products").delete().eq("id", pid).execute()
    for cid in catalog_ids:
        client.table("affiliate_product_catalog").delete().eq("id", cid).execute()

    return {
        "deleted_products": len(product_ids),
        "deleted_catalog_items": len(catalog_ids),
        "deleted_storage_files": deleted_files,
    }


def cleanup_rejected_publishing_job(job_id: str) -> dict:
    """
    Saat publishing_job ditolak, hapus file gambarnya di Storage jika tidak dipakai job lain,
    dan jika seluruh job dalam run tersebut ditolak, hapus produk beserta katalog & asetnya.
    """

    client = db()
    job_resp = (
        client.table("publishing_jobs")
        .select("id, run_id, media_path, status")
        .eq("id", str(job_id))
        .limit(1)
        .execute()
    )
    if not job_resp.data:
        return {"deleted_storage_files": [], "purged_product": False}

    job = job_resp.data[0]
    run_id = job.get("run_id")
    media_path = job.get("media_path")
    deleted_files: list[str] = []

    if media_path:
        deleted_files = delete_storage_files([media_path])
        client.table("image_assets").delete().eq("image_path", media_path).execute()

    purged_product = False
    if run_id:
        sibling_resp = (
            client.table("publishing_jobs")
            .select("id, status")
            .eq("run_id", str(run_id))
            .execute()
        )
        siblings = sibling_resp.data or []
        active_statuses = {"pending_approval", "approved", "publishing", "published"}
        has_active_or_published = any(
            s.get("status") in active_statuses for s in siblings
        )
        if siblings and not has_active_or_published:
            run_resp = (
                client.table("agent_runs")
                .select("product_id")
                .eq("id", str(run_id))
                .limit(1)
                .execute()
            )
            product_id = run_resp.data[0].get("product_id") if run_resp.data else None
            if product_id:
                purge_product_and_catalog_assets(product_id=str(product_id))
                purged_product = True

    return {
        "deleted_storage_files": deleted_files,
        "purged_product": purged_product,
    }


def reject_catalog_product(catalog_id: str) -> dict:
    try:
        normalized = str(UUID(catalog_id))
    except ValueError:
        return {"success": False, "message": "ID produk katalog tidak valid."}

    client = db()
    item_resp = (
        client.table("affiliate_product_catalog")
        .select("id, name, affiliate_url, imported_product_id, status")
        .eq("id", normalized)
        .limit(1)
        .execute()
    )
    if not item_resp.data:
        return {
            "success": False,
            "message": "Produk tidak ditemukan atau sudah dihapus.",
        }

    item = item_resp.data[0]
    purge_summary = purge_product_and_catalog_assets(
        product_id=item.get("imported_product_id"),
        catalog_id=normalized,
        affiliate_url=item.get("affiliate_url"),
    )

    return {
        "success": True,
        "decision": "rejected",
        "deleted": True,
        "catalog_id": normalized,
        "product_name": item.get("name"),
        **purge_summary,
    }
