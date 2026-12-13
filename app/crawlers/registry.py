from __future__ import annotations

from typing import Optional

from app.crawlers.base import BaseManufacturerCrawler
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


def list_manufacturers() -> list[dict]:
    return [
        {
            "id": c.manufacturer_id,
            "name": c.manufacturer_name,
            "site_url": c.site_url,
            "implemented": c.implemented,
            "status_note": c.status_note,
        }
        for c in _CRAWLERS.values()
    ]


def get_crawler(manufacturer_id: str) -> Optional[BaseManufacturerCrawler]:
    return _CRAWLERS.get(manufacturer_id)
