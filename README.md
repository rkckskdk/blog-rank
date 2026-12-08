# 블로그 순위 : 바디컨설팅

네이버 블로그 검색 1~9위를 하루 두 번(한국 시간 06시·18시) 수집해 공개 페이지로 보여줍니다.

- 공개 페이지: GitHub Pages (`docs/`)
- 수집: GitHub Actions (`.github/workflows/collect.yml`) → `naver_scraper_worker.py`
- 게시 데이터 생성: `build_site_data.py` → `docs/data/` (최근 약 60일 보관)
- 키워드와 추적 대상(블로그 ID·글 링크)은 기존 관리 사이트에서 관리하며, 주소는 저장소 Secrets 의 `DASHBOARD_URL` 에만 있습니다.

색상: 초록 = 추적 블로그 ID 일치, 분홍 = 추적 글 링크 일치(체험단), 흐린 글자 = 그 외. `new` = 직전 회차에 없던 글.
