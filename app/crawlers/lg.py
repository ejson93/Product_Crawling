from __future__ import annotations

import asyncio
import json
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
)
from app.usp_extractor import extract_usps_from_images

LG_BASE = "https://www.lge.co.kr"
LG_PLP_API = "https://apiv2.lge.co.kr/plpsvc/ajax/v1/plp/category/{category_id}/model"
LG_OPTIONS_API = "https://apiv2.lge.co.kr/pdpsvc/ajax/v1/models/{model_id}/summary/options"
LG_ACTION_SHEET_API = "https://apiv2.lge.co.kr/pdpsvc/ajax/v1/models/{model_id}/summary/action-sheet"
LG_MAX_BENEFIT_API = "https://apiv2.lge.co.kr/pdpsvc/ajax/v1/models/{model_id}/summary/price/max-benefit"
LG_SUPPORT_API = "https://apiv2.lge.co.kr/pdpsvc/ajax/v1/models/{model_id}/support"

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "ko-KR,ko;q=0.9,en-US;q=0.8,en;q=0.7",
    "Referer": "https://www.lge.co.kr/",
}

FALLBACK_LG_CATEGORIES: list[CategoryInfo] = [
    CategoryInfo("CT50000025", "TV", "TV/오디오", "https://www.lge.co.kr/category/tvs", {"superCategoryId": "CT50000024"}),
    CategoryInfo("CT50295000", "스탠바이미", "TV/오디오", "https://www.lge.co.kr/category/stan-by-me", {"superCategoryId": "CT50000024"}),
    CategoryInfo("CT50000032", "프로젝터", "TV/오디오", "https://www.lge.co.kr/category/projectors", {"superCategoryId": "CT50000024"}),
    CategoryInfo("CT50000036", "오디오", "TV/오디오", "https://www.lge.co.kr/category/home-audio", {"superCategoryId": "CT50000024"}),
    CategoryInfo("CT50000046", "노트북", "PC/모니터", "https://www.lge.co.kr/category/notebook", {"superCategoryId": "CT50000045"}),
    CategoryInfo("CT50000047", "일체형/데스크톱/태블릿", "PC/모니터", "https://www.lge.co.kr/category/desktops", {"superCategoryId": "CT50000045"}),
    CategoryInfo("CT50000055", "모니터", "PC/모니터", "https://www.lge.co.kr/category/monitors", {"superCategoryId": "CT50000045"}),
    CategoryInfo("CT50000065", "냉장고", "주방가전", "https://www.lge.co.kr/category/refrigerators", {"superCategoryId": "CT50000064"}),
    CategoryInfo("CT50000072", "김치냉장고", "주방가전", "https://www.lge.co.kr/category/kimchi-refrigerators", {"superCategoryId": "CT50000064"}),
    CategoryInfo("CT50000076", "전기레인지", "주방가전", "https://www.lge.co.kr/category/electric-ranges", {"superCategoryId": "CT50000064"}),
    CategoryInfo("CT50000086", "식기세척기", "주방가전", "https://www.lge.co.kr/category/dishwashers", {"superCategoryId": "CT50000064"}),
    CategoryInfo("CT50019018", "광파오븐/전자레인지", "주방가전", "https://www.lge.co.kr/category/microwaves-and-ovens", {"superCategoryId": "CT50000064"}),
    CategoryInfo("CT50000094", "정수기", "주방가전", "https://www.lge.co.kr/category/water-purifiers", {"superCategoryId": "CT50000064"}),
    CategoryInfo("CT50000101", "세탁기", "생활가전", "https://www.lge.co.kr/category/washing-machines", {"superCategoryId": "CT50000100"}),
    CategoryInfo("CT50000107", "의류건조기", "생활가전", "https://www.lge.co.kr/category/dryers", {"superCategoryId": "CT50000100"}),
    CategoryInfo("CT50000110", "의류관리기", "생활가전", "https://www.lge.co.kr/category/lg-styler", {"superCategoryId": "CT50000100"}),
    CategoryInfo("CT50000111", "청소기", "생활가전", "https://www.lge.co.kr/category/vacuum-cleaners", {"superCategoryId": "CT50000100"}),
    CategoryInfo("CT50000131", "에어컨", "에어컨/에어케어", "https://www.lge.co.kr/category/air-conditioners", {"superCategoryId": "CT50000130"}),
    CategoryInfo("CT50000136", "공기청정기", "에어컨/에어케어", "https://www.lge.co.kr/category/air-purifier", {"superCategoryId": "CT50000130"}),
    CategoryInfo("CT50000142", "제습기", "에어컨/에어케어", "https://www.lge.co.kr/category/dehumidifiers", {"superCategoryId": "CT50000130"}),
]

