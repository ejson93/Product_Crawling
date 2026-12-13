from __future__ import annotations

import asyncio
import re
from typing import Any, Callable, Optional
from urllib.parse import urljoin

import httpx
from bs4 import BeautifulSoup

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

HAIER_BASE = "https://www.haier.co.kr"
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "ko-KR,ko;q=0.9",
    "Referer": "https://www.haier.co.kr/",
}

HAIER_CATEGORIES: list[CategoryInfo] = [
    # 냉장고 (대분류 + 세부 카테고리)
    CategoryInfo("0000000218", "냉장고 (전체)", "냉장고", f"{HAIER_BASE}/board/board_product/board_list.asp?scrID=0000000218&pageNum=2&subNum=2&ssubNum=1"),
    CategoryInfo("0000000218:0000000050", "양문형 냉장고(4도어)", "냉장고", f"{HAIER_BASE}/board/board_product/board_list.asp?scrID=0000000218&s_cate=0000000050"),
    CategoryInfo("0000000218:0000000030", "일반 냉장고", "냉장고", f"{HAIER_BASE}/board/board_product/board_list.asp?scrID=0000000218&s_cate=0000000030"),
    CategoryInfo("0000000218:0000000010", "레트로 냉장고", "냉장고", f"{HAIER_BASE}/board/board_product/board_list.asp?scrID=0000000218&s_cate=0000000010"),
    CategoryInfo("0000000218:0000000020", "김치냉장고", "냉장고", f"{HAIER_BASE}/board/board_product/board_list.asp?scrID=0000000218&s_cate=0000000020"),
    CategoryInfo("0000000218:0000000040", "와인셀러", "냉장고", f"{HAIER_BASE}/board/board_product/board_list.asp?scrID=0000000218&s_cate=0000000040"),
    CategoryInfo("0000000218:0000000060", "쇼케이스", "냉장고", f"{HAIER_BASE}/board/board_product/board_list.asp?scrID=0000000218&s_cate=0000000060"),
    # 냉동고
    CategoryInfo("0000000219", "냉동고", "냉동고", f"{HAIER_BASE}/board/board_product/board_list.asp?scrID=0000000219&pageNum=2&subNum=3&ssubNum=1"),
    # 에어컨
    CategoryInfo("0000000220", "에어컨 (벽걸이)", "에어컨", f"{HAIER_BASE}/board/board_product/board_list.asp?scrID=0000000220&pageNum=2&subNum=4&ssubNum=1"),
    # 세탁기 (대분류 + 세부 카테고리)
    CategoryInfo("0000000221", "세탁기 (전체)", "세탁기", f"{HAIER_BASE}/board/board_product/board_list.asp?scrID=0000000221&pageNum=2&subNum=5&ssubNum=1"),
    CategoryInfo("0000000221:0000000200", "드럼세탁기", "세탁기", f"{HAIER_BASE}/board/board_product/board_list.asp?scrID=0000000221&s_cate=0000000200"),
    CategoryInfo("0000000221:0000000100", "통돌이 세탁기", "세탁기", f"{HAIER_BASE}/board/board_product/board_list.asp?scrID=0000000221&s_cate=0000000100"),
    # 생활가전 (대분류 + 세부 카테고리)
    CategoryInfo("0000000249", "생활가전 (전체)", "생활가전", f"{HAIER_BASE}/board/board_product/board_list.asp?scrID=0000000249&pageNum=2&subNum=6&ssubNum=1"),
    CategoryInfo("0000000249:0000000010", "로봇청소기", "생활가전", f"{HAIER_BASE}/board/board_product/board_list.asp?scrID=0000000249&s_cate=0000000010"),
    CategoryInfo("0000000249:0000000011", "식기세척기", "생활가전", f"{HAIER_BASE}/board/board_product/board_list.asp?scrID=0000000249&s_cate=0000000011"),
    CategoryInfo("0000000249:0000000020", "제습기", "생활가전", f"{HAIER_BASE}/board/board_product/board_list.asp?scrID=0000000249&s_cate=0000000020"),
    # 전체
    CategoryInfo("0000000217", "전체상품", "전체", f"{HAIER_BASE}/board/board_product/board_list.asp?scrID=0000000217&pageNum=2&subNum=1&ssubNum=1"),
]


def _clean(s: Any) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip()


def _parse_won(text: str) -> Optional[int]:
    m = re.search(r"([\d,]{4,})\s*원", text or "")
    if m:
        v = int(m.group(1).replace(",", ""))
        return v if v > 0 else None
    return None


