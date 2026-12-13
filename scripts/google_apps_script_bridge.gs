/**
 * ============================================================================
 * 가전제품 통합 크롤러 - Google Drive 직결 클라우드 브릿지 (Google Apps Script)
 * 계정: ejson93@gmail.com
 * 대상 폴더: 가전제품_크롤링_DB (ID: 1sjPwHlkL98I8pJUP4Rhj4Ml5F-vgoMYM)
 * ============================================================================
 * [1회 1분 설치 방법]
 * 1. https://script.google.com 접속 (ejson93@gmail.com 로그인) → [새 프로젝트]
 * 2. 이 파일 전체 내용을 붙여넣고 저장(Ctrl+S)
 * 3. 우측 상단 [배포] → [새 배포] → 유형: [웹 앱]
 *    - 다음 사용자 권한으로 실행: 나 (ejson93@gmail.com)
 *    - 액세스 권한이 있는 사용자: 모든 사용자
 *    → [배포] 클릭 → 권한 승인 → 발급된 웹 앱 URL(https://script.google.com/macros/s/.../exec) 복사
 * 4. appliance-crawler-standalone.html 의 [☁️ Google Drive 연동 · 크롤링] 탭에 URL 붙여넣기!
 */

const FOLDER_ID = '1sjPwHlkL98I8pJUP4Rhj4Ml5F-vgoMYM';
const DB_FILENAME = 'appliance_db.json';
const MANUALS_FOLDER_NAME = 'manuals';
const DEFAULT_UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36';

function _jsonOut(obj) {
  return ContentService
    .createTextOutput(JSON.stringify(obj))
    .setMimeType(ContentService.MimeType.JSON);
}

function doGet(e) {
  try {
    const action = (e && e.parameter && e.parameter.action) || 'ping';
    if (action === 'ping') {
      const folder = DriveApp.getFolderById(FOLDER_ID);
      return _jsonOut({
        ok: true,
        account: Session.getActiveUser().getEmail() || 'ejson93@gmail.com',
        folder_id: FOLDER_ID,
        folder_name: folder.getName(),
        time: _nowStr()
      });
    }
    if (action === 'load_db') {
      const db = _loadDbFromDrive();
      return _jsonOut({ ok: true, db: db });
    }
    if (action === 'weekly_status') {
      const triggers = ScriptApp.getProjectTriggers()
        .filter(t => t.getHandlerFunction() === 'weeklyAutoPriceUpdate')
        .map(t => t.getUniqueId());
      return _jsonOut({ ok: true, weekly_enabled: triggers.length > 0, trigger_count: triggers.length });
    }
    return _jsonOut({ ok: false, error: 'Unknown GET action: ' + action });
  } catch (err) {
    return _jsonOut({ ok: false, error: String(err) });
  }
}

