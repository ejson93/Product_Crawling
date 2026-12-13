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
    CategoryInfo("0000000218", "냉장고", "주방가전", f"{HAIER_BASE}/board/board_product/board_list.asp?scrID=0000000218&pageNum=2&subNum=2&ssubNum=1"),
    CategoryInfo("0000000219", "냉동고", "주방가전", f"{HAIER_BASE}/board/board_product/board_list.asp?scrID=0000000219&pageNum=2&subNum=3&ssubNum=1"),
    CategoryInfo("0000000220", "에어컨", "에어케어", f"{HAIER_BASE}/board/board_product/board_list.asp?scrID=0000000220&pageNum=2&subNum=4&ssubNum=1"),
    CategoryInfo("0000000221", "세탁기", "생활가전", f"{HAIER_BASE}/board/board_product/board_list.asp?scrID=0000000221&pageNum=2&subNum=5&ssubNum=1"),
    CategoryInfo("0000000249", "생활가전 (TV/소형가전)", "생활가전", f"{HAIER_BASE}/board/board_product/board_list.asp?scrID=0000000249&pageNum=2&subNum=6&ssubNum=1"),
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
        progress_cb: Optional[ProgressCallback] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> list[dict[str, str]]:
        """Crawl all pages of Haier Korea board_list.asp (handling both href and onclick JS detail links)."""
        found: list[dict[str, str]] = []
        seen_bd: set[str] = set()

        for page_num in range(1, 20):
            if cancel_check and cancel_check():
                break
            url = f"{category.url}&page={page_num}&e_page={page_num}"
            r = await hc.get(url, timeout=20.0)
            if r.status_code != 200:
                break
            html = r.text
            soup = BeautifulSoup(html, "lxml")

            added_this_page = 0
            # Match direct links or onclick view calls with bd_num
            for a in soup.select("a[href*='board_detail.asp'], a[onclick*='bd_num'], [onclick*='board_detail'], [onclick*='goView'], [onclick*='fnView']"):
                href = a.get("href") or ""
                onclick = a.get("onclick") or ""
                text = _clean(a.get_text(" ", strip=True))
                m_bd = re.search(r"bd_num=(\d+)", href + " " + onclick) or re.search(r"['\"](\d{18,22})['\"]", onclick)
                if not m_bd:
                    continue
                bd_num = m_bd.group(1)
                if bd_num in seen_bd:
                    continue
                seen_bd.add(bd_num)
                if "board_detail.asp" in href:
                    detail_url = urljoin(HAIER_BASE, href)
                else:
                    detail_url = f"{HAIER_BASE}/board/board_product/board_detail.asp?scrID={category.id}&bd_num={bd_num}&act=view"
                img_el = a.find("img")
                img_url = urljoin(HAIER_BASE, img_el.get("src")) if img_el and img_el.get("src") else ""
                found.append({"bd_num": bd_num, "url": detail_url, "card_text": text, "img": img_url})
                added_this_page += 1

            # Also regex fallback for raw bd_num tokens in HTML
            if added_this_page == 0:
                for bd_num in dict.fromkeys(re.findall(r"bd_num=(\d{12,24})", html)):
                    if bd_num not in seen_bd:
                        seen_bd.add(bd_num)
                        found.append(
                            {
                                "bd_num": bd_num,
                                "url": f"{HAIER_BASE}/board/board_product/board_detail.asp?scrID={category.id}&bd_num={bd_num}&act=view",
                                "card_text": "",
                                "img": "",
                            }
                        )
                        added_this_page += 1

            if progress_cb:
                progress_cb(f"하이얼코리아 목록 페이지 {page_num} 조회 — 누적 {len(found)}개 제품", 0, len(found))
            if added_this_page == 0:
                break

        # Fallback: also scrape featured products from homepage for matching scrID if board used JS rendering
        if not found:
            rh = await hc.get(HAIER_BASE, timeout=20.0)
            soup_h = BeautifulSoup(rh.text, "lxml")
            for a in soup_h.select("a[href*='board_detail.asp']"):
                href = a.get("href") or ""
                if category.id != "0000000217" and f"scrID={category.id}" not in href:
                    continue
                m_bd = re.search(r"bd_num=(\d+)", href)
                if not m_bd or m_bd.group(1) in seen_bd:
                    continue
                seen_bd.add(m_bd.group(1))
                found.append(
                    {
                        "bd_num": m_bd.group(1),
                        "url": urljoin(HAIER_BASE, href),
                        "card_text": _clean(a.get_text(" ", strip=True)),
                        "img": "",
                    }
                )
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
            entries = await self._discover_product_urls(hc, category, progress_cb=progress_cb, cancel_check=cancel_check)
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
                    prod = await self._crawl_detail(
                        hc,
                        e,
                        category,
                        download_manuals=(download_manuals and not price_only),
                        extract_image_usp=(extract_image_usp and not price_only),
                        gemini_api_key=gemini_api_key,
                    )
                    products.append(prod)
                    if on_product_ready:
                        on_product_ready(prod)
                    done += 1
                    if progress_cb:
                        progress_cb(f"하이얼 상세·스펙·USP 수집 중 ({done}/{total}) — {prod.model_code}", done, total)

            await asyncio.gather(*(run_one(e) for e in entries))
            return products