class HaierCrawler(BaseManufacturerCrawler):
    manufacturer_id = "haier"
    manufacturer_name = "하이얼 (Haier)"
    site_url = "https://www.haier.co.kr"
    implemented = True
    status_note = "하이얼코리아 공식 홈페이지 전체 카테고리 · 페이징 · 스펙/USP OCR · 매뉴얼 지원"

    async def get_categories(self, force_refresh: bool = False) -> list[CategoryInfo]:
        return list(HAIER_CATEGORIES)

    async def _discover_product_urls(
        self,
        hc: httpx.AsyncClient,
        category: CategoryInfo,
        max_products: Optional[int] = None,
        progress_cb: Optional[ProgressCallback] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> list[dict[str, str]]:
        """Crawl all pages of Haier Korea via its official AJAX endpoint POST getPrdList.asp."""
        found: list[dict[str, str]] = []
        seen_bd: set[str] = set()
        ajax_url = f"{HAIER_BASE}/board/board_product/getPrdList.asp"

        scr_id, s_cate = (category.id.split(":", 1) if ":" in category.id else (category.id, ""))
        for page_num in range(1, 30):
            if cancel_check and cancel_check():
                break
            if max_products and len(found) >= max_products:
                break
            try:
                r = await hc.post(
                    ajax_url,
                    data={
                        "s_page": str(page_num),
                        "e_page": str(page_num),
                        "s_string": "",
                        "orderBy": "",
                        "scrID": scr_id,
                        "s_cate": s_cate,
                    },
                    headers={**HEADERS, "Referer": category.url, "X-Requested-With": "XMLHttpRequest"},
                    timeout=20.0,
                )
            except Exception as e:
                if progress_cb:
                    progress_cb(f"[경고] 하이얼 목록 조회 오류(page={page_num}): {type(e).__name__}", 0, len(found))
                break

            if r.status_code != 200 or not r.text.strip():
                if r.status_code in (403, 429, 503) and progress_cb:
                    progress_cb(f"[차단/오류] 하이얼 HTTP {r.status_code}", 0, len(found))
                break

            soup = BeautifulSoup(r.text, "lxml")
            added_this_page = 0
            for li in soup.select("li"):
                a = li.find("a")
                if not a:
                    continue
                href = a.get("href") or ""
                onclick = a.get("onclick") or ""
                m_bd = re.search(r"goDetail\(['\"](\d+)['\"]", href + " " + onclick) or re.search(r"bd_num=(\d+)", href + " " + onclick)
                if not m_bd:
                    continue
                bd_num = m_bd.group(1)
                if bd_num in seen_bd:
                    continue
                seen_bd.add(bd_num)
                # Extract scrID prefix from bd_num (first 10 digits) for accurate detail URL even in 전체상품
                scr_for_item = bd_num[:10] if len(bd_num) >= 18 else category.id
                detail_url = f"{HAIER_BASE}/board/board_product/board_detail.asp?scrID={scr_for_item}&bd_num={bd_num}&act=view"
                img_el = li.find("img")
                img_url = urljoin(HAIER_BASE, img_el.get("src")) if img_el and img_el.get("src") else ""
                found.append(
                    {
                        "bd_num": bd_num,
                        "url": detail_url,
                        "card_text": _clean(li.get_text(" ", strip=True)),
                        "img": img_url,
                    }
                )
                added_this_page += 1

            cur_el = soup.select_one(".cur_status .cur_count")
            tot_el = soup.select_one(".cur_status .total_count")
            cur_cnt = int(cur_el.get_text(strip=True)) if cur_el and cur_el.get_text(strip=True).isdigit() else 0
            tot_cnt = int(tot_el.get_text(strip=True)) if tot_el and tot_el.get_text(strip=True).isdigit() else 0

            if progress_cb:
                progress_cb(f"하이얼코리아 목록 페이지 {page_num} 조회 — 누적 {len(found)}개 제품", 0, len(found))
            if added_this_page == 0 or (tot_cnt and cur_cnt >= tot_cnt):
                break
        return found

    async def _crawl_detail(
        self,
        hc: httpx.AsyncClient,
        entry: dict[str, str],
        category: CategoryInfo,
        download_manuals: bool,
        extract_image_usp: bool,
        gemini_api_key: str,
    ) -> ProductData:
        url = entry["url"]
        card_text = entry.get("card_text") or ""
        bd_num = entry["bd_num"]

        model_code = ""
        model_name = card_text
        price = _parse_won(card_text)
        img_url = entry.get("img") or ""
        specs: dict[str, str] = {}
        spec_groups: dict[str, dict[str, str]] = {}
        usps: list[USPItem] = []
        manuals: list[ManualItem] = []
        rel_year = ""

        # Extract year from bd_num pattern (e.g. 00000002182025000007 -> 2025)
        m_yr = re.search(r"0000000\d{3}(202\d)\d{6}", bd_num)
        if m_yr:
            rel_year = m_yr.group(1)

        try:
            r = await hc.get(url, timeout=20.0)
            if r.status_code == 200:
                soup = BeautifulSoup(r.text, "lxml")
                for bad in soup.select("header, footer, nav, script, style"):
                    bad.decompose()

                # Model code & title
                h_title = soup.select_one("h2, h3, .prod_name, .product_name, .view_tit, .tit")
                if h_title:
                    t = _clean(h_title.get_text(" ", strip=True))
                    if len(t) >= 3:
                        model_name = t
                full_text = _clean(soup.get_text(" ", strip=True))
                m_code = re.search(r"\b([A-Z]{2,5}\d{2,4}[A-Z0-9-]{1,8})\b", model_name + " " + card_text + " " + full_text[:400])
                if m_code:
                    model_code = m_code.group(1)
                if not price:
                    price = _parse_won(full_text)

                # Specs from tables / dl
                for tr in soup.select("table tr"):
                    th, td = tr.find("th"), tr.find("td")
                    if th and td:
                        k, v = _clean(th.get_text(" ", strip=True)), _clean(td.get_text(" ", strip=True))
                        if k and v and len(k) <= 50 and len(v) <= 250:
                            specs[k] = v
                            spec_groups.setdefault("제품 스펙", {})[k] = v
                for dl in soup.select("dl"):
                    for dt, dd in zip(dl.find_all("dt"), dl.find_all("dd")):
                        k, v = _clean(dt.get_text(" ", strip=True)), _clean(dd.get_text(" ", strip=True))
                        if k and v and len(k) <= 50 and len(v) <= 250:
                            specs[k] = v
                            spec_groups.setdefault("제품 스펙", {})[k] = v

                # Text USPs
                for li in soup.select(".prod_info li, .view_con p, .feature li, .usp li")[:25]:
                    txt = _clean(li.get_text(" ", strip=True))
                    if 10 <= len(txt) <= 400:
                        usps.append(USPItem(usp_type="text", feature_title=txt[:60], feature_description=txt))

                # Product & USP Detail Images
                usp_imgs: list[dict[str, str]] = []
                seen_i: set[str] = set()
                for im in soup.find_all("img"):
                    src = im.get("src") or ""
                    if not src:
                        continue
                    abs_src = urljoin(HAIER_BASE, src)
                    low = abs_src.lower()
                    if any(t in low for t in ("logo", "icon", "btn", "top", "gnb", "footer", ".gif")):
                        continue
                    if not img_url and ("upload" in low or "product" in low or "board" in low):
                        img_url = abs_src
                    if abs_src not in seen_i and ("upload" in low or "editor" in low or "board" in low):
                        seen_i.add(abs_src)
                        usp_imgs.append({"url": abs_src, "alt": _clean(im.get("alt"))})

                if extract_image_usp and usp_imgs:
                    img_usps = await extract_usps_from_images(
                        usp_imgs[:15],
                        manufacturer=self.manufacturer_id,
                        model_code=model_code or bd_num,
                        model_name=model_name,
                        http_client=hc,
                        gemini_api_key=gemini_api_key,
                        max_images=15,
                    )
                    usps.extend(img_usps)

                # PDF manual links on page
                for a in soup.select("a[href*='.pdf'], a[href*='download'], a[href*='manual']"):
                    href = urljoin(HAIER_BASE, a.get("href") or "")
                    if ".pdf" in href.lower():
                        m_item = ManualItem(title=_clean(a.get_text()) or "사용설명서", source_url=href, language="한글", file_type="PDF")
                        if download_manuals:
                            try:
                                dl = await hc.get(href, timeout=30.0)
                                if dl.status_code == 200 and len(dl.content) > 2000:
                                    safe_code = re.sub(r"[^A-Za-z0-9._-]", "_", model_code or bd_num)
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
                ManualItem(
                    title="하이얼코리아 공식 제품 설명서 자료실",
                    source_url=f"{HAIER_BASE}/board/board_manual/board_list.asp?scrID=0000000231&pageNum=3&subNum=7&ssubNum=1",
                    language="한글",
                    file_type="HTML",
                )
            )

        if not model_code:
            model_code = f"HAIER_{bd_num[-8:]}"
        key_specs = build_key_specs({}, specs, rel_year)

        return ProductData(
            manufacturer=self.manufacturer_id,
            manufacturer_name=self.manufacturer_name,
            category_id=category.id,
            category_name=category.name,
            model_code=model_code,
            model_name=model_name or model_code,
            release_year=rel_year,
            release_date_raw=rel_year,
            pdp_url=url,
            image_url=img_url,
            original_price=price,
            sale_price=price,
            currency="KRW",
            price_note="하이얼코리아 공식가" if price else "",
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
        async with httpx.AsyncClient(headers=HEADERS, follow_redirects=True) as hc:
            entries = await self._discover_product_urls(
                hc, category, max_products=max_products, progress_cb=progress_cb, cancel_check=cancel_check
            )
            if max_products and max_products > 0:
                entries = entries[:max_products]
            total = len(entries)
            products: list[ProductData] = []
            sem = asyncio.Semaphore(4)
            done = 0

            async def run_one(e: dict[str, str]) -> None:
                nonlocal done
                if cancel_check and cancel_check():
                    return
                async with sem:
                    try:
                        prod = await asyncio.wait_for(
                            self._crawl_detail(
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
                            progress_cb(f"하이얼 상세·스펙·USP 수집 중 ({done}/{total}) — {prod.model_code}", done, total)
                    except asyncio.TimeoutError:
                        done += 1
                        if progress_cb:
                            progress_cb(f"[타임아웃] 하이얼 {e.get('bd_num')} 건너뜀 ({done}/{total})", done, total)

            await asyncio.gather(*(run_one(e) for e in entries))
            return products