function doPost(e) {
  try {
    const raw = (e && e.postData && e.postData.contents) || '{}';
    const req = JSON.parse(raw);
    const action = req.action || '';

    if (action === 'save_db') {
      const db = req.db;
      if (!db || !Array.isArray(db.products)) {
        return _jsonOut({ ok: false, error: 'Invalid db payload' });
      }
      db.generated_at = _nowStr() + ' (Google Drive 저장)';
      const fileId = _saveDbToDrive(db);
      return _jsonOut({ ok: true, file_id: fileId, product_count: db.products.length, saved_at: db.generated_at });
    }

    if (action === 'upsert_product') {
      const db = _loadDbFromDrive();
      const prod = req.product;
      if (!prod || !prod.code) return _jsonOut({ ok: false, error: 'Missing product.code' });
      _mergeProductIntoDb(db, prod, false);
      db.generated_at = _nowStr() + ' (스펙 수동/누적 저장)';
      const fileId = _saveDbToDrive(db);
      return _jsonOut({ ok: true, file_id: fileId, total_products: db.products.length, product: prod });
    }

    if (action === 'crawl') {
      const mfr = req.manufacturer || 'lg';
      const catId = req.category_id || (mfr === 'lg' ? 'CT50000025' : mfr === 'samsung' ? '34060000' : mfr === 'xiaomi' ? 'tv' : '0000000218');
      const catName = req.category_name || 'TV';
      const mode = req.mode || 'full'; // 'full' or 'price_only'
      const maxProducts = Math.min(Math.max(parseInt(req.max_products || '5', 10) || 5, 1), 30);
      const offset = Math.max(parseInt(req.offset || '0', 10) || 0, 0);
      const downloadManuals = req.download_manuals !== false;

      const crawlRes = _crawlBatch(mfr, catId, catName, mode, offset, maxProducts, downloadManuals);
      const db = _loadDbFromDrive();
      crawlRes.products.forEach(p => _mergeProductIntoDb(db, p, mode === 'price_only'));
      db.generated_at = _nowStr() + ' (Google Drive 클라우드 크롤링)';
      const fileId = _saveDbToDrive(db);

      return _jsonOut({
        ok: true,
        manufacturer: mfr,
        category_id: catId,
        mode: mode,
        offset: offset,
        fetched_count: crawlRes.products.length,
        total_available: crawlRes.total_available,
        next_offset: offset + crawlRes.products.length,
        has_more: (offset + crawlRes.products.length) < crawlRes.total_available,
        manuals_saved: crawlRes.manuals_saved,
        drive_db_file_id: fileId,
        total_db_products: db.products.length,
        products: crawlRes.products,
        logs: crawlRes.logs
      });
    }

    if (action === 'setup_weekly_trigger') {
      const enabled = req.enabled !== false;
      ScriptApp.getProjectTriggers().forEach(t => {
        if (t.getHandlerFunction() === 'weeklyAutoPriceUpdate') ScriptApp.deleteTrigger(t);
      });
      if (enabled) {
        ScriptApp.newTrigger('weeklyAutoPriceUpdate')
          .timeBased()
          .onWeekDay(ScriptApp.WeekDay.MONDAY)
          .atHour(3)
          .create();
      }
      return _jsonOut({ ok: true, weekly_enabled: enabled });
    }

    return _jsonOut({ ok: false, error: 'Unknown POST action: ' + action });
  } catch (err) {
    return _jsonOut({ ok: false, error: String(err) });
  }
}

/**
 * 매주 월요일 새벽 3시 자동 실행되는 주간 가격 업데이트 트리거 함수
 */
function weeklyAutoPriceUpdate() {
  const targets = [
    { mfr: 'lg', catId: 'CT50000025', catName: 'TV' },
    { mfr: 'samsung', catId: '34060000', catName: 'TV' },
    { mfr: 'xiaomi', catId: 'tv', catName: 'TV' }
  ];
  const db = _loadDbFromDrive();
  targets.forEach(t => {
    try {
      const res = _crawlBatch(t.mfr, t.catId, t.catName, 'price_only', 0, 300, false);
      res.products.forEach(p => _mergeProductIntoDb(db, p, true));
    } catch (e) {}
  });
  db.generated_at = _nowStr() + ' (주간 자동 가격 업데이트)';
  _saveDbToDrive(db);
}

// ==================== Google Drive DB I/O ====================

function _loadDbFromDrive() {
  const folder = DriveApp.getFolderById(FOLDER_ID);
  const files = folder.getFilesByName(DB_FILENAME);
  if (files.hasNext()) {
    const f = files.next();
    try {
      const parsed = JSON.parse(f.getBlob().getDataAsString('UTF-8'));
      if (parsed && Array.isArray(parsed.products)) return parsed;
    } catch (e) {}
  }
  return { generated_at: _nowStr(), products: [] };
}

function _saveDbToDrive(db) {
  const folder = DriveApp.getFolderById(FOLDER_ID);
  const content = JSON.stringify(db);
  const files = folder.getFilesByName(DB_FILENAME);
  if (files.hasNext()) {
    const f = files.next();
    f.setContent(content);
    return f.getId();
  } else {
    const created = folder.createFile(DB_FILENAME, content, MimeType.PLAIN_TEXT);
    return created.getId();
  }
}

function _getOrCreateSubfolder(parent, name) {
  const it = parent.getFoldersByName(name);
  return it.hasNext() ? it.next() : parent.createFolder(name);
}

