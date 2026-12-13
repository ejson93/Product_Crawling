from __future__ import annotations

from typing import Callable, Optional

from app.crawlers.base import BaseManufacturerCrawler, CategoryInfo, ProductData, ProgressCallback


class _ScaffoldCrawler(BaseManufacturerCrawler):
    implemented = False

    def __init__(
        self,
        manufacturer_id: str,
        manufacturer_name: str,
        site_url: str,
        categories: list[tuple[str, str, str, str]],
        status_note: str,
    ) -> None:
        self.manufacturer_id = manufacturer_id
        self.manufacturer_name = manufacturer_name
        self.site_url = site_url
        self.status_note = status_note
        self._categories = [
            CategoryInfo(id=cid, name=cname, group=grp, url=url)
            for cid, cname, grp, url in categories
        ]

    async def get_categories(self, force_refresh: bool = False) -> list[CategoryInfo]:
        return list(self._categories)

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
        on_product_ready=None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> list[ProductData]:
        raise NotImplementedError(
            f"{self.manufacturer_name} 크롤러는 2단계 확장 예정입니다. "
            f"먼저 LG전자 TV 테스트 검증 후 {self.manufacturer_name} ({self.site_url}) 어댑터를 활성화할 수 있습니다."
        )


def build_scaffold_crawlers() -> dict[str, BaseManufacturerCrawler]:
    samsung = _ScaffoldCrawler(
        manufacturer_id="samsung",
        manufacturer_name="삼성전자",
        site_url="https://www.samsung.com/sec",
        status_note="2단계 확장 준비 (카테고리 매핑 완료)",
        categories=[
            ("tv", "TV", "TV/오디오", "https://www.samsung.com/sec/tvs/all-tvs/"),
            ("audio", "오디오/사운드바", "TV/오디오", "https://www.samsung.com/sec/audio-devices/all-audio-devices/"),
            ("refrigerators", "냉장고", "주방가전", "https://www.samsung.com/sec/refrigerators/all-refrigerators/"),
            ("kimchi", "김치냉장고", "주방가전", "https://www.samsung.com/sec/kimchi-refrigerators/all-kimchi-refrigerators/"),
            ("dishwashers", "식기세척기", "주방가전", "https://www.samsung.com/sec/dishwashers/all-dishwashers/"),
            ("cooking", "인덕션/오븐/전자레인지", "주방가전", "https://www.samsung.com/sec/cooking-appliances/all-cooking-appliances/"),
            ("washers", "세탁기", "생활가전", "https://www.samsung.com/sec/washers-and-dryers/all-washers-and-dryers/"),
            ("dryers", "건조기", "생활가전", "https://www.samsung.com/sec/dryers/all-dryers/"),
            ("airdresser", "에어드레서", "생활가전", "https://www.samsung.com/sec/airdresser/all-airdresser/"),
            ("vacuum", "청소기", "생활가전", "https://www.samsung.com/sec/vacuum-cleaners/all-vacuum-cleaners/"),
            ("airconditioners", "에어컨", "에어케어", "https://www.samsung.com/sec/air-conditioners/all-air-conditioners/"),
            ("airpurifiers", "공기청정기", "에어케어", "https://www.samsung.com/sec/air-purifiers/all-air-purifiers/"),
        ],
    )

    haier = _ScaffoldCrawler(
        manufacturer_id="haier",
        manufacturer_name="하이얼 (Haier)",
        site_url="https://www.haier.com/kr",
        status_note="2단계 확장 준비 (한국/글로벌 사이트 선택 후 활성화)",
        categories=[
            ("tv", "TV", "TV/영상", "https://www.haier.com/kr/tv/"),
            ("refrigerators", "냉장고", "주방가전", "https://www.haier.com/kr/refrigerators/"),
            ("freezers", "냉동고", "주방가전", "https://www.haier.com/kr/freezers/"),
            ("wine-coolers", "와인셀러", "주방가전", "https://www.haier.com/kr/wine-coolers/"),
            ("washers", "세탁기", "생활가전", "https://www.haier.com/kr/washing-machines/"),
            ("air-conditioners", "에어컨", "에어케어", "https://www.haier.com/kr/air-conditioners/"),
        ],
    )

    midea = _ScaffoldCrawler(
        manufacturer_id="midea",
        manufacturer_name="메이디 (Midea)",
        site_url="https://www.midea.com/global",
        status_note="2단계 확장 준비 (한국/글로벌 사이트 선택 후 활성화)",
        categories=[
            ("refrigerators", "냉장고", "주방가전", "https://www.midea.com/global/refrigerators"),
            ("dishwashers", "식기세척기", "주방가전", "https://www.midea.com/global/dishwashers"),
            ("laundry", "세탁기/건조기", "생활가전", "https://www.midea.com/global/laundry"),
            ("air-conditioners", "에어컨", "에어케어", "https://www.midea.com/global/air-conditioners"),
            ("floor-care", "청소기/로봇청소기", "생활가전", "https://www.midea.com/global/floor-care"),
            ("small-appliances", "소형 주방가전", "주방가전", "https://www.midea.com/global/kitchen-appliances"),
        ],
    )

    xiaomi = _ScaffoldCrawler(
        manufacturer_id="xiaomi",
        manufacturer_name="샤오미 (Xiaomi)",
        site_url="https://www.mi.com/kr",
        status_note="2단계 확장 준비 (한국/중국 사이트 선택 후 활성화)",
        categories=[
            ("tv", "TV / 디스플레이", "TV/영상", "https://www.mi.com/kr/product-list/tv-media/tv/"),
            ("vacuum", "로봇청소기/무선청소기", "생활가전", "https://www.mi.com/kr/product-list/smart-home/vacuum-cleaner/"),
            ("air-purifier", "공기청정기", "에어케어", "https://www.mi.com/kr/product-list/smart-home/air-purifier/"),
            ("kitchen", "주방가전", "주방가전", "https://www.mi.com/kr/product-list/smart-home/kitchen-appliance/"),
            ("home-appliances", "대형/생활가전", "생활가전", "https://www.mi.com/kr/product-list/smart-home/"),
        ],
    )

    return {
        "samsung": samsung,
        "haier": haier,
        "midea": midea,
        "xiaomi": xiaomi,
    }
