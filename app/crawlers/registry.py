from __future__ import annotations

from typing import Optional

from app.crawlers.base import BaseManufacturerCrawler, CategoryInfo
from app.crawlers.custom_generic import GenericCustomCrawler
from app.crawlers.haier import HaierCrawler
from app.crawlers.lg import LGElectronicsCrawler
from app.crawlers.midea import MideaCrawler
from app.crawlers.samsung import SamsungElectronicsCrawler
from app.crawlers.xiaomi import XiaomiCrawler


_CRAWLERS: dict[str, BaseManufacturerCrawler] = {
    "lg": LGElectronicsCrawler(),
    "samsung": SamsungElectronicsCrawler(),
    "haier": HaierCrawler(),
    "midea": MideaCrawler(),
    "xiaomi": XiaomiCrawler(),
}


def is_builtin_manufacturer(manufacturer_id: str) -> bool:
    return manufacturer_id in _CRAWLERS


def list_manufacturers() -> list[dict]:
    items = [
        {
            "id": c.manufacturer_id,
            "name": c.manufacturer_name,
            "site_url": c.site_url,
            "implemented": c.implemented,
            "status_note": c.status_note,
            "is_custom": False,
        }
        for c in _CRAWLERS.values()
    ]
    try:
        from app.database import list_custom_manufacturers

        for cm in list_custom_manufacturers():
            if cm["id"] in _CRAWLERS:
                continue
            items.append(
                {
                    "id": cm["id"],
                    "name": cm["name"],
                    "site_url": cm["site_url"],
                    "implemented": True,
                    "status_note": cm.get("status_note") or "사용자 정의 동적 크롤러",
                    "use_browser": cm.get("use_browser", True),
                    "is_custom": True,
                }
            )
    except Exception:
        pass
    return items


def get_crawler(manufacturer_id: str) -> Optional[BaseManufacturerCrawler]:
    if manufacturer_id in _CRAWLERS:
        return _CRAWLERS[manufacturer_id]
    try:
        from app.database import get_custom_manufacturer

        cm = get_custom_manufacturer(manufacturer_id)
        if cm:
            return GenericCustomCrawler(
                manufacturer_id=cm["id"],
                manufacturer_name=cm["name"],
                site_url=cm["site_url"],
                status_note=cm.get("status_note") or "",
                use_browser=cm.get("use_browser", True),
            )
    except Exception:
        pass
    return None


async def get_all_categories_for_manufacturer(
    manufacturer_id: str, force_refresh: bool = False
) -> list[CategoryInfo]:
    """
    Returns built-in categories merged with any user-defined custom categories for the manufacturer.
    """
    crawler = get_crawler(manufacturer_id)
    if not crawler:
        return []
    cats = await crawler.get_categories(force_refresh=force_refresh)
    if is_builtin_manufacturer(manufacturer_id):
        try:
            from app.database import list_custom_categories

            seen = {c.id for c in cats}
            for r in list_custom_categories(manufacturer_id):
                if r["id"] in seen:
                    continue
                seen.add(r["id"])
                cats.append(
                    CategoryInfo(
                        id=r["id"],
                        name=r["name"],
                        group=r.get("group") or "커스텀 추가 카테고리",
                        url=r["url"],
                        extra={
                            "product_url_pattern": r.get("product_url_pattern") or "",
                            "css_selector": r.get("css_selector") or "",
                            "use_browser": r.get("use_browser", True),
                            "is_custom": True,
                        },
                    )
                )
        except Exception:
            pass
    return cats
