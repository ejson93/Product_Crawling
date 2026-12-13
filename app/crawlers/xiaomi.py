from __future__ import annotations

import asyncio
import re
from typing import Any, Callable, Optional

import httpx
from bs4 import BeautifulSoup

from app.crawlers.base import (
    BaseManufacturerCrawler,
    CategoryInfo,
    ManualItem,
    ProductData,
    ProductReadyCallback,
    ProgressCallback,
    USPItem,
    build_key_specs,
)
from app.usp_extractor import extract_usps_from_images

XIAOMI_NAV_API = "https://go.buy.mi.com/kr/v2/item/category/nav?from=laptop"
XIAOMI_LIST_API = "https://go.buy.mi.com/kr/search/product-list"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "ko-KR,ko;q=0.9,en-US;q=0.8",
    "Referer": "https://www.mi.com/kr/",
}

FALLBACK_XIAOMI_CATEGORIES: list[CategoryInfo] = [
    CategoryInfo("xiaomi", "Xiaomi 스마트폰 (휴대폰)", "모바일 · 스마트폰", "https://www.mi.com/kr/product-list/phone/xiaomi/"),
    CategoryInfo("poco", "POCO 스마트폰 (휴대폰)", "모바일 · 스마트폰", "https://www.mi.com/kr/product-list/phone/poco/"),
    CategoryInfo("tablet", "Xiaomi/Redmi 패드 (태블릿)", "모바일 · 태블릿", "https://www.mi.com/kr/product-list/tablets/tablet/"),
    CategoryInfo("watch", "스마트 워치", "웨어러블", "https://www.mi.com/kr/product-list/smart-watch/watch/"),
    CategoryInfo("band", "스마트 밴드", "웨어러블", "https://www.mi.com/kr/product-list/smart-band/band/"),
    CategoryInfo("tws-earphone", "TWS 이어폰", "웨어러블", "https://www.mi.com/kr/product-list/earphones/tws-earphone/"),
    CategoryInfo("tv", "TV", "TV 및 가전 제품", "https://www.mi.com/kr/product-list/tvs-ha/tv/"),
    CategoryInfo("robot-vacuum", "로봇 청소기", "청소기", "https://www.mi.com/kr/product-list/vacuum-cleaner/robot-vacuum/"),
    CategoryInfo("stick-vacuums", "스틱 청소기", "청소기", "https://www.mi.com/kr/product-list/vacuum-cleaner/stick-vacuums/"),
    CategoryInfo("handheld-vacuums", "휴대용 청소기", "청소기", "https://www.mi.com/kr/product-list/vacuum-cleaner/handheld-vacuums/"),
    CategoryInfo("air-purifier", "공기청정기", "에어케어", "https://www.mi.com/kr/product-list/environment-appliance/air-purifier/"),
    CategoryInfo("fan", "선풍기", "에어케어", "https://www.mi.com/kr/product-list/environment-appliance/fan/"),
    CategoryInfo("humidifier", "가습기", "에어케어", "https://www.mi.com/kr/product-list/environment-appliance/humidifier/"),
    CategoryInfo("dehumidifier", "제습기", "에어케어", "https://www.mi.com/kr/product-list/environment-appliance/dehumidifier/"),
    CategoryInfo("heater", "히터", "에어케어", "https://www.mi.com/kr/product-list/environment-appliance/heater/"),
    CategoryInfo("microwave-oven", "전자레인지", "주방 가전제품", "https://www.mi.com/kr/product-list/kitchen-appliance/microwave-oven/"),
    CategoryInfo("electrical-cooker", "전기밥솥", "주방 가전제품", "https://www.mi.com/kr/product-list/kitchen-appliance/electrical-cooker/"),
    CategoryInfo("air-fryer", "에어프라이어", "조리 가전제품", "https://www.mi.com/kr/product-list/cooking-appliance/air-fryer/"),
    CategoryInfo("kettle", "주전자", "조리 가전제품", "https://www.mi.com/kr/product-list/cooking-appliance/kettle/"),
    CategoryInfo("blender", "블렌더", "주방 가전제품", "https://www.mi.com/kr/product-list/kitchen-appliance/blender/"),
    CategoryInfo("toaster", "토스터기", "주방 가전제품", "https://www.mi.com/kr/product-list/kitchen-appliance/toaster/"),
    CategoryInfo("router", "라우터", "라이프스타일 · 오피스", "https://www.mi.com/kr/product-list/office/router/"),
    CategoryInfo("keyboard-mouse", "마우스/PC주변기기", "라이프스타일 · 오피스", "https://www.mi.com/kr/product-list/office/keyboard-mouse/"),
]


