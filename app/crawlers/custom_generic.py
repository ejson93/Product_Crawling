from __future__ import annotations

import asyncio
import hashlib
import json
import re
from typing import Any, Callable, Optional
from urllib.parse import urljoin, urlparse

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

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "ko-KR,ko;q=0.9,en-US;q=0.8,en;q=0.7",
}

NOISE_PATH_KEYWORDS = (
    "/login", "/signin", "/signup", "/register", "/cart", "/bag", "/checkout",
    "/mypage", "/account", "/member", "/support", "/service", "/faq", "/help",
    "/contact", "/about", "/company", "/career", "/recruit", "/investor", "/ir/",
    "/news", "/press", "/blog", "/event", "/notice", "/privacy", "/terms",
    "/policy", "/legal", "/sitemap", "/search", "/store-locator", "/stores",
    "/warranty", "/repair", "/download", "/community", "/forum", "/review",
    "javascript:", "mailto:", "tel:",
)

NOISE_TEXT_KEYWORDS = (
    "로그인", "회원가입", "장바구니", "마이페이지", "고객지원", "고객센터", "서비스센터",
    "개인정보", "이용약관", "회사소개", "채용", "뉴스룸", "공지사항", "매장안내", "매장 찾기",
    "검색", "이벤트", "자주 묻는 질문", "문의하기", "Sign in", "Log in", "Cart", "Bag",
    "Support", "Contact", "Privacy", "Terms", "Careers", "About", "Search", "Store",
)

PRODUCT_URL_HINTS = (
    "/product", "/products", "/item", "/goods", "/detail", "/model", "/p/", "/dp/",
    "/buy", "/shop/", "/sku/", "/prd", "/pd/", "/spec",
)

LOAD_MORE_SELECTORS = [
    "button:has-text('더보기')",
    "button:has-text('더 보기')",
    "a:has-text('더보기')",
    "a:has-text('더 보기')",
    "button:has-text('Load More')",
    "button:has-text('Show More')",
    "button:has-text('View More')",
    "a:has-text('Load More')",
    "a:has-text('Show More')",
    "[class*='load-more']",
    "[class*='loadMore']",
    "[class*='btn-more']",
]


def _clean(s: Any) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip()


def _slugify(text: str, fallback_prefix: str = "cat") -> str:
    s = re.sub(r"[^a-zA-Z0-9_-]+", "-", (text or "").strip().lower()).strip("-")
    if len(s) >= 2:
        return s[:48]
    h = hashlib.md5((text or fallback_prefix).encode("utf-8", errors="ignore")).hexdigest()[:8]
    return f"{fallback_prefix}-{h}"


def _same_registrable_host(u1: str, u2: str) -> bool:
    h1 = (urlparse(u1).hostname or "").lower().removeprefix("www.")
    h2 = (urlparse(u2).hostname or "").lower().removeprefix("www.")
    if not h1 or not h2:
        return False
    if h1 == h2:
        return True
    p1 = h1.split(".")
    p2 = h2.split(".")
    return len(p1) >= 2 and len(p2) >= 2 and p1[-2:] == p2[-2:]


def _parse_price_from_text(text: str) -> tuple[Optional[int], str]:
    t = text or ""
    # KRW patterns: 1,290,000원 or ₩1,290,000
    m = re.search(r"(?:₩|KRW\s*)\s*([1-9]\d{0,2}(?:,\d{3})+)", t)
    if not m:
        m = re.search(r"([1-9]\d{0,2}(?:,\d{3})+)\s*원", t)
    if m:
        val = int(m.group(1).replace(",", ""))
        if 1000 <= val <= 200_000_000:
            return val, "KRW"
    # USD pattern: $999 or $1,299
    m_usd = re.search(r"\$\s*([1-9]\d{1,5}(?:,\d{3})*)(?:\.\d{2})?", t)
    if m_usd:
        val = int(m_usd.group(1).replace(",", ""))
        if 10 <= val <= 100_000:
            return val, "USD"
    return None, "KRW"


def _extract_json_ld_objects(soup: BeautifulSoup) -> list[dict[str, Any]]:
    objs: list[dict[str, Any]] = []
    for sc in soup.find_all("script", attrs={"type": re.compile(r"ld\+json", re.I)}):
        raw = sc.string or sc.get_text() or ""
        if not raw.strip():
            continue
        try:
            data = json.loads(raw)
        except Exception:
            continue
        stack = data if isinstance(data, list) else [data]
        while stack:
            item = stack.pop(0)
            if isinstance(item, dict):
                if "@graph" in item and isinstance(item["@graph"], list):
                    stack.extend(item["@graph"])
                objs.append(item)
            elif isinstance(item, list):
                stack.extend(item)
    return objs


