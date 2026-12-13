#!/usr/bin/env python3
"""
CLI runner for GitHub Actions weekly/manual crawls and local batch automation.
Supports:
  --categories major          -> All major home appliances (TV, 냉장고, 김치냉장고, 세탁기, 건조기, 에어컨, 공기청정기, 식기세척기, 청소기 등)
  --categories all / *        -> Every category of the manufacturer
  --categories TV,냉장고      -> Match by category ID OR Korean category name
  --max-runtime-minutes 75    -> Gracefully stop before GitHub Actions 90m timeout so DB/Excel/HTML always commit!
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.crawlers.custom_generic import GenericCustomCrawler
from app.crawlers.registry import get_all_categories_for_manufacturer, get_crawler, is_builtin_manufacturer, list_manufacturers
from app.database import get_dashboard_stats, init_db, upsert_product
from app.exporter import export_to_excel
from app.gdrive_sync import DEFAULT_GDRIVE_ACCOUNT, DEFAULT_GDRIVE_FOLDER_ID, sync_crawl_results_to_gdrive

# Major appliance & IT/Mobile category keywords per manufacturer (works even if site changes internal IDs!)
MAJOR_APPLIANCE_NAMES: dict[str, tuple[str, ...]] = {
    "lg": (
        "TV", "냉장고", "김치냉장고", "세탁기", "세탁 건조기", "의류건조기",
        "의류관리기", "식기세척기", "광파오븐", "전기레인지", "에어컨", "공기청정기", "청소기",
        "노트북", "일체형/데스크톱/태블릿", "모니터",
    ),
    "samsung": (
        "TV", "오디오", "냉장고", "김치냉장고", "식기세척기", "인덕션", "정수기",
        "세탁기", "에어드레서", "청소기", "에어컨", "공기청정기", "제습기",
        "갤럭시 스마트폰", "갤럭시 탭", "갤럭시 북", "데스크탑", "모니터",
    ),
    "xiaomi": (
        "Xiaomi 시리즈", "POCO 스마트폰", "탭", "TV", "로봇 청소기", "스틱 청소기",
        "공기청정기", "가습기", "제습기", "선풍기", "전자레인지", "전기밥솥", "에어프라이어",
    ),
    "haier": ("냉장고", "냉동고", "에어컨", "세탁기", "생활가전"),
    "midea": ("4도어 냉장고", "양문형 냉장고", "벽걸이 에어컨", "스탠드 에어컨", "세탁기", "건조기", "식기세척기", "청소기"),
}


def _select_categories(mfr_id: str, all_cats: list, raw_spec: str, all_flag: bool) -> list:
    spec = (raw_spec or "").strip()
    if all_flag or spec.lower() in ("all", "*"):
        # Exclude duplicate '전체상품' summary board and sub-tab duplicates on Haier when crawling all
        return [
            c for c in all_cats
            if c.id != "0000000217" and not (mfr_id == "haier" and ":" in c.id)
        ]
    if not spec or spec.lower() == "major":
        keywords = MAJOR_APPLIANCE_NAMES.get(mfr_id, ())
        picked = []
        seen_id = set()
        seen_name = set()
        for c in all_cats:
            if c.id == "0000000217" or (mfr_id == "haier" and ":" in c.id):
                continue
            # Skip subscription/consumable duplicate trees in major mode
            low_u = (c.url or "").lower()
            if any(skip in low_u for skip in ("care-solutions", "disposable", "consumable", "accessories")):
                continue
            if any(kw == c.name or kw in c.name for kw in keywords):
                if c.id not in seen_id and c.name not in seen_name:
                    seen_id.add(c.id)
                    seen_name.add(c.name)
                    picked.append(c)
        return picked or all_cats[:5]

    tokens = [x.strip() for x in spec.split(",") if x.strip()]
    by_id = {c.id: c for c in all_cats}
    picked = []
    seen = set()
    for tok in tokens:
        if tok in by_id and tok not in seen:
            seen.add(tok)
            picked.append(by_id[tok])
        else:
            for c in all_cats:
                if (tok.lower() == c.name.lower() or tok.lower() in c.name.lower()) and c.id not in seen:
                    seen.add(c.id)
                    picked.append(c)
    return picked


async def run_cli(args: argparse.Namespace) -> None:
    init_db()
    t_start = time.time()
    deadline = t_start + (args.max_runtime_minutes * 60) if args.max_runtime_minutes else None

    if args.manufacturer == "all":
        mfr_ids = [m["id"] for m in list_manufacturers() if m["implemented"]]
    else:
        mfr_ids = [x.strip() for x in args.manufacturer.split(",") if x.strip()]

    price_only = args.mode == "price_only"
    gemini_key = args.gemini_api_key or os.environ.get("GEMINI_API_KEY", "")

    out_all: Path | None = None
    downloaded_manuals: list[Path] = []
    timed_out = False

    for mfr_id in mfr_ids:
        if deadline and time.time() >= deadline:
            print(f"[TIME-GUARD] Reached {args.max_runtime_minutes}m budget; saving progress cleanly.", flush=True)
            timed_out = True
            break

        crawler = get_crawler(mfr_id)
        if not crawler or not crawler.implemented:
            print(f"[SKIP] Unknown or unimplemented manufacturer: {mfr_id}", flush=True)
            continue

        all_cats = await get_all_categories_for_manufacturer(mfr_id, force_refresh=True)
        target_cats = _select_categories(mfr_id, all_cats, args.categories, args.all_categories)
        if not target_cats:
            print(f"[WARN] No matching categories for {mfr_id} (input='{args.categories}')", flush=True)
            continue

        print(
            f"=== [{crawler.manufacturer_name}] mode={args.mode} image_usp={not args.no_image_usp} "
            f"categories({len(target_cats)})={[c.name for c in target_cats]} ===",
            flush=True,
        )
        for cat in target_cats:
            if deadline and time.time() >= deadline:
                print(f"[TIME-GUARD] Stopping before [{cat.name}] to save & commit collected DB.", flush=True)
                timed_out = True
                break

            saved = 0

            def _on_prod(prod):
                nonlocal saved
                upsert_product(prod, price_only=price_only)
                saved += 1
                for m in prod.manuals:
                    if m.local_path:
                        downloaded_manuals.append(Path(m.local_path))

            active_crawler = crawler
            if is_builtin_manufacturer(mfr_id) and (cat.extra or {}).get("is_custom"):
                active_crawler = GenericCustomCrawler(
                    manufacturer_id=crawler.manufacturer_id,
                    manufacturer_name=crawler.manufacturer_name,
                    site_url=crawler.site_url,
                    use_browser=bool((cat.extra or {}).get("use_browser", True)),
                )

            await active_crawler.crawl_category(
                cat,
                price_only=price_only,
                download_manuals=(not args.no_manuals and not price_only),
                extract_image_usp=(not args.no_image_usp and not price_only),
                gemini_api_key=gemini_key,
                max_products=args.max_products,
                progress_cb=lambda m, p, t: print(f"  [{mfr_id}/{cat.name}] {m}", flush=True),
                on_product_ready=_on_prod,
                cancel_check=(lambda: bool(deadline and time.time() >= deadline)),
            )
            print(f"  -> Saved {saved} products for {crawler.manufacturer_name} / {cat.name}", flush=True)

    print(f"Finished in {time.time()-t_start:.1f}s (time_guard_hit={timed_out}) | DB Stats:", get_dashboard_stats(), flush=True)

    if args.export:
        docs_exports = ROOT / "docs" / "exports"
        docs_exports.mkdir(parents=True, exist_ok=True)
        out_all = export_to_excel(filename="All_Manufacturers_Appliances_Report.xlsx")
        target_copy = docs_exports / out_all.name
        target_copy.write_bytes(out_all.read_bytes())
        print(f"Exported Excel: {out_all} & {target_copy}", flush=True)

    if args.build_html:
        from scripts.build_standalone_html import build_standalone_files
        build_standalone_files()

    if args.gdrive_upload:
        if out_all is None:
            out_all = export_to_excel()
        res = sync_crawl_results_to_gdrive(
            excel_path=out_all,
            manual_paths=downloaded_manuals,
            include_db=True,
            include_standalone_html=bool(args.build_html),
            folder_id=args.gdrive_folder_id,
            account=args.gdrive_account,
            cleanup_local_after_upload=(not args.keep_local),
        )
        print("Google Drive Sync Result:", res, flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="Appliance Crawler CLI for GitHub Actions & Local Automation")
    parser.add_argument("--manufacturer", default="all", help="lg, samsung, haier, midea, xiaomi, or all (comma-separated allowed)")
    parser.add_argument("--categories", default="major", help="'major' (all main appliances), 'all'/'*', or comma-separated IDs/names (e.g. TV,냉장고,세탁기)")
    parser.add_argument("--all-categories", action="store_true", help="Crawl EVERY category of the manufacturer")
    parser.add_argument("--mode", choices=["full", "price_only"], default="price_only")
    parser.add_argument("--max-products", type=int, default=None)
    parser.add_argument("--max-runtime-minutes", type=int, default=75, help="Graceful stop deadline so outputs always export & commit")
    parser.add_argument("--no-manuals", action="store_true")
    parser.add_argument("--no-image-usp", action="store_true")
    parser.add_argument("--gemini-api-key", default="")
    parser.add_argument("--export", action="store_true", help="Export multi-sheet Excel report")
    parser.add_argument("--build-html", action="store_true", help="Rebuild standalone single-file HTML & docs/index.html")
    parser.add_argument("--gdrive-upload", action="store_true", help="Auto-upload outputs directly to Google Drive (ejson93@gmail.com)")
    parser.add_argument("--gdrive-account", default=DEFAULT_GDRIVE_ACCOUNT)
    parser.add_argument("--gdrive-folder-id", default=DEFAULT_GDRIVE_FOLDER_ID)
    parser.add_argument("--keep-local", action="store_true", help="Keep local temporary files after Google Drive upload")
    args = parser.parse_args()
    asyncio.run(run_cli(args))


if __name__ == "__main__":
    main()
