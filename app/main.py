from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from app.config import MANUALS_DIR, TEMPLATES_DIR, USP_IMAGES_DIR
from app.crawlers.custom_generic import _slugify, discover_categories_from_homepage
from app.crawlers.registry import (
    get_all_categories_for_manufacturer,
    get_crawler,
    is_builtin_manufacturer,
    list_manufacturers,
)
from app.database import (
    create_schedule,
    delete_custom_category,
    delete_custom_manufacturer,
    delete_schedule,
    get_conn,
    get_dashboard_stats,
    get_job,
    get_product_detail,
    get_settings,
    init_db,
    list_custom_categories,
    list_custom_manufacturers,
    list_jobs,
    list_schedules,
    query_products,
    toggle_schedule,
    update_settings,
    upsert_custom_category,
    upsert_custom_manufacturer,
)
from app.exporter import export_to_excel
from app.gdrive_sync import sync_crawl_results_to_gdrive
from app.job_runner import job_manager
from app.scheduler import weekly_scheduler


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    weekly_scheduler.start()
    yield
    weekly_scheduler.shutdown()


app = FastAPI(title="가전제품 정보 크롤러", version="1.0.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

app.mount("/files/manuals", StaticFiles(directory=str(MANUALS_DIR)), name="manuals")
app.mount("/files/usp_images", StaticFiles(directory=str(USP_IMAGES_DIR)), name="usp_images")


# --- Request models ---

class StartCrawlRequest(BaseModel):
    manufacturer: str
    category_ids: list[str]
    mode: str = "full"  # 'full' or 'price_only'
    download_manuals: Optional[bool] = None
    extract_image_usp: Optional[bool] = None
    max_products: Optional[int] = None


class CreateScheduleRequest(BaseModel):
    name: str
    manufacturer: str
    categories: list[str]
    mode: str = "price_only"  # 'full' or 'price_only'
    day_of_week: str = "mon"  # mon, tue, wed, thu, fri, sat, sun
    hour: int = 3
    minute: int = 0
    enabled: bool = True


class ToggleScheduleRequest(BaseModel):
    enabled: bool


class UpdateSettingsRequest(BaseModel):
    download_manuals: Optional[bool] = None
    extract_image_usp: Optional[bool] = None
    gemini_api_key: Optional[str] = None
    max_usp_images_per_product: Optional[int] = None
    gdrive_auto_upload: Optional[bool] = None
    gdrive_account: Optional[str] = None
    gdrive_folder_id: Optional[str] = None
    gdrive_cleanup_local: Optional[bool] = None


class CustomManufacturerRequest(BaseModel):
    id: Optional[str] = None
    name: str
    site_url: str
    status_note: str = ""
    use_browser: bool = True


class DiscoverCategoriesRequest(BaseModel):
    site_url: str
    use_browser: bool = True


class CustomCategoryRequest(BaseModel):
    manufacturer_id: str
    id: Optional[str] = None
    name: str
    group: str = "커스텀 카테고리"
    url: str
    product_url_pattern: str = ""
    css_selector: str = ""
    use_browser: bool = True


class BulkCustomCategoriesRequest(BaseModel):
    manufacturer_id: str
    categories: list[CustomCategoryRequest]


# --- UI ---

@app.get("/", response_class=HTMLResponse)
async def index():
    html_path = TEMPLATES_DIR / "index.html"
    return HTMLResponse(html_path.read_text(encoding="utf-8"))


# --- Manufacturers & Categories ---

@app.get("/api/manufacturers")
async def api_manufacturers():
    return {"manufacturers": list_manufacturers()}


@app.get("/api/manufacturers/{manufacturer_id}/categories")
async def api_categories(manufacturer_id: str, refresh: bool = False):
    crawler = get_crawler(manufacturer_id)
    if not crawler:
        raise HTTPException(status_code=404, detail="제조사를 찾을 수 없습니다.")
    cats = await get_all_categories_for_manufacturer(manufacturer_id, force_refresh=refresh)
    return {
        "manufacturer": crawler.manufacturer_id,
        "manufacturer_name": crawler.manufacturer_name,
        "implemented": crawler.implemented,
        "status_note": crawler.status_note,
        "is_custom": not is_builtin_manufacturer(manufacturer_id),
        "categories": [
            {
                "id": c.id,
                "name": c.name,
                "group": c.group,
                "url": c.url,
                "is_custom": bool((c.extra or {}).get("is_custom", False)),
            }
            for c in cats
        ],
    }


# --- Custom Dynamic Manufacturers & Categories ---

@app.get("/api/custom-manufacturers")
async def api_list_custom_manufacturers():
    mfrs = list_custom_manufacturers()
    all_cats = list_custom_categories()
    cats_by_mfr: dict[str, list[dict]] = {}
    for c in all_cats:
        cats_by_mfr.setdefault(c["manufacturer_id"], []).append(c)
    for m in mfrs:
        m["categories"] = cats_by_mfr.get(m["id"], [])
    return {"custom_manufacturers": mfrs, "all_custom_categories": all_cats}


@app.post("/api/custom-manufacturers")
async def api_upsert_custom_manufacturer(req: CustomManufacturerRequest):
    if not req.name.strip() or not req.site_url.strip():
        raise HTTPException(status_code=400, detail="회사명과 공식 홈페이지 URL을 입력하세요.")
    site_url = req.site_url.strip()
    if not site_url.startswith(("http://", "https://")):
        site_url = "https://" + site_url
    mfr_id = _slugify(req.id or req.name, "company")
    if is_builtin_manufacturer(mfr_id):
        raise HTTPException(status_code=400, detail=f"'{mfr_id}'는 기본 내장 제조사 ID입니다. 다른 ID를 사용하세요.")
    saved = upsert_custom_manufacturer(
        mfr_id=mfr_id,
        name=req.name.strip(),
        site_url=site_url,
        status_note=req.status_note,
        use_browser=req.use_browser,
    )
    return {"manufacturer": saved}


@app.delete("/api/custom-manufacturers/{manufacturer_id}")
async def api_delete_custom_manufacturer(manufacturer_id: str):
    if is_builtin_manufacturer(manufacturer_id):
        raise HTTPException(status_code=400, detail="기본 내장 제조사는 삭제할 수 없습니다.")
    delete_custom_manufacturer(manufacturer_id)
    return {"deleted": manufacturer_id}


@app.post("/api/custom-manufacturers/discover")
async def api_discover_custom_categories(req: DiscoverCategoriesRequest):
    if not req.site_url.strip():
        raise HTTPException(status_code=400, detail="탐색할 홈페이지 URL을 입력하세요.")
    found = await discover_categories_from_homepage(req.site_url.strip(), use_browser=req.use_browser)
    return {"site_url": req.site_url.strip(), "count": len(found), "categories": found}


@app.post("/api/custom-categories")
async def api_upsert_custom_category(req: CustomCategoryRequest):
    if not get_crawler(req.manufacturer_id):
        raise HTTPException(status_code=404, detail="대상 제조사를 먼저 등록하세요.")
    if not req.name.strip() or not req.url.strip():
        raise HTTPException(status_code=400, detail="카테고리명과 목록 페이지 URL을 입력하세요.")
    url = req.url.strip()
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    cat_id = _slugify(req.id or req.name, "cat")
    saved = upsert_custom_category(
        manufacturer_id=req.manufacturer_id,
        cat_id=cat_id,
        name=req.name.strip(),
        url=url,
        group=req.group or "커스텀 카테고리",
        product_url_pattern=req.product_url_pattern,
        css_selector=req.css_selector,
        use_browser=req.use_browser,
    )
    return {"category": saved}


@app.post("/api/custom-categories/bulk")
async def api_bulk_upsert_custom_categories(req: BulkCustomCategoriesRequest):
    if not get_crawler(req.manufacturer_id):
        raise HTTPException(status_code=404, detail="대상 제조사를 먼저 등록하세요.")
    saved_list = []
    for c in req.categories:
        if not c.name.strip() or not c.url.strip():
            continue
        url = c.url.strip()
        if not url.startswith(("http://", "https://")):
            url = "https://" + url
        cat_id = _slugify(c.id or c.name, "cat")
        saved_list.append(
            upsert_custom_category(
                manufacturer_id=req.manufacturer_id,
                cat_id=cat_id,
                name=c.name.strip(),
                url=url,
                group=c.group or "커스텀 카테고리",
                product_url_pattern=c.product_url_pattern,
                css_selector=c.css_selector,
                use_browser=c.use_browser,
            )
        )
    return {"saved_count": len(saved_list), "categories": saved_list}


@app.delete("/api/custom-categories/{manufacturer_id}/{cat_id}")
async def api_delete_custom_category(manufacturer_id: str, cat_id: str):
    delete_custom_category(manufacturer_id, cat_id)
    return {"deleted": cat_id, "manufacturer_id": manufacturer_id}


# --- Crawl Jobs ---

@app.post("/api/crawl")
async def api_start_crawl(req: StartCrawlRequest):
    crawler = get_crawler(req.manufacturer)
    if not crawler:
        raise HTTPException(status_code=404, detail="제조사를 찾을 수 없습니다.")
    if not crawler.implemented:
        raise HTTPException(
            status_code=400,
            detail=f"{crawler.manufacturer_name} 크롤러는 2단계 확장 예정입니다. 현재 LG전자 크롤러가 완전히 활성화되어 있습니다.",
        )
    if not req.category_ids:
        raise HTTPException(status_code=400, detail="크롤링할 제품 카테고리를 1개 이상 선택하세요.")

    job_type = "manual_price" if req.mode == "price_only" else "manual_full"
    job_id = await job_manager.start_crawl_job(
        manufacturer=req.manufacturer,
        category_ids=req.category_ids,
        mode=req.mode,
        job_type=job_type,
        download_manuals=req.download_manuals,
        extract_image_usp=req.extract_image_usp,
        max_products=req.max_products,
    )
    return {"job_id": job_id, "status": "running"}


@app.get("/api/jobs")
async def api_list_jobs(limit: int = 20):
    jobs = list_jobs(limit=limit)
    for j in jobs:
        j["is_live"] = job_manager.is_running(j["id"])
    return {"jobs": jobs}


@app.get("/api/jobs/{job_id}")
async def api_get_job(job_id: int):
    job = get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="작업을 찾을 수 없습니다.")
    job["is_live"] = job_manager.is_running(job_id)
    return job