function _mergeProductIntoDb(db, incoming, priceOnly) {
  const today = Utilities.formatDate(new Date(), 'Asia/Seoul', 'yyyy-MM-dd');
  const now = _nowStr();
  let idx = db.products.findIndex(p => p.mfr === incoming.mfr && p.code === incoming.code);

  if (idx === -1) {
    const maxId = db.products.reduce((acc, p) => Math.max(acc, Number(p.id) || 0), 0);
    incoming.id = maxId + 1;
    incoming.upd = now;
    if (!incoming.ph) incoming.ph = [];
    if (incoming.sp || incoming.op) {
      incoming.ph.push({ dt: today, op: incoming.op || null, sp: incoming.sp || null, nt: incoming.pnote || '' });
    }
    db.products.unshift(incoming);
    return;
  }

  const cur = db.products[idx];
  if (incoming.op) cur.op = incoming.op;
  if (incoming.sp) cur.sp = incoming.sp;
  if (incoming.pnote) cur.pnote = incoming.pnote;
  if (incoming.url) cur.url = incoming.url;
  if (incoming.img) cur.img = incoming.img;
  cur.upd = now;

  // 날짜별 가격 이력 누적 (이전 날짜 보존!)
  if (!Array.isArray(cur.ph)) cur.ph = [];
  if (incoming.sp || incoming.op) {
    const phIdx = cur.ph.findIndex(x => x.dt === today);
    const snap = { dt: today, op: incoming.op || cur.op || null, sp: incoming.sp || cur.sp || null, nt: incoming.pnote || '' };
    if (phIdx >= 0) cur.ph[phIdx] = snap;
    else cur.ph.push(snap);
  }

  if (!priceOnly) {
    if (incoming.name) cur.name = incoming.name;
    if (incoming.year) cur.year = incoming.year;
    if (incoming.rel) cur.rel = incoming.rel;
    if (incoming.cat_id) cur.cat_id = incoming.cat_id;
    if (incoming.cat_name) cur.cat_name = incoming.cat_name;
    if (incoming.ks && Object.keys(incoming.ks).length) cur.ks = Object.assign({}, cur.ks || {}, incoming.ks);
    if (incoming.specs && Object.keys(incoming.specs).length) cur.specs = Object.assign({}, cur.specs || {}, incoming.specs);
    if (incoming.sg && Object.keys(incoming.sg).length) cur.sg = incoming.sg;
    if (incoming.usps && incoming.usps.length) cur.usps = incoming.usps;
    if (incoming.mans && incoming.mans.length) cur.mans = incoming.mans;
  }
}

// ==================== Cloud Crawlers (Server-side via UrlFetchApp) ====================

function _crawlBatch(mfr, catId, catName, mode, offset, maxProducts, downloadManuals) {
  if (mfr === 'lg') return _crawlLG(catId, catName, mode, offset, maxProducts, downloadManuals);
  if (mfr === 'samsung') return _crawlSamsung(catId, catName, mode, offset, maxProducts);
  if (mfr === 'xiaomi') return _crawlXiaomi(catId, catName, mode, offset, maxProducts);
  if (mfr === 'haier') return _crawlHaier(catId, catName, mode, offset, maxProducts);
  return { products: [], total_available: 0, manuals_saved: 0, logs: ['지원되지 않는 제조사: ' + mfr] };
}

