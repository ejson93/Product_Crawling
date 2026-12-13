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

SAMSUNG_BASE = "https://www.samsung.com"
SAMSUNG_GOODS_LIST_API = "https://www.samsung.com/sec/cxhr/pf/goodsList"
SAMSUNG_SPEC_API = "https://www.samsung.com/sec/xhr/goods/getGoodsSpecList"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "ko-KR,ko;q=0.9,en-US;q=0.8",
    "Referer": "https://www.samsung.com/sec/",
}

SAMSUNG_CATEGORIES: list[CategoryInfo] = [
    # TV / 오디오
    CategoryInfo("34060000", "TV", "TV/오디오", "https://www.samsung.com/sec/tvs/all-tvs/"),
    CategoryInfo("100049602", "프로젝터", "TV/오디오", "https://www.samsung.com/sec/projectors/all-projectors/"),
    CategoryInfo("100043573", "무빙스타일", "TV/오디오", "https://www.samsung.com/sec/moving_style/all-moving_style/"),
    CategoryInfo("41040000", "삼성 오디오/사운드바", "TV/오디오", "https://www.samsung.com/sec/samsung-audio/all-samsung-audio/"),
    CategoryInfo("100050210", "하만 오디오 (JBL/하만카돈)", "TV/오디오", "https://www.samsung.com/sec/harman-speaker/all-harman-speaker/"),
    # 주방가전
    CategoryInfo("36010000", "냉장고", "주방가전", "https://www.samsung.com/sec/refrigerators/all-refrigerators/"),
    CategoryInfo("36020000", "김치냉장고", "주방가전", "https://www.samsung.com/sec/kimchi-refrigerators/all-kimchi-refrigerators/"),
    CategoryInfo("36080000", "식기세척기", "주방가전", "https://www.samsung.com/sec/dishwashers/all-dishwashers/"),
    CategoryInfo("36070000", "인덕션/전기레인지·큐커", "주방가전", "https://www.samsung.com/sec/electric-range/all-electric-range/"),
    CategoryInfo("100020195", "정수기", "주방가전", "https://www.samsung.com/sec/water-purifier/all-water-purifier/"),
    CategoryInfo("100027453", "빌트인 후드", "주방가전", "https://www.samsung.com/sec/hood/all-hood/"),
    # 생활가전
    CategoryInfo("100043932", "세탁기 & 건조기", "생활가전", "https://www.samsung.com/sec/washers-and-dryers/all-washers-and-dryers/"),
    CategoryInfo("37090000", "에어드레서 & 슈드레서", "생활가전", "https://www.samsung.com/sec/airdresser/all-airdresser/"),
    CategoryInfo("37030000", "청소기 (무선·로봇)", "생활가전", "https://www.samsung.com/sec/vacuum-cleaners/all-vacuum-cleaners/"),
    CategoryInfo("37050000", "소형가전", "생활가전", "https://www.samsung.com/sec/small-appliances/all-small-appliances/"),
    # 에어케어
    CategoryInfo("37010000", "에어컨", "에어케어", "https://www.samsung.com/sec/air-conditioners/all-air-conditioners/"),
    CategoryInfo("100024278", "시스템에어컨", "에어케어", "https://www.samsung.com/sec/system-air-conditioners/all-system-air-conditioners/"),
    CategoryInfo("37040000", "공기청정기", "에어케어", "https://www.samsung.com/sec/air-cleaner/all-air-cleaner/"),
    CategoryInfo("100043590", "제습기", "에어케어", "https://www.samsung.com/sec/dehumidifier/all-dehumidifier/"),
    # PC / 모니터
    CategoryInfo("39120000", "갤럭시 북 (노트북)", "PC/모니터", "https://www.samsung.com/sec/galaxybook/all-galaxybook/"),
    CategoryInfo("39020000", "데스크탑 / 올인원 PC", "PC/모니터", "https://www.samsung.com/sec/pc/all-pc/"),
    CategoryInfo("39030000", "모니터", "PC/모니터", "https://www.samsung.com/sec/monitors/all-monitors/"),
    CategoryInfo("39040000", "프린터", "PC/모니터", "https://www.samsung.com/sec/printers/all-printers/"),
    CategoryInfo("40030000", "메모리/스토리지", "PC/모니터", "https://www.samsung.com/sec/memory-storage/all-memory-storage/"),
    # 모바일 / 태블릿(패드) / 웨어러블
    CategoryInfo("33010000", "갤럭시 스마트폰 (휴대폰)", "모바일/태블릿", "https://www.samsung.com/sec/smartphones/all-smartphones/"),
    CategoryInfo("33020000", "갤럭시 탭 (패드/태블릿)", "모바일/태블릿", "https://www.samsung.com/sec/tablets/all-tablets/"),
    CategoryInfo("33110000", "갤럭시 워치", "모바일/태블릿", "https://www.samsung.com/sec/watches/all-watches/"),
    CategoryInfo("33120000", "갤럭시 버즈", "모바일/태블릿", "https://www.samsung.com/sec/buds/all-buds/"),
    CategoryInfo("100040645", "갤럭시 링", "모바일/태블릿", "https://www.samsung.com/sec/rings/all-rings/"),
    CategoryInfo("100024735", "스마트싱스 상품", "모바일/태블릿", "https://www.samsung.com/sec/smartthings-accessories/all-smartthings-accessories/"),
]


