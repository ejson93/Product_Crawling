from __future__ import annotations

import asyncio
import re
from typing import Any, Callable, Optional
from urllib.parse import urljoin

import httpx
from bs4 import BeautifulSoup
from playwright.async_api import async_playwright

from app.config import MANUALS_DIR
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

MIDEA_BASE = "https://www.midea.com"
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "ko-KR,ko;q=0.9,en-US;q=0.8",
}

MIDEA_CATEGORIES: list[CategoryInfo] = [
    CategoryInfo("quad-door", "4도어 냉장고", "냉장고", f"{MIDEA_BASE}/kr/refrigerator/quad-door"),
    CategoryInfo("side-by-side", "양문형 냉장고", "냉장고", f"{MIDEA_BASE}/kr/refrigerator/side-by-side"),
    CategoryInfo("3doorfridge", "3도어 냉장고", "냉장고", f"{MIDEA_BASE}/kr/refrigerator/3doorfridge"),
    CategoryInfo("two-door", "2도어 냉장고", "냉장고", f"{MIDEA_BASE}/kr/refrigerator/standard-refrigerator/two-door"),
    CategoryInfo("one-door", "1도어 냉장고", "냉장고", f"{MIDEA_BASE}/kr/refrigerator/standard-refrigerator/one-door"),
    CategoryInfo("mini-bar", "미니 냉장고", "냉장고", f"{MIDEA_BASE}/kr/refrigerator/mini-bar"),
    CategoryInfo("freezer", "냉동고", "냉장고", f"{MIDEA_BASE}/kr/refrigerator/freezer"),
    CategoryInfo("wall-mounted", "벽걸이 에어컨", "에어컨", f"{MIDEA_BASE}/kr/air-conditioner/residential/wall-mounted"),
    CategoryInfo("standing", "스탠드 에어컨", "에어컨", f"{MIDEA_BASE}/kr/air-conditioner/residential/standing"),
    CategoryInfo("washer", "세탁기", "세탁기 & 건조기", f"{MIDEA_BASE}/kr/laundry/washer"),
    CategoryInfo("dryer", "건조기", "세탁기 & 건조기", f"{MIDEA_BASE}/kr/laundry/dryer"),
    CategoryInfo("washcombo", "세탁건조기", "세탁기 & 건조기", f"{MIDEA_BASE}/kr/laundry/washcombo"),
    CategoryInfo("dish-washer", "식기세척기", "주방 가전", f"{MIDEA_BASE}/kr/kitchen-appliances/dish-washer"),
    CategoryInfo("microwave", "전자레인지", "주방 가전", f"{MIDEA_BASE}/kr/kitchen-appliances/microwave"),
    CategoryInfo("oven", "오븐", "주방 가전", f"{MIDEA_BASE}/kr/kitchen-appliances/oven"),
    CategoryInfo("air-fryer", "에어프라이어", "주방 가전", f"{MIDEA_BASE}/kr/kitchen-appliances/air-fryer"),
    CategoryInfo("induction", "인덕션", "주방 가전", f"{MIDEA_BASE}/kr/kitchen-appliances/induction"),
    CategoryInfo("vacuum-cleaner", "청소기", "생활가전", f"{MIDEA_BASE}/kr/living-appliances/vacuum-cleaner"),
    CategoryInfo("air-solution", "공조가전 (공기청정기/제습기)", "생활가전", f"{MIDEA_BASE}/kr/living-appliances/air-solution"),
    CategoryInfo("heater", "히터", "생활가전", f"{MIDEA_BASE}/kr/living-appliances/heater"),
]


def _clean(s: Any) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip()