function _crawlLG(catId, catName, mode, offset, maxProducts, downloadManuals) {
  const logs = [];
  const apiUrl = 'https://apiv2.lge.co.kr/plpsvc/ajax/v1/plp/category/' + encodeURIComponent(catId) + '/model';
  const allRows = [];
  const seen = {};
  let totalExpected = 0;

  // Bypass '더보기' across pages (30 per page)
  const neededEnd = offset + maxProducts;
  for (let pg = 1; pg <= 15; pg++) {
    const payload = {
      sortType: 'sort_pick', mltpModelFilterFlag: '', cmbnDcFilterFlag: '', tomorrowDeliveryFilterFlag: '',
      spaceModelFilterFlag: '', upApplianceFilterFlag: '', highEfficiencyFilterFlag: '', empFilterType: '',
      lineupId: '', subCategoryId: '', carePromotionBadgeFilterList: [], subCategoryFilterList: [],
      colorFilterList: [], tagFilterList: [], brandFilterList: [], productFilterList: [],
      priceFilter: {}, compSetFilter: {}, page: pg, b2cYn: 'Y'
    };
    const resp = UrlFetchApp.fetch(apiUrl, {
      method: 'post',
      contentType: 'application/json',
      headers: { 'User-Agent': DEFAULT_UA, 'Origin': 'https://www.lge.co.kr', 'Referer': 'https://www.lge.co.kr/' },
      payload: JSON.stringify(payload),
      muteHttpExceptions: true
    });
    if (resp.getResponseCode() !== 200) break;
    const data = (JSON.parse(resp.getContentText()).data) || {};
    if (!totalExpected) totalExpected = Number(data.totalModelCnt || 0);
    const list = data.modelList || [];
    if (!list.length) break;
    list.forEach(m => {
      const code = String(m.modelName || m.modelId || '').trim();
      if (code && !seen[code]) { seen[code] = true; allRows.push(m); }
    });
    if (allRows.length >= neededEnd && mode === 'full') break;
    if (totalExpected && allRows.length >= totalExpected) break;
  }

  logs.push('LG전자 ' + catName + ' 목록 조회 완료 (전체 ' + (totalExpected || allRows.length) + '건 중 ' + offset + '~' + Math.min(allRows.length, neededEnd) + ' 처리)');
  const slice = allRows.slice(offset, offset + maxProducts);
  const products = [];
  let manualsSaved = 0;

  let manualsRoot = null;
  if (downloadManuals && mode !== 'price_only') {
    manualsRoot = _getOrCreateSubfolder(DriveApp.getFolderById(FOLDER_ID), MANUALS_FOLDER_NAME);
  }

  slice.forEach(m => {
    const code = String(m.modelName || m.modelId || '').trim();
    const pinfo = m.priceInfo || {};
    const orig = Number(pinfo.obsOriginalPrice || 0) || null;
    const sell = Number(pinfo.obsSellingPrice || 0) || null;
    const benefit = Number(pinfo.lastBenefitPrc || 0) || null;
    const pdpUrl = m.modelUrlPath ? ('https://www.lge.co.kr' + m.modelUrlPath) : '';
    const imgUrl = m.largeImageAddr ? (m.largeImageAddr.indexOf('http') === 0 ? m.largeImageAddr : 'https://www.lge.co.kr' + m.largeImageAddr) : '';
    const relMatch = String(m.modelReleaseDate || '').match(/(20\d{2})-(\d{2})/);
    const year = relMatch ? relMatch[1] : '';
    const rel = relMatch ? (relMatch[1] + '-' + relMatch[2]) : '';

    const prod = {
      mfr: 'lg', mfr_name: 'LG전자', cat_id: catId, cat_name: catName,
      code: code, name: _stripHtml(m.modelDisplayName || ''),
      year: year, rel: rel, url: pdpUrl, img: imgUrl,
      op: orig, sp: benefit || sell || orig, pnote: benefit ? '최대혜택가' : (sell ? '판매가' : ''),
      ks: {}, sg: {}, specs: {}, usps: [], mans: [], ph: []
    };
    if (m.subCategoryName) prod.specs['세부카테고리'] = String(m.subCategoryName);

    if (mode !== 'price_only' && pdpUrl) {
      try {
        const html = UrlFetchApp.fetch(pdpUrl, { headers: { 'User-Agent': DEFAULT_UA }, muteHttpExceptions: true }).getContentText();
        // Parse RSC JSON spec pairs: {"name":"...","value":"...","glossary":...}
        const reSpec = /\\"name\\":\\"([^"\\]{1,70})\\",\\"value\\":\\"((?:[^"\\]|\\.)*?)\\"(?:,\\"glossary\\":|\})/g;
        let sm;
        while ((sm = reSpec.exec(html)) !== null) {
          const k = _stripHtml(sm[1]);
          const v = _stripHtml(sm[2].replace(/\\u003c/g, '<').replace(/\\u003e/g, '>').replace(/\\n/g, ' '));
          if (k && v && k.length <= 55 && k !== '전체' && k !== '닫기') {
            prod.specs[k] = v;
            if (k.indexOf('출시년월') >= 0) {
              const ym = v.match(/(20\d{2})[-./년\s]*(\d{1,2})?/);
              if (ym) { prod.year = ym[1]; prod.rel = ym[2] ? (ym[1] + '-' + ('0' + ym[2]).slice(-2)) : ym[1]; }
            }
          }
        }
        prod.ks = _buildKeySpecs(prod.specs, prod.rel);
        prod.sg = { '상세 스펙': prod.specs };

        // Extract text USP headlines & alt descriptions from overview section
        const ovIdx = html.indexOf('tab-panel-overview');
        if (ovIdx > 0) {
          const ovChunk = html.slice(ovIdx, ovIdx + 120000);
          const hRe = /<h[234][^>]*>([\s\S]*?)<\/h[234]>/gi;
          let hm;
          const seenU = {};
          while ((hm = hRe.exec(ovChunk)) !== null && prod.usps.length < 30) {
            const t = _stripHtml(hm[1]);
            if (t.length >= 4 && t.length <= 120 && !seenU[t]) {
              seenU[t] = true;
              prod.usps.push({ t: 'text', h: t, d: t, i: '' });
            }
          }
          // Image alt feature descriptions
          const altRe = /alt="([^"]{12,240})"/gi;
          let am;
          while ((am = altRe.exec(ovChunk)) !== null && prod.usps.length < 50) {
            const alt = _stripHtml(am[1]);
            if (/(AI|프로세서|인증|Hz|HDR|돌비|webOS|ThinQ|부스터|업스케일|화질|사운드|게이밍)/i.test(alt) && !seenU[alt.slice(0, 40)]) {
              seenU[alt.slice(0, 40)] = true;
              prod.usps.push({ t: 'image_ocr', h: alt.slice(0, 60), d: alt, i: '' });
            }
          }
        }

        // Fetch manuals from LG Support API & save PDFs directly to Google Drive manuals/!
        if (m.modelId) {
          const supUrl = 'https://apiv2.lge.co.kr/pdpsvc/ajax/v1/models/' + encodeURIComponent(m.modelId) + '/support?category=' + encodeURIComponent(m.superCategoryId || 'CT50000024');
          const sr = UrlFetchApp.fetch(supUrl, { headers: { 'User-Agent': DEFAULT_UA }, muteHttpExceptions: true });
          if (sr.getResponseCode() === 200) {
            const sdata = (JSON.parse(sr.getContentText()).data) || {};
            (sdata.products || []).forEach(pe => {
              (pe.manuals || []).forEach(mn => {
                (mn.files || []).forEach(fl => {
                  if (!fl.url) return;
                  const ftype = String(fl.type || 'PDF').toUpperCase();
                  let driveUrl = fl.url;
                  if (downloadManuals && manualsRoot && ftype === 'PDF') {
                    try {
                      const fname = code + '_' + (mn.fileId || 'manual') + '.pdf';
                      const existing = manualsRoot.getFilesByName(fname);
                      if (existing.hasNext()) {
                        driveUrl = existing.next().getUrl();
                      } else {
                        const pdfResp = UrlFetchApp.fetch(fl.url, { headers: { 'User-Agent': DEFAULT_UA }, muteHttpExceptions: true });
                        if (pdfResp.getResponseCode() === 200 && pdfResp.getBlob().getBytes().length > 1000) {
                          const savedFile = manualsRoot.createFile(pdfResp.getBlob().setName(fname));
                          driveUrl = savedFile.getUrl();
                          manualsSaved++;
                        }
                      }
                    } catch (e) {}
                  }
                  prod.mans.push({ tt: mn.typeLabel || '사용설명서', lg: mn.language || '한글', ft: ftype, u: driveUrl, sz: 0 });
                });
              });
            });
          }
        }
      } catch (e) {
        logs.push('PDP 경고(' + code + '): ' + e);
      }
    }
    products.push(prod);
  });

  return { products: products, total_available: totalExpected || allRows.length, manuals_saved: manualsSaved, logs: logs };
}