def _extract_release_year(specs: dict[str, str], body_text: str) -> tuple[str, str]:
    for k, v in specs.items():
        if any(w in k for w in ("출시", "제조년", "연식", "Release", "Launch")):
            m = re.search(r"(20[12]\d)[\s./년-]*(\d{1,2})?", v)
            if m:
                yr = m.group(1)
                mo = f"{int(m.group(2)):02d}" if m.group(2) and 1 <= int(m.group(2)) <= 12 else ""
                return yr, (f"{yr}-{mo}" if mo else yr)
    m = re.search(r"(?:출시년월|출시일|Release\s*Date)\s*[:：]?\s*(20[12]\d)[\s./년-]*(\d{1,2})?", body_text, re.I)
    if m:
        yr = m.group(1)
        mo = f"{int(m.group(2)):02d}" if m.group(2) and 1 <= int(m.group(2)) <= 12 else ""
        return yr, (f"{yr}-{mo}" if mo else yr)
    return "", ""


async def _fetch_html_playwright(url: str, *, expand_more: bool = False, timeout_ms: int = 35000) -> str:
    from playwright.async_api import async_playwright

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        context = await browser.new_context(
            user_agent=HEADERS["User-Agent"],
            locale="ko-KR",
            viewport={"width": 1440, "height": 900},
        )
        page = await context.new_page()

        async def _route(route):
            if route.request.resource_type in ("media", "font"):
                await route.abort()
            else:
                await route.continue_()

        await page.route("**/*", _route)
        try:
            await page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
            try:
                await page.wait_for_load_state("networkidle", timeout=8000)
            except Exception:
                pass
            await page.wait_for_timeout(1200)

            if expand_more:
                # Scroll & click "더보기 / Load More" buttons up to 10 rounds
                prev_height = 0
                for _ in range(10):
                    await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
                    await page.wait_for_timeout(700)
                    clicked = False
                    for sel in LOAD_MORE_SELECTORS:
                        try:
                            loc = page.locator(sel).first
                            if await loc.is_visible(timeout=400):
                                await loc.click(timeout=1500)
                                clicked = True
                                await page.wait_for_timeout(1200)
                                break
                        except Exception:
                            continue
                    cur_height = await page.evaluate("document.body.scrollHeight")
                    if not clicked and cur_height == prev_height:
                        break
                    prev_height = cur_height
            else:
                # Gentle scroll on PDP to trigger lazy-loaded spec tables / USP images
                for frac in (0.35, 0.7, 1.0):
                    await page.evaluate(f"window.scrollTo(0, Math.floor(document.body.scrollHeight * {frac}))")
                    await page.wait_for_timeout(350)

            return await page.content()
        finally:
            await context.close()
            await browser.close()


async def _fetch_html(url: str, *, use_browser: bool = True, expand_more: bool = False) -> str:
    if use_browser:
        try:
            return await _fetch_html_playwright(url, expand_more=expand_more)
        except Exception:
            pass
    async with httpx.AsyncClient(headers=HEADERS, timeout=25.0, follow_redirects=True) as hc:
        r = await hc.get(url)
        r.raise_for_status()
        return r.text