class MideaCrawler(BaseManufacturerCrawler):
    manufacturer_id = "midea"
    manufacturer_name = "메이디 (Midea)"
    site_url = "https://www.midea.com/kr"
    implemented = True
    status_note = "마이디어 코리아 공식 사이트 전체 카테고리 · Playwright 동적 로딩 · 스펙/USP OCR 지원"

    def __init__(self) -> None:
        self._cached_cats: Optional[list[CategoryInfo]] = None

    async def get_categories(self, force_refresh: bool = False) -> list[CategoryInfo]:
        if self._cached_cats and not force_refresh:
            return list(self._cached_cats)
        try:
            async with httpx.AsyncClient(headers=HEADERS, timeout=20.0, follow_redirects=True) as hc:
                r = await hc.get(f"{MIDEA_BASE}/kr")
                if r.status_code == 200:
                    soup = BeautifulSoup(r.text, "lxml")
                    group_labels = {
                        "air-conditioner": "에어컨",
                        "refrigerator": "냉장고",
                        "laundry": "세탁기 & 건조기",
                        "kitchen-appliances": "주방 가전",
                        "living-appliances": "생활가전",
                    }
                    cats: list[CategoryInfo] = []
                    seen: set[str] = set()
                    for a in soup.select("a[href]"):
                        h = (a.get("href") or "").split("?")[0].rstrip("/")
                        t = _clean(a.get_text(" ", strip=True))
                        parts = [x for x in h.split("/") if x]
                        if len(parts) < 3 or parts[0] != "kr" or parts[1] not in group_labels or not t:
                            continue
                        if parts[-1] in ("residential", "standard-refrigerator"):
                            continue
                        cid = parts[-1]
                        if cid in seen:
                            continue
                        seen.add(cid)
                        cats.append(CategoryInfo(cid, t, group_labels[parts[1]], f"{MIDEA_BASE}{h}"))
                    if len(cats) >= 10:
                        self._cached_cats = cats
                        return list(cats)
        except Exception:
            pass
        return list(MIDEA_CATEGORIES)

    async def _discover_products_via_playwright(
        self,
        category: CategoryInfo,
        progress_cb: Optional[ProgressCallback] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> list[dict[str, str]]:
        """Render Midea KR category page with Playwright, click any '더보기'/'Load More' buttons, collect all PDP URLs."""
        prefix = category.url.replace(MIDEA_BASE, "").rstrip("/") + "/"
        items: list[dict[str, str]] = []
        seen: set[str] = set()

        async with async_playwright() as p:
            try:
                browser = await p.chromium.launch(channel="chrome", headless=True)
            except Exception:
                browser = await p.chromium.launch(headless=True)
            page = await browser.new_page(locale="ko-KR", viewport={"width": 1440, "height": 900})
            try:
                await page.goto(category.url, wait_until="networkidle", timeout=35000)
                await page.wait_for_timeout(2500)

                # Click "더보기" / "Load More" if present
                for _ in range(15):
                    if cancel_check and cancel_check():
                        break
                    more = page.locator("button:has-text('더보기'), button:has-text('Load More'), a:has-text('더보기')").first
                    if await more.count() > 0 and await more.is_visible():
                        try:
                            await more.scroll_into_view_if_needed()
                            await more.click(force=True)
                            await page.wait_for_timeout(1800)
                        except Exception:
                            break
                    else:
                        break

                links = await page.evaluate(
                    """(prefix) => {
                        const out = [];
                        for (const a of document.querySelectorAll('a[href]')) {
                            const h = a.getAttribute('href') || '';
                            if (h.includes(prefix) && h.length > prefix.length + 2) {
                                const img = a.querySelector('img') || a.parentElement?.querySelector('img');
                                out.push({
                                    href: a.href,
                                    title: (a.innerText || '').trim().replace(/\\s+/g, ' '),
                                    img: img ? (img.currentSrc || img.src || '') : ''
                                });
                            }
                        }
                        return out;
                    }""",
                    prefix,
                )
                for lk in links:
                    href = lk["href"].split("?")[0]
                    if href in seen:
                        continue
                    seen.add(href)
                    items.append({"url": href, "title": lk.get("title") or "", "img": lk.get("img") or ""})
            except Exception:
                pass
            finally:
                await browser.close()

        if progress_cb:
            progress_cb(f"마이디어 코리아 목록 탐색 완료 — {len(items)}개 제품 발견", 0, len(items))
        return items

    async def _crawl_pdp(
        self,
        hc: httpx.AsyncClient,
        entry: dict[str, str],
        category: CategoryInfo,
        download_manuals: bool,
        extract_image_usp: bool,
        gemini_api_key: str,
    ) -> ProductData:
        url = entry["url"]
        # Midea PDP URLs end with .<model_code>, e.g. midea-4-door-refrigerator-479l.mdrf648fgf46
        slug = url.rstrip("/").split("/")[-1]
        model_code = slug.split(".")[-1].upper() if "." in slug else slug.upper()
        model_name = entry.get("title") or model_code
        img_url = entry.get("img") or ""
        specs: dict[str, str] = {}
        spec_groups: dict[str, dict[str, str]] = {}
        usps: list[USPItem] = []
        manuals: list[ManualItem] = []
        rel_year = ""

        try:
            r = await hc.get(url, timeout=25.0)
            if r.status_code == 200:
                soup = BeautifulSoup(r.text, "lxml")
                for bad in soup.select("header, footer, nav, script, style"):
                    bad.decompose()

                h1 = soup.select_one("h1, .product-title, [class*='pdp-title']")
                if h1 and _clean(h1.get_text()):
                    model_name = _clean(h1.get_text())

                # Specs from tables / dl / spec rows
                for tr in soup.select("table tr"):
                    cells = tr.find_all(["th", "td"])
                    if len(cells) >= 2:
                        k, v = _clean(cells[0].get_text(" ", strip=True)), _clean(cells[1].get_text(" ", strip=True))
                        if k and v and len(k) <= 55:
                            specs[k] = v
                            spec_groups.setdefault("제품 스펙", {})[k] = v
                for dl in soup.select("dl"):
                    for dt, dd in zip(dl.find_all("dt"), dl.find_all("dd")):
                        k, v = _clean(dt.get_text(" ", strip=True)), _clean(dd.get_text(" ", strip=True))
                        if k and v and len(k) <= 55:
                            specs[k] = v
                            spec_groups.setdefault("제품 스펙", {})[k] = v

                # Text USPs
                seen_u: set[str] = set()
                for sec in soup.select("section, [class*='feature'], [class*='usp'], [class*='highlight']")[:30]:
                    h = sec.select_one("h2, h3, h4, .title")
                    t = _clean(h.get_text(" ", strip=True)) if h else ""
                    ps = [_clean(p.get_text(" ", strip=True)) for p in sec.select("p, li")]
                    ps = [x for x in ps if 8 <= len(x) <= 500]
                    body = "\n".join(dict.fromkeys(ps))
                    if (t or body) and len(body) >= 10:
                        key = t[:40] + body[:50]
                        if key not in seen_u:
                            seen_u.add(key)
                            usps.append(USPItem(usp_type="text", feature_title=t[:140], feature_description=body[:2000]))

                # USP Images OCR
                if extract_image_usp:
                    cands = []
                    seen_i: set[str] = set()
                    for im in soup.find_all("img"):
                        src = _clean(im.get("data-src") or im.get("src"))
                        if not src:
                            continue
                        abs_u = urljoin(MIDEA_BASE, src)
                        if abs_u not in seen_i and not any(x in abs_u.lower() for x in ("logo", "icon", ".svg", "flag")):
                            seen_i.add(abs_u)
                            if not img_url:
                                img_url = abs_u
                            cands.append({"url": abs_u, "alt": _clean(im.get("alt"))})
                    if cands:
                        img_usps = await extract_usps_from_images(
                            cands[:15],
                            manufacturer=self.manufacturer_id,
                            model_code=model_code,
                            model_name=model_name,
                            http_client=hc,
                            gemini_api_key=gemini_api_key,
                            max_images=15,
                        )
                        usps.extend(img_usps)

                # Manuals PDF links
                for pu in sorted(set(re.findall(r'https?://[^"\'\s<>]+?\.pdf', r.text, re.I)))[:3]:
                    m_item = ManualItem(title="마이디어 제품 매뉴얼 (PDF)", source_url=pu, language="한글", file_type="PDF")
                    if download_manuals:
                        try:
                            dl = await hc.get(pu, timeout=30.0)
                            if dl.status_code == 200 and len(dl.content) > 2000:
                                safe_code = re.sub(r"[^A-Za-z0-9._-]", "_", model_code)
                                tdir = MANUALS_DIR / self.manufacturer_id / safe_code
                                tdir.mkdir(parents=True, exist_ok=True)
                                lf = tdir / f"{safe_code}_manual.pdf"
                                lf.write_bytes(dl.content)
                                m_item.local_path = str(lf)
                                m_item.file_size = lf.stat().st_size
                        except Exception:
                            pass
                    manuals.append(m_item)
        except Exception:
            pass

        if not manuals:
            manuals.append(
                ManualItem(title="마이디어 코리아 공식 고객지원", source_url=f"{MIDEA_BASE}/kr/support", language="한글", file_type="HTML")
            )

        key_specs = build_key_specs({}, specs, rel_year)
        return ProductData(
            manufacturer=self.manufacturer_id,
            manufacturer_name=self.manufacturer_name,
            category_id=category.id,
            category_name=category.name,
            model_code=model_code,
            model_name=model_name,
            release_year=rel_year,
            release_date_raw=rel_year,
            pdp_url=url,
            image_url=img_url,
            currency="KRW",
            key_specs=key_specs,
            spec_groups=spec_groups,
            specs=specs,
            usps=usps,
            manuals=manuals,
        )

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
        entries = await self._discover_products_via_playwright(category, progress_cb=progress_cb, cancel_check=cancel_check)
        if max_products and max_products > 0:
            entries = entries[:max_products]
        total = len(entries)
        products: list[ProductData] = []

        async with httpx.AsyncClient(headers=HEADERS, follow_redirects=True) as hc:
            sem = asyncio.Semaphore(4)
            done = 0

            async def run_one(e: dict[str, str]) -> None:
                nonlocal done
                if cancel_check and cancel_check():
                    return
                async with sem:
                    try:
                        prod = await asyncio.wait_for(
                            self._crawl_pdp(
                                hc,
                                e,
                                category,
                                download_manuals=(download_manuals and not price_only),
                                extract_image_usp=(extract_image_usp and not price_only),
                                gemini_api_key=gemini_api_key,
                            ),
                            timeout=60.0,
                        )
                        products.append(prod)
                        if on_product_ready:
                            on_product_ready(prod)
                        done += 1
                        if progress_cb:
                            progress_cb(f"마이디어 상세·스펙·USP 수집 중 ({done}/{total}) — {prod.model_code}", done, total)
                    except asyncio.TimeoutError:
                        done += 1
                        if progress_cb:
                            progress_cb(f"[타임아웃] 마이디어 {e.get('url')} 60초 초과 건너뜀 ({done}/{total})", done, total)

            await asyncio.gather(*(run_one(e) for e in entries))
        return products