function _crawlSamsung(catId, catName, mode, offset, maxProducts) {
  const logs = [];
  const page = Math.floor(offset / 30) + 1;
  const url = 'https://www.samsung.com/sec/cxhr/pf/goodsList?searchFilter=&dispClsfNo=' + encodeURIComponent(catId) + '&sortType=10&page=' + page + '&rows=30&ehcacheYn=Y&soldOutExceptYn=N&pfFasterUseYn=Y';
  const resp = UrlFetchApp.fetch(url, { headers: { 'User-Agent': DEFAULT_UA, 'Referer': 'https://www.samsung.com/sec/' }, muteHttpExceptions: true });
  if (resp.getResponseCode() !== 200) return { products: [], total_available: 0, manuals_saved: 0, logs: ['삼성 API 응답 오류: ' + resp.getResponseCode()] };
  const data = JSON.parse(resp.getContentText());
  const total = Number(data.count || 0);
  const startInPage = offset % 30;
  const slice = (data.products || []).slice(startInPage, startInPage + maxProducts);
  const products = [];

  slice.forEach(it => {
    const code = String(it.mdlCode || it.mdlNm || it.goodsId || '').trim();
    const name = _stripHtml(it.goodsNm || '');
    const sale = Number(it.salePrice || it.curPrice || 0) || null;
    const ym = name.match(/(202\d)/);
    const pdpUrl = it.goodsPath ? ('https://www.samsung.com' + it.goodsPath) : ('https://www.samsung.com/sec/tvs/' + (it.grpPath || '') + '/' + code + '/');
    const imgUrl = it.imgPath1 ? (it.imgPath1.indexOf('//') === 0 ? 'https:' + it.imgPath1 : it.imgPath1) : '';
    const prod = {
      mfr: 'samsung', mfr_name: '삼성전자', cat_id: catId, cat_name: catName,
      code: code, name: name, year: ym ? ym[1] : '', rel: ym ? ym[1] : '',
      url: pdpUrl, img: imgUrl, op: sale, sp: sale, pnote: sale ? '삼성닷컴 기준가' : '',
      ks: {}, sg: {}, specs: {}, usps: [], mans: [{ tt: '삼성전자 고객지원 매뉴얼', lg: '한글', ft: 'HTML', u: 'https://www.samsung.com/sec/support/model/' + code + '/', sz: 0 }], ph: []
    };

    if (mode !== 'price_only' && it.goodsId) {
      try {
        const spResp = UrlFetchApp.fetch('https://www.samsung.com/sec/xhr/goods/getGoodsSpecList', {
          method: 'post',
          payload: { goodsId: String(it.goodsId) },
          headers: { 'User-Agent': DEFAULT_UA, 'Referer': pdpUrl, 'X-Requested-With': 'XMLHttpRequest' },
          muteHttpExceptions: true
        });
        if (spResp.getResponseCode() === 200) {
          const shtml = spResp.getContentText();
          const dtdd = /<dt[^>]*>([\s\S]*?)<\/dt>\s*<dd[^>]*>([\s\S]*?)<\/dd>/gi;
          let m2;
          while ((m2 = dtdd.exec(shtml)) !== null) {
            const k = _stripHtml(m2[1]), v = _stripHtml(m2[2]);
            if (k && v && k.length <= 55) prod.specs[k] = v;
          }
          prod.ks = _buildKeySpecs(prod.specs, prod.rel);
          prod.sg = { '상세 스펙': prod.specs };
        }
      } catch (e) {}
    }
    products.push(prod);
  });

  logs.push('삼성전자 ' + catName + ' ' + products.length + '개 수집 (전체 ' + total + '건)');
  return { products: products, total_available: total, manuals_saved: 0, logs: logs };
}