@app.post("/api/jobs/{job_id}/cancel")
async def api_cancel_job(job_id: int):
    cancelled = job_manager.cancel_job(job_id)
    return {"job_id": job_id, "cancel_requested": cancelled}


# --- Dashboard & Products ---

@app.get("/api/stats")
async def api_stats():
    return get_dashboard_stats()


@app.get("/api/products")
async def api_products(
    manufacturer: Optional[str] = None,
    category_id: Optional[str] = None,
    search: Optional[str] = None,
    limit: int = Query(default=200, le=2000),
    offset: int = 0,
):
    return query_products(
        manufacturer=manufacturer or None,
        category_id=category_id or None,
        search=search or None,
        limit=limit,
        offset=offset,
    )


@app.get("/api/products/{product_id}")
async def api_product_detail(product_id: int):
    detail = get_product_detail(product_id)
    if not detail:
        raise HTTPException(status_code=404, detail="제품을 찾을 수 없습니다.")
    return detail


@app.get("/api/manuals/{manual_id}/download")
async def api_download_manual(manual_id: int):
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM product_manuals WHERE id = ?", (manual_id,)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="매뉴얼을 찾을 수 없습니다.")
    local_path = Path(row["local_path"] or "")
    if not local_path.exists():
        raise HTTPException(status_code=404, detail="로컬 매뉴얼 파일이 존재하지 않습니다.")
    return FileResponse(
        path=str(local_path),
        filename=local_path.name,
        media_type="application/pdf",
    )