# Ordered headline key-spec matchers: (Display Label, candidate spec key substrings)
KEY_SPEC_RULES: list[tuple[str, tuple[str, ...]]] = [
    ("화면 크기", ("화면 사이즈 (베젤 미포함)", "화면 사이즈", "화면크기", "대각선 길이")),
    ("디스플레이 종류", ("디스플레이 종류", "패널 종류", "패널")),
    ("해상도", ("해상도",)),
    ("주사율", ("주사율",)),
    ("화질 프로세서", ("화질 프로세서", "AI 프로세서", "프로세서")),
    ("HDR", ("HDR (High Dynamic Range)", "HDR")),
    ("디밍 방식", ("디밍 방식",)),
    ("스피커 출력", ("스피커 출력", "정격 출력")),
    ("스피커 채널", ("스피커 채널",)),
    ("운영체제", ("운영체제", "OS")),
    ("에너지효율등급", ("에너지소비효율등급", "소비효율등급")),
    ("소비전력", ("소비전력 (W)", "소비전력", "정격소비전력 (W)")),
    ("용량", ("전체 용량", "세탁 용량", "건조 용량", "냉방면적", "청정면적", "용량")),
    ("크기(WxHxD)", ("스탠드 포함크기", "스탠드 제외크기", "크기 (WxHxD)", "외관 크기")),
    ("출시년월", ("동일 모델의 출시년월", "출시년월", "출시일")),
]


def _extract_rsc_text(html: str) -> str:
    chunks = re.findall(r'self\.__next_f\.push\(\[1,"(.*?)"\]\)</script>', html, re.S)
    parts: list[str] = []
    for c in chunks:
        try:
            parts.append(json.loads(f'"{c}"'))
        except Exception:
            parts.append(c)
    return "\n".join(parts)


def _extract_balanced_json(blob: str, start_idx: int) -> Optional[str]:
    if start_idx < 0 or start_idx >= len(blob):
        return None
    open_ch = blob[start_idx]
    close_ch = "}" if open_ch == "{" else "]"
    depth = 0
    in_str = False
    esc = False
    for i in range(start_idx, min(len(blob), start_idx + 600_000)):
        ch = blob[i]
        if esc:
            esc = False
            continue
        if ch == "\\":
            esc = True
            continue
        if ch == '"':
            in_str = not in_str
            continue
        if not in_str:
            if ch == open_ch:
                depth += 1
            elif ch == close_ch:
                depth -= 1
                if depth == 0:
                    return blob[start_idx : i + 1]
    return None


def _clean_html_text(val: str) -> str:
    if not val:
        return ""
    if "<" in val and ">" in val:
        val = BeautifulSoup(val, "lxml").get_text(" ", strip=True)
    return re.sub(r"\s+", " ", val).strip()


def _parse_int_price(val: Any) -> Optional[int]:
    if val is None or val == "" or val == "$undefined":
        return None
    if isinstance(val, (int, float)):
        v = int(val)
        return v if v > 0 else None
    digits = re.sub(r"[^0-9]", "", str(val))
    if not digits:
        return None
    v = int(digits)
    return v if v > 0 else None


def _extract_release_year(raw: str) -> tuple[str, str]:
    if not raw or raw == "$undefined":
        return "", ""
    s = str(raw).strip()
    if s.startswith("$D"):
        s = s[2:]
    m = re.search(r"(20\d{2})[-./년\s]*(\d{1,2})?", s)
    if m:
        yr = m.group(1)
        mo = m.group(2)
        if mo and 1 <= int(mo) <= 12:
            return yr, f"{yr}-{int(mo):02d}"
        return yr, yr
    return "", s


def _normalize_lg_img_url(src: str) -> str:
    if not src:
        return ""
    src = src.strip()
    if src.startswith("data:"):
        return ""
    if "?_m2_next=" in src:
        src = src.split("?_m2_next=", 1)[0]
    if src.startswith("//"):
        return "https:" + src
    if src.startswith("/"):
        return LG_BASE + src
    return src


def _is_relevant_usp_image(url: str, alt: str) -> bool:
    low = url.lower()
    if not low.startswith("http"):
        return False
    skip_tokens = (
        "logo", "icon", "btn_", "button", "arrow", "close",
        "home-main-pdp", "pdp-notice", "banner", "gnb", "footer",
        "useinsider", ".svg", ".gif", "_mo.", "_mo_", "-mo.", "/mo/", "mobile",
    )
    if any(t in low for t in skip_tokens):
        return False
    return any(low.split("?")[0].endswith(ext) for ext in (".jpg", ".jpeg", ".png", ".webp"))


