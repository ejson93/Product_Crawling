from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Optional

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from app.config import EXPORTS_DIR
from app.database import get_conn


HEADER_FILL = PatternFill(start_color="1F3864", end_color="1F3864", fill_type="solid")
KEYSPEC_FILL = PatternFill(start_color="2B579A", end_color="2B579A", fill_type="solid")
SUBHEADER_FILL = PatternFill(start_color="3B4D6B", end_color="3B4D6B", fill_type="solid")
HEADER_FONT = Font(name="Malgun Gothic", size=10, bold=True, color="FFFFFF")
BODY_FONT = Font(name="Malgun Gothic", size=9)
BOLD_FONT = Font(name="Malgun Gothic", size=9, bold=True)


def _style_header(ws, row_idx: int = 1, fill=HEADER_FILL) -> None:
    ws.row_dimensions[row_idx].height = 24
    for cell in ws[row_idx]:
        cell.fill = fill
        cell.font = HEADER_FONT
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)


def _auto_fit_columns(ws, max_width: int = 50, min_width: int = 10) -> None:
    for col_idx, col in enumerate(ws.columns, start=1):
        max_len = min_width
        for cell in col[:200]:
            val = str(cell.value or "")
            first_line = val.split("\n")[0]
            # Korean characters take ~1.7x width
            eff_len = sum(1.7 if ord(ch) > 127 else 1.0 for ch in first_line)
            if eff_len + 3 > max_len:
                max_len = eff_len + 3
        ws.column_dimensions[get_column_letter(col_idx)].width = min(max_len, max_width)