function _crawlXiaomi(catId, catName, mode, offset, maxProducts) {
  const pageIdx = Math.floor(offset / 24);
  const url = 'https://go.buy.mi.com/kr/search/product-list?version=v4&cacheable=1&page_size=24&type=2&page_index=' + pageIdx + '&category_tag=' + encodeURIComponent(catId) + '&from=laptop';
  const resp = UrlFetchApp.fetch(url, { headers: { 'User-Agent': DEFAULT_UA }, muteHttpExceptions: true });
  if (resp.getResponseCode() !== 200) return { products: [], total_available: 0, manuals_saved: 0, logs: ['샤오미 API 오류'] };
  const dp = (JSON.parse(resp.getContentText()).data || {}).data_provider || {};
  const total = Number(dp.product_total_count || 0);
  const list = ((dp.data || {}).product_list || []).slice(offset % 24, (offset % 24) + maxProducts);
  const products = list.map(entry => {
    const p = entry.product || entry;
    const link = String(p.item_link || '');
    const code = (link.replace(/\/$/, '').split('/').pop() || String(p.id)).toUpperCase();
    const sp = Number(p.price_min_num || p.show_sales_price || 0) || null;
    const op = Number(p.market_price_max_num || p.show_market_price || 0) || sp;
    return {
      mfr: 'xiaomi', mfr_name: '샤오미 (Xiaomi)', cat_id: catId, cat_name: catName,
      code: code, name: _stripHtml(p.name || ''), year: '', rel: '',
      url: link, img: String(p.image || ''), op: op, sp: sp, pnote: sp ? '샤오미 공식몰' : '',
      ks: p.comb_sec_spec ? { '기본규격': String(p.comb_sec_spec) } : {},
      sg: {}, specs: p.comb_sec_spec ? { '기본규격': String(p.comb_sec_spec) } : {},
      usps: [], mans: [{ tt: '샤오미 공식 사용자 가이드', lg: '한글', ft: 'HTML', u: 'https://www.mi.com/kr/support/user-guide/', sz: 0 }], ph: []
    };
  });
  return { products: products, total_available: total, manuals_saved: 0, logs: ['샤오미 ' + catName + ' ' + products.length + '개 수집'] };
}