def _build_key_specs(raw_summary: dict[str, str], all_specs: dict[str, str], release_date_raw: str) -> dict[str, str]:
    """Build clean, consistent Key Specs combining LG's official Summary Specs + standardized headline specs."""
    key_specs: dict[str, str] = {}

    # 1. Standardized headline specs in clean order
    for label, candidates in KEY_SPEC_RULES:
        found = ""
        for cand in candidates:
            if cand in all_specs and all_specs[cand]:
                found = all_specs[cand]
                break
        if not found:
            for cand in candidates:
                for k, v in all_specs.items():
                    if cand in k and v:
                        found = v
                        break
                if found:
                    break
        if not found and label == "출시년월" and release_date_raw:
            found = release_date_raw
        if found:
            key_specs[label] = found

    # 2. Include any LG official "스펙 요약 정보" entries not already covered
    existing_vals = set(key_specs.values())
    for k, v in raw_summary.items():
        if k and v and k not in key_specs and v not in existing_vals:
            key_specs[k] = v

    return key_specs


class LGElectronicsCrawler(BaseManufacturerCrawler):
    manufacturer_id = "lg"
    manufacturer_name = "LG전자"
    site_url = "https://www.lge.co.kr"
    implemented = True
    status_note = "전체 카테고리 · 옵션 모델 전개 · 주요스펙/전체스펙 · USP OCR · 매뉴얼 완전 지원"

    def __init__(self) -> None:
        self._cached_categories: Optional[list[CategoryInfo]] = None

    async def get_categories(self, force_refresh: bool = False) -> list[CategoryInfo]:
        if self._cached_categories and not force_refresh:
            return list(self._cached_categories)

        try:
            async with httpx.AsyncClient(headers=DEFAULT_HEADERS, timeout=20.0, follow_redirects=True) as hc:
                resp = await hc.get(f"{LG_BASE}/category/tvs")
                resp.raise_for_status()
                blob = _extract_rsc_text(resp.text)

            categories: list[CategoryInfo] = []
            seen_ids: set[str] = set()

            pattern = re.compile(
                r'\{"categoryId":"(CT\d+)","categoryName":"([^"]+)","categoryType":"category"[^}]*?"lowerCategoryList":\['
            )
            for m in pattern.finditer(blob):
                super_id = m.group(1)
                super_name = m.group(2)
                arr_start = m.end() - 1
                arr_str = _extract_balanced_json(blob, arr_start)
                if not arr_str:
                    continue
                try:
                    lower_list = json.loads(arr_str)
                except Exception:
                    continue
                for item in lower_list:
                    cid = str(item.get("categoryId") or "").strip()
                    cname = str(item.get("categoryName") or "").strip()
                    link = str(item.get("linkUrl") or "").strip()
                    if not cid or not cname or cid in seen_ids:
                        continue
                    if "/category/" not in link and not cid.startswith("CT"):
                        continue
                    seen_ids.add(cid)
                    categories.append(
                        CategoryInfo(
                            id=cid,
                            name=cname,
                            group=super_name,
                            url=link if link.startswith("http") else urljoin(LG_BASE, link),
                            extra={"superCategoryId": super_id},
                        )
                    )

            if categories:
                self._cached_categories = categories
                return list(categories)
        except Exception:
            pass

        return list(FALLBACK_LG_CATEGORIES)

    async def _paginate_plp_api(
        self,
        hc: httpx.AsyncClient,
        category: CategoryInfo,
        b2c_yn: str,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> list[dict[str, Any]]:
        url = LG_PLP_API.format(category_id=category.id)
        rows: list[dict[str, Any]] = []
        seen_mids: set[str] = set()
        page_num = 1
        total_expected: Optional[int] = None

        while page_num <= 60:
            if cancel_check and cancel_check():
                break
            payload = {
                "sortType": "sort_pick",
                "mltpModelFilterFlag": "",
                "cmbnDcFilterFlag": "",
                "tomorrowDeliveryFilterFlag": "",
                "spaceModelFilterFlag": "",
                "upApplianceFilterFlag": "",
                "highEfficiencyFilterFlag": "",
                "empFilterType": "",
                "lineupId": "",
                "subCategoryId": "",
                "carePromotionBadgeFilterList": [],
                "subCategoryFilterList": [],
                "colorFilterList": [],
                "tagFilterList": [],
                "brandFilterList": [],
                "productFilterList": [],
                "priceFilter": {},
                "compSetFilter": {},
                "page": page_num,
                "b2cYn": b2c_yn,
            }
            resp = await hc.post(
                url,
                json=payload,
                headers={
                    **DEFAULT_HEADERS,
                    "Content-Type": "application/json",
                    "Origin": LG_BASE,
                    "Referer": category.url or f"{LG_BASE}/category/tvs",
                },
                timeout=25.0,
            )
            if resp.status_code != 200:
                break
            data = resp.json().get("data") or {}
            if total_expected is None:
                total_expected = int(data.get("totalModelCnt") or 0)
            model_list = data.get("modelList") or []
            if not model_list:
                break

            added = 0
            for m in model_list:
                mid = str(m.get("modelId") or "").strip()
                if not mid or mid in seen_mids:
                    continue
                seen_mids.add(mid)
                rows.append(m)
                added += 1

            if added == 0 or (total_expected and len(rows) >= total_expected) or len(model_list) < 10:
                break
            page_num += 1
            await asyncio.sleep(0.1)

        return rows

    async def _fetch_all_category_models(
        self,
        hc: httpx.AsyncClient,
        category: CategoryInfo,
        max_products: Optional[int] = None,
        progress_cb: Optional[ProgressCallback] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> list[dict[str, Any]]:
        """
        Fetch ALL models in a category completely:
        1. Bypass '더보기' pagination for BOTH b2cYn='Y' (online mall) AND b2cYn='N' (retail/general intro models).
        2. Expand ALL optionGroup (selectionMap) sibling models (e.g., 55/65/75/77/85-inch & mount variants hidden inside a single PLP card).
        When max_products is small (test mode), stops early once enough models are gathered for fast execution.
        """
        if progress_cb:
            progress_cb("더보기 전체 페이징(온라인몰 + 일반소개 모델) 조회 중...", 0, 0)

        y_rows = await self._paginate_plp_api(hc, category, "Y", cancel_check=cancel_check)
        if max_products and len(y_rows) >= max_products:
            # Fast path for quick limited crawls
            by_name_fast: dict[str, dict[str, Any]] = {}
            for m in y_rows:
                mn = str(m.get("modelName") or m.get("modelId") or "").strip()
                if mn and mn not in by_name_fast:
                    by_name_fast[mn] = dict(m)
                if len(by_name_fast) >= max_products:
                    break
            return list(by_name_fast.values())
        n_rows = await self._paginate_plp_api(hc, category, "N", cancel_check=cancel_check)

        # Merge by modelId first (prefer b2cYn=Y entry because it has live online pricing)
        by_mid: dict[str, dict[str, Any]] = {}
        for m in y_rows:
            by_mid[str(m["modelId"])] = m
        for m in n_rows:
            mid = str(m["modelId"])
            if mid not in by_mid:
                by_mid[mid] = m

        # Collect unique optGrpId -> (representative modelId, parent card dict)
        opt_grps: dict[str, dict[str, Any]] = {}
        for m in by_mid.values():
            og = str(m.get("optGrpId") or "").strip()
            if og and og not in opt_grps:
                opt_grps[og] = m

        if progress_cb:
            progress_cb(
                f"기본 목록 {len(by_mid)}건 확보 → 옵션 그룹({len(opt_grps)}개) 내 숨겨진 인치/변형 모델 전개 중...",
                0,
                len(by_mid),
            )

        # Concurrently expand all optionGroup selectionMaps!
        sem = asyncio.Semaphore(10)
        sibling_entries: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {}  # mid -> (selection_obj, parent_m)

        async def _expand_group(parent_m: dict[str, Any]) -> None:
            if cancel_check and cancel_check():
                return
            mid = str(parent_m.get("modelId") or "")
            if not mid:
                return
            async with sem:
                try:
                    r = await hc.get(
                        LG_OPTIONS_API.format(model_id=mid),
                        params={"categoryId": category.id},
                        timeout=15.0,
                    )
                    if r.status_code != 200:
                        return
                    smap = ((r.json().get("data") or {}).get("optionGroup") or {}).get("selectionMap") or {}
                    for entry in smap.values():
                        if isinstance(entry, dict) and entry.get("modelId"):
                            smid = str(entry["modelId"])
                            if smid not in by_mid and smid not in sibling_entries:
                                sibling_entries[smid] = (entry, parent_m)
                except Exception:
                    pass

        await asyncio.gather(*(_expand_group(pm) for pm in opt_grps.values()))

        # Deduplicate cleanly by unique modelName (keeping richest entry: prefer b2cYn=Y > b2cYn=N > sibling, and stand over wall)
        by_name: dict[str, dict[str, Any]] = {}
        mount_variants: dict[str, set[str]] = {}

        def _register(entry: dict[str, Any], priority: int) -> None:
            mname = str(entry.get("modelName") or entry.get("modelId") or "").strip()
            if not mname:
                return
            disp = str(entry.get("modelDisplayName") or "")
            if "스탠드" in disp:
                mount_variants.setdefault(mname, set()).add("스탠드형")
            elif "벽걸이" in disp:
                mount_variants.setdefault(mname, set()).add("벽걸이형")

            entry["_priority"] = priority + (1 if "스탠드" in disp else 0)
            prev = by_name.get(mname)
            if prev is None or entry["_priority"] > prev.get("_priority", -1):
                by_name[mname] = entry

        for m in y_rows:
            _register(dict(m), priority=30)
        for m in n_rows:
            _register(dict(m), priority=20)
        for smid, (s_obj, parent_m) in sibling_entries.items():
            # Strip query params like ?modelId=... from modelUrl for cleaner canonical URL
            raw_url = str(s_obj.get("modelUrl") or "").split("?")[0]
            synth = {
                "modelId": smid,
                "modelName": str(s_obj.get("modelName") or smid).strip(),
                "modelDisplayName": str(s_obj.get("modelDisplayName") or parent_m.get("modelDisplayName") or ""),
                "modelUrlPath": raw_url,
                "largeImageAddr": str(s_obj.get("imageUrl") or parent_m.get("largeImageAddr") or ""),
                "categoryId": category.id,
                "superCategoryId": parent_m.get("superCategoryId") or category.extra.get("superCategoryId") or "",
                "subCategoryName": parent_m.get("subCategoryName") or "",
                "_from_option_group": True,
            }
            _register(synth, priority=10)

        final_models = list(by_name.values())
        for m in final_models:
            mname = str(m.get("modelName") or m.get("modelId") or "").strip()
            variants = sorted(mount_variants.get(mname, set()))
            if variants:
                m["_mount_variants"] = " / ".join(variants)

        if progress_cb:
            progress_cb(
                f"전체 모델 탐색 완료: 총 {len(final_models)}개 고유 모델 확보 (옵션 전개 +{len(sibling_entries)}건 반영)",
                0,
                len(final_models),
            )

        return final_models

    def _model_summary_to_product(self, m: dict[str, Any], category: CategoryInfo) -> ProductData:
        model_id = str(m.get("modelId") or "").strip()
        model_code = str(m.get("modelName") or model_id).strip()
        model_name = _clean_html_text(str(m.get("modelDisplayName") or ""))
        rel_year, rel_raw = _extract_release_year(str(m.get("modelReleaseDate") or ""))

        path = str(m.get("modelUrlPath") or "").strip()
        pdp_url = urljoin(LG_BASE, path) if path else ""

        img_addr = str(m.get("largeImageAddr") or m.get("mediumImageAddr") or "").strip()
        image_url = _normalize_lg_img_url(img_addr)

        pinfo = m.get("priceInfo") or {}
        parea = m.get("priceArea") or {}
        normal_area = parea.get("normal") or {}
        max_reward = parea.get("maxReward") or {}

        original_price = _parse_int_price(pinfo.get("obsOriginalPrice")) or _parse_int_price(normal_area.get("originPrice"))
        selling_price = _parse_int_price(pinfo.get("obsSellingPrice")) or _parse_int_price(normal_area.get("price"))
        max_benefit = _parse_int_price(pinfo.get("lastBenefitPrc")) or _parse_int_price(max_reward.get("price"))

        sale_price = max_benefit or selling_price or original_price
        price_note = ""
        if max_benefit:
            price_note = "최대혜택가"
        elif selling_price:
            price_note = "판매가"
        elif m.get("soldOutText"):
            price_note = str(m.get("soldOutText"))
        elif m.get("rentalOnlyFlag") == "Y":
            price_note = "구독 전용"

        specs: dict[str, str] = {}
        if m.get("subCategoryName"):
            specs["세부카테고리"] = str(m.get("subCategoryName"))
        if m.get("_mount_variants"):
            specs["지원 설치타입"] = str(m["_mount_variants"])
        if m.get("sku"):
            specs["SKU"] = str(m.get("sku"))

        return ProductData(
            manufacturer=self.manufacturer_id,
            manufacturer_name=self.manufacturer_name,
            category_id=category.id,
            category_name=category.name,
            model_code=model_code,
            model_name=model_name,
            release_year=rel_year,
            release_date_raw=rel_raw,
            pdp_url=pdp_url,
            image_url=image_url,
            original_price=original_price,
            sale_price=sale_price,
            member_price=selling_price,
            currency="KRW",
            price_note=price_note,
            specs=specs,
            raw_meta={
                "modelId": model_id,
                "superCategoryId": str(m.get("superCategoryId") or category.extra.get("superCategoryId") or ""),
                "from_option_group": bool(m.get("_from_option_group")),
            },
        )

    async def _enrich_missing_price(self, hc: httpx.AsyncClient, prod: ProductData) -> None:
        """Fetch live price for sibling models discovered via optionGroup (which didn't come directly from modelList)."""
        model_id = prod.raw_meta.get("modelId")
        if not model_id:
            return
        try:
            r1 = await hc.get(
                LG_ACTION_SHEET_API.format(model_id=model_id),
                params={"categoryId": prod.category_id},
                timeout=12.0,
            )
            if r1.status_code == 200:
                sheet = ((r1.json().get("data") or {}).get("actionSheet")) or {}
                orig = _parse_int_price(sheet.get("originalPrice"))
                unit = _parse_int_price(sheet.get("unitPrice"))
                if orig:
                    prod.original_price = orig
                if unit:
                    prod.member_price = unit
                    if not prod.sale_price:
                        prod.sale_price = unit
                        prod.price_note = "판매가"
        except Exception:
            pass

        try:
            r2 = await hc.get(LG_MAX_BENEFIT_API.format(model_id=model_id), timeout=12.0)
            if r2.status_code == 200:
                mb = _parse_int_price((r2.json().get("data") or {}).get("maxBenefitPrice"))
                if mb:
                    prod.sale_price = mb
                    prod.price_note = "최대혜택가"
        except Exception:
            pass

    def _parse_pdp_specs_and_usps(
        self,
        pdp_html: str,
        product: ProductData,
    ) -> list[dict[str, str]]:
        """
        Parse LG official Summary Specs (주요 스펙), Grouped Full Specs (그룹별 스펙),
        Release Year, Text USPs, and candidate USP images from PDP HTML.
        """
        rsc = _extract_rsc_text(pdp_html)
        soup = BeautifulSoup(pdp_html, "lxml")

        raw_summary: dict[str, str] = {}
        spec_groups: dict[str, dict[str, str]] = {}

        # 1. Parse #tab-panel-spec HTML cleanly for Summary Specs + Grouped Full Specs
        spec_panel = soup.select_one("#tab-panel-spec")
        if spec_panel:
            # Find "스펙 요약 정보" list (first <ul> right after <h3>스펙 요약 정보</h3> or containing ':')
            uls = spec_panel.find_all("ul", recursive=True)
            if uls:
                for li in uls[0].find_all("li", recursive=False):
                    txt = _clean_html_text(li.get_text(" ", strip=True))
                    if ":" in txt:
                        k, v = txt.split(":", 1)
                        k, v = k.strip(), v.strip()
                        if k and v:
                            raw_summary[k] = v
                            product.specs[k] = v

            # Extract grouped <dl> specs with their group heading (디스플레이, 화질, 게이밍, 스마트, 사운드, 입출력, 크기/무게, 전원, 기본정보...)
            for dl in spec_panel.find_all("dl"):
                # Determine group title from preceding sibling heading or parent container heading
                grp_name = ""
                parent = dl.parent
                if parent:
                    for tag_name in ("h4", "h3", "strong", "p", "div", "span"):
                        cand = parent.find(tag_name, recursive=False)
                        if cand and cand != dl:
                            t = _clean_html_text(cand.get_text(" ", strip=True))
                            if 1 <= len(t) <= 30 and ":" not in t:
                                grp_name = t
                                break
                if not grp_name:
                    prev = dl.find_previous_sibling()
                    if prev:
                        t = _clean_html_text(prev.get_text(" ", strip=True))
                        if 1 <= len(t) <= 30:
                            grp_name = t
                grp_name = grp_name or "상세 스펙"

                dts = dl.find_all("dt")
                dds = dl.find_all("dd")
                for dt, dd in zip(dts, dds):
                    k = _clean_html_text(dt.get_text(" ", strip=True))
                    v = _clean_html_text(dd.get_text(" ", strip=True))
                    if not k or not v or len(k) > 65:
                        continue
                    spec_groups.setdefault(grp_name, {})[k] = v
                    product.specs[k] = v
                    if "출시년월" in k or "출시일" in k or "출시연도" in k:
                        yr, raw = _extract_release_year(v)
                        if yr:
                            product.release_year = yr
                            product.release_date_raw = raw or v

        # 2. Supplement/backfill with RSC JSON spec pairs (captures hidden/accordion specs & exact 출시년월)
        spec_pairs = re.findall(
            r'\{"name":"([^"\\]{1,80})","value":"((?:[^"\\]|\\.)*?)"(?:,"glossary":|\})',
            rsc,
        )
        for k_raw, v_raw in spec_pairs:
            k = _clean_html_text(k_raw)
            try:
                v = _clean_html_text(json.loads(f'"{v_raw}"'))
            except Exception:
                v = _clean_html_text(v_raw)
            if not k or not v or len(k) > 65 or k in ("전체", "닫기", "더보기"):
                continue
            if k not in product.specs:
                product.specs[k] = v
                spec_groups.setdefault("기타 상세 스펙", {})[k] = v
            if "출시년월" in k or "출시일" in k or "출시연도" in k:
                yr, raw = _extract_release_year(v)
                if yr:
                    product.release_year = yr
                    product.release_date_raw = raw or v

        # Also extract group titles cleanly from RSC JSON if spec_groups was flat
        if not spec_groups and product.specs:
            spec_groups["전체 스펙"] = dict(product.specs)

        # Build clean highlighted Key Specs!
        product.key_specs = _build_key_specs(raw_summary, product.specs, product.release_date_raw)
        product.spec_groups = spec_groups

        # Also backfill product image if missing
        if not product.image_url:
            og_img = soup.select_one('meta[property="og:image"]')
            if og_img and og_img.get("content"):
                product.image_url = _normalize_lg_img_url(og_img["content"])

        # 3. Extract Text USPs & candidate USP images from #tab-panel-overview
        overview = soup.select_one("#tab-panel-overview") or soup.select_one("#overview")
        image_candidates: list[dict[str, str]] = []
        seen_usp_keys: set[str] = set()

        if overview:
            for bad in overview.select("script, style, noscript"):
                bad.decompose()

            sections = overview.select(".iw_component") or [overview]
            for sec in sections:
                headings = [
                    _clean_html_text(h.get_text(" ", strip=True))
                    for h in sec.select("h1, h2, h3, h4, .tit, .title, [class*='title'], [class*='head']")
                ]
                headings = [h for h in headings if 2 <= len(h) <= 120]

                paragraphs = [
                    _clean_html_text(p.get_text(" ", strip=True))
                    for p in sec.select("p, li, .desc, .txt, .text, [class*='desc'], [class*='copy']")
                ]
                paragraphs = [p for p in paragraphs if len(p) >= 6]

                uniq_p: list[str] = []
                for p_txt in paragraphs:
                    if p_txt not in uniq_p and not any(p_txt in prev for prev in uniq_p):
                        uniq_p.append(p_txt)

                title = headings[0] if headings else ""
                body = "\n".join(uniq_p)

                if not title and not body:
                    raw_txt = _clean_html_text(sec.get_text(" ", strip=True))
                    if len(raw_txt) >= 15:
                        title = raw_txt[:80]
                        body = raw_txt

                if title or body:
                    if not title and body.startswith("*") and len(body) < 120:
                        continue
                    dedup_key = (title[:60] + "|" + body[:80]).strip()
                    if dedup_key not in seen_usp_keys:
                        seen_usp_keys.add(dedup_key)
                        product.usps.append(
                            USPItem(
                                usp_type="text",
                                feature_title=title[:150],
                                feature_description=body[:2500],
                            )
                        )

            seen_img_urls: set[str] = set()
            for img in overview.find_all("img"):
                raw_src = img.get("data-pc-src") or img.get("data-src") or img.get("src") or ""
                url = _normalize_lg_img_url(raw_src)
                alt = _clean_html_text(img.get("alt") or "")
                if not url or url in seen_img_urls:
                    continue
                if not _is_relevant_usp_image(url, alt):
                    continue
                seen_img_urls.add(url)
                image_candidates.append({"url": url, "alt": alt})

        return image_candidates

    async def _fetch_and_download_manuals(
        self,
        hc: httpx.AsyncClient,
        product: ProductData,
        download_files: bool = True,
    ) -> list[ManualItem]:
        model_id = product.raw_meta.get("modelId", "")
        super_cat = product.raw_meta.get("superCategoryId", "")
        if not model_id:
            return []

        params = {"category": super_cat} if super_cat else {}
        try:
            resp = await hc.get(
                LG_SUPPORT_API.format(model_id=model_id),
                params=params,
                timeout=20.0,
            )
            if resp.status_code != 200:
                return []
            data = resp.json().get("data") or {}
        except Exception:
            return []

        manuals: list[ManualItem] = []
        seen_urls: set[str] = set()
        safe_code = re.sub(r"[^A-Za-z0-9._-]", "_", product.model_code)
        target_dir = MANUALS_DIR / self.manufacturer_id / safe_code

        for prod_entry in data.get("products") or []:
            entry_cd = str(prod_entry.get("prodModelCd") or "")
            for m in prod_entry.get("manuals") or []:
                m_type = str(m.get("typeLabel") or m.get("type") or "사용설명서").strip()
                lang = str(m.get("language") or "한글").strip()
                for f in m.get("files") or []:
                    f_url = str(f.get("url") or "").strip()
                    f_type = str(f.get("type") or "PDF").upper()
                    if not f_url or f_url in seen_urls:
                        continue
                    seen_urls.add(f_url)

                    title = f"{m_type} ({entry_cd})" if entry_cd and entry_cd != product.model_code else m_type
                    item = ManualItem(
                        title=title,
                        source_url=f_url,
                        language=lang,
                        file_type=f_type,
                    )

                    if download_files and f_type in ("PDF", "ZIP", "DOC", "DOCX"):
                        try:
                            target_dir.mkdir(parents=True, exist_ok=True)
                            ext = f".{f_type.lower()}"
                            idx = len(manuals) + 1
                            local_file = target_dir / f"{safe_code}_manual_{idx}{ext}"
                            if not local_file.exists() or local_file.stat().st_size == 0:
                                dl = await hc.get(f_url, timeout=40.0, follow_redirects=True)
                                if dl.status_code == 200 and len(dl.content) > 1000:
                                    cd = dl.headers.get("content-disposition", "")
                                    cd_match = re.search(r'filename="?([^";]+)"?', cd)
                                    if cd_match:
                                        orig_name = re.sub(r'[<>:"/\\|?*]', "_", cd_match.group(1).strip())
                                        if orig_name:
                                            local_file = target_dir / f"{safe_code}_{orig_name}"
                                    local_file.write_bytes(dl.content)
                            if local_file.exists() and local_file.stat().st_size > 0:
                                item.local_path = str(local_file)
                                item.file_size = local_file.stat().st_size
                        except Exception:
                            pass

                    manuals.append(item)
        return manuals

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
        limits = httpx.Limits(max_connections=16, max_keepalive_connections=8)
        async with httpx.AsyncClient(headers=DEFAULT_HEADERS, limits=limits, follow_redirects=True) as hc:
            raw_models = await self._fetch_all_category_models(
                hc, category, max_products=max_products, progress_cb=progress_cb, cancel_check=cancel_check
            )
            if max_products and max_products > 0:
                raw_models = raw_models[:max_products]

            products = [self._model_summary_to_product(m, category) for m in raw_models]
            total = len(products)

            if price_only:
                sem_p = asyncio.Semaphore(8)
                async def _price_one(prod: ProductData) -> None:
                    if cancel_check and cancel_check():
                        return
                    if prod.raw_meta.get("from_option_group") and prod.sale_price is None:
                        async with sem_p:
                            await self._enrich_missing_price(hc, prod)
                    if on_product_ready:
                        on_product_ready(prod)

                await asyncio.gather(*(_price_one(p) for p in products))
                if progress_cb:
                    progress_cb(f"전체 가격 목록 수집 완료 ({total}개 모델)", total, total)
                return products

            sem = asyncio.Semaphore(6)
            ocr_sem = asyncio.Semaphore(2)
            done_count = 0
            consecutive_failures = 0
            circuit_open = False

            async def enrich_one(prod: ProductData) -> None:
                nonlocal done_count, consecutive_failures, circuit_open
                if circuit_open or (cancel_check and cancel_check()):
                    return
                async with sem:
                    if circuit_open:
                        return
                    async def _work() -> bool:
                        if prod.raw_meta.get("from_option_group") and prod.sale_price is None:
                            await self._enrich_missing_price(hc, prod)
                        pdp_ok = False
                        if prod.pdp_url:
                            for attempt in range(2):
                                try:
                                    r = await hc.get(prod.pdp_url, timeout=20.0)
                                    if r.status_code == 200:
                                        pdp_ok = True
                                        img_candidates = self._parse_pdp_specs_and_usps(r.text, prod)
                                        if extract_image_usp and img_candidates:
                                            async with ocr_sem:
                                                img_usps = await extract_usps_from_images(
                                                    img_candidates,
                                                    manufacturer=self.manufacturer_id,
                                                    model_code=prod.model_code,
                                                    model_name=prod.model_name,
                                                    http_client=hc,
                                                    gemini_api_key=gemini_api_key,
                                                    max_images=20,
                                                )
                                                prod.usps.extend(img_usps)
                                        break
                                    elif r.status_code in (403, 429, 503):
                                        if progress_cb:
                                            progress_cb(f"[제조사 응답 경고] LG {prod.model_code} HTTP {r.status_code}", done_count, total)
                                        await asyncio.sleep(1.0)
                                except Exception as exc:
                                    if attempt == 0:
                                        await asyncio.sleep(0.5)
                                    elif progress_cb:
                                        progress_cb(f"[요청 오류] LG {prod.model_code}: {type(exc).__name__}", done_count, total)
                        try:
                            prod.manuals = await self._fetch_and_download_manuals(
                                hc, prod, download_files=download_manuals
                            )
                        except Exception:
                            pass
                        return pdp_ok

                    try:
                        ok = await asyncio.wait_for(_work(), timeout=90.0)
                        if ok:
                            consecutive_failures = 0
                        else:
                            consecutive_failures += 1
                    except asyncio.TimeoutError:
                        consecutive_failures += 1
                        if progress_cb:
                            progress_cb(f"[타임아웃] LG {prod.model_code} 90초 초과 건너뜀", done_count, total)

                    if consecutive_failures >= 8 and not circuit_open:
                        circuit_open = True
                        if progress_cb:
                            progress_cb(
                                "[차단 감지/자동중단] LG전자 연속 8건 실패(해외 IP 차단 또는 타임아웃) — 안전 중단",
                                done_count,
                                total,
                            )
                        return

                    if on_product_ready:
                        on_product_ready(prod)

                    done_count += 1
                    if progress_cb and (done_count % 5 == 0 or done_count == total or done_count == 1):
                        progress_cb(
                            f"상세·주요스펙·USP·매뉴얼 수집 중 ({done_count}/{total}) — 최근: {prod.model_code} (스펙 {len(prod.specs)}개)",
                            done_count,
                            total,
                        )

            await asyncio.gather(*(enrich_one(p) for p in products))
            return products
