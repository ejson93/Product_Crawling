# GitHub 및 단일 HTML 웹앱 실행 가이드

이 패키지는 **두 가지 방식**으로 즉시 동작하도록 설계되어 있습니다.

---

## 방법 1. 단일 HTML 웹앱 파일로 바로 사용하기 (설치 불필요)

Google Drive에서 **`appliance-crawler-standalone.html`** 파일을 PC/모바일로 내려받은 뒤 브라우저(Chrome / Edge / Safari)로 **더블클릭**하세요.

- **서버 없이 단독 동작**: 현재 수집된 전체 DB(LG전자 TV 300개 + 삼성·샤오미·하이얼·메이디)와 주요 스펙, 그룹별 전체 스펙, 텍스트/이미지 OCR USP, 날짜별 가격 이력, 매뉴얼 링크가 HTML 파일 1개에 압축 내장되어 있습니다.
- **즉시 엑셀(`.xlsx`) 저장**: 상단 `📥 엑셀(.xlsx) 즉시 저장` 버튼으로 현재 필터된 결과를 4시트 엑셀 파일로 바로 내려받을 수 있습니다.
- **주요 스펙 비교**: 표 왼쪽의 비교 체크박스(최대 5개)로 모델 간 주요 스펙을 나란히 비교할 수 있습니다.
- **원격/로컬 크롤링 트리거**:
  - `🚀 원격/로컬 크롤링 실행` 탭에 아래 방법 2에서 만든 **GitHub 저장소 + Token**을 입력하면, 이 단일 HTML 파일에서 버튼 하나로 GitHub 클라우드 크롤링을 즉시 실행할 수 있습니다.
  - 로컬에서 `python run.py` 실행 중이면 `http://127.0.0.1:8000`으로 연결해 실시간 DB 동기화도 가능합니다.

---

## 방법 2. GitHub에서 매주 자동 크롤링 + 웹앱(GitHub Pages) 호스팅하기

`appliance-crawler-github-ready.zip` 압축을 풀고 본인 GitHub 저장소에 올리면 **PC를 켜두지 않아도 매주 월요일 03:00(KST) 자동으로 크롤링·가격 이력 누적·엑셀 생성·웹 대시보드 갱신**이 실행됩니다.

### 1단계: GitHub 저장소 생성 및 푸시
```bash
# 압축 해제한 폴더에서 실행
git init -b main
git add .
git commit -m "Initial commit: Appliance Crawler + GitHub Actions + Pages"
git remote add origin https://github.com/<본인아이디>/appliance-crawler.git
git push -u origin main
```

### 2단계: GitHub Pages 활성화 (웹 대시보드 주소 생성)
1. GitHub 저장소 → **Settings** → **Pages**
2. **Source**: `Deploy from a branch`
3. **Branch**: `main` / 폴더: **`/docs`** 선택 → **Save**
4. 1~2분 후 `https://<본인아이디>.github.io/appliance-crawler/` 주소로 웹앱이 열립니다!

### 3단계: GitHub Actions 권한 및 수동/주간 실행
1. GitHub 저장소 → **Settings** → **Actions** → **General** → **Workflow permissions**에서 **`Read and write permissions`** 선택 후 **Save**
2. *(선택)* 이미지 USP를 Gemini Vision AI로 분석하려면 **Settings → Secrets and variables → Actions**에 `GEMINI_API_KEY` 등록 (미등록 시 무료 Linux 한국어 Tesseract OCR 자동 사용)
3. **Actions** 탭 → **Weekly Appliance Crawler & GitHub Pages Deploy** → **Run workflow** 버튼으로 제조사(`lg`, `samsung`, `xiaomi`, `haier`, `midea`, `all`), 카테고리 ID, 모드(`price_only` / `full`)를 골라 언제든 수동 실행할 수 있습니다.
4. 매주 월요일 새벽 03:00(KST)마다 자동으로 주간 가격 업데이트 및 DB/엑셀/웹페이지 갱신이 실행됩니다.

### 4단계: 단일 HTML 파일에서 GitHub 크롤링 버튼 연동 (선택)
1. GitHub → **Settings → Developer settings → Personal access tokens (Fine-grained)**에서 해당 저장소의 **Actions: Read and write** 권한이 있는 토큰 발급
2. 단일 HTML 파일(`appliance-crawler-standalone.html` 또는 GitHub Pages 주소)의 **`🚀 원격/로컬 크롤링 실행`** 탭에 `본인아이디/appliance-crawler`와 토큰을 입력하면, 웹앱 화면에서 제조사·카테고리를 고르고 바로 클라우드 크롤링을 실행할 수 있습니다.