function _crawlHaier(catId, catName, mode, offset, maxProducts) {
  const resp = UrlFetchApp.fetch('https://www.haier.co.kr/', { headers: { 'User-Agent': DEFAULT_UA }, muteHttpExceptions: true });
  const html = resp.getContentText();
  const re = /href="([^"]*board_detail\.asp[^"]*bd_num=(\d+)[^"]*)"[^>]*>([\s\S]*?)<\/a>/gi;
  const found = [];
  const seen = {};
  let m;
  while ((m = re.exec(html)) !== null) {
    const href = m[1], bd = m[2], txt = _stripHtml(m[3]);
    if (seen[bd] || !txt) continue;
    if (catId !== '0000000217' && href.indexOf('scrID=' + catId) === -1) continue;
    seen[bd] = true;
    const cm = txt.match(/\b([A-Z]{2,5}\d{2,4}[A-Z0-9-]{1,8})\b/);
    const pm = txt.match(/([\d,]{4,})\s*원/);
    const price = pm ? parseInt(pm[1].replace(/,/g, ''), 10) : null;
    found.push({
      mfr: 'haier', mfr_name: '하이얼 (Haier)', cat_id: catId, cat_name: catName,
      code: cm ? cm[1] : ('HAIER_' + bd.slice(-6)), name: txt, year: '', rel: '',
      url: href.indexOf('http') === 0 ? href : ('https://www.haier.co.kr' + href),
      img: '', op: price, sp: price, pnote: price ? '하이얼코리아 공식가' : '',
      ks: {}, sg: {}, specs: {}, usps: [],
      mans: [{ tt: '하이얼코리아 제품 설명서 자료실', lg: '한글', ft: 'HTML', u: 'https://www.haier.co.kr/board/board_manual/board_list.asp?scrID=0000000231', sz: 0 }], ph: []
    });
  }
  const slice = found.slice(offset, offset + maxProducts);
  return { products: slice, total_available: found.length, manuals_saved: 0, logs: ['하이얼 ' + catName + ' ' + slice.length + '개 수집'] };
}

function _buildKeySpecs(specs, rel) {
  const rules = [
    ['화면 크기', ['화면 사이즈 (베젤 미포함)', '화면 사이즈', '화면크기']],
    ['디스플레이 종류', ['디스플레이 종류', '디스플레이 유형', '패널 종류']],
    ['해상도', ['해상도']],
    ['주사율', ['주사율']],
    ['화질 프로세서', ['화질 프로세서', '화질엔진', 'AI 프로세서', '프로세서']],
    ['HDR', ['HDR (High Dynamic Range)', 'HDR 10+', 'HDR']],
    ['스피커 출력', ['스피커 출력', '사운드출력(RMS)', '오디오 출력']],
    ['스피커 채널', ['스피커 채널', '스피커 시스템']],
    ['운영체제', ['운영체제', '운영 체제']],
    ['에너지효율등급', ['에너지소비효율등급', '소비효율등급']],
    ['소비전력', ['소비전력 (W)', '소비전력']],
    ['용량', ['전체 용량', '세탁 용량', '냉방면적', '용량']],
    ['출시년월', ['동일 모델의 출시년월', '동일모델의 출시년월', '출시년월']]
  ];
  const ks = {};
  rules.forEach(pair => {
    const label = pair[0], cands = pair[1];
    let val = '';
    for (let i = 0; i < cands.length && !val; i++) {
      if (specs[cands[i]]) val = specs[cands[i]];
      else {
        Object.keys(specs).some(k => { if (k.indexOf(cands[i]) >= 0 && specs[k]) { val = specs[k]; return true; } return false; });
      }
    }
    if (!val && label === '출시년월' && rel) val = rel;
    if (val) ks[label] = val;
  });
  return ks;
}

function _stripHtml(s) {
  return String(s || '').replace(/<[^>]+>/g, ' ').replace(/&nbsp;/g, ' ').replace(/&amp;/g, '&').replace(/\s+/g, ' ').trim();
}

function _nowStr() {
  return Utilities.formatDate(new Date(), 'Asia/Seoul', 'yyyy-MM-dd HH:mm:ss');
}