def _clean(s: Any) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip()


def _parse_int(v: Any) -> Optional[int]:
    if v is None or v == "":
        return None
    try:
        iv = int(float(str(v).replace(",", "")))
        return iv if iv > 0 else None
    except Exception:
        return None


class XiaomiCrawler(BaseManufacturerCrawler):
    manufacturer_id = "xiaomi"
    manufacturer_name = "샤오미 (Xiaomi)"
    site_url = "https://www.mi.com/kr"
    implemented = True
    status_note = "샤오미 코리아 공식몰 동적 카테고리 · 전체 페이징 · 사양/USP OCR 지원"

    def __init__(self) -> None:
        self._cached_cats: Optional[list[CategoryInfo]] = None

    async def get_categories(self, force_refresh: bool = False) -> list[CategoryInfo]:
        if self._cached_cats and not force_refresh:
            return list(self._cached_cats)
        try:
            async with httpx.AsyncClient(headers=HEADERS, timeout=20.0) as hc:
                r = await hc.get(XIAOMI_NAV_API)
                if r.status_code == 200:
                    root = r.json().get("data") or {}
                    cats: list[CategoryInfo] = []
                    seen: set[str] = set()
                    # Include ALL official Xiaomi Korea product categories (스마트 홈, 라이프스타일, 모바일, 웨어러블)
                    for top in root.get("children") or []:
                        top_title = _clean(top.get("title"))
                        for mid in top.get("children") or []:
                            grp_name = _clean(mid.get("title")) or top_title
                            mid_tag = str(mid.get("category_tag") or "")
                            leaves = mid.get("children") or []
                            if not leaves and mid_tag and mid_tag not in seen:
                                seen.add(mid_tag)
                                cats.append(CategoryInfo(mid_tag, grp_name, top_title, f"https://www.mi.com/kr/product-list/{mid_tag}/"))
                            for leaf in leaves:
                                ltag = str(leaf.get("category_tag") or "")
                                lname = _clean(leaf.get("title"))
                                if not ltag or ltag in seen:
                                    continue
                                seen.add(ltag)
                                cats.append(
                                    CategoryInfo(
                                        id=ltag,
                                        name=lname,
                                        group=f"{top_title} · {grp_name}" if top_title and top_title != grp_name else grp_name,
                                        url=f"https://www.mi.com/kr/product-list/{mid_tag}/{ltag}/",
                                    )
                                )
                    if cats:
                        self._cached_cats = cats
                        return list(cats)
        except Exception:
            pass
        return list(FALLBACK_XIAOMI_CATEGORIES)

    async def _fetch_all_items(
        self,
        hc: httpx.AsyncClient,
        category: CategoryInfo,
        max_products: Optional[int] = None,
        progress_cb: Optional[ProgressCallback] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        seen: set[str] = set()
        page_idx = 0

        while page_idx < 25:
            if cancel_check and cancel_check():
                break
            if max_products and len(items) >= max_products:
                break
            r = await hc.get(
                XIAOMI_LIST_API,
                params={
                    "version": "v4",
                    "cacheable": "1",
                    "page_size": "24",
                    "type": "2",
                    "page_index": str(page_idx),
                    "category_tag": category.id,
                    "from": "laptop",
                },
                timeout=20.0,
            )
            if r.status_code != 200:
                if progress_cb:
                    progress_cb(f"[차단/오류] 샤오미 API HTTP {r.status_code}", 0, len(items))
                break
            dp = (r.json().get("data") or {}).get("data_provider") or {}
            total = int(dp.get("product_total_count") or 0)
            plist = ((dp.get("data") or {}).get("product_list")) or []
            if not plist:
                break
            added = 0
            for entry in plist:
                p = entry.get("product") or entry
                pid = str(p.get("id") or p.get("name") or "")
                if not pid or pid in seen:
                    continue
                seen.add(pid)
                items.append(p)
                added += 1
            if progress_cb:
                progress_cb(f"샤오미 상품 목록 조회 중 (페이지 {page_idx+1}) — {len(items)}/{total}개", 0, total or len(items))
            if added == 0 or (total and len(items) >= total):
                break
            page_idx += 1
        return items

    def _to_product(self, p: dict[str, Any], category: CategoryInfo) -> ProductData:
        name = _clean(p.get("name"))
        link = _clean(p.get("item_link"))
        slug = link.rstrip("/").split("/")[-1] if link else str(p.get("id") or name)
        model_code = slug.upper() if slug else str(p.get("id"))
        sale_price = _parse_int(p.get("price_min_num")) or _parse_int(p.get("show_sales_price"))
        orig_price = _parse_int(p.get("market_price_max_num")) or _parse_int(p.get("show_market_price")) or sale_price
        img = _clean(p.get("image"))
        if img.startswith("//"):
            img = "https:" + img
        yr_m = re.search(r"(202\d)", name + " " + img)
        rel_year = yr_m.group(1) if yr_m else ""

        specs: dict[str, str] = {}
        if p.get("comb_sec_spec"):
            specs["기본규격"] = _clean(p.get("comb_sec_spec"))

        return ProductData(
            manufacturer=self.manufacturer_id,
            manufacturer_name=self.manufacturer_name,
            category_id=category.id,
            category_name=category.name,
            model_code=model_code,
            model_name=name,
            release_year=rel_year,
            release_date_raw=rel_year,
            pdp_url=link,
            image_url=img,
            original_price=orig_price,
            sale_price=sale_price,
            currency="KRW",
            price_note="샤오미 공식몰 판매가" if sale_price else "",
            specs=specs,
        )

    async def _enrich_product(
        self,
        hc: httpx.AsyncClient,
        prod: ProductData,
        extract_image_usp: bool,
        gemini_api_key: str,
    ) -> None:
        if not prod.pdp_url:
            return
        base_url = prod.pdp_url.rstrip("/")

        # 1. Specs page (/specs/)
        try:
            rs = await hc.get(f"{base_url}/specs/", timeout=20.0)
            if rs.status_code == 200:
                soup = BeautifulSoup(rs.text, "lxml")
                for bad in soup.select("header, footer, nav, script, style"):
                    bad.decompose()
                spec_groups: dict[str, dict[str, str]] = {}

                # Xiaomi specs layout uses section rows with left title + right key/value blocks
                sections = soup.select("[class*='specs'] [class*='section'], [class*='spec-item'], .specs-content > div, main section")
                for sec in sections:
                    grp_el = sec.select_one("h2, h3, [class*='title'], [class*='left']")
                    grp = _clean(grp_el.get_text(" ", strip=True)) if grp_el else "사양"
                    if len(grp) > 30:
                        grp = "사양"
                    lines = [_clean(el.get_text(" ", strip=True)) for el in sec.select("p, li, span, div") if not el.find(["p", "div"])]
                    lines = [ln for ln in lines if ln and not ln.startswith("*") and ln != grp]
                    i = 0
                    while i + 1 < len(lines):
                        k, v = lines[i], lines[i + 1]
                        if 1 <= len(k) <= 40 and len(v) <= 200 and k != v:
                            spec_groups.setdefault(grp, {})[k] = v
                            prod.specs[k] = v
                            i += 2
                        else:
                            i += 1

                # Clean universal line-pair parser for both TV and non-TV Xiaomi /specs/ pages!
                if len(prod.specs) < 5:
                    raw_lines = [_clean(x) for x in soup.get_text("\n").splitlines()]
                    raw_lines = [ln for ln in raw_lines if ln and not ln.startswith("*")]
                    # Start right after the last nav tab ("구매하기" or "사양")
                    start_idx = 0
                    for marker in ("구매하기", "구매 가이드", "구매 시 유의사항"):
                        if marker in raw_lines:
                            start_idx = max(start_idx, raw_lines.index(marker) + 1)
                    body_lines = raw_lines[start_idx:]
                    # Skip leading section title "사양"
                    if body_lines and body_lines[0] == "사양":
                        body_lines = body_lines[1:]

                    stop_headers = {"패키지 구성품", "박스 구성품", "유의사항", "참고사항"}
                    group_headers = {
                        "디스플레이", "스피커", "운영 체제", "플랫폼", "스마트 홈", "연결성",
                        "전원 및 작동 환경", "크기 및 무게", "올인원 스테이션", "기본 사양",
                        "배터리", "모터", "필터", "청소", "센서", "사양",
                    }
                    cur_grp = "사양"
                    idx = 0
                    while idx < len(body_lines):
                        ln = body_lines[idx]
                        if ln in stop_headers:
                            break
                        if ":" in ln and len(ln) < 120:
                            k, v = ln.split(":", 1)
                            k, v = k.strip(), v.strip()
                            if 1 <= len(k) <= 35 and v:
                                prod.specs[k] = v
                                spec_groups.setdefault(cur_grp, {})[k] = v
                            idx += 1
                            continue
                        if ln in group_headers:
                            cur_grp = ln
                            idx += 1
                            continue
                        # Treat short label followed by value as (k, v) pair
                        if idx + 1 < len(body_lines) and 1 <= len(ln) <= 32 and body_lines[idx + 1] not in stop_headers and body_lines[idx + 1] not in group_headers:
                            val = body_lines[idx + 1]
                            if len(val) <= 180 and ln != val:
                                prod.specs[ln] = val
                                spec_groups.setdefault(cur_grp, {})[ln] = val
                                idx += 2
                                continue
                        idx += 1

                prod.spec_groups = spec_groups
                prod.key_specs = build_key_specs({}, prod.specs, prod.release_date_raw)
        except Exception:
            pass

        # 2. Overview page USPs (Text + Images OCR)
        try:
            ro = await hc.get(f"{base_url}/", timeout=20.0)
            if ro.status_code == 200:
                soup = BeautifulSoup(ro.text, "lxml")
                for bad in soup.select("header, footer, nav, script, style"):
                    bad.decompose()
                seen_u: set[str] = set()
                for sec in soup.select("section, [class*='section'], [class*='overview'] > div")[:35]:
                    h = sec.select_one("h1, h2, h3, [class*='title']")
                    title = _clean(h.get_text(" ", strip=True)) if h else ""
                    ps = [_clean(p.get_text(" ", strip=True)) for p in sec.select("p, [class*='desc'], [class*='sub']")]
                    ps = [x for x in ps if 8 <= len(x) <= 500 and not x.startswith("*")]
                    body = "\n".join(dict.fromkeys(ps))
                    if title and body and (title[:40] + body[:40]) not in seen_u:
                        seen_u.add(title[:40] + body[:40])
                        prod.usps.append(USPItem(usp_type="text", feature_title=title[:140], feature_description=body[:2000]))

                if extract_image_usp:
                    imgs = []
                    seen_i: set[str] = set()
                    for im in soup.find_all("img"):
                        src = _clean(im.get("data-src") or im.get("src"))
                        if src.startswith("//"):
                            src = "https:" + src
                        if src.startswith("http") and src not in seen_i and not any(t in src.lower() for t in ("logo", "icon", ".svg", "avatar")):
                            seen_i.add(src)
                            imgs.append({"url": src, "alt": _clean(im.get("alt"))})
                    if imgs:
                        img_usps = await extract_usps_from_images(
                            imgs[:15],
                            manufacturer=self.manufacturer_id,
                            model_code=prod.model_code,
                            model_name=prod.model_name,
                            http_client=hc,
                            gemini_api_key=gemini_api_key,
                            max_images=15,
                        )
                        prod.usps.extend(img_usps)

            prod.manuals.append(
                ManualItem(
                    title="샤오미 코리아 공식 지원/사용자 가이드",
                    source_url="https://www.mi.com/kr/support/user-guide/",
                    language="한글",
                    file_type="HTML",
                )
            )
        except Exception:
            pass

    async def crawl_category(
        self,
        category: CategoryInfo,
        *,
        price_only: bool = False,
        download_manuals: bool = True,
        extract_image_usp: bool = True,
        gemini_api_key: str = "",
        max_products: Optional[int] = None,
        progress_cb: Optional[ProgressCallback] = None,
        on_product_ready: Optional[ProductReadyCallback] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> list[ProductData]:
        async with httpx.AsyncClient(headers=HEADERS, follow_redirects=True) as hc:
            raw = await self._fetch_all_items(
                hc, category, max_products=max_products, progress_cb=progress_cb, cancel_check=cancel_check
            )
            if max_products and max_products > 0:
                raw = raw[:max_products]
            products = [self._to_product(x, category) for x in raw]
            total = len(products)
            if price_only:
                for p in products:
                    if on_product_ready:
                        on_product_ready(p)
                return products

            sem = asyncio.Semaphore(4)
            done = 0

            async def run_one(prod: ProductData) -> None:
                nonlocal done
                if cancel_check and cancel_check():
                    return
                async with sem:
                    try:
                        await asyncio.wait_for(
                            self._enrich_product(hc, prod, extract_image_usp, gemini_api_key),
                            timeout=60.0,
                        )
                    except asyncio.TimeoutError:
                        if progress_cb:
                            progress_cb(f"[타임아웃] 샤오미 {prod.model_code} 상세 수집 건너뜀", done, total)
                    if on_product_ready:
                        on_product_ready(prod)
                    done += 1
                    if progress_cb:
                        progress_cb(f"샤오미 상세·사양·USP 수집 중 ({done}/{total}) — {prod.model_name}", done, total)

            await asyncio.gather(*(run_one(p) for p in products))
            return products