async def discover_categories_from_homepage(site_url: str, use_browser: bool = True) -> list[dict[str, str]]:
    """
    Auto-discovers product category links from any company's homepage GNB / nav / header.
    Returns candidate list of {id, name, group, url}.
    """
    if not site_url.startswith(("http://", "https://")):
        site_url = "https://" + site_url.strip()

    html = ""
    try:
        async with httpx.AsyncClient(headers=HEADERS, timeout=18.0, follow_redirects=True) as hc:
            r = await hc.get(site_url)
            if r.status_code == 200:
                html = r.text
    except Exception:
        html = ""

    def _parse_nav(raw_html: str) -> list[dict[str, str]]:
        soup = BeautifulSoup(raw_html, "lxml")
        containers = soup.select("header, nav, [role='navigation'], [class*='gnb'], [class*='menu'], [class*='nav']")
        anchors = []
        for c in containers:
            anchors.extend(c.find_all("a", href=True))
        if len(anchors) < 8:
            anchors = soup.find_all("a", href=True)

        seen_url: set[str] = set()
        seen_name: set[str] = set()
        results: list[dict[str, str]] = []
        base_norm = site_url.rstrip("/")

        for a in anchors:
            href = (a.get("href") or "").strip()
            if not href or href.startswith(("#", "javascript:", "mailto:", "tel:")):
                continue
            full_url = urljoin(site_url, href).split("#")[0]
            if full_url.rstrip("/") == base_norm:
                continue
            if not _same_registrable_host(site_url, full_url):
                continue
            low_u = full_url.lower()
            if any(nk in low_u for nk in NOISE_PATH_KEYWORDS):
                continue

            name = _clean(a.get_text(" ", strip=True))
            if not name or len(name) < 2 or len(name) > 36:
                continue
            if any(nt.lower() in name.lower() for nt in NOISE_TEXT_KEYWORDS):
                continue
            if full_url in seen_url or name in seen_name:
                continue

            # Try to infer group from URL path segment
            parts = [p for p in urlparse(full_url).path.split("/") if p and p.lower() not in ("kr", "ko", "sec", "en", "us", "category", "categories", "products", "product-list")]
            grp = "자동 탐색 카테고리"
            if len(parts) >= 2:
                grp = parts[0].replace("-", " ").replace("_", " ").title()[:24]

            seen_url.add(full_url)
            seen_name.add(name)
            results.append(
                {
                    "id": _slugify(parts[-1] if parts else name, "cat"),
                    "name": name,
                    "group": grp,
                    "url": full_url,
                }
            )
            if len(results) >= 60:
                break
        return results

    found = _parse_nav(html) if html else []
    if len(found) < 5 and use_browser:
        try:
            rendered = await _fetch_html_playwright(site_url, expand_more=False, timeout_ms=25000)
            found2 = _parse_nav(rendered)
            if len(found2) > len(found):
                found = found2
        except Exception:
            pass
    return found