# --- Excel Export ---

@app.get("/api/export/excel")
async def api_export_excel(
    manufacturer: Optional[str] = None,
    category_id: Optional[str] = None,
):
    out_path = export_to_excel(
        manufacturer=manufacturer or None,
        category_id=category_id or None,
    )
    return FileResponse(
        path=str(out_path),
        filename=out_path.name,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


# --- Weekly Schedules ---

@app.get("/api/schedules")
async def api_list_schedules():
    schedules = list_schedules()
    next_runs = weekly_scheduler.get_next_runs()
    for s in schedules:
        s["next_run_at"] = next_runs.get(s["id"], "-")
    return {"schedules": schedules}


@app.post("/api/schedules")
async def api_create_schedule(req: CreateScheduleRequest):
    crawler = get_crawler(req.manufacturer)
    if not crawler:
        raise HTTPException(status_code=404, detail="제조사를 찾을 수 없습니다.")
    sid = create_schedule(
        name=req.name,
        manufacturer=crawler.manufacturer_id,
        manufacturer_name=crawler.manufacturer_name,
        categories=req.categories or ["*"],
        mode=req.mode,
        day_of_week=req.day_of_week,
        hour=req.hour,
        minute=req.minute,
        enabled=req.enabled,
    )
    weekly_scheduler.sync_schedules()
    return {"id": sid}


@app.patch("/api/schedules/{schedule_id}")
async def api_toggle_schedule(schedule_id: int, req: ToggleScheduleRequest):
    toggle_schedule(schedule_id, req.enabled)
    weekly_scheduler.sync_schedules()
    return {"id": schedule_id, "enabled": req.enabled}


@app.delete("/api/schedules/{schedule_id}")
async def api_delete_schedule(schedule_id: int):
    delete_schedule(schedule_id)
    weekly_scheduler.sync_schedules()
    return {"deleted": schedule_id}


@app.post("/api/schedules/{schedule_id}/run-now")
async def api_run_schedule_now(schedule_id: int):
    scheds = {s["id"]: s for s in list_schedules()}
    sched = scheds.get(schedule_id)
    if not sched:
        raise HTTPException(status_code=404, detail="스케줄을 찾을 수 없습니다.")
    crawler = get_crawler(sched["manufacturer"])
    if not crawler or not crawler.implemented:
        raise HTTPException(status_code=400, detail="해당 제조사 크롤러는 아직 활성화되지 않았습니다.")
    job_id = await job_manager.start_crawl_job(
        manufacturer=sched["manufacturer"],
        category_ids=sched["categories"],
        mode=sched["mode"],
        job_type="scheduled_price" if sched["mode"] == "price_only" else "scheduled_full",
        schedule_id=schedule_id,
    )
    return {"job_id": job_id}


# --- Settings ---

@app.get("/api/settings")
async def api_get_settings():
    s = get_settings()
    return {
        "download_manuals": s.get("download_manuals", "true").lower() == "true",
        "extract_image_usp": s.get("extract_image_usp", "true").lower() == "true",
        "gemini_api_key_set": bool(s.get("gemini_api_key", "").strip()),
        "max_usp_images_per_product": int(s.get("max_usp_images_per_product", "25")),
        "gdrive_auto_upload": s.get("gdrive_auto_upload", "true").lower() == "true",
        "gdrive_account": s.get("gdrive_account", "ejson93@gmail.com"),
        "gdrive_folder_id": s.get("gdrive_folder_id", "1sjPwHlkL98I8pJUP4Rhj4Ml5F-vgoMYM"),
        "gdrive_cleanup_local": s.get("gdrive_cleanup_local", "true").lower() == "true",
    }


@app.put("/api/settings")
async def api_update_settings(req: UpdateSettingsRequest):
    updates = {}
    if req.download_manuals is not None:
        updates["download_manuals"] = req.download_manuals
    if req.extract_image_usp is not None:
        updates["extract_image_usp"] = req.extract_image_usp
    if req.gemini_api_key is not None:
        updates["gemini_api_key"] = req.gemini_api_key.strip()
    if req.max_usp_images_per_product is not None:
        updates["max_usp_images_per_product"] = max(1, min(60, req.max_usp_images_per_product))
    if req.gdrive_auto_upload is not None:
        updates["gdrive_auto_upload"] = req.gdrive_auto_upload
    if req.gdrive_account is not None:
        updates["gdrive_account"] = req.gdrive_account.strip()
    if req.gdrive_folder_id is not None:
        updates["gdrive_folder_id"] = req.gdrive_folder_id.strip()
    if req.gdrive_cleanup_local is not None:
        updates["gdrive_cleanup_local"] = req.gdrive_cleanup_local
    update_settings(updates)
    return await api_get_settings()


@app.post("/api/gdrive/sync")
async def api_gdrive_sync(
    manufacturer: Optional[str] = None,
    category_id: Optional[str] = None,
):
    s = get_settings()
    out_xlsx = export_to_excel(manufacturer=manufacturer or None, category_id=category_id or None)
    return sync_crawl_results_to_gdrive(
        excel_path=out_xlsx,
        include_db=True,
        include_standalone_html=False,
        folder_id=s.get("gdrive_folder_id", "1sjPwHlkL98I8pJUP4Rhj4Ml5F-vgoMYM"),
        account=s.get("gdrive_account", "ejson93@gmail.com"),
        cleanup_local_after_upload=s.get("gdrive_cleanup_local", "true").lower() == "true",
    )
