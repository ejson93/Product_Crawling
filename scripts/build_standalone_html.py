#!/usr/bin/env python3
"""
Builds a completely self-contained single-file HTML Web App:
  - data/exports/appliance-crawler-standalone.html
  - docs/index.html
Features:
  1. Direct Google Drive integration (ejson93@gmail.com / 가전제품_크롤링_DB) via Google Apps Script Bridge:
     - Cloud crawling (LG, Samsung, Xiaomi, Haier) with ZERO GitHub and ZERO PC server!
     - Auto-saves specs, USPs, dated price history, and LG PDF manuals directly into Google Drive!
     - Spec accumulation ("스펙 쌓기"): merge crawled batches + add/edit specs manually & sync straight to Drive!
     - 1-click weekly Monday 03:00 auto price update trigger in Google Cloud!
  2. Embedded gzip+base64 full DB snapshot (works instantly offline too!)
  3. Side-by-side Key Spec Comparison (up to 5 products) + Comparison Excel export + Full Multi-Sheet Excel export
"""
from __future__ import annotations

import asyncio
import base64
import gzip
import json
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.config import EXPORTS_DIR
from app.crawlers.registry import get_all_categories_for_manufacturer, list_manufacturers
from app.database import get_conn, get_dashboard_stats, init_db


async def _collect_snapshot() -> dict:
    init_db()
    mfrs = list_manufacturers()
    categories_by_mfr: dict[str, list[dict]] = {}
    for m in mfrs:
        cats = []
        try:
            cat_objs = await get_all_categories_for_manufacturer(m["id"], force_refresh=True)
            cats = [{"id": x.id, "name": x.name, "group": x.group, "url": x.url} for x in cat_objs]
        except Exception:
            cats = []
        categories_by_mfr[m["id"]] = cats

    with get_conn() as conn:
        prod_rows = conn.execute(
            "SELECT * FROM products ORDER BY manufacturer, category_name, release_year DESC, model_code ASC"
        ).fetchall()

        usps_by_pid: dict[int, list[dict]] = {}
        for u in conn.execute(
            "SELECT product_id, usp_type, feature_title, feature_description, image_url FROM product_usps ORDER BY product_id, sort_order, id"
        ).fetchall():
            usps_by_pid.setdefault(u["product_id"], []).append(
                {
                    "t": u["usp_type"],
                    "h": u["feature_title"] or "",
                    "d": (u["feature_description"] or "")[:1200],
                    "i": u["image_url"] or "",
                }
            )

        prices_by_pid: dict[int, list[dict]] = {}
        for ph in conn.execute(
            "SELECT product_id, recorded_date, original_price, sale_price, price_note FROM price_history ORDER BY product_id, recorded_date ASC"
        ).fetchall():
            prices_by_pid.setdefault(ph["product_id"], []).append(
                {
                    "dt": ph["recorded_date"],
                    "op": ph["original_price"],
                    "sp": ph["sale_price"],
                    "nt": ph["price_note"] or "",
                }
            )

        manuals_by_pid: dict[int, list[dict]] = {}
        for m in conn.execute(
            "SELECT product_id, title, language, file_type, source_url, file_size FROM product_manuals ORDER BY product_id, id"
        ).fetchall():
            manuals_by_pid.setdefault(m["product_id"], []).append(
                {
                    "tt": m["title"] or "",
                    "lg": m["language"] or "",
                    "ft": m["file_type"] or "PDF",
                    "u": m["source_url"] or "",
                    "sz": m["file_size"] or 0,
                }
            )

    products = []
    for r in prod_rows:
        pid = r["id"]
        products.append(
            {
                "id": pid,
                "mfr": r["manufacturer"],
                "mfr_name": r["manufacturer_name"],
                "cat_id": r["category_id"],
                "cat_name": r["category_name"],
                "code": r["model_code"],
                "name": r["model_name"] or "",
                "year": r["release_year"] or "",
                "rel": r["release_date_raw"] or "",
                "url": r["pdp_url"] or "",
                "img": r["image_url"] or "",
                "op": r["original_price"],
                "sp": r["sale_price"],
                "pnote": r["price_note"] or "",
                "ks": json.loads(r["key_specs_json"] or "{}"),
                "sg": json.loads(r["spec_groups_json"] or "{}"),
                "specs": json.loads(r["specs_json"] or "{}"),
                "usps": usps_by_pid.get(pid, []),
                "ph": prices_by_pid.get(pid, []),
                "mans": manuals_by_pid.get(pid, []),
                "upd": r["last_updated_at"] or "",
            }
        )

    return {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "stats": get_dashboard_stats(),
        "manufacturers": mfrs,
        "categories_by_mfr": categories_by_mfr,
        "products": products,
    }


HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="ko">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>가전제품 통합 크롤러 &amp; Google Drive DB (단일 HTML 웹앱)</title>
  <script src="https://cdn.tailwindcss.com"></script>
  <script src="https://cdn.sheetjs.com/xlsx-0.20.3/package/dist/xlsx.full.min.js"></script>
  <style>
    body { font-family: 'Malgun Gothic', 'Apple SD Gothic Neo', -apple-system, BlinkMacSystemFont, sans-serif; }
    .tab-active { border-bottom: 2px solid #2563eb; color: #1d4ed8; font-weight: 700; }
    .badge { display: inline-flex; align-items: center; gap: 4px; padding: 2px 6px; border-radius: 5px; font-size: 11px; }
    .log-box { font-family: Consolas, 'Courier New', monospace; font-size: 12px; }
  </style>
</head>
<body class="bg-slate-50 text-slate-800 min-h-screen">
  <!-- Header -->
  <header class="bg-white border-b border-slate-200 sticky top-0 z-30 shadow-xs">
    <div class="max-w-7xl mx-auto px-4 sm:px-6 py-3 flex flex-wrap items-center justify-between gap-3">
      <div class="flex items-center gap-3">
        <div class="w-9 h-9 rounded-lg bg-gradient-to-br from-blue-600 to-emerald-600 text-white flex items-center justify-center font-bold text-base">AC</div>
        <div>
          <h1 class="text-base sm:text-lg font-bold text-slate-900 flex flex-wrap items-center gap-1.5">
            <span>가전제품 통합 크롤러 &amp; 스펙 DB</span>
            <span id="drive-pill" onclick="switchTab('crawl')" class="cursor-pointer text-[11px] font-semibold px-2 py-0.5 rounded-full bg-amber-100 text-amber-800">☁️ Google Drive 미연결 (클릭해 연결)</span>
          </h1>
          <p class="text-xs text-slate-500">LG · 삼성 · 하이얼 · 메이디 · 샤오미 | 계정: ejson93@gmail.com | 기준: <span id="snap-time">-</span></p>
        </div>
      </div>
      <div class="flex flex-wrap items-center gap-1.5">
        <button onclick="loadFromDrive()" class="px-3 py-2 bg-blue-600 hover:bg-blue-700 text-white text-xs font-semibold rounded-lg shadow-xs">☁️ Drive 불러오기</button>
        <button onclick="saveToDrive()" class="px-3 py-2 bg-indigo-600 hover:bg-indigo-700 text-white text-xs font-semibold rounded-lg shadow-xs">💾 Drive 저장</button>
        <button onclick="exportExcelClient()" class="px-3 py-2 bg-emerald-600 hover:bg-emerald-700 text-white text-xs font-semibold rounded-lg shadow-xs">📥 엑셀(.xlsx)</button>
        <label class="px-2.5 py-2 bg-white hover:bg-slate-100 border border-slate-300 text-slate-700 text-xs font-medium rounded-lg cursor-pointer">
          📂 JSON
          <input type="file" accept=".json" onchange="importJsonFile(event)" class="hidden" />
        </label>
      </div>
    </div>
    <div class="max-w-7xl mx-auto px-4 sm:px-6 flex gap-6 text-sm border-t border-slate-100 overflow-x-auto">
      <button id="tab-btn-db" onclick="switchTab('db')" class="py-2.5 tab-active whitespace-nowrap">📦 제품 DB &amp; 스펙 쌓기</button>
      <button id="tab-btn-crawl" onclick="switchTab('crawl')" class="py-2.5 text-slate-600 hover:text-slate-900 whitespace-nowrap">☁️ Google Drive 크롤링 · 자동화</button>
      <button id="tab-btn-compare" onclick="switchTab('compare')" class="py-2.5 text-slate-600 hover:text-slate-900 whitespace-nowrap">⚖️ 주요 스펙 비교 (<span id="cmp-cnt">0</span>)</button>
    </div>
  </header>

  <main class="max-w-7xl mx-auto px-4 sm:px-6 py-5 space-y-5">
    <!-- KPIs -->
    <section class="grid grid-cols-2 md:grid-cols-4 gap-3.5">
      <div class="bg-white rounded-xl p-4 border border-slate-200 shadow-xs">
        <div class="text-xs text-slate-500">누적 수집 제품</div>
        <div id="kpi-products" class="text-2xl font-bold text-slate-900 mt-1">...</div>
      </div>
      <div class="bg-white rounded-xl p-4 border border-slate-200 shadow-xs">
        <div class="text-xs text-slate-500">추출된 USP · 기능 항목</div>
        <div id="kpi-usps" class="text-2xl font-bold text-blue-700 mt-1">...</div>
      </div>
      <div class="bg-white rounded-xl p-4 border border-slate-200 shadow-xs">
        <div class="text-xs text-slate-500">매뉴얼 링크 / Drive PDF</div>
        <div id="kpi-manuals" class="text-2xl font-bold text-emerald-700 mt-1">...</div>
      </div>
      <div class="bg-white rounded-xl p-4 border border-slate-200 shadow-xs">
        <div class="text-xs text-slate-500">날짜별 가격 이력</div>
        <div id="kpi-prices" class="text-2xl font-bold text-amber-600 mt-1">...</div>
      </div>
    </section>

    <!-- TAB 1: PRODUCT DB & SPEC ACCUMULATION -->
    <section id="tab-db" class="space-y-4">
      <div class="bg-white rounded-xl border border-slate-200 p-4 flex flex-wrap items-center gap-2.5 shadow-xs">
        <select id="f-mfr" onchange="onFilterMfrChange()" class="rounded-lg border border-slate-300 px-3 py-1.5 text-xs sm:text-sm bg-white"></select>
        <select id="f-cat" onchange="renderProducts()" class="rounded-lg border border-slate-300 px-3 py-1.5 text-xs sm:text-sm bg-white">
          <option value="">전체 카테고리</option>
        </select>
        <select id="f-year" onchange="renderProducts()" class="rounded-lg border border-slate-300 px-3 py-1.5 text-xs sm:text-sm bg-white">
          <option value="">전체 출시연도</option>
        </select>
        <select id="f-sort" onchange="renderProducts()" class="rounded-lg border border-slate-300 px-3 py-1.5 text-xs sm:text-sm bg-white">
          <option value="default">기본 정렬</option>
          <option value="year_desc">최신 출시순</option>
          <option value="price_asc">낮은 가격순</option>
          <option value="price_desc">높은 가격순</option>
          <option value="code_asc">모델명순</option>
        </select>
        <input id="f-search" oninput="renderProducts()" type="text" placeholder="모델코드, 제품명, 주요스펙, USP 검색..." class="flex-1 min-w-[180px] rounded-lg border border-slate-300 px-3 py-1.5 text-xs sm:text-sm" />
        <button onclick="openAddProductModal()" class="px-3 py-1.5 bg-slate-900 hover:bg-black text-white text-xs font-semibold rounded-lg">+ 제품/스펙 직접 쌓기</button>
      </div>

      <div class="bg-white rounded-xl border border-slate-200 shadow-xs overflow-hidden">
        <div class="px-4 py-2.5 bg-slate-50 border-b border-slate-200 flex flex-wrap justify-between items-center gap-2 text-xs text-slate-600">
          <span>표시 중: <strong id="shown-count" class="text-slate-900">0</strong>개 (행 클릭 시 스펙 보기·추가·편집 / 체크박스로 비교)</span>
          <div class="flex items-center gap-2">
            <button onclick="prevPage()" class="px-2 py-1 border rounded bg-white hover:bg-slate-100">◀ 이전</button>
            <span id="page-info">1 / 1</span>
            <button onclick="nextPage()" class="px-2 py-1 border rounded bg-white hover:bg-slate-100">다음 ▶</button>
          </div>
        </div>
        <div class="overflow-x-auto">
          <table class="w-full text-left border-collapse text-xs">
            <thead>
              <tr class="bg-slate-100 text-slate-600 border-b border-slate-200">
                <th class="py-2.5 px-2 text-center">비교</th>
                <th class="py-2.5 px-3">제조사/카테고리</th>
                <th class="py-2.5 px-3">모델코드 / 제품명</th>
                <th class="py-2.5 px-3">출시년월</th>
                <th class="py-2.5 px-3 text-right">정가</th>
                <th class="py-2.5 px-3 text-right">판매/혜택가</th>
                <th class="py-2.5 px-3">⭐ 주요 스펙 (Key Specs)</th>
                <th class="py-2.5 px-2 text-center">스펙</th>
                <th class="py-2.5 px-2 text-center">USP</th>
                <th class="py-2.5 px-2 text-center">매뉴얼</th>
              </tr>
            </thead>
            <tbody id="products-tbody" class="divide-y divide-slate-100">
              <tr><td colspan="10" class="py-10 text-center text-slate-400">내장 DB 로딩 중...</td></tr>
            </tbody>
          </table>
        </div>
      </div>
    </section>

    <!-- TAB 2: DIRECT GOOGLE DRIVE CLOUD CRAWLING & SYNC (NO GITHUB REQUIRED!) -->
    <section id="tab-crawl" class="hidden space-y-5">
      <!-- Bridge Connection Card -->
      <div class="bg-white rounded-xl border-2 border-blue-200 p-5 space-y-4 shadow-xs">
        <div class="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h2 class="font-bold text-slate-900 text-base">☁️ Google Drive 직결 브릿지 설정 (GitHub · PC 서버 불필요)</h2>
            <p class="text-xs text-slate-500 mt-0.5">
              본인 Google 계정(<strong>ejson93@gmail.com</strong>)의 Apps Script 웹앱 URL만 1회 입력하면, 인터넷 연결만으로
              <strong>클라우드 크롤링 → 스펙 누적 → 매뉴얼 PDF 저장 → Google Drive(<code>가전제품_크롤링_DB</code>) 자동 동기화</strong>가 모두 동작합니다.
            </p>
          </div>
          <a href="https://drive.google.com/drive/folders/1sjPwHlkL98I8pJUP4Rhj4Ml5F-vgoMYM" target="_blank" class="px-3 py-1.5 bg-slate-100 hover:bg-slate-200 rounded-lg text-xs font-semibold text-slate-700">📁 내 Drive 폴더 열기 ↗</a>
        </div>

        <div class="flex flex-wrap gap-2 text-xs">
          <input id="gas-url" type="text" placeholder="https://script.google.com/macros/s/AKfycb.../exec" class="flex-1 min-w-[260px] rounded-lg border border-slate-300 px-3 py-2" />
          <button onclick="saveAndPingBridge()" class="px-4 py-2 bg-blue-600 hover:bg-blue-700 text-white rounded-lg font-bold">🔗 연결 저장 &amp; 테스트</button>
          <button onclick="loadFromDrive()" class="px-3.5 py-2 bg-slate-800 hover:bg-black text-white rounded-lg font-semibold">☁️ Drive DB 불러오기</button>
          <button onclick="saveToDrive()" class="px-3.5 py-2 bg-indigo-600 hover:bg-indigo-700 text-white rounded-lg font-semibold">💾 현재 DB → Drive 저장</button>
        </div>
        <div id="gas-status" class="text-xs text-slate-600"></div>

        <!-- 1-Minute Setup Guide + 1-Click Copy Bridge Code -->
        <details class="bg-slate-50 border border-slate-200 rounded-lg p-3 text-xs">
          <summary class="font-bold text-blue-700 cursor-pointer">📖 최초 1회(1분) Google Drive 직결 브릿지 만드는 법 &amp; 코드 복사</summary>
          <ol class="list-decimal ml-5 mt-2.5 space-y-1.5 text-slate-700">
            <li><a href="https://script.google.com" target="_blank" class="text-blue-600 underline font-semibold">script.google.com</a> 접속 (<code>ejson93@gmail.com</code> 로그인) → <strong>[새 프로젝트]</strong> 클릭</li>
            <li>아래 <strong>[브릿지 코드 전체 복사]</strong> 버튼을 눌러 기존 코드를 지우고 붙여넣은 뒤 저장(<code>Ctrl+S</code>)</li>
            <li>우측 상단 <strong>[배포] → [새 배포] → 유형: [웹 앱]</strong> 선택
              <br/>• 다음 사용자 권한으로 실행: <strong>나 (ejson93@gmail.com)</strong>
              <br/>• 액세스 권한이 있는 사용자: <strong>모든 사용자</strong> → <strong>[배포]</strong> → 권한 승인</li>
            <li>생성된 <strong>웹 앱 URL</strong>(<code>https://script.google.com/macros/s/.../exec</code>)을 위 입력창에 붙여넣고 <strong>[연결 저장 &amp; 테스트]</strong> 클릭!</li>
          </ol>
          <div class="mt-3 flex items-center gap-2">
            <button onclick="copyGasCode()" class="px-3.5 py-1.5 bg-emerald-600 hover:bg-emerald-700 text-white rounded font-semibold">📋 브릿지 코드(Code.gs) 전체 복사</button>
            <span id="copy-gas-msg" class="text-emerald-700 font-semibold"></span>
          </div>
        </details>
      </div>

      <!-- Direct Cloud Crawl Runner -->
      <div class="grid grid-cols-1 lg:grid-cols-3 gap-5">
        <div class="lg:col-span-2 bg-white rounded-xl border border-slate-200 p-5 space-y-4 shadow-xs">
          <div class="flex flex-wrap items-center justify-between gap-2">
            <h2 class="font-bold text-slate-900 text-base">🚀 인터넷만으로 즉시 크롤링 &amp; Google Drive에 스펙 쌓기</h2>
            <button id="btn-weekly-toggle" onclick="toggleWeeklyCloudTrigger()" class="px-3 py-1.5 bg-amber-100 hover:bg-amber-200 text-amber-900 rounded-lg text-xs font-semibold">🗓️ 매주 월요일 03:00 자동 가격 업데이트 켜기</button>
          </div>

          <div class="grid grid-cols-1 sm:grid-cols-3 gap-3 text-xs">
            <div>
              <label class="block font-semibold text-slate-600 mb-1">제조사 선택</label>
              <select id="c-mfr" onchange="onCloudMfrChange()" class="w-full rounded-lg border border-slate-300 px-3 py-2 bg-white"></select>
            </div>
            <div>
              <label class="block font-semibold text-slate-600 mb-1">가전 카테고리</label>
              <select id="c-cat" class="w-full rounded-lg border border-slate-300 px-3 py-2 bg-white"></select>
            </div>
            <div>
              <label class="block font-semibold text-slate-600 mb-1">크롤링 모드</label>
              <select id="c-mode" class="w-full rounded-lg border border-slate-300 px-3 py-2 bg-white">
                <option value="full">전체 상세 크롤링 (스펙·USP·매뉴얼 PDF)</option>
                <option value="price_only">주간 가격 업데이트 (날짜별 가격 누적)</option>
              </select>
            </div>
          </div>

          <div class="flex flex-wrap items-center justify-between gap-3 pt-2 border-t border-slate-100 text-xs">
            <div class="flex flex-wrap items-center gap-4">
              <label class="flex items-center gap-1.5">
                <span>수집 개수 (1~300):</span>
                <input id="c-limit" type="number" min="1" max="300" value="5" class="w-20 rounded border border-slate-300 px-2 py-1" />
              </label>
              <label class="flex items-center gap-1.5">
                <span>시작 위치(offset):</span>
                <input id="c-offset" type="number" min="0" value="0" class="w-20 rounded border border-slate-300 px-2 py-1" />
              </label>
              <label class="flex items-center gap-1.5 cursor-pointer">
                <input id="c-manuals" type="checkbox" checked class="rounded text-blue-600" />
                <span>매뉴얼 PDF Drive 저장</span>
              </label>
            </div>
            <div class="flex gap-2">
              <button id="btn-stop-crawl" onclick="stopCloudCrawl()" class="hidden px-3.5 py-2 bg-rose-100 text-rose-700 rounded-lg font-bold">중단</button>
              <button id="btn-run-crawl" onclick="runCloudCrawl()" class="px-5 py-2 bg-blue-600 hover:bg-blue-700 text-white rounded-lg font-bold shadow-xs">▶ Drive 연동 크롤링 시작</button>
            </div>
          </div>
        </div>

        <!-- Live Crawl Log -->
        <div class="bg-white rounded-xl border border-slate-200 p-4 space-y-2.5 shadow-xs">
          <div class="flex justify-between items-center text-xs">
            <span class="font-bold text-slate-800">실시간 크롤링 &amp; Drive 저장 로그</span>
            <span id="c-pct" class="font-semibold text-blue-700">대기 중</span>
          </div>
          <div class="w-full bg-slate-200 rounded-full h-2 overflow-hidden">
            <div id="c-bar" class="bg-blue-600 h-2 transition-all" style="width:0%"></div>
          </div>
          <div id="c-logs" class="log-box bg-slate-900 text-slate-100 rounded-lg p-3 h-44 overflow-y-auto whitespace-pre-wrap">Google Drive 브릿지 연결 후 크롤링을 시작하세요.</div>
        </div>
      </div>

      <!-- Dynamic Custom Company & Category Builder -->
      <div class="bg-white rounded-xl border border-indigo-200 p-4 space-y-3 shadow-xs text-xs">
        <div class="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h3 class="font-bold text-indigo-900 text-sm">🏢 임의 회사 · 제품 카테고리 동적 추가 (휴대폰 · 패드 · PC · 신규 브랜드)</h3>
            <p class="text-slate-500">애플, 다이슨, 쿠쿠, 소니 등 원하는 회사와 카테고리 URL을 직접 추가하면 위 크롤러 목록에 바로 등록되고 Google Drive에 영구 저장됩니다.</p>
          </div>
          <button onclick="discoverCustomCatsInCloud()" class="px-3 py-1.5 bg-indigo-50 text-indigo-700 border border-indigo-200 hover:bg-indigo-100 rounded-lg font-semibold">🔍 홈페이지 카테고리 자동 탐색</button>
        </div>
        <div class="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-5 gap-2">
          <input id="sc-mfr-name" type="text" placeholder="회사명 (예: 다이슨, 애플)" class="rounded-lg border border-slate-300 px-2.5 py-1.5" />
          <input id="sc-mfr-url" type="url" placeholder="홈페이지 URL (https://...)" class="rounded-lg border border-slate-300 px-2.5 py-1.5" />
          <input id="sc-cat-grp" type="text" placeholder="그룹 (휴대폰/패드/PC/가전)" value="가전/IT" class="rounded-lg border border-slate-300 px-2.5 py-1.5" />
          <input id="sc-cat-name" type="text" placeholder="카테고리명 (예: 아이폰, 청소기)" class="rounded-lg border border-slate-300 px-2.5 py-1.5" />
          <input id="sc-cat-url" type="url" placeholder="카테고리 목록 URL (https://...)" class="rounded-lg border border-slate-300 px-2.5 py-1.5" />
        </div>
        <div class="flex flex-wrap items-center justify-between gap-2">
          <span id="sc-msg" class="text-emerald-700 font-semibold"></span>
          <button onclick="addCustomCompanyAndCat()" class="px-4 py-1.5 bg-indigo-600 hover:bg-indigo-700 text-white rounded-lg font-bold">+ 회사/카테고리 추가 &amp; Drive 저장</button>
        </div>
        <div id="sc-disc-wrap" class="hidden border-t border-slate-100 pt-2 space-y-1.5">
          <div id="sc-disc-list" class="max-h-36 overflow-y-auto grid grid-cols-2 sm:grid-cols-3 gap-1.5"></div>
          <button onclick="importDiscoveredCloudCats()" class="px-3 py-1 bg-emerald-600 text-white rounded font-semibold">선택한 탐색 카테고리 일괄 등록</button>
        </div>
      </div>

      <!-- Optional Secondary Modes (Local Server / GitHub Actions) -->
      <details class="bg-white rounded-xl border border-slate-200 p-4 text-xs shadow-xs">
        <summary class="font-semibold text-slate-600 cursor-pointer">⚙️ 고급/보조 연동: 로컬 PC 서버(http://127.0.0.1:8000) 또는 GitHub Actions</summary>
        <div class="grid grid-cols-1 md:grid-cols-2 gap-4 mt-3 pt-3 border-t border-slate-100">
          <div class="space-y-2">
            <div class="font-bold text-slate-800">💻 로컬 Python 서버 동기화</div>
            <div class="flex gap-2">
              <input id="local-api-url" type="text" value="http://127.0.0.1:8000" class="flex-1 rounded border border-slate-300 px-2.5 py-1.5" />
              <button onclick="syncFromLocalServer()" class="px-3 py-1.5 bg-slate-800 text-white rounded font-semibold">동기화</button>
            </div>
            <div id="local-msg" class="text-slate-500"></div>
          </div>
          <div class="space-y-2">
            <div class="font-bold text-slate-800">🐙 GitHub Actions 트리거 (선택)</div>
            <div class="flex gap-2">
              <input id="gh-repo" type="text" placeholder="owner/repo" class="w-1/2 rounded border border-slate-300 px-2.5 py-1.5" />
              <input id="gh-token" type="password" placeholder="ghp_..." class="w-1/2 rounded border border-slate-300 px-2.5 py-1.5" />
            </div>
            <button onclick="triggerGithubWorkflow()" class="px-3 py-1.5 bg-slate-700 text-white rounded font-semibold">GitHub 워크플로 실행</button>
            <div id="gh-msg" class="text-slate-500"></div>
          </div>
        </div>
      </details>
    </section>

    <!-- TAB 3: COMPARE -->
    <section id="tab-compare" class="hidden space-y-4">
      <div class="bg-white rounded-xl border border-slate-200 p-4 shadow-xs flex flex-wrap justify-between items-center gap-2 text-xs">
        <span>제품 DB 표에서 <strong>비교 체크박스</strong>를 최대 5개까지 선택하면 주요 스펙과 가격을 나란히 비교합니다.</span>
        <div class="flex gap-2">
          <button onclick="exportCompareExcel()" class="px-3 py-1.5 bg-emerald-600 hover:bg-emerald-700 text-white rounded-lg font-semibold">📥 비교표 엑셀 저장</button>
          <button onclick="clearCompare()" class="px-3 py-1.5 bg-slate-100 hover:bg-slate-200 rounded-lg font-semibold">비교 초기화</button>
        </div>
      </div>
      <div id="compare-container" class="bg-white rounded-xl border border-slate-200 shadow-xs overflow-x-auto p-4 text-xs text-slate-500">
        비교할 제품을 선택해 주세요.
      </div>
    </section>
  </main>

  <!-- DETAIL & SPEC ACCUMULATION MODAL -->
  <div id="detail-modal" class="hidden fixed inset-0 bg-black/50 z-50 flex items-center justify-center p-4">
    <div class="bg-white rounded-2xl shadow-2xl max-w-5xl w-full max-h-[90vh] flex flex-col overflow-hidden">
      <div class="px-6 py-4 border-b border-slate-200 flex items-center justify-between bg-slate-50">
        <div>
          <h3 id="m-title" class="font-bold text-base sm:text-lg text-slate-900"></h3>
          <p id="m-sub" class="text-xs text-slate-500"></p>
        </div>
        <button onclick="closeModal()" class="text-slate-500 hover:text-slate-900 text-2xl leading-none px-2">&times;</button>
      </div>
      <div id="m-body" class="p-6 overflow-y-auto space-y-5 text-sm"></div>
    </div>
  </div>

  <!-- ADD NEW PRODUCT / SPEC MODAL -->
  <div id="add-modal" class="hidden fixed inset-0 bg-black/50 z-50 flex items-center justify-center p-4">
    <div class="bg-white rounded-2xl shadow-2xl max-w-lg w-full p-6 space-y-4 text-xs">
      <div class="flex justify-between items-center border-b pb-2">
        <h3 class="font-bold text-base text-slate-900">➕ 새 제품 / 스펙 직접 추가 (Google Drive 누적)</h3>
        <button onclick="document.getElementById('add-modal').classList.add('hidden')" class="text-xl text-slate-500">&times;</button>
      </div>
      <div class="grid grid-cols-2 gap-3">
        <div><label class="font-semibold block mb-1">제조사</label><select id="add-mfr" class="w-full border rounded px-2.5 py-1.5 bg-white"></select></div>
        <div><label class="font-semibold block mb-1">카테고리명</label><input id="add-cat" type="text" value="TV" class="w-full border rounded px-2.5 py-1.5" /></div>
        <div><label class="font-semibold block mb-1">모델코드 *</label><input id="add-code" type="text" placeholder="예: OLED65G6KNA" class="w-full border rounded px-2.5 py-1.5" /></div>
        <div><label class="font-semibold block mb-1">제품명</label><input id="add-name" type="text" placeholder="예: LG 올레드 evo AI" class="w-full border rounded px-2.5 py-1.5" /></div>
        <div><label class="font-semibold block mb-1">출시년월</label><input id="add-rel" type="text" placeholder="예: 2026-05" class="w-full border rounded px-2.5 py-1.5" /></div>
        <div><label class="font-semibold block mb-1">판매/혜택가(원)</label><input id="add-price" type="number" placeholder="3490000" class="w-full border rounded px-2.5 py-1.5" /></div>
      </div>
      <div>
        <label class="font-semibold block mb-1">주요 스펙 (한 줄에 <code>항목: 값</code> 형식)</label>
        <textarea id="add-specs" rows="4" placeholder="화면 크기: 163 cm&#10;디스플레이 종류: 올레드&#10;해상도: 4K UHD&#10;주사율: 120Hz" class="w-full border rounded p-2"></textarea>
      </div>
      <div class="flex justify-end gap-2">
        <button onclick="document.getElementById('add-modal').classList.add('hidden')" class="px-3.5 py-2 bg-slate-100 rounded-lg">취소</button>
        <button onclick="submitNewProduct()" class="px-4 py-2 bg-blue-600 text-white font-bold rounded-lg">저장 &amp; Google Drive 반영</button>
      </div>
    </div>
  </div>

  <!-- Embedded Compressed DB & Google Apps Script Source -->
  <script id="embedded-db-gzip" type="application/octet-stream">__EMBEDDED_GZIP_B64__</script>
  <script id="embedded-gas-code" type="text/plain">__EMBEDDED_GAS_CODE__</script>

  <script>
    let DB = null;
    let filteredProducts = [];
    let currentPage = 1;
    let crawlAborted = false;
    const PAGE_SIZE = 50;
    const compareIds = new Set();

    function esc(s) {
      return String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
    }
    function fmtWon(v) {
      if (v === null || v === undefined || v === '') return '-';
      return Number(v).toLocaleString('ko-KR') + '원';
    }
    function getGasUrl() {
      return (document.getElementById('gas-url')?.value || localStorage.getItem('ac_gas_url') || '').trim();
    }

    async function inflateEmbeddedDb() {
      const b64 = document.getElementById('embedded-db-gzip').textContent.trim();
      const binStr = atob(b64);
      const bytes = new Uint8Array(binStr.length);
      for (let i = 0; i < binStr.length; i++) bytes[i] = binStr.charCodeAt(i);
      const ds = new DecompressionStream('gzip');
      const stream = new Blob([bytes]).stream().pipeThrough(ds);
      const text = await new Response(stream).text();
      return JSON.parse(text);
    }

    function switchTab(name) {
      ['db', 'crawl', 'compare'].forEach(t => {
        document.getElementById('tab-' + t).classList.toggle('hidden', t !== name);
        const b = document.getElementById('tab-btn-' + t);
        b.classList.toggle('tab-active', t === name);
        b.classList.toggle('text-slate-600', t !== name);
      });
      if (name === 'compare') renderCompare();
    }

    function setDrivePill(connected, label) {
      const el = document.getElementById('drive-pill');
      if (connected) {
        el.className = 'cursor-pointer text-[11px] font-semibold px-2.5 py-0.5 rounded-full bg-emerald-100 text-emerald-800';
        el.textContent = '☁️ ' + (label || 'Google Drive 연결됨 (ejson93@gmail.com)');
      } else {
        el.className = 'cursor-pointer text-[11px] font-semibold px-2.5 py-0.5 rounded-full bg-amber-100 text-amber-800';
        el.textContent = '☁️ ' + (label || 'Google Drive 미연결 (클릭해 연결)');
      }
    }

    // ==================== Google Apps Script Drive Bridge ====================
    async function gasGet(action) {
      const url = getGasUrl();
      if (!url) throw new Error('Google Drive 브릿지 URL이 설정되지 않았습니다. [☁️ Google Drive 크롤링 · 자동화] 탭에서 URL을 입력하세요.');
      const sep = url.includes('?') ? '&' : '?';
      const resp = await fetch(`${url}${sep}action=${encodeURIComponent(action)}`, { redirect: 'follow' });
      if (!resp.ok) throw new Error('HTTP ' + resp.status);
      return await resp.json();
    }

    async function gasPost(payload) {
      const url = getGasUrl();
      if (!url) throw new Error('Google Drive 브릿지 URL이 설정되지 않았습니다.');
      // text/plain avoids CORS preflight OPTIONS so file:// -> script.google.com works cleanly!
      const resp = await fetch(url, {
        method: 'POST',
        headers: { 'Content-Type': 'text/plain;charset=utf-8' },
        body: JSON.stringify(payload),
        redirect: 'follow',
      });
      if (!resp.ok) throw new Error('HTTP ' + resp.status);
      return await resp.json();
    }

    async function saveAndPingBridge() {
      const url = document.getElementById('gas-url').value.trim();
      const st = document.getElementById('gas-status');
      if (!url.startsWith('https://script.google.com/')) {
        st.innerHTML = '<span class="text-rose-600">올바른 Google Apps Script 웹 앱 URL(https://script.google.com/macros/s/.../exec)을 입력하세요.</span>';
        return;
      }
      localStorage.setItem('ac_gas_url', url);
      st.textContent = 'Google Drive 브릿지 연결 확인 중...';
      try {
        const res = await gasGet('ping');
        if (res.ok) {
          setDrivePill(true, `Google Drive 연결됨 (${res.folder_name})`);
          st.innerHTML = `<span class="text-emerald-700 font-bold">✅ 연결 성공!</span> 계정: ${esc(res.account)} | 폴더: <strong>${esc(res.folder_name)}</strong> (${esc(res.time)})`;
          const ws = await gasGet('weekly_status');
          updateWeeklyBtn(ws.weekly_enabled);
        } else {
          setDrivePill(false);
          st.innerHTML = `<span class="text-rose-600">연결 오류: ${esc(res.error)}</span>`;
        }
      } catch (e) {
        setDrivePill(false);
        st.innerHTML = `<span class="text-rose-600">연결 실패: ${esc(e.message)} (웹 앱 배포 시 '모든 사용자' 액세스를 선택했는지 확인하세요)</span>`;
      }
    }

    async function loadFromDrive() {
      const st = document.getElementById('gas-status');
      try {
        if (!getGasUrl()) { switchTab('crawl'); alert('먼저 Google Drive 브릿지 URL을 입력해 연결하세요.'); return; }
        st.textContent = 'Google Drive에서 최신 DB 불러오는 중...';
        const res = await gasGet('load_db');
        if (!res.ok) throw new Error(res.error || '불러오기 실패');
        const driveDb = res.db;
        if (driveDb && Array.isArray(driveDb.products) && driveDb.products.length > 0) {
          DB.products = driveDb.products;
          DB.generated_at = driveDb.generated_at || new Date().toLocaleString('ko-KR');
          populateFilters();
          setDrivePill(true, `Drive 동기화 완료 (${DB.products.length}개)`);
          st.innerHTML = `<span class="text-emerald-700 font-bold">✅ Google Drive에서 ${DB.products.length}개 제품을 불러왔습니다!</span>`;
        } else {
          st.innerHTML = '<span class="text-amber-700">Drive에 저장된 DB가 비어 있습니다. [💾 현재 DB → Drive 저장]을 눌러 현재 내장 DB를 먼저 올려보세요.</span>';
        }
      } catch (e) {
        st.innerHTML = `<span class="text-rose-600">Drive 불러오기 오류: ${esc(e.message)}</span>`;
      }
    }

    async function saveToDrive() {
      const st = document.getElementById('gas-status');
      try {
        if (!getGasUrl()) { switchTab('crawl'); alert('먼저 Google Drive 브릿지 URL을 입력해 연결하세요.'); return; }
        st.textContent = `현재 DB(${DB.products.length}개 제품)를 Google Drive에 저장 중...`;
        const res = await gasPost({ action: 'save_db', db: { generated_at: DB.generated_at, products: DB.products } });
        if (!res.ok) throw new Error(res.error || '저장 실패');
        DB.generated_at = res.saved_at || DB.generated_at;
        document.getElementById('snap-time').textContent = DB.generated_at;
        setDrivePill(true, `Drive 저장 완료 (${res.product_count}개)`);
        st.innerHTML = `<span class="text-emerald-700 font-bold">✅ Google Drive 저장 완료!</span> 총 ${res.product_count}개 제품 (파일 ID: <code>${esc(res.file_id)}</code>)`;
      } catch (e) {
        st.innerHTML = `<span class="text-rose-600">Drive 저장 오류: ${esc(e.message)}</span>`;
      }
    }

    function updateWeeklyBtn(enabled) {
      const btn = document.getElementById('btn-weekly-toggle');
      btn.dataset.enabled = enabled ? '1' : '0';
      if (enabled) {
        btn.className = 'px-3 py-1.5 bg-emerald-600 hover:bg-emerald-700 text-white rounded-lg text-xs font-semibold';
        btn.textContent = '🗓️ 매주 월요일 03:00 자동 가격 업데이트 ON (클릭해 끄기)';
      } else {
        btn.className = 'px-3 py-1.5 bg-amber-100 hover:bg-amber-200 text-amber-900 rounded-lg text-xs font-semibold';
        btn.textContent = '🗓️ 매주 월요일 03:00 자동 가격 업데이트 켜기';
      }
    }

    async function toggleWeeklyCloudTrigger() {
      try {
        const cur = document.getElementById('btn-weekly-toggle').dataset.enabled === '1';
        const res = await gasPost({ action: 'setup_weekly_trigger', enabled: !cur });
        if (!res.ok) throw new Error(res.error);
        updateWeeklyBtn(res.weekly_enabled);
        alert(res.weekly_enabled ? '매주 월요일 새벽 3시 Google 클라우드 자동 가격 업데이트가 켜졌습니다!' : '주간 자동 업데이트가 해제되었습니다.');
      } catch (e) { alert('설정 오류: ' + e.message); }
    }

    function copyGasCode() {
      const code = document.getElementById('embedded-gas-code').textContent;
      navigator.clipboard.writeText(code).then(() => {
        document.getElementById('copy-gas-msg').textContent = '복사 완료! script.google.com에 붙여넣으세요.';
        setTimeout(() => document.getElementById('copy-gas-msg').textContent = '', 3500);
      });
    }

    // ==================== Direct Cloud Crawl Loop (Batching into Drive) ====================
    function appendCrawlLog(msg) {
      const box = document.getElementById('c-logs');
      const ts = new Date().toTimeString().slice(0, 8);
      box.textContent += `\n[${ts}] ${msg}`;
      box.scrollTop = box.scrollHeight;
    }

    function stopCloudCrawl() { crawlAborted = true; appendCrawlLog('중단 요청됨 — 현재 배치 완료 후 멈춥니다.'); }

    async function runCloudCrawl() {
      if (!getGasUrl()) { alert('먼저 상단 Google Drive 브릿지 URL을 입력하고 연결하세요.'); return; }
      const mfr = document.getElementById('c-mfr').value;
      const mfrObj = (DB.manufacturers || []).find(x => x.id === mfr);
      const mfrName = mfrObj ? mfrObj.name : mfr;
      const catSel = document.getElementById('c-cat');
      const catId = catSel.value;
      const catObj = ((DB.categories_by_mfr || {})[mfr] || []).find(x => x.id === catId);
      const catName = (catObj && catObj.name) || catSel.options[catSel.selectedIndex]?.text || catId;
      const catUrl = (catObj && catObj.url) || '';
      const mode = document.getElementById('c-mode').value;
      const targetTotal = Math.max(1, parseInt(document.getElementById('c-limit').value, 10) || 5);
      let offset = Math.max(0, parseInt(document.getElementById('c-offset').value, 10) || 0);
      const downloadManuals = document.getElementById('c-manuals').checked;

      const batchSize = mode === 'price_only' ? 30 : 5;
      crawlAborted = false;
      document.getElementById('btn-run-crawl').disabled = true;
      document.getElementById('btn-stop-crawl').classList.remove('hidden');
      document.getElementById('c-logs').textContent = `[시작] ${mfrName} / ${catName} (${mode}, 목표 ${targetTotal}개, 시작 offset=${offset})`;

      let collected = 0;
      try {
        while (collected < targetTotal && !crawlAborted) {
          const ask = Math.min(batchSize, targetTotal - collected);
          appendCrawlLog(`Google 클라우드 크롤링 요청 중 (offset=${offset}, count=${ask})...`);
          const res = await gasPost({
            action: 'crawl',
            manufacturer: mfr,
            manufacturer_name: mfrName,
            category_id: catId,
            category_name: catName,
            category_url: catUrl,
            mode: mode,
            offset: offset,
            max_products: ask,
            download_manuals: downloadManuals,
          });
          if (!res.ok) throw new Error(res.error || '크롤링 실패');
          (res.logs || []).forEach(l => appendCrawlLog(l));

          // Merge returned products into in-memory DB right away!
          (res.products || []).forEach(p => mergeLocalProduct(p, mode === 'price_only'));
          collected += res.fetched_count || 0;
          offset = res.next_offset || (offset + ask);

          const pct = Math.min(100, Math.round((collected / targetTotal) * 100));
          document.getElementById('c-bar').style.width = pct + '%';
          document.getElementById('c-pct').textContent = `${pct}% (${collected}/${targetTotal})`;
          appendCrawlLog(`✅ Drive 저장 완료! 이번 배치 ${res.fetched_count}개, Drive 누적 ${res.total_db_products}개, PDF 매뉴얼 ${res.manuals_saved || 0}건`);
          populateFilters();

          if (!res.has_more || (res.fetched_count || 0) === 0) {
            appendCrawlLog('카테고리의 모든 제품을 끝까지 수집했습니다.');
            break;
          }
        }
        setDrivePill(true, `Drive 크롤링 반영 (${DB.products.length}개)`);
        appendCrawlLog(`🎉 완료! 총 ${collected}개 크롤링 및 ejson93@gmail.com Google Drive 저장 완료.`);
      } catch (e) {
        appendCrawlLog('❌ 오류: ' + e.message);
      } finally {
        document.getElementById('btn-run-crawl').disabled = false;
        document.getElementById('btn-stop-crawl').classList.add('hidden');
      }
    }

    let cloudDiscoveredCats = [];

    function _slugStr(s, pref) {
      const clean = String(s || '').toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '').slice(0, 32);
      return clean.length >= 2 ? clean : (pref + '-' + Math.random().toString(36).slice(2, 8));
    }

    async function addCustomCompanyAndCat() {
      const mfrName = document.getElementById('sc-mfr-name').value.trim();
      const mfrUrl = document.getElementById('sc-mfr-url').value.trim();
      const grp = document.getElementById('sc-cat-grp').value.trim() || '커스텀';
      const catName = document.getElementById('sc-cat-name').value.trim();
      const catUrl = document.getElementById('sc-cat-url').value.trim();
      if (!mfrName || !catName || !catUrl) { alert('회사명, 카테고리명, 카테고리 목록 URL을 입력하세요.'); return; }
      let mObj = (DB.manufacturers || []).find(m => m.name === mfrName || m.id === _slugStr(mfrName, 'co'));
      if (!mObj) {
        mObj = { id: _slugStr(mfrName, 'co'), name: mfrName, site_url: mfrUrl || catUrl, implemented: true, is_custom: true };
        DB.manufacturers = DB.manufacturers || [];
        DB.manufacturers.push(mObj);
      }
      DB.categories_by_mfr = DB.categories_by_mfr || {};
      DB.categories_by_mfr[mObj.id] = DB.categories_by_mfr[mObj.id] || [];
      const catId = 'custom-' + _slugStr(catName, 'cat');
      if (!DB.categories_by_mfr[mObj.id].some(c => c.url === catUrl)) {
        DB.categories_by_mfr[mObj.id].push({ id: catId, name: catName, group: grp, url: catUrl });
      }
      populateFilters();
      document.getElementById('c-mfr').value = mObj.id;
      onCloudMfrChange();
      document.getElementById('c-cat').value = catId;
      document.getElementById('sc-cat-name').value = '';
      document.getElementById('sc-cat-url').value = '';
      document.getElementById('sc-msg').textContent = `✅ '${mObj.name} / ${catName}' 등록 완료!`;
      if (getGasUrl()) {
        try { await gasPost({ action: 'save_db', db: DB }); document.getElementById('sc-msg').textContent += ' (Google Drive 저장됨)'; } catch (e) {}
      }
    }

    async function discoverCustomCatsInCloud() {
      const siteUrl = document.getElementById('sc-mfr-url').value.trim();
      if (!siteUrl) { alert('먼저 홈페이지 URL을 입력하세요.'); return; }
      if (!getGasUrl()) { alert('자동 탐색은 상단 Google Drive 브릿지 연결 후 사용할 수 있습니다. (수동 URL 입력은 연결 없이도 가능합니다)'); return; }
      document.getElementById('sc-msg').textContent = '🔍 홈페이지 분석 중...';
      try {
        const res = await gasPost({ action: 'discover_categories', site_url: siteUrl });
        if (!res.ok) throw new Error(res.error || '탐색 실패');
        cloudDiscoveredCats = res.categories || [];
        document.getElementById('sc-disc-wrap').classList.remove('hidden');
        document.getElementById('sc-disc-list').innerHTML = cloudDiscoveredCats.map((c, i) => `
          <label class="flex items-center gap-1 bg-slate-50 border rounded px-2 py-1 truncate">
            <input type="checkbox" class="sc-dchk" value="${i}" checked />
            <span class="truncate" title="${esc(c.url)}">${esc(c.name)}</span>
          </label>
        `).join('');
        document.getElementById('sc-msg').textContent = `후보 카테고리 ${cloudDiscoveredCats.length}건 발견!`;
      } catch (e) {
        document.getElementById('sc-msg').textContent = '❌ 탐색 오류: ' + e.message;
      }
    }

    async function importDiscoveredCloudCats() {
      const mfrName = document.getElementById('sc-mfr-name').value.trim();
      const mfrUrl = document.getElementById('sc-mfr-url').value.trim();
      if (!mfrName) { alert('회사명을 먼저 입력하세요.'); return; }
      let mObj = (DB.manufacturers || []).find(m => m.name === mfrName || m.id === _slugStr(mfrName, 'co'));
      if (!mObj) {
        mObj = { id: _slugStr(mfrName, 'co'), name: mfrName, site_url: mfrUrl, implemented: true, is_custom: true };
        DB.manufacturers.push(mObj);
      }
      DB.categories_by_mfr[mObj.id] = DB.categories_by_mfr[mObj.id] || [];
      let added = 0;
      document.querySelectorAll('.sc-dchk:checked').forEach(el => {
        const c = cloudDiscoveredCats[parseInt(el.value, 10)];
        if (c && !DB.categories_by_mfr[mObj.id].some(x => x.url === c.url)) {
          DB.categories_by_mfr[mObj.id].push(c);
          added++;
        }
      });
      populateFilters();
      document.getElementById('c-mfr').value = mObj.id;
      onCloudMfrChange();
      document.getElementById('sc-msg').textContent = `✅ ${added}개 카테고리 일괄 등록 완료!`;
      if (getGasUrl()) {
        try { await gasPost({ action: 'save_db', db: DB }); } catch (e) {}
      }
    }

    function mergeLocalProduct(incoming, priceOnly) {
      const today = new Date().toISOString().slice(0, 10);
      const idx = DB.products.findIndex(p => p.mfr === incoming.mfr && p.code === incoming.code);
      if (idx === -1) {
        const maxId = DB.products.reduce((a, p) => Math.max(a, Number(p.id) || 0), 0);
        incoming.id = maxId + 1;
        if (!incoming.ph) incoming.ph = [];
        if (incoming.sp || incoming.op) incoming.ph.push({ dt: today, op: incoming.op, sp: incoming.sp, nt: incoming.pnote || '' });
        DB.products.unshift(incoming);
      } else {
        const cur = DB.products[idx];
        if (incoming.op) cur.op = incoming.op;
        if (incoming.sp) cur.sp = incoming.sp;
        if (incoming.pnote) cur.pnote = incoming.pnote;
        if (!Array.isArray(cur.ph)) cur.ph = [];
        if (incoming.sp || incoming.op) {
          const pi = cur.ph.findIndex(x => x.dt === today);
          const snap = { dt: today, op: incoming.op || cur.op, sp: incoming.sp || cur.sp, nt: incoming.pnote || '' };
          if (pi >= 0) cur.ph[pi] = snap; else cur.ph.push(snap);
        }
        if (!priceOnly) {
          if (incoming.name) cur.name = incoming.name;
          if (incoming.year) cur.year = incoming.year;
          if (incoming.rel) cur.rel = incoming.rel;
          if (incoming.ks && Object.keys(incoming.ks).length) cur.ks = { ...(cur.ks || {}), ...incoming.ks };
          if (incoming.specs && Object.keys(incoming.specs).length) cur.specs = { ...(cur.specs || {}), ...incoming.specs };
          if (incoming.sg && Object.keys(incoming.sg).length) cur.sg = incoming.sg;
          if (incoming.usps && incoming.usps.length) cur.usps = incoming.usps;
          if (incoming.mans && incoming.mans.length) cur.mans = incoming.mans;
        }
      }
    }

    // ==================== UI Rendering & Filters ====================
    function populateFilters() {
      document.getElementById('snap-time').textContent = DB.generated_at || '-';
      const prods = DB.products || [];
      let totalUsps = 0, totalMans = 0, totalPh = 0;
      prods.forEach(p => {
        totalUsps += (p.usps || []).length;
        totalMans += (p.mans || []).length;
        totalPh += (p.ph || []).length;
      });
      document.getElementById('kpi-products').textContent = prods.length.toLocaleString();
      document.getElementById('kpi-usps').textContent = totalUsps.toLocaleString();
      document.getElementById('kpi-manuals').textContent = totalMans.toLocaleString();
      document.getElementById('kpi-prices').textContent = totalPh.toLocaleString();

      const mSel = document.getElementById('f-mfr');
      const cMfr = document.getElementById('c-mfr');
      const addMfr = document.getElementById('add-mfr');
      const prevFMfr = mSel.value;
      const prevCMfr = cMfr.value;

      mSel.innerHTML = '<option value="">전체 제조사 (' + prods.length + ')</option>';
      cMfr.innerHTML = '';
      addMfr.innerHTML = '';

      const mfrCounts = {};
      prods.forEach(p => mfrCounts[p.mfr] = (mfrCounts[p.mfr] || 0) + 1);
      (DB.manufacturers || []).forEach(m => {
        mSel.innerHTML += `<option value="${esc(m.id)}">${esc(m.name)} (${mfrCounts[m.id] || 0})</option>`;
        cMfr.innerHTML += `<option value="${esc(m.id)}">${esc(m.name)}</option>`;
        addMfr.innerHTML += `<option value="${esc(m.id)}">${esc(m.name)}</option>`;
      });
      if (prevFMfr) mSel.value = prevFMfr;
      if (prevCMfr) cMfr.value = prevCMfr;

      const years = [...new Set(prods.map(p => p.year).filter(Boolean))].sort().reverse();
      const ySel = document.getElementById('f-year');
      const prevY = ySel.value;
      ySel.innerHTML = '<option value="">전체 출시연도</option>' + years.map(y => `<option value="${esc(y)}">${esc(y)}년</option>`).join('');
      if (prevY) ySel.value = prevY;

      onFilterMfrChange();
      onCloudMfrChange();
    }

    function onCloudMfrChange() {
      const mfr = document.getElementById('c-mfr').value;
      const cats = (DB.categories_by_mfr || {})[mfr] || [];
      const cSel = document.getElementById('c-cat');
      cSel.innerHTML = cats.map(c => `<option value="${esc(c.id)}">${esc(c.group ? `[${c.group}] ` : '')}${esc(c.name)}</option>`).join('') || '<option value="tv">TV</option>';
    }

    function onFilterMfrChange() {
      const mfr = document.getElementById('f-mfr').value;
      const catsMap = new Map();
      (DB.products || []).forEach(p => { if (!mfr || p.mfr === mfr) catsMap.set(p.cat_id, p.cat_name); });
      const cSel = document.getElementById('f-cat');
      cSel.innerHTML = '<option value="">전체 카테고리</option>';
      catsMap.forEach((name, id) => { cSel.innerHTML += `<option value="${esc(id)}">${esc(name)}</option>`; });
      currentPage = 1;
      renderProducts();
    }

    function getFilteredProducts() {
      const mfr = document.getElementById('f-mfr').value;
      const cat = document.getElementById('f-cat').value;
      const year = document.getElementById('f-year').value;
      const sort = document.getElementById('f-sort').value;
      const q = document.getElementById('f-search').value.trim().toLowerCase();

      let list = (DB.products || []).filter(p => {
        if (mfr && p.mfr !== mfr) return false;
        if (cat && p.cat_id !== cat) return false;
        if (year && p.year !== year) return false;
        if (q) {
          const hay = (p.code + ' ' + p.name + ' ' + p.mfr_name + ' ' + p.cat_name + ' ' + JSON.stringify(p.ks) + ' ' + JSON.stringify(p.specs)).toLowerCase();
          if (!hay.includes(q)) return false;
        }
        return true;
      });
      if (sort === 'year_desc') list.sort((a, b) => (b.rel || b.year || '').localeCompare(a.rel || a.year || ''));
      else if (sort === 'price_asc') list.sort((a, b) => (a.sp || 9e12) - (b.sp || 9e12));
      else if (sort === 'price_desc') list.sort((a, b) => (b.sp || 0) - (a.sp || 0));
      else if (sort === 'code_asc') list.sort((a, b) => (a.code || '').localeCompare(b.code || ''));
      return list;
    }

    function renderProducts() {
      filteredProducts = getFilteredProducts();
      const totalPages = Math.max(1, Math.ceil(filteredProducts.length / PAGE_SIZE));
      if (currentPage > totalPages) currentPage = 1;
      document.getElementById('shown-count').textContent = filteredProducts.length.toLocaleString();
      document.getElementById('page-info').textContent = `${currentPage} / ${totalPages}`;

      const slice = filteredProducts.slice((currentPage - 1) * PAGE_SIZE, currentPage * PAGE_SIZE);
      const tbody = document.getElementById('products-tbody');
      if (slice.length === 0) {
        tbody.innerHTML = '<tr><td colspan="10" class="py-10 text-center text-slate-400">조건에 맞는 제품이 없습니다.</td></tr>';
        return;
      }

      const badgeOrder = ['화면 크기', '디스플레이 종류', '해상도', '주사율', '화질 프로세서', '스피커 출력', '운영체제', '에너지효율등급', '용량'];
      tbody.innerHTML = slice.map(p => {
        const ks = p.ks || {};
        const entries = [];
        badgeOrder.forEach(k => { if (ks[k]) entries.push([k, ks[k]]); });
        Object.entries(ks).forEach(([k, v]) => { if (k !== '출시년월' && !badgeOrder.includes(k) && entries.length < 6) entries.push([k, v]); });
        const ksHtml = entries.length > 0
          ? `<div class="flex flex-wrap gap-1 max-w-md">` + entries.slice(0, 6).map(([k, v]) =>
              `<span class="badge bg-slate-100 border border-slate-200"><strong class="text-slate-500 font-medium">${esc(k)}:</strong> <span class="text-slate-800 font-semibold">${esc(String(v).slice(0, 24))}</span></span>`
            ).join('') + `</div>`
          : '<span class="text-slate-400">-</span>';

        const specCnt = Object.keys(p.specs || {}).length;
        const checked = compareIds.has(p.id) ? 'checked' : '';
        return `
          <tr onclick="openDetail(${p.id})" class="hover:bg-blue-50/50 cursor-pointer">
            <td class="py-2 px-2 text-center" onclick="event.stopPropagation()">
              <input type="checkbox" ${checked} onchange="toggleCompare(${p.id}, this.checked)" class="rounded text-blue-600" />
            </td>
            <td class="py-2 px-3 whitespace-nowrap">
              <div class="font-bold text-slate-800">${esc(p.mfr_name)}</div>
              <div class="text-[11px] text-slate-500">${esc(p.cat_name)}</div>
            </td>
            <td class="py-2 px-3">
              <div class="flex items-center gap-2">
                ${p.img ? `<img src="${esc(p.img)}" loading="lazy" class="w-9 h-9 object-contain rounded border border-slate-100 bg-white shrink-0" />` : ''}
                <div>
                  <div class="font-bold text-blue-700">${esc(p.code)}</div>
                  <div class="text-slate-700 max-w-[210px] truncate" title="${esc(p.name)}">${esc(p.name)}</div>
                </div>
              </div>
            </td>
            <td class="py-2 px-3 whitespace-nowrap font-medium">${esc(p.rel || p.year || '-')}</td>
            <td class="py-2 px-3 text-right text-slate-500 whitespace-nowrap">${fmtWon(p.op)}</td>
            <td class="py-2 px-3 text-right font-bold text-slate-900 whitespace-nowrap">
              ${fmtWon(p.sp)}
              ${p.pnote ? `<div class="text-[10px] font-normal text-blue-600">${esc(p.pnote)}</div>` : ''}
            </td>
            <td class="py-2 px-3">${ksHtml}</td>
            <td class="py-2 px-2 text-center"><span class="px-1.5 py-0.5 rounded font-semibold ${specCnt>10?'bg-blue-100 text-blue-700':'bg-slate-100 text-slate-500'}">${specCnt}</span></td>
            <td class="py-2 px-2 text-center"><span class="px-1.5 py-0.5 rounded bg-purple-50 text-purple-700 font-semibold">${(p.usps||[]).length}</span></td>
            <td class="py-2 px-2 text-center"><span class="px-1.5 py-0.5 rounded bg-emerald-50 text-emerald-700 font-semibold">${(p.mans||[]).length}</span></td>
          </tr>
        `;
      }).join('');
    }

    function prevPage() { if (currentPage > 1) { currentPage--; renderProducts(); } }
    function nextPage() { const maxP = Math.max(1, Math.ceil(filteredProducts.length / PAGE_SIZE)); if (currentPage < maxP) { currentPage++; renderProducts(); } }

    // ==================== Detail Modal + Inline Spec Adding ("스펙 쌓기") ====================
    function openDetail(pid) {
      const p = (DB.products || []).find(x => x.id === pid);
      if (!p) return;
      document.getElementById('m-title').textContent = `${p.name || p.code} (${p.code})`;
      document.getElementById('m-sub').textContent = `${p.mfr_name} · ${p.cat_name} · 출시: ${p.rel || p.year || '-'} · 정가 ${fmtWon(p.op)} / 판매·혜택가 ${fmtWon(p.sp)}`;

      const ksCards = Object.entries(p.ks || {}).map(([k, v]) => `
        <div class="bg-white border border-blue-100 rounded-lg p-2.5">
          <div class="text-[11px] font-semibold text-blue-600">${esc(k)}</div>
          <div class="text-xs font-bold text-slate-900 mt-0.5 break-words">${esc(v)}</div>
        </div>
      `).join('');

      const phRows = (p.ph || []).map(x => `
        <tr class="border-b border-slate-100">
          <td class="py-1.5 px-3 font-semibold">${esc(x.dt)}</td>
          <td class="py-1.5 px-3 text-right">${fmtWon(x.op)}</td>
          <td class="py-1.5 px-3 text-right font-bold text-blue-700">${fmtWon(x.sp)}</td>
          <td class="py-1.5 px-3 text-slate-500">${esc(x.nt)}</td>
        </tr>
      `).join('');

      const manHtml = (p.mans || []).map(m => `
        <div class="flex items-center justify-between p-2.5 rounded-lg border border-slate-200 bg-slate-50 text-xs gap-2">
          <div>
            <div class="font-semibold text-slate-800">${esc(m.tt)}</div>
            <div class="text-slate-500">${esc(m.ft)} · ${esc(m.lg)} ${m.sz ? '· ' + (m.sz/1024).toFixed(1) + ' KB' : ''}</div>
          </div>
          <a href="${esc(m.u)}" target="_blank" class="px-3 py-1 bg-emerald-600 text-white rounded font-semibold hover:bg-emerald-700 shrink-0">열기/다운로드 ↗</a>
        </div>
      `).join('');

      const typeTag = {
        text: '<span class="px-1.5 py-0.5 rounded bg-blue-100 text-blue-700 text-[10px] font-bold">텍스트 USP</span>',
        image_ocr: '<span class="px-1.5 py-0.5 rounded bg-purple-100 text-purple-700 text-[10px] font-bold">이미지 OCR</span>',
        image_ai: '<span class="px-1.5 py-0.5 rounded bg-indigo-100 text-indigo-700 text-[10px] font-bold">이미지 AI</span>',
      };
      const uspHtml = (p.usps || []).map(u => `
        <div class="p-3 rounded-lg border border-slate-200 bg-white space-y-1">
          <div class="flex items-center gap-2">${typeTag[u.t] || ''}<span class="font-bold text-slate-900">${esc(u.h || '제품 기능')}</span></div>
          <div class="text-xs text-slate-700 whitespace-pre-line leading-relaxed">${esc(u.d)}</div>
          ${u.i ? `<a href="${esc(u.i)}" target="_blank" class="text-[11px] text-blue-600 hover:underline break-all">원본 이미지 보기 ↗</a>` : ''}
        </div>
      `).join('');

      const sgEntries = Object.entries(p.sg || {}).filter(([, kv]) => kv && Object.keys(kv).length > 0);
      const specsHtml = sgEntries.length > 0
        ? sgEntries.map(([g, kv]) => `
            <div class="border border-slate-200 rounded-lg overflow-hidden">
              <div class="px-3 py-1.5 bg-slate-100 font-bold text-slate-800 text-xs border-b">${esc(g)} (${Object.keys(kv).length})</div>
              <table class="w-full text-xs"><tbody>
                ${Object.entries(kv).map(([k, v]) => `<tr class="border-b border-slate-100 last:border-0"><th class="py-1.5 px-3 bg-slate-50 text-slate-600 font-semibold w-1/3 text-left align-top">${esc(k)}</th><td class="py-1.5 px-3 text-slate-800">${esc(v)}</td></tr>`).join('')}
              </tbody></table>
            </div>
          `).join('')
        : `<div class="border border-slate-200 rounded-lg overflow-hidden text-xs"><table class="w-full"><tbody>${
            Object.entries(p.specs || {}).map(([k, v]) => `<tr class="border-b border-slate-100"><th class="py-1.5 px-3 bg-slate-50 text-slate-600 w-1/3 text-left">${esc(k)}</th><td class="py-1.5 px-3">${esc(v)}</td></tr>`).join('') || '<tr><td class="p-3 text-slate-400">스펙 정보 없음</td></tr>'
          }</tbody></table></div>`;

      document.getElementById('m-body').innerHTML = `
        <div class="flex flex-wrap items-center justify-between gap-3 bg-blue-50/60 border border-blue-100 rounded-xl p-4">
          <div class="flex items-center gap-3">
            ${p.img ? `<img src="${esc(p.img)}" class="w-16 h-16 object-contain bg-white rounded-lg border p-1" />` : ''}
            <div class="text-xs space-y-1">
              <div><strong>모델명:</strong> ${esc(p.code)} | <strong>출시:</strong> ${esc(p.rel || p.year || '-')}</div>
              <div><strong>가격:</strong> 정가 ${fmtWon(p.op)} → <span class="text-blue-700 font-bold">${fmtWon(p.sp)}</span> ${esc(p.pnote)}</div>
            </div>
          </div>
          ${p.url ? `<a href="${esc(p.url)}" target="_blank" class="px-3.5 py-2 bg-white border border-blue-300 text-blue-700 rounded-lg text-xs font-semibold hover:bg-blue-50">공식 PDP 열기 ↗</a>` : ''}
        </div>
        ${ksCards ? `<div class="space-y-2 bg-slate-50 border border-slate-200 rounded-xl p-4"><h4 class="font-bold text-slate-900">⭐ 주요 스펙 (Key Specs)</h4><div class="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-4 gap-2">${ksCards}</div></div>` : ''}
        <div class="bg-indigo-50/50 border border-indigo-200 rounded-xl p-3.5 space-y-2 text-xs">
          <div class="font-bold text-indigo-900">✏️ 이 제품에 스펙/메모 추가 쌓기 (즉시 Google Drive 저장 가능)</div>
          <div class="flex flex-wrap gap-2">
            <input id="inline-spec-k" type="text" placeholder="항목명 (예: 패널 밝기 / 비고)" class="w-44 rounded border border-slate-300 px-2.5 py-1.5 bg-white" />
            <input id="inline-spec-v" type="text" placeholder="값 (예: 최대 2,500 니트)" class="flex-1 min-w-[160px] rounded border border-slate-300 px-2.5 py-1.5 bg-white" />
            <label class="flex items-center gap-1"><input id="inline-spec-key" type="checkbox" checked class="rounded" />주요스펙 표시</label>
            <button onclick="addSpecToProduct(${p.id})" class="px-3.5 py-1.5 bg-indigo-600 hover:bg-indigo-700 text-white rounded font-semibold">+ 스펙 추가</button>
          </div>
        </div>
        <div class="grid grid-cols-1 md:grid-cols-2 gap-5">
          <div class="space-y-2">
            <h4 class="font-bold text-slate-900">📈 날짜별 가격 변동 이력 (${(p.ph||[]).length})</h4>
            <div class="border border-slate-200 rounded-lg overflow-hidden text-xs"><table class="w-full"><thead class="bg-slate-100 text-slate-600"><tr><th class="py-1.5 px-3 text-left">날짜</th><th class="py-1.5 px-3 text-right">정가</th><th class="py-1.5 px-3 text-right">판매가</th><th class="py-1.5 px-3 text-left">비고</th></tr></thead><tbody>${phRows || '<tr><td colspan="4" class="p-3 text-center text-slate-400">가격 이력 없음</td></tr>'}</tbody></table></div>
          </div>
          <div class="space-y-2">
            <h4 class="font-bold text-slate-900">📘 제품 매뉴얼 (${(p.mans||[]).length})</h4>
            <div class="space-y-2">${manHtml || '<div class="text-xs text-slate-400">매뉴얼 정보 없음</div>'}</div>
          </div>
        </div>
        <div class="space-y-2">
          <h4 class="font-bold text-slate-900">✨ 제품 USP 및 기능 상세 (${(p.usps||[]).length}건)</h4>
          <div class="space-y-2 max-h-80 overflow-y-auto pr-1">${uspHtml || '<div class="text-xs text-slate-400">USP 정보 없음</div>'}</div>
        </div>
        <div class="space-y-2">
          <h4 class="font-bold text-slate-900">📋 전체 제품 스펙 — 카테고리별 (${Object.keys(p.specs||{}).length}개)</h4>
          <div class="space-y-3 max-h-96 overflow-y-auto pr-1">${specsHtml}</div>
        </div>
      `;
      document.getElementById('detail-modal').classList.remove('hidden');
    }

    async function addSpecToProduct(pid) {
      const p = DB.products.find(x => x.id === pid);
      const k = document.getElementById('inline-spec-k').value.trim();
      const v = document.getElementById('inline-spec-v').value.trim();
      const asKey = document.getElementById('inline-spec-key').checked;
      if (!p || !k || !v) { alert('항목명과 값을 모두 입력하세요.'); return; }
      p.specs = p.specs || {};
      p.specs[k] = v;
      p.sg = p.sg || {};
      p.sg['추가 스펙'] = p.sg['추가 스펙'] || {};
      p.sg['추가 스펙'][k] = v;
      if (asKey) { p.ks = p.ks || {}; p.ks[k] = v; }
      populateFilters();
      openDetail(pid);
      if (getGasUrl()) {
        try { await gasPost({ action: 'upsert_product', product: p }); } catch (e) {}
      }
    }

    function openAddProductModal() { document.getElementById('add-modal').classList.remove('hidden'); }

    async function submitNewProduct() {
      const mfrId = document.getElementById('add-mfr').value;
      const mObj = (DB.manufacturers || []).find(x => x.id === mfrId) || { id: mfrId, name: mfrId };
      const code = document.getElementById('add-code').value.trim();
      if (!code) { alert('모델코드를 입력하세요.'); return; }
      const specs = {};
      document.getElementById('add-specs').value.split('\n').forEach(ln => {
        if (ln.includes(':')) { const [k, ...rest] = ln.split(':'); if (k.trim() && rest.join(':').trim()) specs[k.trim()] = rest.join(':').trim(); }
      });
      const rel = document.getElementById('add-rel').value.trim();
      const price = parseInt(document.getElementById('add-price').value, 10) || null;
      const prod = {
        mfr: mObj.id, mfr_name: mObj.name, cat_id: 'custom', cat_name: document.getElementById('add-cat').value.trim() || '가전',
        code: code, name: document.getElementById('add-name').value.trim() || code,
        year: (rel.match(/20\d{2}/) || [''])[0], rel: rel, url: '', img: '',
        op: price, sp: price, pnote: price ? '수동등록' : '',
        ks: { ...specs }, sg: { '등록 스펙': { ...specs } }, specs: specs, usps: [], mans: [], ph: []
      };
      mergeLocalProduct(prod, false);
      populateFilters();
      document.getElementById('add-modal').classList.add('hidden');
      if (getGasUrl()) {
        try {
          const res = await gasPost({ action: 'upsert_product', product: prod });
          if (res.ok) alert('Google Drive에 바로 누적 저장되었습니다!');
        } catch (e) { alert('로컬 DB에 추가됨 (Drive 동기화 실패: ' + e.message + ')'); }
      }
    }

    function closeModal() { document.getElementById('detail-modal').classList.add('hidden'); }

    // ==================== Compare & Comparison Excel ====================
    function toggleCompare(pid, checked) {
      if (checked) {
        if (compareIds.size >= 5) { alert('최대 5개 제품까지 비교할 수 있습니다.'); renderProducts(); return; }
        compareIds.add(pid);
      } else compareIds.delete(pid);
      document.getElementById('cmp-cnt').textContent = compareIds.size;
    }
    function clearCompare() { compareIds.clear(); document.getElementById('cmp-cnt').textContent = 0; renderProducts(); renderCompare(); }
    function renderCompare() {
      const box = document.getElementById('compare-container');
      const items = (DB.products || []).filter(p => compareIds.has(p.id));
      if (items.length === 0) { box.innerHTML = '제품 DB 표에서 비교 체크박스를 선택해 주세요.'; return; }
      const ksKeys = [...new Set(items.flatMap(p => Object.keys(p.ks || {})))];
      box.innerHTML = `
        <table class="w-full text-xs border-collapse">
          <thead>
            <tr class="bg-slate-100 border-b">
              <th class="p-2.5 text-left w-36">항목</th>
              ${items.map(p => `<th class="p-2.5 text-left border-l"><div class="font-bold text-blue-700">${esc(p.code)}</div><div class="font-normal text-slate-600">${esc(p.name)}</div></th>`).join('')}
            </tr>
          </thead>
          <tbody class="divide-y">
            <tr><th class="p-2.5 bg-slate-50 text-left">제조사 / 카테고리</th>${items.map(p => `<td class="p-2.5 border-l">${esc(p.mfr_name)} / ${esc(p.cat_name)}</td>`).join('')}</tr>
            <tr><th class="p-2.5 bg-slate-50 text-left">출시년월</th>${items.map(p => `<td class="p-2.5 border-l font-semibold">${esc(p.rel || p.year || '-')}</td>`).join('')}</tr>
            <tr><th class="p-2.5 bg-slate-50 text-left">판매/혜택가</th>${items.map(p => `<td class="p-2.5 border-l font-bold text-blue-700">${fmtWon(p.sp)}</td>`).join('')}</tr>
            ${ksKeys.map(k => `<tr><th class="p-2.5 bg-slate-50 text-left">${esc(k)}</th>${items.map(p => `<td class="p-2.5 border-l">${esc((p.ks||{})[k] || '-')}</td>`).join('')}</tr>`).join('')}
          </tbody>
        </table>
      `;
    }

    function exportCompareExcel() {
      const items = (DB.products || []).filter(p => compareIds.has(p.id));
      if (items.length === 0) { alert('먼저 비교할 제품을 선택하세요.'); return; }
      const ksKeys = [...new Set(items.flatMap(p => Object.keys(p.ks || {})))];
      const rows = [
        { '항목': '제조사', ...Object.fromEntries(items.map(p => [p.code, p.mfr_name])) },
        { '항목': '제품명', ...Object.fromEntries(items.map(p => [p.code, p.name])) },
        { '항목': '출시년월', ...Object.fromEntries(items.map(p => [p.code, p.rel || p.year || '-'])) },
        { '항목': '판매/혜택가', ...Object.fromEntries(items.map(p => [p.code, p.sp || ''])) },
        ...ksKeys.map(k => ({ '항목': k, ...Object.fromEntries(items.map(p => [p.code, (p.ks || {})[k] || '-'])) })),
      ];
      const wb = XLSX.utils.book_new();
      XLSX.utils.book_append_sheet(wb, XLSX.utils.json_to_sheet(rows), '주요스펙_비교표');
      XLSX.writeFile(wb, `spec_comparison_${new Date().toISOString().slice(0,10)}.xlsx`);
    }

    // ==================== Full Excel & JSON I/O ====================
    function exportExcelClient() {
      const list = filteredProducts.length > 0 ? filteredProducts : (DB.products || []);
      if (list.length === 0) { alert('내보낼 제품이 없습니다.'); return; }
      const ksKeys = [...new Set(list.flatMap(p => Object.keys(p.ks || {})))];
      const sheet1 = list.map(p => {
        const row = {
          '제조사': p.mfr_name, '카테고리': p.cat_name, '모델코드': p.code, '제품명': p.name,
          '출시연도': p.year, '출시년월': p.rel, '정가(원)': p.op || '', '판매/혜택가(원)': p.sp || '', '가격비고': p.pnote,
        };
        ksKeys.forEach(k => row['[주요스펙] ' + k] = (p.ks || {})[k] || '');
        row['PDP URL'] = p.url;
        return row;
      });
      if (typeof XLSX === 'undefined') {
        const cols = Object.keys(sheet1[0]);
        const csv = '\uFEFF' + [cols.join(','), ...sheet1.map(r => cols.map(c => `"${String(r[c]??'').replace(/"/g,'""')}"`).join(','))].join('\n');
        const a = document.createElement('a'); a.href = URL.createObjectURL(new Blob([csv], { type: 'text/csv;charset=utf-8;' })); a.download = 'appliance_products.csv'; a.click();
        return;
      }
      const wb = XLSX.utils.book_new();
      XLSX.utils.book_append_sheet(wb, XLSX.utils.json_to_sheet(sheet1), '제품목록_주요스펙');
      const sheet2 = [];
      list.forEach(p => (p.usps || []).forEach((u, idx) => sheet2.push({ '제조사': p.mfr_name, '모델코드': p.code, '제품명': p.name, '순번': idx+1, '유형': u.t, '기능명': u.h, '상세설명': u.d, '이미지URL': u.i })));
      XLSX.utils.book_append_sheet(wb, XLSX.utils.json_to_sheet(sheet2.length ? sheet2 : [{'안내':'USP 없음'}]), '제품_USP_기능상세');
      const sheet3 = [];
      list.forEach(p => (p.ph || []).forEach(x => sheet3.push({ '제조사': p.mfr_name, '모델코드': p.code, '제품명': p.name, '기록일자': x.dt, '정가(원)': x.op || '', '판매/혜택가(원)': x.sp || '', '비고': x.nt })));
      XLSX.utils.book_append_sheet(wb, XLSX.utils.json_to_sheet(sheet3.length ? sheet3 : [{'안내':'가격이력 없음'}]), '가격이력_날짜별');
      const sheet4 = [];
      list.forEach(p => (p.mans || []).forEach(m => sheet4.push({ '제조사': p.mfr_name, '모델코드': p.code, '제품명': p.name, '매뉴얼제목': m.tt, '유형': m.ft, '언어': m.lg, '다운로드URL': m.u })));
      XLSX.utils.book_append_sheet(wb, XLSX.utils.json_to_sheet(sheet4.length ? sheet4 : [{'안내':'매뉴얼 없음'}]), '제품_매뉴얼');
      XLSX.writeFile(wb, `appliance_crawler_export_${new Date().toISOString().slice(0,10)}.xlsx`);
    }

    function importJsonFile(ev) {
      const f = ev.target.files[0]; if (!f) return;
      const reader = new FileReader();
      reader.onload = () => {
        try {
          const parsed = JSON.parse(reader.result);
          if (parsed.products) { DB.products = parsed.products; DB.generated_at = parsed.generated_at || 'JSON 불러옴'; populateFilters(); alert(`총 ${DB.products.length}개 제품을 불러왔습니다.`); }
        } catch (e) { alert('올바른 스냅샷 JSON 파일이 아닙니다.'); }
      };
      reader.readAsText(f);
    }

    // ==================== Secondary Optional Sync (Local / GitHub) ====================
    async function syncFromLocalServer() {
      const base = document.getElementById('local-api-url').value.trim().replace(/\/$/, '');
      const msg = document.getElementById('local-msg');
      try {
        const data = await fetch(`${base}/api/products?limit=2000`).then(r => r.json());
        DB.products = (data.items || []).map(p => ({
          id: p.id, mfr: p.manufacturer, mfr_name: p.manufacturer_name, cat_id: p.category_id, cat_name: p.category_name,
          code: p.model_code, name: p.model_name, year: p.release_year, rel: p.release_date_raw,
          url: p.pdp_url, img: p.image_url, op: p.original_price, sp: p.sale_price, pnote: p.price_note,
          ks: p.key_specs || {}, sg: p.spec_groups || {}, specs: p.specs || {}, usps: [], ph: [], mans: [], upd: p.last_updated_at
        }));
        populateFilters();
        msg.textContent = `로컬 서버에서 ${DB.products.length}개 동기화 완료`;
      } catch (e) { msg.textContent = '연결 실패: ' + e.message; }
    }

    async function triggerGithubWorkflow() {
      const repo = document.getElementById('gh-repo').value.trim();
      const token = document.getElementById('gh-token').value.trim();
      const msg = document.getElementById('gh-msg');
      if (!repo || !token) { alert('저장소와 토큰을 입력하세요.'); return; }
      localStorage.setItem('ac_gh_repo', repo); localStorage.setItem('ac_gh_token', token);
      try {
        const resp = await fetch(`https://api.github.com/repos/${repo}/actions/workflows/weekly_crawl.yml/dispatches`, {
          method: 'POST', headers: { 'Authorization': `Bearer ${token}`, 'Accept': 'application/vnd.github+json', 'Content-Type': 'application/json' },
          body: JSON.stringify({ ref: 'main', inputs: { manufacturer: document.getElementById('c-mfr').value, categories: document.getElementById('c-cat').value, mode: document.getElementById('c-mode').value } })
        });
        msg.textContent = resp.status === 204 ? 'GitHub Actions 시작됨!' : ('실패: HTTP ' + resp.status);
      } catch (e) { msg.textContent = '오류: ' + e.message; }
    }

    // ==================== Init ====================
    (async () => {
      try {
        DB = await inflateEmbeddedDb();
        document.getElementById('gas-url').value = localStorage.getItem('ac_gas_url') || '';
        document.getElementById('gh-repo').value = localStorage.getItem('ac_gh_repo') || '';
        document.getElementById('gh-token').value = localStorage.getItem('ac_gh_token') || '';
        populateFilters();
        if (getGasUrl()) {
          gasGet('ping').then(r => { if (r.ok) setDrivePill(true, `Google Drive 연결됨 (${r.folder_name})`); }).catch(() => {});
        }
      } catch (e) {
        document.getElementById('products-tbody').innerHTML = `<tr><td colspan="10" class="py-10 text-center text-rose-600">내장 DB 로드 오류: ${esc(e.message)}</td></tr>`;
      }
    })();
  </script>
</body>
</html>
"""


def build_standalone_files() -> tuple[Path, Path, Path]:
    snapshot = asyncio.run(_collect_snapshot())
    raw_json = json.dumps(snapshot, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    gz_b64 = base64.b64encode(gzip.compress(raw_json, compresslevel=9)).decode("ascii")

    gas_path = ROOT / "scripts" / "google_apps_script_bridge.gs"
    gas_code = gas_path.read_text(encoding="utf-8") if gas_path.exists() else ""
    # Escape closing script tag defensively
    gas_code_safe = gas_code.replace("</script>", "<\\/script>")

    html = (
        HTML_TEMPLATE
        .replace("__EMBEDDED_GZIP_B64__", gz_b64)
        .replace("__EMBEDDED_GAS_CODE__", gas_code_safe)
    )

    standalone_path = EXPORTS_DIR / "appliance-crawler-standalone.html"
    docs_dir = ROOT / "docs"
    docs_dir.mkdir(parents=True, exist_ok=True)
    docs_index = docs_dir / "index.html"

    standalone_path.write_text(html, encoding="utf-8")
    docs_index.write_text(html, encoding="utf-8")

    data_dir = docs_dir / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_json_path = data_dir / "appliance_db.json"
    db_json_path.write_bytes(raw_json)

    print(
        f"Standalone HTML built! raw_json={len(raw_json):,}B -> gzip_b64={len(gz_b64):,}B -> "
        f"HTML={standalone_path.stat().st_size:,}B ({standalone_path})"
    )
    return standalone_path, docs_index, db_json_path


if __name__ == "__main__":
    build_standalone_files()