def _clean(s: Any) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip()


def _parse_int(v: Any) -> Optional[int]:
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        iv = int(v)
        return iv if iv > 0 else None
    d = re.sub(r"[^0-9]", "", str(v))
    return int(d) if d and int(d) > 0 else None


def _extract_release_year(raw: str) -> tuple[str, str]:
    m = re.search(r"(20\d{2})[-./년\s]*(\d{1,2})?", str(raw or ""))
    if m:
        yr, mo = m.group(1), m.group(2)
        if mo and 1 <= int(mo) <= 12:
            return yr, f"{yr}-{int(mo):02d}"
        return yr, yr
    return "", str(raw or "").strip()


def _norm_img(src: str) -> str:
    src = (src or "").strip()
    if not src or src.startswith("data:"):
        return ""
    if src.startswith("//"):
        return "https:" + src
    if src.startswith("/"):
        return SAMSUNG_BASE + src
    return src


def _is_usp_img(url: str) -> bool:
    low = url.lower()
    if not low.startswith("http"):
        return False
    skip = ("icon", "logo", "svg", "card-", "coupon", "badge", "comment", "review", "blank", "spacer", "btn", "arrow")
    if any(t in low for t in skip):
        return False
    return any(x in low for x in ("images.samsung.com", "kdp/goods", "smart/pdp", "pdp", ".jpg", ".jpeg", ".png", ".webp"))


