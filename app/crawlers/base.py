from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Optional


@dataclass
class CategoryInfo:
    id: str
    name: str
    group: str = ""
    url: str = ""
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class USPItem:
    usp_type: str  # 'text', 'bullet', 'image_ocr', 'image_ai'
    feature_title: str = ""
    feature_description: str = ""
    image_url: str = ""
    local_image_path: str = ""
    raw_ocr_text: str = ""


@dataclass
class ManualItem:
    title: str
    source_url: str
    language: str = "Korean"
    file_type: str = "PDF"
    local_path: str = ""
    file_size: int = 0


@dataclass
class ProductData:
    manufacturer: str
    manufacturer_name: str
    category_id: str
    category_name: str
    model_code: str
    model_name: str = ""
    release_year: str = ""
    release_date_raw: str = ""
    pdp_url: str = ""
    image_url: str = ""
    original_price: Optional[int] = None
    sale_price: Optional[int] = None
    member_price: Optional[int] = None
    currency: str = "KRW"
    price_note: str = ""
    key_specs: dict[str, str] = field(default_factory=dict)
    spec_groups: dict[str, dict[str, str]] = field(default_factory=dict)
    specs: dict[str, str] = field(default_factory=dict)
    usps: list[USPItem] = field(default_factory=list)
    manuals: list[ManualItem] = field(default_factory=list)
    raw_meta: dict[str, Any] = field(default_factory=dict)


ProgressCallback = Callable[[str, Optional[int], Optional[int]], None]
ProductReadyCallback = Callable[[ProductData], None]

STANDARD_KEY_SPEC_RULES: list[tuple[str, tuple[str, ...]]] = [
    ("화면 크기", ("화면 사이즈 (베젤 미포함)", "화면 사이즈", "화면크기", "화면 크기", "디스플레이 크기", "크기(Main Display)", "대각선 길이", "Screen Size")),
    ("디스플레이 종류", ("디스플레이 종류", "디스플레이 유형", "디스플레이(Main)", "패널 종류", "패널 유형", "패널", "Display")),
    ("해상도", ("해상도", "해상도(Main Display)", "Resolution")),
    ("주사율", ("주사율", "최대 주사율", "재생률", "Refresh Rate")),
    ("프로세서/CPU", ("CPU 속도", "CPU 종류", "프로세서", "화질 프로세서", "화질엔진", "AI 프로세서", "CPU", "칩셋", "AP", "Processor")),
    ("메모리(RAM)", ("메모리(GB)", "메모리", "시스템 메모리", "RAM")),
    ("저장용량", ("스토리지(GB)", "스토리지", "저장공간", "저장 용량", "SSD", "내장 메모리", "Storage")),
    ("그래픽(GPU)", ("그래픽", "GPU")),
    ("카메라", ("후면 카메라 - 화소", "후면 카메라", "메인 카메라", "카메라", "Camera")),
    ("배터리", ("배터리 용량", "배터리", "Battery")),
    ("HDR", ("HDR (High Dynamic Range)", "HDR 10+", "HDR")),
    ("디밍 방식", ("디밍 방식", "디밍 기술")),
    ("스피커 출력", ("스피커 출력", "사운드출력(RMS)", "오디오 출력", "정격 출력")),
    ("스피커 채널", ("스피커 채널", "스피커 시스템")),
    ("운영체제", ("운영체제", "운영 체제", "OS")),
    ("에너지효율등급", ("에너지소비효율등급", "에너지 소비효율등급", "소비효율등급", "효율등급")),
    ("용량/면적", ("전체 용량", "총 용량", "전체용량", "세탁 용량", "세탁용량", "건조 용량", "냉방면적", "청정면적", "표준사용면적", "사용면적", "적용 면적", "유효내용적", "용량")),
    ("필터/정수방식", ("정수방식", "정수 방식", "필터", "집진필터")),
    ("무게", ("무게 (g)", "무게 (kg)", "제품 무게", "무게", "중량", "Weight")),
    ("크기(WxHxD)", ("스탠드 포함크기", "스탠드 제외크기", "크기(가로x높이x깊이)", "크기 (WxHxD)", "크기(세로x가로x두께)", "외관 크기", "제품 크기", "크기", "치수")),
    ("소비전력", ("소비전력 (W)", "소비전력", "정격소비전력", "정격 소비전력", "정격 전력", "전력 (먼지 흡입 중)")),
    ("출시년월", ("동일 모델의 출시년월", "동일모델의 출시년월", "출시년월", "출시일", "출시연도")),
]


def build_key_specs(
    raw_summary: dict[str, str],
    all_specs: dict[str, str],
    release_date_raw: str = "",
) -> dict[str, str]:
    key_specs: dict[str, str] = {}
    for label, candidates in STANDARD_KEY_SPEC_RULES:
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

    existing_vals = set(key_specs.values())
    for k, v in raw_summary.items():
        if k and v and k not in key_specs and v not in existing_vals:
            key_specs[k] = v

    # Fallback: for specialty appliances or custom-company products where standard rules matched < 4 items,
    # surface the top concise specs so Key Specs is always informative.
    if len(key_specs) < 4 and all_specs:
        skip_words = ("KC", "인증", "A/S", "제조국", "수입자", "품질보증", "법적", "고객상담", "제조자", "주의사항")
        for k, v in all_specs.items():
            if len(key_specs) >= 6:
                break
            if not k or not v or len(k) > 28 or len(v) > 90:
                continue
            if any(sw in k for sw in skip_words):
                continue
            if k not in key_specs and v not in existing_vals:
                key_specs[k] = v
                existing_vals.add(v)
    return key_specs


class BaseManufacturerCrawler:
    manufacturer_id: str = ""
    manufacturer_name: str = ""
    site_url: str = ""
    implemented: bool = False
    status_note: str = ""

    async def get_categories(self, force_refresh: bool = False) -> list[CategoryInfo]:
        raise NotImplementedError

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
        raise NotImplementedError
