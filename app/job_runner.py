from __future__ import annotations

import asyncio
import traceback
from pathlib import Path
from typing import Optional

from app.crawlers.custom_generic import GenericCustomCrawler
from app.crawlers.registry import get_all_categories_for_manufacturer, get_crawler, is_builtin_manufacturer
from app.database import (
    create_job,
    finish_job,
    get_settings,
    mark_schedule_ran,
    update_job_progress,
    upsert_product,
)
from app.exporter import export_to_excel
from app.gdrive_sync import sync_crawl_results_to_gdrive


class CrawlJobManager:
    def __init__(self) -> None:
        self._tasks: dict[int, asyncio.Task] = {}
        self._cancel_flags: set[int] = set()

    def is_running(self, job_id: int) -> bool:
        t = self._tasks.get(job_id)
        return t is not None and not t.done()

    def cancel_job(self, job_id: int) -> bool:
        self._cancel_flags.add(job_id)
        return self.is_running(job_id)

    async def start_crawl_job(
        self,
        *,
        manufacturer: str,
        category_ids: list[str],
        mode: str = "full",  # 'full' or 'price_only'
        job_type: str = "manual_full",
        download_manuals: Optional[bool] = None,
        extract_image_usp: Optional[bool] = None,
        max_products: Optional[int] = None,
        schedule_id: Optional[int] = None,
    ) -> int:
        crawler = get_crawler(manufacturer)
        if not crawler:
            raise ValueError(f"지원하지 않는 제조사입니다: {manufacturer}")

        settings = get_settings()
        dl_manuals = (
            download_manuals
            if download_manuals is not None
            else settings.get("download_manuals", "true").lower() == "true"
        )
        do_img_usp = (
            extract_image_usp
            if extract_image_usp is not None
            else settings.get("extract_image_usp", "true").lower() == "true"
        )
        gemini_key = settings.get("gemini_api_key", "")

        job_id = create_job(job_type, crawler.manufacturer_id, crawler.manufacturer_name, category_ids)

        task = asyncio.create_task(
            self._run_job(
                job_id=job_id,
                manufacturer=manufacturer,
                category_ids=category_ids,
                price_only=(mode == "price_only"),
                download_manuals=dl_manuals,
                extract_image_usp=do_img_usp,
                gemini_api_key=gemini_key,
                max_products=max_products,
                schedule_id=schedule_id,
            )
        )
        self._tasks[job_id] = task
        return job_id

    async def _run_job(
        self,
        *,
        job_id: int,
        manufacturer: str,
        category_ids: list[str],
        price_only: bool,
        download_manuals: bool,
        extract_image_usp: bool,
        gemini_api_key: str,
        max_products: Optional[int],
        schedule_id: Optional[int],
    ) -> None:
        crawler = get_crawler(manufacturer)
        if not crawler:
            finish_job(job_id, "failed", f"Unknown manufacturer: {manufacturer}")
            return

        total_saved = 0
        total_manuals = 0
        downloaded_manual_paths: list[Path] = []
        settings = get_settings()

        try:
            update_job_progress(job_id, f"{crawler.manufacturer_name} 카테고리 목록 확인 중...")
            all_cats = await get_all_categories_for_manufacturer(manufacturer)
            cat_map = {c.id: c for c in all_cats}

            if "*" in category_ids or not category_ids:
                selected_cats = all_cats
            else:
                selected_cats = [cat_map[cid] for cid in category_ids if cid in cat_map]

            if not selected_cats:
                finish_job(job_id, "failed", "선택된 카테고리를 찾을 수 없습니다.")
                return

            mode_label = "주간 가격 업데이트" if price_only else "전체 상세 크롤링"
            update_job_progress(
                job_id,
                f"[{mode_label}] {len(selected_cats)}개 카테고리 크롤링 시작: "
                + ", ".join(c.name for c in selected_cats[:10])
                + ("..." if len(selected_cats) > 10 else ""),
            )

            for c_idx, cat in enumerate(selected_cats, start=1):
                if job_id in self._cancel_flags:
                    update_job_progress(job_id, "사용자에 의해 크롤링이 중단되었습니다.")
                    finish_job(job_id, "cancelled")
                    return

                update_job_progress(
                    job_id,
                    f"({c_idx}/{len(selected_cats)}) [{cat.name}] 카테고리 크롤링 시작...",
                )

                def _cb(msg: str, proc: Optional[int] = None, tot: Optional[int] = None) -> None:
                    update_job_progress(
                        job_id,
                        f"[{cat.name}] {msg}",
                        processed=(total_saved + proc) if proc is not None else None,
                        total=(total_saved + tot) if tot is not None else None,
                        manuals_downloaded=total_manuals,
                    )

                saved_in_cat = 0

                def _on_prod(prod) -> None:
                    nonlocal total_saved, total_manuals, saved_in_cat
                    upsert_product(prod, price_only=price_only)
                    total_saved += 1
                    saved_in_cat += 1
                    for m in prod.manuals:
                        if m.local_path:
                            total_manuals += 1
                            downloaded_manual_paths.append(Path(m.local_path))

                active_crawler = crawler
                if is_builtin_manufacturer(manufacturer) and (cat.extra or {}).get("is_custom"):
                    active_crawler = GenericCustomCrawler(
                        manufacturer_id=crawler.manufacturer_id,
                        manufacturer_name=crawler.manufacturer_name,
                        site_url=crawler.site_url,
                        use_browser=bool((cat.extra or {}).get("use_browser", True)),
                    )

                products = await active_crawler.crawl_category(
                    cat,
                    price_only=price_only,
                    download_manuals=download_manuals,
                    extract_image_usp=extract_image_usp,
                    gemini_api_key=gemini_api_key,
                    max_products=max_products,
                    progress_cb=_cb,
                    on_product_ready=_on_prod,
                    cancel_check=lambda: job_id in self._cancel_flags,
                )

                # Fallback for crawlers that don't invoke on_product_ready
                if saved_in_cat == 0 and products:
                    for prod in products:
                        _on_prod(prod)

                update_job_progress(
                    job_id,
                    f"[{cat.name}] 완료 — {len(products)}개 제품 DB 반영 (누적 {total_saved}개, 매뉴얼 {total_manuals}건)",
                    processed=total_saved,
                    manuals_downloaded=total_manuals,
                )

            if schedule_id is not None:
                mark_schedule_ran(schedule_id)

            if job_id in self._cancel_flags:
                finish_job(job_id, "cancelled")
            else:
                # Auto-upload crawled results directly to Google Drive (ejson93@gmail.com)
                if settings.get("gdrive_auto_upload", "true").lower() == "true" and total_saved > 0:
                    gdrive_acc = settings.get("gdrive_account", "ejson93@gmail.com")
                    gdrive_fid = settings.get("gdrive_folder_id", "1sjPwHlkL98I8pJUP4Rhj4Ml5F-vgoMYM")
                    cleanup_local = settings.get("gdrive_cleanup_local", "true").lower() == "true"
                    update_job_progress(job_id, f"Google Drive({gdrive_acc})로 엑셀·DB·매뉴얼 자동 저장 중...")
                    cat_filter = selected_cats[0].id if len(selected_cats) == 1 else None
                    out_xlsx = export_to_excel(manufacturer=manufacturer, category_id=cat_filter)
                    sync_res = await asyncio.to_thread(
                        sync_crawl_results_to_gdrive,
                        excel_path=out_xlsx,
                        manual_paths=downloaded_manual_paths,
                        include_db=True,
                        folder_id=gdrive_fid,
                        account=gdrive_acc,
                        cleanup_local_after_upload=cleanup_local,
                    )
                    if sync_res.get("uploaded"):
                        names = ", ".join(u["file"] for u in sync_res["uploaded"][:5])
                        update_job_progress(
                            job_id,
                            f"Google Drive({gdrive_acc}) 업로드 완료 ({len(sync_res['uploaded'])}개 파일: {names}) | 로컬 임시파일 정리: {len(sync_res['cleaned_local'])}건",
                        )
                    elif sync_res.get("errors"):
                        update_job_progress(job_id, f"Google Drive 업로드 안내: {sync_res['errors'][0].get('error', '')[:180]}")

                update_job_progress(
                    job_id,
                    f"크롤링 완료! 총 {total_saved}개 제품 저장, 매뉴얼 {total_manuals}건 처리 완료.",
                    processed=total_saved,
                    manuals_downloaded=total_manuals,
                )
                finish_job(job_id, "completed")
        except Exception as exc:
            err = f"{type(exc).__name__}: {exc}"
            update_job_progress(job_id, f"오류 발생: {err}\n{traceback.format_exc()[-400:]}")
            finish_job(job_id, "failed", err)
        finally:
            self._cancel_flags.discard(job_id)


job_manager = CrawlJobManager()
