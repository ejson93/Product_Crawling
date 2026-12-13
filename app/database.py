from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from typing import Any, Optional

from app.config import DB_PATH
from app.crawlers.base import ProductData


def _now_iso() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _today_str() -> str:
    return datetime.now().strftime("%Y-%m-%d")


@contextmanager
def get_conn():
    conn = sqlite3.connect(str(DB_PATH), timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA busy_timeout = 30000;")
    conn.execute("PRAGMA foreign_keys = ON;")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    with get_conn() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS products (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                manufacturer TEXT NOT NULL,
                manufacturer_name TEXT NOT NULL,
                category_id TEXT NOT NULL,
                category_name TEXT NOT NULL,
                model_code TEXT NOT NULL,
                model_name TEXT DEFAULT '',
                release_year TEXT DEFAULT '',
                release_date_raw TEXT DEFAULT '',
                pdp_url TEXT DEFAULT '',
                image_url TEXT DEFAULT '',
                original_price INTEGER,
                sale_price INTEGER,
                member_price INTEGER,
                currency TEXT DEFAULT 'KRW',
                price_note TEXT DEFAULT '',
                key_specs_json TEXT DEFAULT '{}',
                spec_groups_json TEXT DEFAULT '{}',
                specs_json TEXT DEFAULT '{}',
                usp_summary TEXT DEFAULT '',
                manual_count INTEGER DEFAULT 0,
                first_seen_at TEXT NOT NULL,
                last_updated_at TEXT NOT NULL,
                last_price_updated_at TEXT,
                UNIQUE(manufacturer, model_code)
            );

            CREATE TABLE IF NOT EXISTS price_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                product_id INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
                recorded_date TEXT NOT NULL,
                recorded_at TEXT NOT NULL,
                original_price INTEGER,
                sale_price INTEGER,
                member_price INTEGER,
                currency TEXT DEFAULT 'KRW',
                price_note TEXT DEFAULT '',
                UNIQUE(product_id, recorded_date)
            );

            CREATE TABLE IF NOT EXISTS product_usps (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                product_id INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
                sort_order INTEGER DEFAULT 0,
                usp_type TEXT NOT NULL,
                feature_title TEXT DEFAULT '',
                feature_description TEXT DEFAULT '',
                image_url TEXT DEFAULT '',
                local_image_path TEXT DEFAULT '',
                raw_ocr_text TEXT DEFAULT ''
            );

            CREATE TABLE IF NOT EXISTS product_manuals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                product_id INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
                title TEXT DEFAULT '',
                language TEXT DEFAULT 'Korean',
                file_type TEXT DEFAULT 'PDF',
                source_url TEXT NOT NULL,
                local_path TEXT DEFAULT '',
                file_size INTEGER DEFAULT 0,
                downloaded_at TEXT NOT NULL,
                UNIQUE(product_id, source_url)
            );

            CREATE TABLE IF NOT EXISTS crawl_jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                job_type TEXT NOT NULL,
                manufacturer TEXT NOT NULL,
                manufacturer_name TEXT NOT NULL,
                categories_json TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'queued',
                total_products INTEGER DEFAULT 0,
                processed_products INTEGER DEFAULT 0,
                manuals_downloaded INTEGER DEFAULT 0,
                progress_message TEXT DEFAULT '',
                logs_json TEXT DEFAULT '[]',
                started_at TEXT,
                finished_at TEXT,
                error_message TEXT DEFAULT ''
            );

            CREATE TABLE IF NOT EXISTS schedules (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                manufacturer TEXT NOT NULL,
                manufacturer_name TEXT NOT NULL,
                categories_json TEXT NOT NULL,
                mode TEXT NOT NULL DEFAULT 'price_only',
                day_of_week TEXT NOT NULL DEFAULT 'mon',
                hour INTEGER NOT NULL DEFAULT 3,
                minute INTEGER NOT NULL DEFAULT 0,
                enabled INTEGER NOT NULL DEFAULT 1,
                last_run_at TEXT,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS image_ocr_cache (
                image_url TEXT PRIMARY KEY,
                ocr_text TEXT NOT NULL DEFAULT '',
                local_path TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS custom_manufacturers (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                site_url TEXT NOT NULL,
                status_note TEXT DEFAULT '',
                use_browser INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS custom_categories (
                id TEXT NOT NULL,
                manufacturer_id TEXT NOT NULL,
                name TEXT NOT NULL,
                grp TEXT DEFAULT '커스텀 카테고리',
                url TEXT NOT NULL,
                product_url_pattern TEXT DEFAULT '',
                css_selector TEXT DEFAULT '',
                use_browser INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (manufacturer_id, id)
            );

            CREATE INDEX IF NOT EXISTS idx_products_mfr_cat ON products(manufacturer, category_id);
            CREATE INDEX IF NOT EXISTS idx_price_history_prod_date ON price_history(product_id, recorded_date);
            CREATE INDEX IF NOT EXISTS idx_usps_prod ON product_usps(product_id);
            CREATE INDEX IF NOT EXISTS idx_manuals_prod ON product_manuals(product_id);
            CREATE INDEX IF NOT EXISTS idx_custom_cats_mfr ON custom_categories(manufacturer_id);
            """
        )

        # Seamless schema migration for existing DBs
        existing_cols = {
            r["name"] for r in conn.execute("PRAGMA table_info(products)").fetchall()
        }
        if "key_specs_json" not in existing_cols:
            conn.execute("ALTER TABLE products ADD COLUMN key_specs_json TEXT DEFAULT '{}'")
        if "spec_groups_json" not in existing_cols:
            conn.execute("ALTER TABLE products ADD COLUMN spec_groups_json TEXT DEFAULT '{}'")

        # Default settings
        defaults = {
            "download_manuals": "true",
            "extract_image_usp": "true",
            "gemini_api_key": "",
            "max_usp_images_per_product": "25",
            "gdrive_auto_upload": "true",
            "gdrive_account": "ejson93@gmail.com",
            "gdrive_folder_id": "1sjPwHlkL98I8pJUP4Rhj4Ml5F-vgoMYM",
            "gdrive_cleanup_local": "true",
        }
        for k, v in defaults.items():
            conn.execute(
                "INSERT OR IGNORE INTO settings(key, value) VALUES (?, ?)", (k, v)
            )

        # Seed default weekly schedules if empty (Requirement 5 & 8)
        existing_sched = conn.execute("SELECT COUNT(*) FROM schedules").fetchone()[0]
        if existing_sched == 0:
            now = _now_iso()
            conn.execute(
                """
                INSERT INTO schedules(name, manufacturer, manufacturer_name, categories_json, mode, day_of_week, hour, minute, enabled, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "LG전자 TV 주간 가격 업데이트",
                    "lg",
                    "LG전자",
                    json.dumps(["CT50000025"], ensure_ascii=False),
                    "price_only",
                    "mon",
                    3,
                    0,
                    1,
                    now,
                ),
            )
            conn.execute(
                """
                INSERT INTO schedules(name, manufacturer, manufacturer_name, categories_json, mode, day_of_week, hour, minute, enabled, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "LG전자 전체 제품군 주간 최신 DB 업데이트",
                    "lg",
                    "LG전자",
                    json.dumps(["*"], ensure_ascii=False),
                    "full",
                    "sun",
                    2,
                    0,
                    0,  # Disabled until user confirms TV test & activates full product lines
                    now,
                ),
            )


def get_settings() -> dict[str, str]:
    with get_conn() as conn:
        rows = conn.execute("SELECT key, value FROM settings").fetchall()
        return {r["key"]: r["value"] for r in rows}


def update_settings(updates: dict[str, Any]) -> dict[str, str]:
    with get_conn() as conn:
        for k, v in updates.items():
            val = "true" if v is True else ("false" if v is False else str(v))
            conn.execute(
                "INSERT INTO settings(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (k, val),
            )
    return get_settings()


def _build_usp_summary(usps: list) -> str:
    parts: list[str] = []
    seen: set[str] = set()
    for u in usps:
        title = (u.feature_title or "").strip()
        desc = (u.feature_description or "").strip()
        if title and desc:
            line = f"[{title}] {desc}"
        elif title:
            line = title
        elif desc:
            line = desc
        else:
            continue
        norm = line[:120]
        if norm not in seen:
            seen.add(norm)
            parts.append(line)
    return "\n".join(parts)


def upsert_product(product: ProductData, *, price_only: bool = False, recorded_date: Optional[str] = None) -> int:
    now = _now_iso()
    rec_date = recorded_date or _today_str()

    with get_conn() as conn:
        row = conn.execute(
            "SELECT id, key_specs_json, spec_groups_json, specs_json, usp_summary, release_year, release_date_raw, manual_count FROM products WHERE manufacturer=? AND model_code=?",
            (product.manufacturer, product.model_code),
        ).fetchone()

        if row is None:
            usp_summary = _build_usp_summary(product.usps)
            cur = conn.execute(
                """
                INSERT INTO products (
                    manufacturer, manufacturer_name, category_id, category_name,
                    model_code, model_name, release_year, release_date_raw,
                    pdp_url, image_url, original_price, sale_price, member_price,
                    currency, price_note, key_specs_json, spec_groups_json, specs_json,
                    usp_summary, manual_count,
                    first_seen_at, last_updated_at, last_price_updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    product.manufacturer,
                    product.manufacturer_name,
                    product.category_id,
                    product.category_name,
                    product.model_code,
                    product.model_name,
                    product.release_year,
                    product.release_date_raw,
                    product.pdp_url,
                    product.image_url,
                    product.original_price,
                    product.sale_price,
                    product.member_price,
                    product.currency,
                    product.price_note,
                    json.dumps(product.key_specs, ensure_ascii=False),
                    json.dumps(product.spec_groups, ensure_ascii=False),
                    json.dumps(product.specs, ensure_ascii=False),
                    usp_summary,
                    len(product.manuals),
                    now,
                    now,
                    now,
                ),
            )
            product_id = cur.lastrowid
        else:
            product_id = row["id"]
            if price_only:
                conn.execute(
                    """
                    UPDATE products
                    SET original_price = COALESCE(?, original_price),
                        sale_price = COALESCE(?, sale_price),
                        member_price = COALESCE(?, member_price),
                        price_note = CASE WHEN ? != '' THEN ? ELSE price_note END,
                        pdp_url = CASE WHEN ? != '' THEN ? ELSE pdp_url END,
                        image_url = CASE WHEN ? != '' THEN ? ELSE image_url END,
                        last_price_updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        product.original_price,
                        product.sale_price,
                        product.member_price,
                        product.price_note,
                        product.price_note,
                        product.pdp_url,
                        product.pdp_url,
                        product.image_url,
                        product.image_url,
                        now,
                        product_id,
                    ),
                )
            else:
                usp_summary = _build_usp_summary(product.usps) if product.usps else row["usp_summary"]
                key_specs_json = json.dumps(product.key_specs, ensure_ascii=False) if product.key_specs else (row["key_specs_json"] or "{}")
                spec_groups_json = json.dumps(product.spec_groups, ensure_ascii=False) if product.spec_groups else (row["spec_groups_json"] or "{}")
                specs_json = json.dumps(product.specs, ensure_ascii=False) if product.specs else row["specs_json"]
                conn.execute(
                    """
                    UPDATE products
                    SET category_id = ?,
                        category_name = ?,
                        model_name = CASE WHEN ? != '' THEN ? ELSE model_name END,
                        release_year = CASE WHEN ? != '' THEN ? ELSE release_year END,
                        release_date_raw = CASE WHEN ? != '' THEN ? ELSE release_date_raw END,
                        pdp_url = CASE WHEN ? != '' THEN ? ELSE pdp_url END,
                        image_url = CASE WHEN ? != '' THEN ? ELSE image_url END,
                        original_price = COALESCE(?, original_price),
                        sale_price = COALESCE(?, sale_price),
                        member_price = COALESCE(?, member_price),
                        currency = ?,
                        price_note = CASE WHEN ? != '' THEN ? ELSE price_note END,
                        key_specs_json = ?,
                        spec_groups_json = ?,
                        specs_json = ?,
                        usp_summary = ?,
                        last_updated_at = ?,
                        last_price_updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        product.category_id,
                        product.category_name,
                        product.model_name,
                        product.model_name,
                        product.release_year,
                        product.release_year,
                        product.release_date_raw,
                        product.release_date_raw,
                        product.pdp_url,
                        product.pdp_url,
                        product.image_url,
                        product.image_url,
                        product.original_price,
                        product.sale_price,
                        product.member_price,
                        product.currency,
                        product.price_note,
                        product.price_note,
                        key_specs_json,
                        spec_groups_json,
                        specs_json,
                        usp_summary,
                        now,
                        now,
                        product_id,
                    ),
                )

        # Always record dated price snapshot (preserves historical prices per date!)
        if any(p is not None for p in (product.original_price, product.sale_price, product.member_price)) or product.price_note:
            conn.execute(
                """
                INSERT INTO price_history (
                    product_id, recorded_date, recorded_at,
                    original_price, sale_price, member_price, currency, price_note
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(product_id, recorded_date) DO UPDATE SET
                    recorded_at = excluded.recorded_at,
                    original_price = COALESCE(excluded.original_price, price_history.original_price),
                    sale_price = COALESCE(excluded.sale_price, price_history.sale_price),
                    member_price = COALESCE(excluded.member_price, price_history.member_price),
                    price_note = CASE WHEN excluded.price_note != '' THEN excluded.price_note ELSE price_history.price_note END
                """,
                (
                    product_id,
                    rec_date,
                    now,
                    product.original_price,
                    product.sale_price,
                    product.member_price,
                    product.currency,
                    product.price_note,
                ),
            )

        # Update USPs (only on full crawl when USPs were extracted)
        if not price_only and product.usps:
            conn.execute("DELETE FROM product_usps WHERE product_id = ?", (product_id,))
            for idx, u in enumerate(product.usps):
                conn.execute(
                    """
                    INSERT INTO product_usps (
                        product_id, sort_order, usp_type,
                        feature_title, feature_description,
                        image_url, local_image_path, raw_ocr_text
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        product_id,
                        idx,
                        u.usp_type,
                        u.feature_title,
                        u.feature_description,
                        u.image_url,
                        u.local_image_path,
                        u.raw_ocr_text,
                    ),
                )

        # Upsert manuals
        if not price_only and product.manuals:
            for m in product.manuals:
                conn.execute(
                    """
                    INSERT INTO product_manuals (
                        product_id, title, language, file_type,
                        source_url, local_path, file_size, downloaded_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(product_id, source_url) DO UPDATE SET
                        title = excluded.title,
                        local_path = CASE WHEN excluded.local_path != '' THEN excluded.local_path ELSE product_manuals.local_path END,
                        file_size = CASE WHEN excluded.file_size > 0 THEN excluded.file_size ELSE product_manuals.file_size END,
                        downloaded_at = excluded.downloaded_at
                    """,
                    (
                        product_id,
                        m.title,
                        m.language,
                        m.file_type,
                        m.source_url,
                        m.local_path,
                        m.file_size,
                        now,
                    ),
                )
            cnt = conn.execute(
                "SELECT COUNT(*) FROM product_manuals WHERE product_id = ?", (product_id,)
            ).fetchone()[0]
            conn.execute("UPDATE products SET manual_count = ? WHERE id = ?", (cnt, product_id))

        return int(product_id)


# --- Job tracking ---

def create_job(job_type: str, manufacturer: str, manufacturer_name: str, categories: list[str]) -> int:
    with get_conn() as conn:
        cur = conn.execute(
            """
            INSERT INTO crawl_jobs (job_type, manufacturer, manufacturer_name, categories_json, status, started_at, logs_json)
            VALUES (?, ?, ?, ?, 'running', ?, '[]')
            """,
            (job_type, manufacturer, manufacturer_name, json.dumps(categories, ensure_ascii=False), _now_iso()),
        )
        return int(cur.lastrowid)


def update_job_progress(
    job_id: int,
    message: str,
    *,
    processed: Optional[int] = None,
    total: Optional[int] = None,
    manuals_downloaded: Optional[int] = None,
) -> None:
    with get_conn() as conn:
        row = conn.execute("SELECT logs_json FROM crawl_jobs WHERE id = ?", (job_id,)).fetchone()
        logs = json.loads(row["logs_json"]) if row and row["logs_json"] else []
        logs.append(f"[{datetime.now().strftime('%H:%M:%S')}] {message}")
        if len(logs) > 400:
            logs = logs[-400:]
        fields = ["progress_message = ?", "logs_json = ?"]
        params: list[Any] = [message, json.dumps(logs, ensure_ascii=False)]
        if processed is not None:
            fields.append("processed_products = ?")
            params.append(processed)
        if total is not None:
            fields.append("total_products = ?")
            params.append(total)
        if manuals_downloaded is not None:
            fields.append("manuals_downloaded = ?")
            params.append(manuals_downloaded)
        params.append(job_id)
        conn.execute(f"UPDATE crawl_jobs SET {', '.join(fields)} WHERE id = ?", params)


def finish_job(job_id: int, status: str, error_message: str = "") -> None:
    with get_conn() as conn:
        conn.execute(
            "UPDATE crawl_jobs SET status = ?, finished_at = ?, error_message = ? WHERE id = ?",
            (status, _now_iso(), error_message, job_id),
        )


def list_jobs(limit: int = 20) -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM crawl_jobs ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
        res = []
        for r in rows:
            d = dict(r)
            d["categories"] = json.loads(d.pop("categories_json") or "[]")
            d["logs"] = json.loads(d.pop("logs_json") or "[]")
            res.append(d)
        return res


def get_job(job_id: int) -> Optional[dict[str, Any]]:
    with get_conn() as conn:
        r = conn.execute("SELECT * FROM crawl_jobs WHERE id = ?", (job_id,)).fetchone()
        if not r:
            return None
        d = dict(r)
        d["categories"] = json.loads(d.pop("categories_json") or "[]")
        d["logs"] = json.loads(d.pop("logs_json") or "[]")
        return d


# --- Product queries ---

def query_products(
    manufacturer: Optional[str] = None,
    category_id: Optional[str] = None,
    search: Optional[str] = None,
    limit: int = 500,
    offset: int = 0,
) -> dict[str, Any]:
    where: list[str] = []
    params: list[Any] = []
    if manufacturer:
        where.append("manufacturer = ?")
        params.append(manufacturer)
    if category_id:
        where.append("category_id = ?")
        params.append(category_id)
    if search:
        where.append("(model_code LIKE ? OR model_name LIKE ? OR usp_summary LIKE ? OR specs_json LIKE ?)")
        like = f"%{search}%"
        params.extend([like, like, like, like])
    where_sql = f"WHERE {' AND '.join(where)}" if where else ""

    with get_conn() as conn:
        total = conn.execute(f"SELECT COUNT(*) FROM products {where_sql}", params).fetchone()[0]
        rows = conn.execute(
            f"SELECT * FROM products {where_sql} ORDER BY last_updated_at DESC, id DESC LIMIT ? OFFSET ?",
            [*params, limit, offset],
        ).fetchall()
        items = []
        for r in rows:
            d = dict(r)
            d["key_specs"] = json.loads(d.pop("key_specs_json", "{}") or "{}")
            d["spec_groups"] = json.loads(d.pop("spec_groups_json", "{}") or "{}")
            d["specs"] = json.loads(d.pop("specs_json") or "{}")
            items.append(d)
        return {"total": total, "items": items}


def get_product_detail(product_id: int) -> Optional[dict[str, Any]]:
    with get_conn() as conn:
        r = conn.execute("SELECT * FROM products WHERE id = ?", (product_id,)).fetchone()
        if not r:
            return None
        d = dict(r)
        d["key_specs"] = json.loads(d.pop("key_specs_json", "{}") or "{}")
        d["spec_groups"] = json.loads(d.pop("spec_groups_json", "{}") or "{}")
        d["specs"] = json.loads(d.pop("specs_json") or "{}")
        d["usps"] = [
            dict(u)
            for u in conn.execute(
                "SELECT * FROM product_usps WHERE product_id = ? ORDER BY sort_order, id",
                (product_id,),
            ).fetchall()
        ]
        d["manuals"] = [
            dict(m)
            for m in conn.execute(
                "SELECT * FROM product_manuals WHERE product_id = ? ORDER BY id",
                (product_id,),
            ).fetchall()
        ]
        d["price_history"] = [
            dict(p)
            for p in conn.execute(
                "SELECT * FROM price_history WHERE product_id = ? ORDER BY recorded_date ASC",
                (product_id,),
            ).fetchall()
        ]
        return d


def get_dashboard_stats() -> dict[str, Any]:
    with get_conn() as conn:
        total_products = conn.execute("SELECT COUNT(*) FROM products").fetchone()[0]
        total_manuals = conn.execute("SELECT COUNT(*) FROM product_manuals WHERE local_path != ''").fetchone()[0]
        total_usps = conn.execute("SELECT COUNT(*) FROM product_usps").fetchone()[0]
        total_price_points = conn.execute("SELECT COUNT(*) FROM price_history").fetchone()[0]
        by_mfr = [
            dict(r)
            for r in conn.execute(
                """
                SELECT manufacturer, manufacturer_name, COUNT(*) AS product_count,
                       SUM(manual_count) AS manual_count,
                       MAX(last_updated_at) AS last_updated_at
                FROM products GROUP BY manufacturer, manufacturer_name
                """
            ).fetchall()
        ]
        return {
            "total_products": total_products,
            "total_manuals": total_manuals,
            "total_usps": total_usps,
            "total_price_points": total_price_points,
            "by_manufacturer": by_mfr,
        }


# --- Schedules ---

def list_schedules() -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM schedules ORDER BY id ASC").fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["categories"] = json.loads(d.pop("categories_json") or "[]")
            d["enabled"] = bool(d["enabled"])
            out.append(d)
        return out


def create_schedule(
    name: str,
    manufacturer: str,
    manufacturer_name: str,
    categories: list[str],
    mode: str,
    day_of_week: str,
    hour: int,
    minute: int,
    enabled: bool = True,
) -> int:
    with get_conn() as conn:
        cur = conn.execute(
            """
            INSERT INTO schedules(name, manufacturer, manufacturer_name, categories_json, mode, day_of_week, hour, minute, enabled, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                name,
                manufacturer,
                manufacturer_name,
                json.dumps(categories, ensure_ascii=False),
                mode,
                day_of_week,
                hour,
                minute,
                1 if enabled else 0,
                _now_iso(),
            ),
        )
        return int(cur.lastrowid)


def toggle_schedule(schedule_id: int, enabled: bool) -> None:
    with get_conn() as conn:
        conn.execute("UPDATE schedules SET enabled = ? WHERE id = ?", (1 if enabled else 0, schedule_id))


def delete_schedule(schedule_id: int) -> None:
    with get_conn() as conn:
        conn.execute("DELETE FROM schedules WHERE id = ?", (schedule_id,))


def mark_schedule_ran(schedule_id: int) -> None:
    with get_conn() as conn:
        conn.execute("UPDATE schedules SET last_run_at = ? WHERE id = ?", (_now_iso(), schedule_id))


# --- Shared Image OCR Cache (deduplicates shared USP images across product sizes/variants) ---

def get_cached_ocr_map(urls: list[str]) -> dict[str, tuple[str, str]]:
    if not urls:
        return {}
    out: dict[str, tuple[str, str]] = {}
    with get_conn() as conn:
        for i in range(0, len(urls), 200):
            chunk = urls[i : i + 200]
            ph = ",".join("?" for _ in chunk)
            for r in conn.execute(
                f"SELECT image_url, ocr_text, local_path FROM image_ocr_cache WHERE image_url IN ({ph})",
                chunk,
            ).fetchall():
                out[r["image_url"]] = (r["ocr_text"], r["local_path"])
    return out


def save_cached_ocr_batch(entries: list[tuple[str, str, str]]) -> None:
    """entries: list of (image_url, ocr_text, local_path)"""
    if not entries:
        return
    now = _now_iso()
    with get_conn() as conn:
        conn.executemany(
            """
            INSERT INTO image_ocr_cache(image_url, ocr_text, local_path, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(image_url) DO UPDATE SET
                ocr_text = excluded.ocr_text,
                local_path = CASE WHEN excluded.local_path != '' THEN excluded.local_path ELSE image_ocr_cache.local_path END,
                updated_at = excluded.updated_at
            """,
            [(u, t, lp, now) for u, t, lp in entries],
        )


# --- Custom Dynamic Manufacturers & Categories ---

def list_custom_manufacturers() -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM custom_manufacturers ORDER BY created_at ASC").fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["use_browser"] = bool(d.get("use_browser", 1))
            out.append(d)
        return out


def get_custom_manufacturer(mfr_id: str) -> Optional[dict[str, Any]]:
    with get_conn() as conn:
        r = conn.execute("SELECT * FROM custom_manufacturers WHERE id = ?", (mfr_id,)).fetchone()
        if not r:
            return None
        d = dict(r)
        d["use_browser"] = bool(d.get("use_browser", 1))
        return d


def upsert_custom_manufacturer(
    mfr_id: str,
    name: str,
    site_url: str,
    status_note: str = "",
    use_browser: bool = True,
) -> dict[str, Any]:
    now = _now_iso()
    note = status_note.strip() or "사용자 정의 동적 크롤러 (범용 HTML/JS 렌더링 · 스펙/USP/매뉴얼 자동 추출)"
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO custom_manufacturers(id, name, site_url, status_note, use_browser, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                name = excluded.name,
                site_url = excluded.site_url,
                status_note = excluded.status_note,
                use_browser = excluded.use_browser,
                updated_at = excluded.updated_at
            """,
            (mfr_id, name.strip(), site_url.strip(), note, 1 if use_browser else 0, now, now),
        )
    return get_custom_manufacturer(mfr_id) or {}


def delete_custom_manufacturer(mfr_id: str) -> None:
    with get_conn() as conn:
        conn.execute("DELETE FROM custom_categories WHERE manufacturer_id = ?", (mfr_id,))
        conn.execute("DELETE FROM custom_manufacturers WHERE id = ?", (mfr_id,))


def list_custom_categories(manufacturer_id: Optional[str] = None) -> list[dict[str, Any]]:
    with get_conn() as conn:
        if manufacturer_id:
            rows = conn.execute(
                "SELECT * FROM custom_categories WHERE manufacturer_id = ? ORDER BY grp, created_at ASC",
                (manufacturer_id,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM custom_categories ORDER BY manufacturer_id, grp, created_at ASC"
            ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["group"] = d.pop("grp", "") or "커스텀 카테고리"
            d["use_browser"] = bool(d.get("use_browser", 1))
            out.append(d)
        return out


def upsert_custom_category(
    manufacturer_id: str,
    cat_id: str,
    name: str,
    url: str,
    group: str = "커스텀 카테고리",
    product_url_pattern: str = "",
    css_selector: str = "",
    use_browser: bool = True,
) -> dict[str, Any]:
    now = _now_iso()
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO custom_categories(
                id, manufacturer_id, name, grp, url, product_url_pattern, css_selector, use_browser, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(manufacturer_id, id) DO UPDATE SET
                name = excluded.name,
                grp = excluded.grp,
                url = excluded.url,
                product_url_pattern = excluded.product_url_pattern,
                css_selector = excluded.css_selector,
                use_browser = excluded.use_browser,
                updated_at = excluded.updated_at
            """,
            (
                cat_id.strip(),
                manufacturer_id.strip(),
                name.strip(),
                (group or "커스텀 카테고리").strip(),
                url.strip(),
                (product_url_pattern or "").strip(),
                (css_selector or "").strip(),
                1 if use_browser else 0,
                now,
                now,
            ),
        )
        r = conn.execute(
            "SELECT * FROM custom_categories WHERE manufacturer_id = ? AND id = ?",
            (manufacturer_id.strip(), cat_id.strip()),
        ).fetchone()
        d = dict(r) if r else {}
        if d:
            d["group"] = d.pop("grp", "") or "커스텀 카테고리"
            d["use_browser"] = bool(d.get("use_browser", 1))
        return d


def delete_custom_category(manufacturer_id: str, cat_id: str) -> None:
    with get_conn() as conn:
        conn.execute(
            "DELETE FROM custom_categories WHERE manufacturer_id = ? AND id = ?",
            (manufacturer_id, cat_id),
        )