class SamsungElectronicsCrawler(BaseManufacturerCrawler):
    manufacturer_id = "samsung"
    manufacturer_name = "삼성전자"
    site_url = "https://www.samsung.com/sec"
    implemented = True
    status_note = "삼성닷컴 전체 가전 카테고리 · 더보기 페이징 · 스펙 API · USP OCR 지원"

    async def get_categories(self, force_refresh: bool = False) -> list[CategoryInfo]:
        return list(SAMSUNG_CATEGORIES)

    async def _fetch_all_goods(
        self,
        hc: httpx.AsyncClient,
        category: CategoryInfo,
        max_products: Optional[int] = None,
        progress_cb: Optional[ProgressCallback] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        seen_codes: set[str] = set()
        page = 1
        total_expected: Optional[int] = None

        while page <= 40:
            if cancel_check and cancel_check():
                break
            if max_products and len(rows) >= max_products:
                break
            params = {
                "searchFilter": "",
                "dispClsfNo": category.id,
                "sortType": "10",
                "page": str(page),
                "rows": "30",
                "ehcacheYn": "Y",
                "soldOutExceptYn": "N",
                "pfFasterUseYn": "Y",
            }
            try:
                resp = await hc.get(
                    SAMSUNG_GOODS_LIST_API,
                    params=params,
                    headers={**HEADERS, "Referer": category.url or "https://www.samsung.com/sec/"},
                    timeout=20.0,
                )
            except Exception as exc:
                if progress_cb:
                    progress_cb(f"[차단/타임아웃] 삼성닷컴 목록 조회 실패(page={page}): {type(exc).__name__}", 0, len(rows))
                break
            if resp.status_code != 200:
                if progress_cb:
                    progress_cb(
                        f"[제조사 차단/오류] 삼성닷컴 목록 API HTTP {resp.status_code} (해외 IP/WAF 차단 가능성)",
                        0,
                        len(rows),
                    )
                break
            data = resp.json()
            if total_expected is None:
                total_expected = int(data.get("count") or 0)
            prods = data.get("products") or []
            if not prods:
                break

            added = 0
            for p in prods:
                code = _clean(p.get("mdlCode") or p.get("mdlNm") or p.get("goodsId"))
                if not code or code in seen_codes:
                    continue
                seen_codes.add(code)
                rows.append(p)
                added += 1

            if progress_cb:
                progress_cb(
                    f"삼성닷컴 상품 목록 페이징 중 (페이지 {page}) — {len(rows)}/{total_expected or '?'}개 확보",
                    0,
                    total_expected or len(rows),
                )
            if max_products and len(rows) >= max_products:
                break
            if added == 0 or (total_expected and len(rows) >= total_expected) or len(prods) < 10:
                break
            page += 1
            await asyncio.sleep(0.15)

        return rows

    def _to_product(self, item: dict[str, Any], category: CategoryInfo) -> ProductData:
        goods_id = _clean(item.get("goodsId"))
        model_code = _clean(item.get("mdlCode") or item.get("mdlNm") or goods_id)
        model_name = _clean(item.get("goodsNm"))

        # Parse priceStr format: e.g. "999233|00|3399000|3399000" -> [orig, ?, sale, benefit]
        orig_price = _parse_int(item.get("priceStr1")) or _parse_int(item.get("maxSalePrice"))
        sale_price = _parse_int(item.get("salePrice")) or _parse_int(item.get("curPrice")) or _parse_int(item.get("fvtPrice"))
        pstr = str(item.get("priceStr") or "")
        if "|" in pstr:
            parts = pstr.split("|")
            if len(parts) >= 4:
                p_orig = _parse_int(parts[2])
                p_sale = _parse_int(parts[3])
                if p_orig and (not orig_price or p_orig > (orig_price or 0)):
                    orig_price = p_orig
                if p_sale:
                    sale_price = p_sale

        # Build canonical Samsung PDP URL
        gpath = _clean(item.get("goodsPath"))
        grp_path = _clean(item.get("grpPath"))
        cat_slug = category.url.rstrip("/").split("/")[-2] if "/all-" in category.url else "tvs"
        if gpath:
            pdp_url = urljoin(SAMSUNG_BASE, gpath if gpath.startswith("/") else f"/sec/{gpath}")
        elif grp_path and model_code:
            pdp_url = f"{SAMSUNG_BASE}/sec/{cat_slug}/{grp_path}/{model_code}/"
        else:
            pdp_url = f"{SAMSUNG_BASE}/sec/{cat_slug}/all-{cat_slug}/"

        img_url = _norm_img(item.get("imgPath1") or item.get("imgPath2") or "")
        yr_m = re.search(r"(202\d)", model_name)
        rel_year = yr_m.group(1) if yr_m else ""

        return ProductData(
            manufacturer=self.manufacturer_id,
            manufacturer_name=self.manufacturer_name,
            category_id=category.id,
            category_name=category.name,
            model_code=model_code,
            model_name=model_name,
            release_year=rel_year,
            release_date_raw=rel_year,
            pdp_url=pdp_url,
            image_url=img_url,
            original_price=orig_price or sale_price,
            sale_price=sale_price or orig_price,
            currency="KRW",
            price_note="삼성닷컴 기준가" if sale_price else "",
            specs={"상품ID": goods_id} if goods_id else {},
            raw_meta={
                "goodsId": goods_id,
                "optGoodsIds": re.findall(r"G\d{9}", str(item.get("goodsOptStr") or "")),
            },
        )

    def _parse_samsung_spec_html(self, html: str, prod: ProductData, spec_groups: dict[str, dict[str, str]]) -> int:
        before = len(prod.specs)
        soup = BeautifulSoup(html, "lxml")
        for sec in soup.select("li.spec-group, .spec-detail-list > li, .spec-list > li, section, div.spec-group"):
            grp_el = sec.select_one("h3, h4, .spec-group-title, .tit, strong")
            grp_name = _clean(grp_el.get_text(" ", strip=True)) if grp_el else "상세 스펙"
            if len(grp_name) > 35:
                grp_name = "상세 스펙"
            for dl in sec.select("dl"):
                for dt, dd in zip(dl.find_all("dt"), dl.find_all("dd")):
                    k = _clean(dt.get_text(" ", strip=True))
                    v = _clean(dd.get_text(" ", strip=True))
                    if k and v and len(k) <= 65:
                        spec_groups.setdefault(grp_name, {})[k] = v
                        prod.specs[k] = v
            for tr in sec.select("tr"):
                th, td = tr.find("th"), tr.find("td")
                if th and td:
                    k, v = _clean(th.get_text(" ", strip=True)), _clean(td.get_text(" ", strip=True))
                    if k and v and len(k) <= 65:
                        spec_groups.setdefault(grp_name, {})[k] = v
                        prod.specs[k] = v

        if len(prod.specs) == before:
            for dl in soup.select("dl"):
                prev = dl.find_previous(["h3", "h4", "strong", "dt"])
                grp = _clean(prev.get_text(" ", strip=True)) if prev else "상세 스펙"
                if len(grp) > 30:
                    grp = "상세 스펙"
                for dt, dd in zip(dl.find_all("dt"), dl.find_all("dd")):
                    k, v = _clean(dt.get_text(" ", strip=True)), _clean(dd.get_text(" ", strip=True))
                    if k and v and len(k) <= 65:
                        spec_groups.setdefault(grp, {})[k] = v
                        prod.specs[k] = v
            for tr in soup.select("tr"):
                th, td = tr.find("th"), tr.find("td")
                if th and td:
                    k, v = _clean(th.get_text(" ", strip=True)), _clean(td.get_text(" ", strip=True))
                    if k and v and len(k) <= 65:
                        spec_groups.setdefault("상세 스펙", {})[k] = v
                        prod.specs[k] = v
        return len(prod.specs) - before

    async def _fetch_specs(self, hc: httpx.AsyncClient, prod: ProductData) -> bool:
        goods_id = prod.raw_meta.get("goodsId")
        if not goods_id:
            return False
        candidate_ids = [goods_id] + [g for g in (prod.raw_meta.get("optGoodsIds") or []) if g != goods_id][:2]
        spec_groups: dict[str, dict[str, str]] = {}
        got_any_200 = False

        for gid in candidate_ids:
            try:
                r = await hc.post(
                    SAMSUNG_SPEC_API,
                    data={"goodsId": gid},
                    headers={**HEADERS, "Referer": prod.pdp_url, "X-Requested-With": "XMLHttpRequest"},
                    timeout=18.0,
                )
                if r.status_code != 200:
                    continue
                got_any_200 = True
                if len(r.text) < 200:
                    continue
                added = self._parse_samsung_spec_html(r.text, prod, spec_groups)
                if added >= 3:
                    break
            except Exception:
                continue

        for k, v in prod.specs.items():
            if "출시년월" in k or "출시일" in k:
                yr, raw = _extract_release_year(v)
                if yr:
                    prod.release_year = yr
                    prod.release_date_raw = raw or v

        prod.spec_groups = spec_groups
        prod.key_specs = build_key_specs({}, prod.specs, prod.release_date_raw)
        return got_any_200

    async def _fetch_pdp_usps_and_manuals(
        self,
        hc: httpx.AsyncClient,
        prod: ProductData,
        download_manuals: bool,
        extract_image_usp: bool,
        gemini_api_key: str,
    ) -> None:
        if not prod.pdp_url or "/all-" in prod.pdp_url:
            return
        try:
            r = await hc.get(prod.pdp_url, timeout=25.0)
            if r.status_code != 200:
                return
            soup = BeautifulSoup(r.text, "lxml")

            # Extract text USPs from feature/USP sections
            seen_u: set[str] = set()
            usp_containers = soup.select(
                "[class*='feature'], [class*='usp'], [class*='detail-view'], [class*='pdp-benefit'], [id*='feature'], [id*='usp']"
            )
            for box in usp_containers[:40]:
                h = box.select_one("h2, h3, h4, .tit, .title")
                title = _clean(h.get_text(" ", strip=True)) if h else ""
                ps = [_clean(p.get_text(" ", strip=True)) for p in box.select("p, li, .desc")]
                ps = [x for x in ps if 8 <= len(x) <= 600]
                body = "\n".join(dict.fromkeys(ps))
                if (title or body) and len(body) >= 10:
                    key = (title[:50] + "|" + body[:60])
                    if key not in seen_u:
                        seen_u.add(key)
                        prod.usps.append(USPItem(usp_type="text", feature_title=title[:140], feature_description=body[:2000]))

            # Extract USP images for OCR
            if extract_image_usp:
                img_cands: list[dict[str, str]] = []
                seen_img: set[str] = set()
                for img in soup.select("main img, [class*='feature'] img, [class*='detail'] img, [class*='usp'] img"):
                    src = _norm_img(img.get("data-src-pc") or img.get("data-src") or img.get("src") or "")
                    alt = _clean(img.get("alt"))
                    if src and src not in seen_img and _is_usp_img(src):
                        seen_img.add(src)
                        img_cands.append({"url": src, "alt": alt})
                if img_cands:
                    img_usps = await extract_usps_from_images(
                        img_cands[:15],
                        manufacturer=self.manufacturer_id,
                        model_code=prod.model_code,
                        model_name=prod.model_name,
                        http_client=hc,
                        gemini_api_key=gemini_api_key,
                        max_images=15,
                    )
                    prod.usps.extend(img_usps)

            # Extract direct PDF manual links if present on PDP or Support page
            pdf_urls = sorted(set(re.findall(r'https?://[^"\'\s<>]+?\.pdf(?:\?[^"\'\s<>]*)?', r.text, re.I)))
            # Always register official Samsung Support manual portal link for this model
            support_url = f"https://www.samsung.com/sec/support/model/{prod.model_code}/"
            safe_code = re.sub(r"[^A-Za-z0-9._-]", "_", prod.model_code)
            target_dir = MANUALS_DIR / self.manufacturer_id / safe_code
            for idx, pu in enumerate(pdf_urls[:3], start=1):
                m_item = ManualItem(title=f"제품 매뉴얼 PDF #{idx}", source_url=pu, language="한글", file_type="PDF")
                if download_manuals:
                    try:
                        dl = await hc.get(pu, timeout=35.0, follow_redirects=True)
                        if dl.status_code == 200 and len(dl.content) > 2000:
                            target_dir.mkdir(parents=True, exist_ok=True)
                            lf = target_dir / f"{safe_code}_manual_{idx}.pdf"
                            lf.write_bytes(dl.content)
                            m_item.local_path = str(lf)
                            m_item.file_size = lf.stat().st_size
                    except Exception:
                        pass
                prod.manuals.append(m_item)
            prod.manuals.append(
                ManualItem(title=f"삼성전자 공식 고객지원 매뉴얼 ({prod.model_code})", source_url=support_url, language="한글", file_type="HTML")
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
        limits = httpx.Limits(max_connections=12, max_keepalive_connections=6)
        async with httpx.AsyncClient(headers=HEADERS, limits=limits, follow_redirects=True) as hc:
            raw_items = await self._fetch_all_goods(
                hc, category, max_products=max_products, progress_cb=progress_cb, cancel_check=cancel_check
            )
            if max_products and max_products > 0:
                raw_items = raw_items[:max_products]
            products = [self._to_product(it, category) for it in raw_items]
            total = len(products)

            if price_only:
                for p in products:
                    if on_product_ready:
                        on_product_ready(p)
                if progress_cb:
                    progress_cb(f"삼성전자 가격 수집 완료 ({total}개)", total, total)
                return products

            sem = asyncio.Semaphore(5)
            done = 0
            consecutive_failures = 0
            circuit_open = False

            async def enrich(prod: ProductData) -> None:
                nonlocal done, consecutive_failures, circuit_open
                if circuit_open or (cancel_check and cancel_check()):
                    return
                async with sem:
                    if circuit_open:
                        return
                    try:
                        async def _work() -> bool:
                            ok = await self._fetch_specs(hc, prod)
                            await self._fetch_pdp_usps_and_manuals(
                                hc, prod, download_manuals, extract_image_usp, gemini_api_key
                            )
                            return ok or len(prod.usps) > 0

                        ok = await asyncio.wait_for(_work(), timeout=75.0)
                        if ok:
                            consecutive_failures = 0
                        else:
                            consecutive_failures += 1
                    except asyncio.TimeoutError:
                        consecutive_failures += 1
                        if progress_cb:
                            progress_cb(f"[타임아웃] 삼성전자 {prod.model_code} 75초 초과 건너뜀", done, total)
                    except Exception as exc:
                        consecutive_failures += 1
                        if progress_cb:
                            progress_cb(f"[오류] 삼성전자 {prod.model_code}: {type(exc).__name__}", done, total)

                    if consecutive_failures >= 8 and not circuit_open:
                        circuit_open = True
                        if progress_cb:
                            progress_cb(
                                "[차단 감지/자동중단] 삼성전자 연속 8건 실패(해외 IP/WAF 차단 또는 타임아웃) — 안전 중단",
                                done,
                                total,
                            )
                        return

                    if on_product_ready:
                        on_product_ready(prod)
                    done += 1
                    if progress_cb and (done % 5 == 0 or done == total or done == 1):
                        progress_cb(
                            f"삼성전자 상세·스펙·USP 수집 중 ({done}/{total}) — 최근: {prod.model_code} (스펙 {len(prod.specs)}개)",
                            done,
                            total,
                        )

            await asyncio.gather(*(enrich(p) for p in products))
            return products