class GenericCustomCrawler(BaseManufacturerCrawler):
    """
    Universal dynamic crawler for ANY user-defined company & category!
    Handles SPA/JS rendering ('더보기'/scroll), JSON-LD, spec tables, text & image USPs, and PDF manuals.
    """

    implemented = True

    def __init__(
        self,
        manufacturer_id: str,
        manufacturer_name: str,
        site_url: str,
        status_note: str = "",
        use_browser: bool = True,
    ) -> None:
        self.manufacturer_id = manufacturer_id
        self.manufacturer_name = manufacturer_name
        self.site_url = site_url
        self.status_note = status_note or "사용자 정의 동적 크롤러 (범용 HTML/JS 렌더링 · 스펙/USP/매뉴얼 자동 추출)"
        self.use_browser = use_browser

    async def get_categories(self, force_refresh: bool = False) -> list[CategoryInfo]:
        from app.database import list_custom_categories

        rows = list_custom_categories(self.manufacturer_id)
        return [
            CategoryInfo(
                id=r["id"],
                name=r["name"],
                group=r.get("group") or "커스텀 카테고리",
                url=r["url"],
                extra={
                    "product_url_pattern": r.get("product_url_pattern") or "",
                    "css_selector": r.get("css_selector") or "",
                    "use_browser": r.get("use_browser", self.use_browser),
                    "is_custom": True,
                },
            )
            for r in rows
        ]

    def _discover_product_urls_from_html(
        self,
        html: str,
        category: CategoryInfo,
    ) -> list[str]:
        soup = BeautifulSoup(html, "lxml")
        cat_url = category.url
        css_sel = (category.extra or {}).get("css_selector", "").strip()
        url_pat = (category.extra or {}).get("product_url_pattern", "").strip()

        ordered: list[str] = []
        seen: set[str] = set()

        def _add(raw_href: str) -> None:
            if not raw_href or raw_href.startswith(("#", "javascript:", "mailto:", "tel:")):
                return
            u = urljoin(cat_url, raw_href).split("#")[0]
            if not _same_registrable_host(cat_url, u):
                return
            if u.rstrip("/") == cat_url.rstrip("/"):
                return
            low = u.lower()
            if any(nk in low for nk in NOISE_PATH_KEYWORDS):
                return
            if re.search(r"\.(jpg|jpeg|png|webp|gif|svg|pdf|zip|mp4|css|js)$", low):
                return
            if u not in seen:
                seen.add(u)
                ordered.append(u)

        # 1. Explicit CSS selector provided by user
        if css_sel:
            for el in soup.select(css_sel):
                if el.name == "a" and el.get("href"):
                    _add(el["href"])
                else:
                    a = el.find("a", href=True)
                    if a:
                        _add(a["href"])
            if ordered:
                return ordered

        # 2. JSON-LD ItemList / Product URLs
        for obj in _extract_json_ld_objects(soup):
            t = str(obj.get("@type") or "").lower()
            if t == "itemlist":
                for el in obj.get("itemListElement") or []:
                    if isinstance(el, dict):
                        u = el.get("url") or (el.get("item") or {}).get("url") if isinstance(el.get("item"), dict) else el.get("url")
                        if u:
                            _add(str(u))
            elif t == "product" and obj.get("url"):
                _add(str(obj["url"]))

        # 3. User-supplied URL pattern regex/substring
        if url_pat:
            try:
                rx = re.compile(url_pat, re.I)
            except re.error:
                rx = None
            for a in soup.find_all("a", href=True):
                u = urljoin(cat_url, a["href"]).split("#")[0]
                if (rx and rx.search(u)) or (not rx and url_pat.lower() in u.lower()):
                    _add(u)
            if ordered:
                return ordered

        if ordered:
            return ordered

        # 4. Smart universal heuristic scoring of same-domain links
        cat_path = urlparse(cat_url).path.rstrip("/")
        scored: list[tuple[int, str]] = []
        seen_cand: set[str] = set()

        # Remove header/footer/nav noise before scanning product grid
        main_soup = BeautifulSoup(html, "lxml")
        for tag in main_soup.select("header, footer, nav"):
            tag.decompose()

        for a in main_soup.find_all("a", href=True):
            href = (a.get("href") or "").strip()
            if not href or href.startswith(("#", "javascript:", "mailto:", "tel:")):
                continue
            u = urljoin(cat_url, href).split("#")[0]
            if u in seen_cand or u.rstrip("/") == cat_url.rstrip("/"):
                continue
            if not _same_registrable_host(cat_url, u):
                continue
            low = u.lower()
            if any(nk in low for nk in NOISE_PATH_KEYWORDS):
                continue
            if re.search(r"\.(jpg|jpeg|png|webp|gif|svg|pdf|zip|mp4|css|js)$", low):
                continue

            score = 0
            path = urlparse(u).path.rstrip("/")
            if any(h in low for h in PRODUCT_URL_HINTS):
                score += 4
            if cat_path and path.startswith(cat_path + "/") and len(path) > len(cat_path) + 2:
                score += 3
            if a.find("img"):
                score += 3
            card_text = _clean(a.get_text(" ", strip=True))
            if not card_text and a.parent:
                card_text = _clean(a.parent.get_text(" ", strip=True))
            if any(nt.lower() in card_text.lower() for nt in NOISE_TEXT_KEYWORDS):
                score -= 5
            if re.search(r"([1-9]\d{0,2}(?:,\d{3})+\s*원|₩|\$\d+)", card_text):
                score += 3
            if re.search(r"\b[A-Z]{2,5}[0-9]{2,}[A-Z0-9-]*\b", card_text):
                score += 2
            if 4 <= len(card_text) <= 180:
                score += 1
            if score >= 4:
                seen_cand.add(u)
                scored.append((score, u))

        scored.sort(key=lambda x: x[0], reverse=True)
        for _, u in scored:
            _add(u)
            if len(ordered) >= 120:
                break

        # 5. If category URL itself is a direct product page (or showcase), include it directly
        if not ordered:
            ordered.append(cat_url)
        return ordered

    def _parse_pdp(self, url: str, html: str, category: CategoryInfo) -> ProductData:
        soup = BeautifulSoup(html, "lxml")
        ld_objs = _extract_json_ld_objects(soup)

        prod_ld: dict[str, Any] = {}
        for o in ld_objs:
            t = o.get("@type")
            if t == "Product" or (isinstance(t, list) and "Product" in t):
                prod_ld = o
                break

        # Model Name
        og_title = ""
        og_el = soup.find("meta", property="og:title")
        if og_el and og_el.get("content"):
            og_title = _clean(og_el["content"])
        h1_el = soup.find("h1")
        h1_txt = _clean(h1_el.get_text(" ", strip=True)) if h1_el else ""
        title_txt = _clean(soup.title.get_text(" ", strip=True)) if soup.title else ""
        model_name = _clean(prod_ld.get("name")) or h1_txt or og_title or title_txt or category.name

        # Model Code
        model_code = _clean(prod_ld.get("sku") or prod_ld.get("mpn") or prod_ld.get("model") or "")
        if not model_code:
            m = re.search(r"\b([A-Z]{2,6}[-_]?[0-9]{2,5}[A-Z0-9-]{0,10})\b", f"{model_name} {url}")
            if m:
                model_code = m.group(1)
        if not model_code:
            slug = [p for p in urlparse(url).path.split("/") if p]
            model_code = re.sub(r"[^A-Za-z0-9_-]", "", slug[-1])[:32].upper() if slug else _slugify(model_name, "PROD").upper()

        # Image URL
        image_url = ""
        ld_img = prod_ld.get("image")
        if isinstance(ld_img, str):
            image_url = ld_img
        elif isinstance(ld_img, list) and ld_img:
            image_url = ld_img[0] if isinstance(ld_img[0], str) else str(ld_img[0].get("url") or "")
        elif isinstance(ld_img, dict):
            image_url = str(ld_img.get("url") or "")
        if not image_url:
            og_img = soup.find("meta", property="og:image")
            if og_img and og_img.get("content"):
                image_url = og_img["content"]
        if image_url:
            image_url = urljoin(url, image_url)

        # Price
        sale_price: Optional[int] = None
        orig_price: Optional[int] = None
        currency = "KRW"
        price_note = ""
        offers = prod_ld.get("offers")
        if isinstance(offers, list) and offers:
            offers = offers[0]
        if isinstance(offers, dict):
            currency = str(offers.get("priceCurrency") or "KRW")
            for key in ("price", "lowPrice"):
                if offers.get(key) is not None:
                    try:
                        v = int(float(str(offers[key]).replace(",", "")))
                        if v > 0:
                            sale_price = v
                            break
                    except Exception:
                        pass
            if offers.get("highPrice") is not None:
                try:
                    v = int(float(str(offers["highPrice"]).replace(",", "")))
                    if v > 0:
                        orig_price = v
                except Exception:
                    pass
            if sale_price:
                price_note = f"{self.manufacturer_name} 공식가"

        body_text = _clean(soup.get_text(" ", strip=True))
        if sale_price is None:
            p_val, p_cur = _parse_price_from_text(body_text[:12000])
            if p_val:
                sale_price = p_val
                currency = p_cur
                price_note = f"{self.manufacturer_name} 페이지 추출가"
        if orig_price is None:
            orig_price = sale_price

        # Specs extraction: JSON-LD additionalProperty + tables + dl/dt/dd
        specs: dict[str, str] = {}
        spec_groups: dict[str, dict[str, str]] = {}

        for prop in prod_ld.get("additionalProperty") or []:
            if isinstance(prop, dict):
                k = _clean(prop.get("name"))
                v = _clean(prop.get("value"))
                if k and v and len(k) <= 60:
                    specs[k] = v
                    spec_groups.setdefault("제품 사양", {})[k] = v

        # Tables
        for tbl_idx, tbl in enumerate(soup.find_all("table")):
            grp_title = "제품 스펙"
            prev_h = tbl.find_previous(["h2", "h3", "h4", "caption"])
            if prev_h:
                ht = _clean(prev_h.get_text(" ", strip=True))
                if 2 <= len(ht) <= 40:
                    grp_title = ht
            for tr in tbl.find_all("tr"):
                cells = tr.find_all(["th", "td"])
                if len(cells) == 2:
                    k = _clean(cells[0].get_text(" ", strip=True))
                    v = _clean(cells[1].get_text(" ", strip=True))
                    if k and v and 1 <= len(k) <= 55 and len(v) <= 400 and k != v:
                        specs[k] = v
                        spec_groups.setdefault(grp_title, {})[k] = v
                elif len(cells) >= 4 and len(cells) % 2 == 0:
                    for i in range(0, len(cells), 2):
                        k = _clean(cells[i].get_text(" ", strip=True))
                        v = _clean(cells[i + 1].get_text(" ", strip=True))
                        if k and v and 1 <= len(k) <= 55 and len(v) <= 300 and k != v:
                            specs[k] = v
                            spec_groups.setdefault(grp_title, {})[k] = v

        # Definition lists <dl><dt><dd>
        for dl in soup.find_all("dl"):
            dts = dl.find_all("dt")
            dds = dl.find_all("dd")
            if len(dts) == len(dds) and dts:
                grp_title = "상세 사양"
                prev_h = dl.find_previous(["h2", "h3", "h4"])
                if prev_h:
                    ht = _clean(prev_h.get_text(" ", strip=True))
                    if 2 <= len(ht) <= 40:
                        grp_title = ht
                for dt, dd in zip(dts, dds):
                    k = _clean(dt.get_text(" ", strip=True))
                    v = _clean(dd.get_text(" ", strip=True))
                    if k and v and 1 <= len(k) <= 55 and len(v) <= 400 and k != v:
                        specs[k] = v
                        spec_groups.setdefault(grp_title, {})[k] = v

        rel_year, rel_raw = _extract_release_year(specs, body_text[:15000])
        key_specs = build_key_specs({}, specs, rel_raw)

        # Text USPs
        usps: list[USPItem] = []
        seen_usp: set[str] = set()
        if prod_ld.get("description"):
            desc = _clean(prod_ld["description"])
            if len(desc) >= 15:
                usps.append(USPItem(usp_type="text", feature_title="제품 핵심 소개", feature_description=desc[:800]))
                seen_usp.add(desc[:80])

        meta_desc = soup.find("meta", attrs={"name": "description"})
        if meta_desc and meta_desc.get("content"):
            md = _clean(meta_desc["content"])
            if len(md) >= 15 and md[:80] not in seen_usp:
                usps.append(USPItem(usp_type="text", feature_title="요약 설명", feature_description=md[:800]))
                seen_usp.add(md[:80])

        content_soup = BeautifulSoup(html, "lxml")
        for tag in content_soup.select("header, footer, nav, script, style, noscript"):
            tag.decompose()
        for h in content_soup.find_all(["h2", "h3"]):
            ht = _clean(h.get_text(" ", strip=True))
            if not ht or len(ht) < 4 or len(ht) > 90:
                continue
            if any(nt.lower() in ht.lower() for nt in NOISE_TEXT_KEYWORDS):
                continue
            desc_parts = []
            sib = h.find_next_sibling()
            steps = 0
            while sib and steps < 3:
                if sib.name in ("h1", "h2", "h3"):
                    break
                st = _clean(sib.get_text(" ", strip=True))
                if st and len(st) >= 8:
                    desc_parts.append(st[:400])
                sib = sib.find_next_sibling()
                steps += 1
            desc_txt = " | ".join(desc_parts)
            sig = f"{ht}:{desc_txt[:60]}"
            if desc_txt and sig not in seen_usp:
                seen_usp.add(sig)
                usps.append(USPItem(usp_type="text", feature_title=ht, feature_description=desc_txt[:800]))
                if len(usps) >= 25:
                    break

        # Manuals (PDF or manual links)
        manuals: list[ManualItem] = []
        seen_man: set[str] = set()
        for a in soup.find_all("a", href=True):
            href = (a.get("href") or "").strip()
            txt = _clean(a.get_text(" ", strip=True))
            low_h = href.lower()
            is_pdf = ".pdf" in low_h
            is_manual_link = any(w in (low_h + " " + txt.lower()) for w in ("manual", "매뉴얼", "사용설명서", "설명서", "datasheet", "규격서", "user-guide"))
            if is_pdf or is_manual_link:
                mu = urljoin(url, href)
                if mu not in seen_man:
                    seen_man.add(mu)
                    manuals.append(
                        ManualItem(
                            title=txt or ("사용설명서 (PDF)" if is_pdf else "제품 매뉴얼"),
                            source_url=mu,
                            language="Korean",
                            file_type="PDF" if is_pdf else "HTML",
                        )
                    )
                    if len(manuals) >= 10:
                        break

        return ProductData(
            manufacturer=self.manufacturer_id,
            manufacturer_name=self.manufacturer_name,
            category_id=category.id,
            category_name=category.name,
            model_code=model_code,
            model_name=model_name[:200],
            release_year=rel_year,
            release_date_raw=rel_raw,
            pdp_url=url,
            image_url=image_url,
            original_price=orig_price,
            sale_price=sale_price,
            currency=currency,
            price_note=price_note,
            key_specs=key_specs,
            spec_groups=spec_groups,
            specs=specs,
            usps=usps,
            manuals=manuals,
        )

    def _collect_usp_images(self, url: str, html: str) -> list[str]:
        soup = BeautifulSoup(html, "lxml")
        for tag in soup.select("header, footer, nav"):
            tag.decompose()
        imgs: list[str] = []
        seen: set[str] = set()
        for img in soup.find_all("img"):
            src = img.get("src") or img.get("data-src") or img.get("data-original") or ""
            if not src or src.startswith("data:"):
                continue
            full = urljoin(url, src)
            low = full.lower()
            if any(skip in low for skip in ("icon", "logo", "sprite", "avatar", "arrow", "btn", ".svg")):
                continue
            if full not in seen:
                seen.add(full)
                imgs.append(full)
                if len(imgs) >= 12:
                    break
        return imgs

    async def _download_pdf_manuals(self, prod: ProductData) -> None:
        pdf_mans = [m for m in prod.manuals if m.file_type == "PDF" or ".pdf" in m.source_url.lower()]
        if not pdf_mans:
            return
        safe_code = re.sub(r"[^A-Za-z0-9._-]", "_", prod.model_code)[:60]
        dest_dir = MANUALS_DIR / self.manufacturer_id / safe_code
        dest_dir.mkdir(parents=True, exist_ok=True)
        async with httpx.AsyncClient(headers=HEADERS, timeout=30.0, follow_redirects=True) as hc:
            for idx, m in enumerate(pdf_mans[:3], 1):
                try:
                    r = await hc.get(m.source_url)
                    if r.status_code == 200 and len(r.content) > 1000:
                        out = dest_dir / f"{safe_code}_manual_{idx}.pdf"
                        out.write_bytes(r.content)
                        m.local_path = str(out)
                        m.file_size = len(r.content)
                except Exception:
                    continue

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
        def _log(msg: str, processed: Optional[int] = None, total: Optional[int] = None) -> None:
            if progress_cb:
                progress_cb(msg, processed, total)

        use_browser = bool((category.extra or {}).get("use_browser", self.use_browser))
        _log(f"[{self.manufacturer_name} / {category.name}] 목록 페이지 로딩 중: {category.url}", 0, 0)

        try:
            list_html = await asyncio.wait_for(
                _fetch_html(category.url, use_browser=use_browser, expand_more=True),
                timeout=90.0,
            )
        except Exception as e:
            _log(f"[{self.manufacturer_name} / {category.name}] 목록 페이지 로드 실패: {e}", 0, 0)
            return []

        pdp_urls = self._discover_product_urls_from_html(list_html, category)
        if max_products and max_products > 0:
            pdp_urls = pdp_urls[:max_products]
        total = len(pdp_urls)
        _log(f"[{self.manufacturer_name} / {category.name}] 제품 링크 {total}건 발견", 0, total)

        results: list[ProductData] = []
        consecutive_errors = 0

        for idx, purl in enumerate(pdp_urls, 1):
            if cancel_check and cancel_check():
                _log("사용자 요청/시간 제한으로 크롤링 중단", idx - 1, total)
                break
            if consecutive_errors >= 8:
                _log("[차단 감지] 연속 8회 실패하여 안전 중단합니다.", idx - 1, total)
                break

            try:
                if purl.rstrip("/") == category.url.rstrip("/"):
                    phtml = list_html
                else:
                    phtml = await asyncio.wait_for(
                        _fetch_html(purl, use_browser=use_browser, expand_more=False),
                        timeout=60.0,
                    )
                prod = self._parse_pdp(purl, phtml, category)
                if not price_only:
                    if extract_image_usp:
                        img_urls = self._collect_usp_images(purl, phtml)
                        if img_urls:
                            img_usps = await extract_usps_from_images(
                                self.manufacturer_id,
                                prod.model_code,
                                img_urls,
                                gemini_api_key=gemini_api_key,
                            )
                            prod.usps.extend(img_usps)
                    if download_manuals:
                        await self._download_pdf_manuals(prod)

                consecutive_errors = 0
                results.append(prod)
                if on_product_ready:
                    on_product_ready(prod)
                _log(
                    f"[{idx}/{total}] {prod.model_code} ({prod.model_name[:28]}) | 스펙 {len(prod.specs)} | USP {len(prod.usps)}",
                    idx,
                    total,
                )
            except Exception as e:
                consecutive_errors += 1
                _log(f"[{idx}/{total}] 수집 오류 ({purl[:60]}): {e}", idx, total)

        return results