def export_to_excel(
    manufacturer: Optional[str] = None,
    category_id: Optional[str] = None,
    filename: Optional[str] = None,
) -> Path:
    where = []
    params = []
    if manufacturer:
        where.append("manufacturer = ?")
        params.append(manufacturer)
    if category_id:
        where.append("category_id = ?")
        params.append(category_id)
    where_sql = f"WHERE {' AND '.join(where)}" if where else ""

    with get_conn() as conn:
        products = [
            dict(r)
            for r in conn.execute(
                f"SELECT * FROM products {where_sql} ORDER BY manufacturer, category_name, model_code",
                params,
            ).fetchall()
        ]
        product_ids = [p["id"] for p in products]

        usps_by_pid: dict[int, list[dict]] = {}
        prices_by_pid: dict[int, list[dict]] = {}
        manuals_by_pid: dict[int, list[dict]] = {}
        all_dates: set[str] = set()

        if product_ids:
            placeholders = ",".join("?" for _ in product_ids)
            for u in conn.execute(
                f"SELECT * FROM product_usps WHERE product_id IN ({placeholders}) ORDER BY product_id, sort_order, id",
                product_ids,
            ).fetchall():
                usps_by_pid.setdefault(u["product_id"], []).append(dict(u))

            for ph in conn.execute(
                f"SELECT * FROM price_history WHERE product_id IN ({placeholders}) ORDER BY product_id, recorded_date ASC",
                product_ids,
            ).fetchall():
                d = dict(ph)
                prices_by_pid.setdefault(d["product_id"], []).append(d)
                all_dates.add(d["recorded_date"])

            for m in conn.execute(
                f"SELECT * FROM product_manuals WHERE product_id IN ({placeholders}) ORDER BY product_id, id",
                product_ids,
            ).fetchall():
                manuals_by_pid.setdefault(m["product_id"], []).append(dict(m))

    # Collect union of key_specs (preserving natural order) and remaining full spec keys
    key_spec_counts: dict[str, int] = {}
    key_spec_order: list[str] = []
    spec_counts: dict[str, int] = {}
    parsed_key_specs: dict[int, dict[str, str]] = {}
    parsed_specs: dict[int, dict[str, str]] = {}
    for p in products:
        ksp = json.loads(p.get("key_specs_json") or "{}")
        sp = json.loads(p.get("specs_json") or "{}")
        parsed_key_specs[p["id"]] = ksp
        parsed_specs[p["id"]] = sp
        for k in ksp.keys():
            if k not in key_spec_counts:
                key_spec_order.append(k)
            key_spec_counts[k] = key_spec_counts.get(k, 0) + 1
        for k in sp.keys():
            spec_counts[k] = spec_counts.get(k, 0) + 1

    key_spec_columns = key_spec_order
    spec_columns = sorted(spec_counts.keys(), key=lambda k: (-spec_counts[k], k))

    wb = Workbook()

    # --- Sheet 1: 제품 목록 및 주요/전체 스펙 ---
    ws1 = wb.active
    ws1.title = "제품목록_주요스펙"
    base_headers = [
        "제조사",
        "카테고리",
        "모델코드",
        "제품명",
        "출시연도",
        "출시년월(원본)",
        "정가(원)",
        "판매가/혜택가(원)",
        "가격비고",
        "매뉴얼 수",
    ]
    key_spec_headers = [f"[주요스펙] {k}" for k in key_spec_columns]
    meta_headers = [
        "주요 USP 요약",
        "PDP URL",
        "최초수집일",
        "최종업데이트일",
    ]
    ws1.append(base_headers + key_spec_headers + meta_headers + spec_columns)
    _style_header(ws1)
    # Highlight Key Spec header columns in distinct blue
    ks_start = len(base_headers) + 1
    ks_end = ks_start + len(key_spec_headers) - 1
    for c_idx in range(ks_start, ks_end + 1):
        ws1.cell(row=1, column=c_idx).fill = KEYSPEC_FILL
    usp_col_idx = ks_end + 1

    for p in products:
        ksp = parsed_key_specs[p["id"]]
        sp = parsed_specs[p["id"]]
        row = (
            [
                p["manufacturer_name"],
                p["category_name"],
                p["model_code"],
                p["model_name"],
                p["release_year"],
                p["release_date_raw"],
                p["original_price"],
                p["sale_price"],
                p["price_note"],
                p["manual_count"],
            ]
            + [ksp.get(k, "") for k in key_spec_columns]
            + [
                (p["usp_summary"] or "")[:32000],
                p["pdp_url"],
                p["first_seen_at"],
                p["last_updated_at"],
            ]
            + [sp.get(k, "") for k in spec_columns]
        )
        ws1.append(row)
        r_idx = ws1.max_row
        for c_idx in range(1, len(row) + 1):
            cell = ws1.cell(row=r_idx, column=c_idx)
            cell.font = BOLD_FONT if (ks_start <= c_idx <= ks_end) else BODY_FONT
            if c_idx in (7, 8) and isinstance(cell.value, int):
                cell.number_format = "#,##0"
            if c_idx == usp_col_idx:
                cell.alignment = Alignment(vertical="top", wrap_text=True)
            else:
                cell.alignment = Alignment(vertical="center")

    ws1.freeze_panes = "E2"
    ws1.auto_filter.ref = ws1.dimensions
    _auto_fit_columns(ws1, max_width=42)
    ws1.column_dimensions[get_column_letter(usp_col_idx)].width = 55

    # --- Sheet 2: 제품 USP 및 기능 상세 ---
    ws2 = wb.create_sheet("제품_USP_기능상세")
    ws2.append(
        [
            "제조사",
            "카테고리",
            "모델코드",
            "제품명",
            "순번",
            "추출유형",
            "기능명(제목)",
            "기능 상세 설명",
            "이미지 URL",
            "로컬 이미지 경로",
        ]
    )
    _style_header(ws2)
    type_label = {
        "text": "텍스트 USP",
        "bullet": "핵심특징",
        "image_ocr": "이미지 OCR",
        "image_ai": "이미지 AI분석",
    }
    for p in products:
        for idx, u in enumerate(usps_by_pid.get(p["id"], []), start=1):
            ws2.append(
                [
                    p["manufacturer_name"],
                    p["category_name"],
                    p["model_code"],
                    p["model_name"],
                    idx,
                    type_label.get(u["usp_type"], u["usp_type"]),
                    u["feature_title"],
                    (u["feature_description"] or "")[:32000],
                    u["image_url"],
                    u["local_image_path"],
                ]
            )
            r_idx = ws2.max_row
            for c_idx in range(1, 11):
                cell = ws2.cell(row=r_idx, column=c_idx)
                cell.font = BOLD_FONT if c_idx == 7 else BODY_FONT
                cell.alignment = Alignment(vertical="top", wrap_text=(c_idx in (7, 8)))

    ws2.freeze_panes = "E2"
    ws2.auto_filter.ref = ws2.dimensions
    _auto_fit_columns(ws2, max_width=55)
    ws2.column_dimensions["H"].width = 65

    # --- Sheet 3: 날짜별 가격 추이 (피벗) ---
    ws3 = wb.create_sheet("가격추이_날짜별")
    sorted_dates = sorted(all_dates)
    ws3.append(
        ["제조사", "카테고리", "모델코드", "제품명", "현재 판매가(원)"] + [f"{d} (판매가)" for d in sorted_dates]
    )
    _style_header(ws3)
    for p in products:
        date_map = {ph["recorded_date"]: ph["sale_price"] for ph in prices_by_pid.get(p["id"], [])}
        row = [
            p["manufacturer_name"],
            p["category_name"],
            p["model_code"],
            p["model_name"],
            p["sale_price"],
        ] + [date_map.get(d) for d in sorted_dates]
        ws3.append(row)
        r_idx = ws3.max_row
        for c_idx in range(1, len(row) + 1):
            cell = ws3.cell(row=r_idx, column=c_idx)
            cell.font = BODY_FONT
            if c_idx >= 5 and isinstance(cell.value, int):
                cell.number_format = "#,##0"

    ws3.freeze_panes = "E2"
    ws3.auto_filter.ref = ws3.dimensions
    _auto_fit_columns(ws3, max_width=35)

    # --- Sheet 4: 가격 변동 상세 로그 ---
    ws4 = wb.create_sheet("가격이력_상세")
    ws4.append(["제조사", "카테고리", "모델코드", "제품명", "기록일자", "정가(원)", "판매가/혜택가(원)", "가격비고", "기록시각"])
    _style_header(ws4)
    for p in products:
        for ph in prices_by_pid.get(p["id"], []):
            ws4.append(
                [
                    p["manufacturer_name"],
                    p["category_name"],
                    p["model_code"],
                    p["model_name"],
                    ph["recorded_date"],
                    ph["original_price"],
                    ph["sale_price"],
                    ph["price_note"],
                    ph["recorded_at"],
                ]
            )
            r_idx = ws4.max_row
            for c_idx in range(1, 10):
                cell = ws4.cell(row=r_idx, column=c_idx)
                cell.font = BODY_FONT
                if c_idx in (6, 7) and isinstance(cell.value, int):
                    cell.number_format = "#,##0"

    ws4.freeze_panes = "E2"
    ws4.auto_filter.ref = ws4.dimensions
    _auto_fit_columns(ws4, max_width=35)

    # --- Sheet 5: 매뉴얼 목록 ---
    ws5 = wb.create_sheet("제품_매뉴얼")
    ws5.append(["제조사", "카테고리", "모델코드", "제품명", "매뉴얼 제목", "언어", "파일유형", "파일크기(KB)", "로컬 파일경로", "원본 URL"])
    _style_header(ws5)
    for p in products:
        for m in manuals_by_pid.get(p["id"], []):
            size_kb = round((m["file_size"] or 0) / 1024, 1) if m["file_size"] else 0
            ws5.append(
                [
                    p["manufacturer_name"],
                    p["category_name"],
                    p["model_code"],
                    p["model_name"],
                    m["title"],
                    m["language"],
                    m["file_type"],
                    size_kb,
                    m["local_path"],
                    m["source_url"],
                ]
            )
            r_idx = ws5.max_row
            for c_idx in range(1, 11):
                cell = ws5.cell(row=r_idx, column=c_idx)
                cell.font = BODY_FONT

    ws5.freeze_panes = "E2"
    ws5.auto_filter.ref = ws5.dimensions
    _auto_fit_columns(ws5, max_width=50)

    if not filename:
        tag = manufacturer or "all"
        cat_tag = f"_{category_id}" if category_id else ""
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        filename = f"appliance_products_{tag}{cat_tag}_{ts}.xlsx"
    out_path = EXPORTS_DIR / filename
    wb.save(str(out_path))
    return out_path
