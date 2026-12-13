#!/usr/bin/env python3
"""
Builds a completely self-contained single-file HTML Web App:
  - data/exports/appliance-crawler-standalone.html (double-click anywhere to open!)
  - docs/index.html (identical file ready for GitHub Pages!)
Embeds the entire SQLite DB (products, key_specs, spec_groups, USPs, dated price_history, manuals)
as gzip+base64 payload inflated natively in the browser via DecompressionStream('gzip').
Supports:
  1. Offline/Standalone browsing, filtering, Key Specs badges, Detail modal, and client-side Excel (.xlsx) export
  2. Remote GitHub Actions crawl trigger (workflow_dispatch) directly from the single HTML file
  3. Optional connection to local FastAPI backend (http://127.0.0.1:8000)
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
from app.crawlers.registry import get_crawler, list_manufacturers
from app.database import get_conn, get_dashboard_stats, init_db


async def _collect_snapshot() -> dict:
    init_db()
    mfrs = list_manufacturers()
    categories_by_mfr: dict[str, list[dict]] = {}
    for m in mfrs:
        c = get_crawler(m["id"])
        cats = []
        if c:
            try:
                # Use cached/fallback fast list without blocking on external network if offline
                cat_objs = await c.get_categories(force_refresh=False)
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
  <title>가전제품 통합 크롤러 &amp; 주간 DB (단일 HTML 웹앱)</title>
  <script src="https://cdn.tailwindcss.com"></script>
  <script src="https://cdn.sheetjs.com/xlsx-0.20.3/package/dist/xlsx.full.min.js"></script>
  <style>
    body { font-family: 'Malgun Gothic', 'Apple SD Gothic Neo', -apple-system, BlinkMacSystemFont, sans-serif; }
    .tab-active { border-bottom: 2px solid #2563eb; color: #1d4ed8; font-weight: 700; }
    .badge { display: inline-flex; align-items: center; gap: 4px; padding: 2px 6px; border-radius: 5px; font-size: 11px; }
  </style>
</head>
<body class="bg-slate-50 text-slate-800 min-h-screen">
  <!-- Header -->
  <header class="bg-white border-b border-slate-200 sticky top-0 z-30 shadow-xs">
    <div class="max-w-7xl mx-auto px-4 sm:px-6 py-3 flex flex-wrap items-center justify-between gap-3">
      <div class="flex items-center gap-3">
        <div class="w-9 h-9 rounded-lg bg-gradient-to-br from-blue-600 to-indigo-700 text-white flex items-center justify-center font-bold text-base">AC</div>
        <div>
          <h1 class="text-base sm:text-lg font-bold text-slate-900">가전제품 통합 크롤러 &amp; 주간 DB <span class="text-xs font-semibold px-2 py-0.5 rounded bg-blue-100 text-blue-700 ml-1">단일 HTML 웹앱</span></h1>
          <p class="text-xs text-slate-500">LG전자 · 삼성전자 · 하이얼 · 메이디 · 샤오미 | 스냅샷 기준: <span id="snap-time">-</span></p>
        </div>
      </div>
      <div class="flex flex-wrap items-center gap-2">
        <button onclick="exportExcelClient()" class="px-3.5 py-2 bg-emerald-600 hover:bg-emerald-700 text-white text-xs sm:text-sm font-semibold rounded-lg shadow-sm">
          📥 엑셀(.xlsx) 즉시 저장
        </button>
        <label class="px-3 py-2 bg-white hover:bg-slate-100 border border-slate-300 text-slate-700 text-xs sm:text-sm font-medium rounded-lg cursor-pointer">
          📂 JSON 불러오기
          <input type="file" accept=".json" onchange="importJsonFile(event)" class="hidden" />
        </label>
      </div>
    </div>
    <div class="max-w-7xl mx-auto px-4 sm:px-6 flex gap-6 text-sm border-t border-slate-100 overflow-x-auto">
      <button id="tab-btn-db" onclick="switchTab('db')" class="py-2.5 tab-active whitespace-nowrap">📦 수집된 제품 DB</button>
      <button id="tab-btn-crawl" onclick="switchTab('crawl')" class="py-2.5 text-slate-600 hover:text-slate-900 whitespace-nowrap">🚀 원격/로컬 크롤링 실행</button>
      <button id="tab-btn-compare" onclick="switchTab('compare')" class="py-2.5 text-slate-600 hover:text-slate-900 whitespace-nowrap">⚖️ 주요 스펙 비교 (<span id="cmp-cnt">0</span>)</button>
    </div>
  </header>

  <main class="max-w-7xl mx-auto px-4 sm:px-6 py-5 space-y-5">
    <!-- KPIs -->
    <section class="grid grid-cols-2 md:grid-cols-4 gap-3.5">
      <div class="bg-white rounded-xl p-4 border border-slate-200 shadow-xs">
        <div class="text-xs text-slate-500">수집된 총 제품</div>
        <div id="kpi-products" class="text-2xl font-bold text-slate-900 mt-1">...</div>
      </div>
      <div class="bg-white rounded-xl p-4 border border-slate-200 shadow-xs">
        <div class="text-xs text-slate-500">추출된 USP · 기능 항목</div>
        <div id="kpi-usps" class="text-2xl font-bold text-blue-700 mt-1">...</div>
      </div>
      <div class="bg-white rounded-xl p-4 border border-slate-200 shadow-xs">
        <div class="text-xs text-slate-500">매뉴얼 링크 / PDF</div>
        <div id="kpi-manuals" class="text-2xl font-bold text-emerald-700 mt-1">...</div>
      </div>
      <div class="bg-white rounded-xl p-4 border border-slate-200 shadow-xs">
        <div class="text-xs text-slate-500">날짜별 가격 이력</div>
        <div id="kpi-prices" class="text-2xl font-bold text-amber-600 mt-1">...</div>
      </div>
    </section>

    <!-- TAB 1: PRODUCT DB -->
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
        <input id="f-search" oninput="renderProducts()" type="text" placeholder="모델코드, 제품명, 주요스펙, USP 검색..." class="flex-1 min-w-[200px] rounded-lg border border-slate-300 px-3 py-1.5 text-xs sm:text-sm" />
      </div>

      <div class="bg-white rounded-xl border border-slate-200 shadow-xs overflow-hidden">
        <div class="px-4 py-2.5 bg-slate-50 border-b border-slate-200 flex flex-wrap justify-between items-center gap-2 text-xs text-slate-600">
          <span>표시 중: <strong id="shown-count" class="text-slate-900">0</strong>개 (행 클릭 시 주요스펙·그룹스펙·USP·가격이력·매뉴얼 상세 보기)</span>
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

    <!-- TAB 2: REMOTE / LOCAL CRAWL TRIGGER -->
    <section id="tab-crawl" class="hidden space-y-5">
      <div class="grid grid-cols-1 lg:grid-cols-2 gap-5">
        <!-- GitHub Actions Trigger -->
        <div class="bg-white rounded-xl border border-slate-200 p-5 space-y-4 shadow-xs">
          <div>
            <h2 class="font-bold text-slate-900 text-base">🐙 GitHub Actions 원격 크롤링 실행 (서버 불필요)</h2>
            <p class="text-xs text-slate-500 mt-1">GitHub 저장소와 Personal Access Token(`workflow` 권한)을 연결하면 이 단일 HTML 파일에서 직접 GitHub 클라우드 크롤링을 실행할 수 있습니다. (매주 월요일 자동 스케줄도 GitHub에서 동작)</p>
          </div>
          <div class="grid grid-cols-1 sm:grid-cols-2 gap-3 text-xs">
            <div>
              <label class="block font-semibold text-slate-600 mb-1">GitHub 저장소 (owner/repo)</label>
              <input id="gh-repo" type="text" placeholder="예: myid/appliance-crawler" class="w-full rounded-lg border border-slate-300 px-3 py-2" />
            </div>
            <div>
              <label class="block font-semibold text-slate-600 mb-1">GitHub Token (브라우저에만 저장)</label>
              <input id="gh-token" type="password" placeholder="ghp_... 또는 github_pat_..." class="w-full rounded-lg border border-slate-300 px-3 py-2" />
            </div>
            <div>
              <label class="block font-semibold text-slate-600 mb-1">제조사 선택</label>
              <select id="gh-mfr" onchange="onCrawlMfrChange('gh')" class="w-full rounded-lg border border-slate-300 px-3 py-2 bg-white"></select>
            </div>
            <div>
              <label class="block font-semibold text-slate-600 mb-1">크롤링 모드</label>
              <select id="gh-mode" class="w-full rounded-lg border border-slate-300 px-3 py-2 bg-white">
                <option value="price_only">주간 가격 업데이트 (초고속)</option>
                <option value="full">전체 상세 크롤링 (스펙·USP·매뉴얼)</option>
              </select>
            </div>
          </div>
          <div class="text-xs">
            <label class="block font-semibold text-slate-600 mb-1">대상 카테고리 선택 (복수 선택 가능)</label>
            <div id="gh-cats" class="max-h-40 overflow-y-auto border border-slate-200 rounded-lg p-2.5 bg-slate-50 grid grid-cols-2 sm:grid-cols-3 gap-1.5"></div>
          </div>
          <div class="flex flex-wrap items-center justify-between gap-2">
            <button onclick="saveGhConfig()" class="px-3 py-2 bg-slate-100 hover:bg-slate-200 rounded-lg text-xs font-semibold">연결 정보 저장</button>
            <button onclick="triggerGithubWorkflow()" class="px-4 py-2 bg-slate-900 hover:bg-black text-white rounded-lg text-xs font-bold">▶ GitHub Actions 크롤링 실행</button>
          </div>
          <div id="gh-msg" class="text-xs text-slate-600"></div>
        </div>

        <!-- Local FastAPI Server Connection -->
        <div class="bg-white rounded-xl border border-slate-200 p-5 space-y-4 shadow-xs">
          <div>
            <h2 class="font-bold text-slate-900 text-base">💻 로컬 크롤러 서버 연결 (선택)</h2>
            <p class="text-xs text-slate-500 mt-1">내 PC에서 <code>python run.py</code>를 실행 중이라면 이 HTML 파일에서 로컬 서버의 최신 DB를 바로 동기화하거나 크롤링을 시작할 수 있습니다.</p>
          </div>
          <div class="flex gap-2 text-xs">
            <input id="local-api-url" type="text" value="http://127.0.0.1:8000" class="flex-1 rounded-lg border border-slate-300 px-3 py-2" />
            <button onclick="syncFromLocalServer()" class="px-4 py-2 bg-blue-600 hover:bg-blue-700 text-white rounded-lg font-bold">🔄 로컬 DB 불러오기</button>
          </div>
          <div id="local-msg" class="text-xs text-slate-600"></div>
          <div class="border-t border-slate-100 pt-3 text-xs text-slate-500 space-y-1.5">
            <div class="font-bold text-slate-700">💡 팁: 완전 오프라인 단독 사용</div>
            <p>• 이 HTML 파일 자체에 <strong>전체 제품 DB, 주요 스펙, 전체 스펙, 텍스트/이미지 OCR USP, 날짜별 가격 이력, 매뉴얼 링크</strong>가 압축 내장되어 있어, 서버나 인터넷 없이도 파일을 더블클릭해 바로 검색·비교·엑셀 저장이 가능합니다.</p>
            <p>• GitHub Pages에 올려두면 매주 월요일 GitHub Actions가 자동으로 이 HTML 파일과 엑셀을 최신 DB로 갱신합니다.</p>
          </div>
        </div>
      </div>
    </section>

    <!-- TAB 3: COMPARE -->
    <section id="tab-compare" class="hidden space-y-4">
      <div class="bg-white rounded-xl border border-slate-200 p-4 shadow-xs flex justify-between items-center text-xs">
        <span>제품 DB 표에서 <strong>비교 체크박스</strong>를 최대 5개까지 선택하면 주요 스펙을 나란히 비교합니다.</span>
        <button onclick="clearCompare()" class="px-3 py-1.5 bg-slate-100 hover:bg-slate-200 rounded-lg font-semibold">비교 초기화</button>
      </div>
      <div id="compare-container" class="bg-white rounded-xl border border-slate-200 shadow-xs overflow-x-auto p-4 text-xs text-slate-500">
        비교할 제품을 선택해 주세요.
      </div>
    </section>
  </main>

  <!-- DETAIL MODAL -->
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

  <!-- Embedded Compressed DB Payload (gzip + base64) -->
  <script id="embedded-db-gzip" type="application/octet-stream">__EMBEDDED_GZIP_B64__</script>

  <script>
    let DB = null;
    let filteredProducts = [];
    let currentPage = 1;
    const PAGE_SIZE = 50;
    const compareIds = new Set();

    function esc(s) {
      return String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
    }

    function fmtWon(v) {
      if (v === null || v === undefined || v === '') return '-';
      return Number(v).toLocaleString('ko-KR') + '원';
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
      const ghMfr = document.getElementById('gh-mfr');
      mSel.innerHTML = '<option value="">전체 제조사 (' + prods.length + ')</option>';
      ghMfr.innerHTML = '<option value="all">전체 5개 제조사</option>';

      const mfrCounts = {};
      prods.forEach(p => mfrCounts[p.mfr] = (mfrCounts[p.mfr] || 0) + 1);
      (DB.manufacturers || []).forEach(m => {
        const cnt = mfrCounts[m.id] || 0;
        mSel.innerHTML += `<option value="${esc(m.id)}">${esc(m.name)} (${cnt})</option>`;
        ghMfr.innerHTML += `<option value="${esc(m.id)}">${esc(m.name)}</option>`;
      });

      const years = [...new Set(prods.map(p => p.year).filter(Boolean))].sort().reverse();
      const ySel = document.getElementById('f-year');
      ySel.innerHTML = '<option value="">전체 출시연도</option>' + years.map(y => `<option value="${esc(y)}">${esc(y)}년</option>`).join('');

      onFilterMfrChange();
      onCrawlMfrChange('gh');
    }

    function onFilterMfrChange() {
      const mfr = document.getElementById('f-mfr').value;
      const catsMap = new Map();
      (DB.products || []).forEach(p => {
        if (!mfr || p.mfr === mfr) catsMap.set(p.cat_id, p.cat_name);
      });
      const cSel = document.getElementById('f-cat');
      cSel.innerHTML = '<option value="">전체 카테고리</option>';
      catsMap.forEach((name, id) => {
        cSel.innerHTML += `<option value="${esc(id)}">${esc(name)}</option>`;
      });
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
        Object.entries(ks).forEach(([k, v]) => {
          if (k !== '출시년월' && !badgeOrder.includes(k) && entries.length < 6) entries.push([k, v]);
        });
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
    function nextPage() {
      const maxP = Math.max(1, Math.ceil(filteredProducts.length / PAGE_SIZE));
      if (currentPage < maxP) { currentPage++; renderProducts(); }
    }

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
          <div class="space-y-2 max-h-96 overflow-y-auto pr-1">${uspHtml || '<div class="text-xs text-slate-400">USP 정보 없음</div>'}</div>
        </div>
        <div class="space-y-2">
          <h4 class="font-bold text-slate-900">📋 전체 제품 스펙 — 카테고리별 (${Object.keys(p.specs||{}).length}개)</h4>
          <div class="space-y-3 max-h-[26rem] overflow-y-auto pr-1">${specsHtml}</div>
        </div>
      `;
      document.getElementById('detail-modal').classList.remove('hidden');
    }

    function closeModal() { document.getElementById('detail-modal').classList.add('hidden'); }

    // --- Compare ---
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

    // --- Client-side Excel (.xlsx) Export via SheetJS (with CSV fallback if offline) ---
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
        // Offline CSV fallback
        const cols = Object.keys(sheet1[0]);
        const csv = '\uFEFF' + [cols.join(','), ...sheet1.map(r => cols.map(c => `"${String(r[c]??'').replace(/"/g,'""')}"`).join(','))].join('\n');
        const a = document.createElement('a');
        a.href = URL.createObjectURL(new Blob([csv], { type: 'text/csv;charset=utf-8;' }));
        a.download = 'appliance_products.csv';
        a.click();
        return;
      }

      const wb = XLSX.utils.book_new();
      XLSX.utils.book_append_sheet(wb, XLSX.utils.json_to_sheet(sheet1), '제품목록_주요스펙');

      const sheet2 = [];
      list.forEach(p => (p.usps || []).forEach((u, idx) => sheet2.push({
        '제조사': p.mfr_name, '모델코드': p.code, '제품명': p.name, '순번': idx + 1, '유형': u.t, '기능명': u.h, '상세설명': u.d, '이미지URL': u.i
      })));
      XLSX.utils.book_append_sheet(wb, XLSX.utils.json_to_sheet(sheet2.length ? sheet2 : [{'안내':'USP 없음'}]), '제품_USP_기능상세');

      const sheet3 = [];
      list.forEach(p => (p.ph || []).forEach(x => sheet3.push({
        '제조사': p.mfr_name, '모델코드': p.code, '제품명': p.name, '기록일자': x.dt, '정가(원)': x.op || '', '판매/혜택가(원)': x.sp || '', '비고': x.nt
      })));
      XLSX.utils.book_append_sheet(wb, XLSX.utils.json_to_sheet(sheet3.length ? sheet3 : [{'안내':'가격이력 없음'}]), '가격이력_날짜별');

      const sheet4 = [];
      list.forEach(p => (p.mans || []).forEach(m => sheet4.push({
        '제조사': p.mfr_name, '모델코드': p.code, '제품명': p.name, '매뉴얼제목': m.tt, '유형': m.ft, '언어': m.lg, '다운로드URL': m.u
      })));
      XLSX.utils.book_append_sheet(wb, XLSX.utils.json_to_sheet(sheet4.length ? sheet4 : [{'안내':'매뉴얼 없음'}]), '제품_매뉴얼');

      XLSX.writeFile(wb, `appliance_crawler_export_${new Date().toISOString().slice(0,10)}.xlsx`);
    }

    function importJsonFile(ev) {
      const f = ev.target.files[0];
      if (!f) return;
      const reader = new FileReader();
      reader.onload = () => {
        try {
          const parsed = JSON.parse(reader.result);
          if (parsed.products) { DB = parsed; populateFilters(); alert(`총 ${DB.products.length}개 제품 데이터를 불러왔습니다.`); }
        } catch (e) { alert('올바른 스냅샷 JSON 파일이 아닙니다.'); }
      };
      reader.readAsText(f);
    }

    // --- GitHub Actions Remote Trigger ---
    function onCrawlMfrChange(prefix) {
      const mfr = document.getElementById(prefix + '-mfr').value;
      const box = document.getElementById(prefix + '-cats');
      if (mfr === 'all') {
        box.innerHTML = '<div class="col-span-full text-slate-500">전체 5개 제조사의 대표 카테고리가 실행됩니다.</div>';
        return;
      }
      const cats = (DB.categories_by_mfr || {})[mfr] || [];
      box.innerHTML = cats.map((c, idx) => `
        <label class="flex items-center gap-1.5 bg-white border border-slate-200 rounded px-2 py-1 cursor-pointer">
          <input type="checkbox" class="gh-cat-cb rounded text-blue-600" value="${esc(c.id)}" ${idx===0?'checked':''} />
          <span class="truncate" title="${esc(c.name)}">${esc(c.name)}</span>
        </label>
      `).join('') || '<div class="text-slate-400">카테고리 없음</div>';
    }

    function saveGhConfig() {
      localStorage.setItem('ac_gh_repo', document.getElementById('gh-repo').value.trim());
      localStorage.setItem('ac_gh_token', document.getElementById('gh-token').value.trim());
      document.getElementById('gh-msg').innerHTML = '<span class="text-emerald-600 font-semibold">브라우저에 GitHub 연결 정보가 저장되었습니다.</span>';
    }

    async function triggerGithubWorkflow() {
      const repo = document.getElementById('gh-repo').value.trim();
      const token = document.getElementById('gh-token').value.trim();
      if (!repo || !token) { alert('GitHub 저장소(owner/repo)와 Token을 입력하세요.'); return; }
      saveGhConfig();
      const mfr = document.getElementById('gh-mfr').value;
      const mode = document.getElementById('gh-mode').value;
      const cats = Array.from(document.querySelectorAll('.gh-cat-cb:checked')).map(x => x.value).join(',');
      const msg = document.getElementById('gh-msg');
      msg.textContent = 'GitHub Actions 워크플로 트리거 요청 중...';
      try {
        const resp = await fetch(`https://api.github.com/repos/${repo}/actions/workflows/weekly_crawl.yml/dispatches`, {
          method: 'POST',
          headers: {
            'Authorization': `Bearer ${token}`,
            'Accept': 'application/vnd.github+json',
            'Content-Type': 'application/json',
          },
          body: JSON.stringify({
            ref: 'main',
            inputs: { manufacturer: mfr, categories: cats || '*', mode: mode }
          })
        });
        if (resp.status === 204) {
          msg.innerHTML = `<span class="text-emerald-700 font-bold">✅ GitHub Actions 크롤링이 시작되었습니다!</span> <a class="underline text-blue-600" target="_blank" href="https://github.com/${esc(repo)}/actions">Actions 진행 상황 보기 ↗</a>`;
        } else {
          const err = await resp.text();
          msg.innerHTML = `<span class="text-rose-600">실패 (${resp.status}): ${esc(err.slice(0, 200))}</span>`;
        }
      } catch (e) {
        msg.innerHTML = `<span class="text-rose-600">네트워크 오류: ${esc(e.message)}</span>`;
      }
    }

    async function syncFromLocalServer() {
      const base = document.getElementById('local-api-url').value.trim().replace(/\/$/, '');
      const msg = document.getElementById('local-msg');
      msg.textContent = '로컬 서버에서 최신 DB 동기화 중...';
      try {
        const res = await fetch(`${base}/api/products?limit=2000`);
        if (!res.ok) throw new Error('HTTP ' + res.status);
        const data = await res.json();
        DB.products = (data.items || []).map(p => ({
          id: p.id, mfr: p.manufacturer, mfr_name: p.manufacturer_name, cat_id: p.category_id, cat_name: p.category_name,
          code: p.model_code, name: p.model_name, year: p.release_year, rel: p.release_date_raw,
          url: p.pdp_url, img: p.image_url, op: p.original_price, sp: p.sale_price, pnote: p.price_note,
          ks: p.key_specs || {}, sg: p.spec_groups || {}, specs: p.specs || {}, usps: [], ph: [], mans: [], upd: p.last_updated_at
        }));
        DB.generated_at = new Date().toLocaleString('ko-KR') + ' (로컬 동기화)';
        populateFilters();
        msg.innerHTML = `<span class="text-emerald-700 font-bold">✅ 로컬 서버에서 ${DB.products.length}개 제품을 동기화했습니다!</span>`;
      } catch (e) {
        msg.innerHTML = `<span class="text-rose-600">로컬 서버 연결 실패 (${esc(e.message)}). 로컬에서 python run.py가 실행 중인지 확인하세요.</span>`;
      }
    }

    (async () => {
      try {
        DB = await inflateEmbeddedDb();
        document.getElementById('gh-repo').value = localStorage.getItem('ac_gh_repo') || '';
        document.getElementById('gh-token').value = localStorage.getItem('ac_gh_token') || '';
        populateFilters();
      } catch (e) {
        document.getElementById('products-tbody').innerHTML = `<tr><td colspan="10" class="py-10 text-center text-rose-600">내장 DB 로드 오류: ${esc(e.message)}</td></tr>`;
      }
    })();
  </script>
</body>
</html>
"""


def build_standalone_files() -> tuple[Path, Path]:
    snapshot = asyncio.run(_collect_snapshot())
    raw_json = json.dumps(snapshot, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    gz_b64 = base64.b64encode(gzip.compress(raw_json, compresslevel=9)).decode("ascii")
    html = HTML_TEMPLATE.replace("__EMBEDDED_GZIP_B64__", gz_b64)

    standalone_path = EXPORTS_DIR / "appliance-crawler-standalone.html"
    docs_dir = ROOT / "docs"
    docs_dir.mkdir(parents=True, exist_ok=True)
    docs_index = docs_dir / "index.html"

    standalone_path.write_text(html, encoding="utf-8")
    docs_index.write_text(html, encoding="utf-8")

    # Also save plain JSON snapshot in docs/data for API/external reuse
    data_dir = docs_dir / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "db_snapshot.json").write_bytes(raw_json)

    print(
        f"Standalone HTML built! raw_json={len(raw_json):,}B -> gzip_b64={len(gz_b64):,}B -> "
        f"HTML={standalone_path.stat().st_size:,}B ({standalone_path} & {docs_index})"
    )
    return standalone_path, docs_index


if __name__ == "__main__":
    build_standalone_files()
