# 블로그 순위 : 바디컨설팅

네이버 블로그 검색 1~9위를 하루 두 번(한국 시간 06시·18시) 수집해 공개 페이지로 보여줍니다.

- 공개 페이지: GitHub Pages (`docs/`)
- 수집: GitHub Actions (`.github/workflows/collect.yml`) → `naver_scraper_worker.py`
- 게시 데이터 생성: `build_site_data.py` → `docs/data/` (최근 약 60일 보관)
- 키워드·블로그 아이디·체험단 글 링크: `config.json` (페이지의 '키워드 & 아이디 관리' 탭에서 편집, 수정 이력 = 이 파일의 커밋 기록)
- 편집 권한: 이 저장소 Contents 쓰기 권한이 있는 GitHub 토큰을 관리 탭에 한 번 입력한 기기
- 기존 사이트에서 처음 한 번 가져오기: `import_history.py` (Actions 의 'Import from old site', 주소는 Secrets 의 `DASHBOARD_URL`)

색상: 초록 = 추적 블로그 ID 일치, 분홍 = 추적 글 링크 일치(체험단), 흐린 글자 = 그 외. `new` = 직전 회차에 없던 글.
