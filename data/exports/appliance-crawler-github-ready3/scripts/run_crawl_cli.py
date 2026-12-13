#!/usr/bin/env python3
"""
CLI runner for GitHub Actions weekly/manual crawls and local batch automation.
Examples:
  python scripts/run_crawl_cli.py --manufacturer lg --categories CT50000025 --mode price_only
  python scripts/run_crawl_cli.py --manufacturer all --mode price_only --export --build-html
  python scripts/run_crawl_cli.py --manufacturer samsung --categories 34060000 --mode full --max-products 30 --export --build-html
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.crawlers.registry import get_crawler, list_manufacturers
from app.database import get_dashboard_stats, init_db, upsert_product
from app.exporter import export_to_excel


async def run_cli(args: argparse.Namespace) -> None:
    init_db()

    if args.manufacturer == "all":
        mfr_ids = [m["id"] for m in list_manufacturers() if m["implemented"]]
    else:
        mfr_ids = [x.strip() for x in args.manufacturer.split(",") if x.strip()]

    price_only = args.mode == "price_only"
    gemini_key = args.gemini_api_key or os.environ.get("GEMINI_API_KEY", "")

    for mfr_id in mfr_ids:
        crawler = get_crawler(mfr_id)
        if not crawler or not crawler.implemented:
            print(f"[SKIP] Unknown or unimplemented manufacturer: {mfr_id}")
            continue

        all_cats = await crawler.get_categories(force_refresh=True)
        cat_map = {c.id: c for c in all_cats}

        if not args.categories or args.categories.strip() == "*":
            # Default: for 'all' weekly test run, pick first/flagship categories unless --all-categories is explicit
            if args.all_categories:
                target_cats = all_cats
            else:
                # Default key category per manufacturer
                defaults = {
                    "lg": ["CT50000025"],
                    "samsung": ["34060000"],
                    "xiaomi": ["tv"],
                    "haier": ["0000000218"],
                    "midea": ["quad-door"],
                }
                target_cats = [cat_map[cid] for cid in defaults.get(mfr_id, []) if cid in cat_map] or all_cats[:1]
        else:
            req_ids = [x.strip() for x in args.categories.split(",") if x.strip()]
            target_cats = [cat_map[cid] for cid in req_ids if cid in cat_map]

        if not target_cats:
            print(f"[WARN] No matching categories for {mfr_id}")
            continue

        print(f"=== [{crawler.manufacturer_name}] mode={args.mode} categories={[c.name for c in target_cats]} ===", flush=True)
        for cat in target_cats:
            saved = 0

            def _on_prod(prod):
                nonlocal saved
                upsert_product(prod, price_only=price_only)
                saved += 1

            await crawler.crawl_category(
                cat,
                price_only=price_only,
                download_manuals=(not args.no_manuals and not price_only),
                extract_image_usp=(not args.no_image_usp and not price_only),
                gemini_api_key=gemini_key,
                max_products=args.max_products,
                progress_cb=lambda m, p, t: print(f"  [{mfr_id}/{cat.name}] {m}", flush=True),
                on_product_ready=_on_prod,
            )
            print(f"  -> Saved {saved} products for {crawler.manufacturer_name} / {cat.name}", flush=True)

    print("DB Stats:", get_dashboard_stats(), flush=True)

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


def main() -> None:
    parser = argparse.ArgumentParser(description="Appliance Crawler CLI for GitHub Actions & Local Automation")
    parser.add_argument("--manufacturer", default="lg", help="lg, samsung, haier, midea, xiaomi, or all (comma-separated allowed)")
    parser.add_argument("--categories", default="", help="Comma-separated category IDs, or '*' for default/all")
    parser.add_argument("--all-categories", action="store_true", help="Crawl EVERY category of the manufacturer when --categories is empty or '*'")
    parser.add_argument("--mode", choices=["full", "price_only"], default="price_only")
    parser.add_argument("--max-products", type=int, default=None)
    parser.add_argument("--no-manuals", action="store_true")
    parser.add_argument("--no-image-usp", action="store_true")
    parser.add_argument("--gemini-api-key", default="")
    parser.add_argument("--export", action="store_true", help="Export multi-sheet Excel report")
    parser.add_argument("--build-html", action="store_true", help="Rebuild standalone single-file HTML & docs/index.html")
    args = parser.parse_args()
    asyncio.run(run_cli(args))


if __name__ == "__main__":
    main()
