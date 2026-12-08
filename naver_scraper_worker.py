#!/usr/bin/env python3
"""
Naver Blog Rank Scraper Worker for Cloud Computer

- Logs-out Chromium context로 네이버 블로그 검색 상위 1~9위를 수집합니다.
- 첫 검색에서 9개 미만을 받은 키워드는 5분 대기 후 해당 키워드만 재시도합니다.
- 정상 재시도 결과는 최초 수집 회차에 보완 저장할 수 있습니다.
- 30개 키워드마다 20~50초 무작위 쿨다운을 적용합니다.

GitHub Actions 이전 시 추가된 것(원본 동작은 그대로):
- --dry-run: 수집·검증까지만 하고 대시보드에 업로드하지 않습니다.
- --summary-file: 수집 결과 요약 JSON을 파일로 남깁니다.
"""

from __future__ import annotations

import argparse
import json
import random
import time
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any

EXPECTED_RANK_COUNT = 9
DEFAULT_RETRY_DELAY_SECONDS = 5 * 60
DEFAULT_MAX_RETRY_ATTEMPTS = 3
BLOG_RESULT_SCOPE = '#main_pack section.sp_nblog [data-meta-ssc="tab.blog.all"][data-meta-area="blg"]'
RESULT_CARD_SELECTOR = '[data-template-id="ugcItem"], .fds-ugc-tab-desk .item-list > :not(.item-divider)'
RESULT_LINK_SELECTOR = ', '.join(
    f'{BLOG_RESULT_SCOPE} {card} a[data-heatmap-target="{target}"]'
    for card in RESULT_CARD_SELECTOR.split(', ')
    for target in ('.nblg', '.imgtitlelink')
)
_diagnostic_count = 0


def fetch_tasks(server_url: str) -> list[dict[str, Any]]:
    """Read every active normal and detail keyword, including older API responses."""
    fetch_url = f"{server_url}/api/trpc/monitor.getOverview"
    request = urllib.request.Request(fetch_url, headers={"User-Agent": "NaverWorker/1.0"})
    with urllib.request.urlopen(request, timeout=30) as response:
        data = json.loads(response.read().decode("utf-8"))

    overview_data = data.get("result", {}).get("data", {})
    overview = overview_data.get("json", overview_data)
    groups = overview.get("groups", [])
    matrix = overview.get("matrixByGroup", {})

    tasks: list[dict[str, Any]] = []
    seen_keyword_ids: set[int] = set()
    for group in groups:
        group_id = group["id"]
        group_data = matrix.get(str(group_id), {})
        all_keywords = group_data.get("keywords", []) + group_data.get("detailKeywords", [])
        for keyword in all_keywords:
            if keyword.get("isActive", True) and keyword["id"] not in seen_keyword_ids:
                seen_keyword_ids.add(keyword["id"])
                tasks.append(
                    {
                        "groupId": group_id,
                        "groupName": group["name"],
                        "keywordId": keyword["id"],
                        "keywordText": keyword["keywordText"],
                    }
                )
    return tasks


def load_tasks_from_config(config_path: str) -> list[dict[str, Any]]:
    """GitHub 판 사이트: config.json 의 일반·세부 키워드를 모두 수집합니다."""
    config = json.loads(Path(config_path).read_text(encoding="utf-8"))
    tasks: list[dict[str, Any]] = []
    seen: set[int] = set()
    for group in config.get("groups", []):
        for keyword in group.get("keywords", []) + group.get("detailKeywords", []):
            if keyword["id"] in seen:
                continue
            seen.add(keyword["id"])
            tasks.append(
                {
                    "groupId": group["id"],
                    "groupName": group["name"],
                    "keywordId": keyword["id"],
                    "keywordText": keyword["text"],
                }
            )
    return tasks


def build_search_url(keyword_text: str) -> str:
    return (
        "https://search.naver.com/search.naver?ssc=tab.blog.all&sm=tab_jum&query="
        + urllib.parse.quote(keyword_text)
    )


def scrape_keyword(page: Any, task: dict[str, Any]) -> dict[str, Any]:
    """Return a result payload for exactly one keyword.

    Navigation or selector failures deliberately return zero items. The caller then
    retries only this keyword after the configured cooldown; stale DOM content is
    never reused as if it were the current query's result.
    """
    keyword_text = task["keywordText"]
    search_url = build_search_url(keyword_text)

    try:
        page.goto(search_url, wait_until="domcontentloaded", timeout=30_000)
        # An empty legacy list can exist before a new-format result is rendered.
        # Wait for actual post links, not merely the empty list container.
        page.wait_for_selector(
            RESULT_LINK_SELECTOR,
            timeout=8_000,
        )
        page.wait_for_function(
            '''({scope, cards}) => {
                const root = document.querySelector(scope);
                if (!root) return false;
                return Array.from(root.querySelectorAll(cards)).filter(card =>
                    card.querySelector('a[data-heatmap-target=".nblg"], a[data-heatmap-target=".imgtitlelink"]')
                ).length >= 9;
            }''',
            arg={'scope': BLOG_RESULT_SCOPE, 'cards': RESULT_CARD_SELECTOR},
            timeout=8_000,
        )
    except Exception as exc:
        print(f"페이지 로드 지연 또는 타임아웃: {exc}")
        save_failure_diagnostic(page, task, str(exc))
        return {
            "keywordId": task["keywordId"],
            "groupId": task["groupId"],
            "keywordText": keyword_text,
            "items": [],
        }

    try:
        items = page.evaluate(
            r"""() => {
                const limit = 9;
                function cleanBlogPostUrl(href, depth = 0) {
                    if (!href) return '';
                    try {
                        const u = new URL(href, 'https://search.naver.com/');
                        const host = u.hostname.toLowerCase().replace(/^www\./, '');
                        if (host === 'blog.naver.com' || host === 'm.blog.naver.com') {
                            const parts = u.pathname.split('/').filter(Boolean);
                            if (parts.length === 2 && /^[\w-]+$/.test(parts[0]) && /^\d+$/.test(parts[1])) {
                                return 'https://blog.naver.com/' + parts[0] + '/' + parts[1];
                            }
                            if (/^\/PostView\.naver$/i.test(u.pathname)) {
                                const id = u.searchParams.get('blogId') || '';
                                const number = u.searchParams.get('logNo') || '';
                                if (/^[\w-]+$/.test(id) && /^\d+$/.test(number)) {
                                    return 'https://blog.naver.com/' + id + '/' + number;
                                }
                            }
                            return ''; // Blog home/profile links are not ranked posts.
                        }
                        const encodedUrl = u.searchParams.get('u') || '';
                        if (encodedUrl && depth < 2 && (host === 'naver.com' || host.endsWith('.naver.com'))) {
                            return cleanBlogPostUrl(decodeURIComponent(encodedUrl), depth + 1);
                        }
                        return '';
                    } catch (error) {
                        return '';
                    }
                }

                function getBlogIdFromUrl(href) {
                    if (!href) return '';
                    try {
                        const u = new URL(href, location.href);
                        const parts = u.pathname.split('/').filter(Boolean);
                        return parts[0] || '';
                    } catch (error) {
                        return '';
                    }
                }

                function toKstDateString(date) {
                    const parts = new Intl.DateTimeFormat('en-CA', {
                        timeZone: 'Asia/Seoul', year: 'numeric', month: '2-digit', day: '2-digit'
                    }).formatToParts(date);
                    const get = (type) => parts.find(part => part.type === type)?.value || '';
                    return `${get('year')}-${get('month')}-${get('day')}`;
                }

                function parsePublishedDate(text) {
                    const source = (text || '').replace(/\s+/g, ' ').trim();
                    if (!source) return null;
                    const now = new Date();

                    let match = source.match(/(\d{4})\.\s*(\d{1,2})\.\s*(\d{1,2})\.?/);
                    if (match) return `${match[1]}-${match[2].padStart(2, '0')}-${match[3].padStart(2, '0')}`;

                    match = source.match(/(\d{1,2})\.\s*(\d{1,2})\.?/);
                    if (match) {
                        const candidate = new Date(now.getFullYear(), Number(match[1]) - 1, Number(match[2]));
                        if (candidate.getTime() > now.getTime() + 24 * 60 * 60 * 1000) candidate.setFullYear(candidate.getFullYear() - 1);
                        return toKstDateString(candidate);
                    }

                    match = source.match(/(\d+)\s*일\s*전/);
                    if (match) {
                        const date = new Date(now);
                        date.setDate(date.getDate() - Number(match[1]));
                        return toKstDateString(date);
                    }

                    match = source.match(/(\d+)\s*시간\s*전/);
                    if (match) return toKstDateString(new Date(now.getTime() - Number(match[1]) * 60 * 60 * 1000));
                    match = source.match(/(\d+)\s*분\s*전/);
                    if (match) return toKstDateString(now);
                    return null;
                }

                function extractPublishedDate(item) {
                    // New markup has no data-template-id but retains profile/date roles.
                    const candidates = [
                        ...Array.from(item.querySelectorAll('time, [data-heatmap-target$="_createdDate"], .sds-comps-profile-info-subtext')),
                        ...Array.from(item.querySelectorAll('[class*="date"], [class*="time"]')),
                    ];
                    for (const node of candidates) {
                        const result = parsePublishedDate(node.getAttribute('datetime') || node.textContent);
                        if (result) return result;
                    }
                    return null;
                }

                // querySelectorAll returns both variants in document/ranking order.
                // Scope both variants to the real blog renderer, not other modules.
                const root = document.querySelector('#main_pack section.sp_nblog [data-meta-ssc="tab.blog.all"][data-meta-area="blg"]');
                if (!root) return [];
                const items = Array.from(root.querySelectorAll(
                    '[data-template-id="ugcItem"], .fds-ugc-tab-desk .item-list > :not(.item-divider)'
                ));
                const seen = new Set();
                const rows = [];

                for (const item of items) {
                    const element = Array.from(item.querySelectorAll(
                        'a[data-heatmap-target=".nblg"], a[data-heatmap-target=".imgtitlelink"], a.title_link, a.link'
                    )).find(anchor => cleanBlogPostUrl(anchor.getAttribute('href') || ''));
                    if (!element) continue;

                    const postUrl = cleanBlogPostUrl(element.getAttribute('href') || '');
                    if (!postUrl || seen.has(postUrl)) continue;

                    const blogId = getBlogIdFromUrl(postUrl);
                    if (!blogId) continue;

                    seen.add(postUrl);
                    const titleNode = element.querySelector(':scope > span.sds-comps-text') || element;
                    rows.push({
                        rank: rows.length + 1,
                        blogId,
                        postUrl,
                        title: titleNode.textContent.replace(/새 창 열림/g, '').replace(/\s+/g, ' ').trim(),
                        publishedDate: extractPublishedDate(item),
                    });
                    if (rows.length >= limit) break;
                }
                return rows;
            }"""
        )
    except Exception as exc:
        print(f"검색 결과 추출 중 오류: {exc}")
        items = []

    if len(items) < EXPECTED_RANK_COUNT:
        save_failure_diagnostic(page, task, f"추출 결과 {len(items)}/{EXPECTED_RANK_COUNT}")

    return {
        "keywordId": task["keywordId"],
        "groupId": task["groupId"],
        "keywordText": keyword_text,
        "items": items,
    }


def save_failure_diagnostic(page: Any, task: dict[str, Any], reason: str) -> None:
    """Keep at most three HTML samples per invocation for future markup failures."""
    global _diagnostic_count
    if _diagnostic_count >= 3:
        return
    _diagnostic_count += 1
    try:
        directory = Path.home() / 'logs/naver-rank-monitor/diagnostics'
        directory.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime('%Y%m%d-%H%M%S-%f')
        stem = directory / f'failed-{stamp}-{task["keywordId"]}'
        summary = page.evaluate('''() => ({
            url: location.href, title: document.title,
            legacyCards: document.querySelectorAll('[data-template-id="ugcItem"]').length,
            newCards: document.querySelectorAll('.fds-ugc-tab-desk .item-list > :not(.item-divider)').length,
            blogLinks: document.querySelectorAll('a[href*="blog.naver.com/"]').length
        })''')
        summary.update(keyword=task['keywordText'], reason=reason)
        stem.with_suffix('.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2))
        stem.with_suffix('.html').write_text(page.content())
        print(f'[진단 자료] {stem}.json / .html')
    except Exception as exc:
        print(f'[진단 자료 저장 실패] {exc}')


def collect_results(
    tasks: list[dict[str, Any]],
    *,
    headless: bool,
    retry_delay_seconds: int,
    max_retry_attempts: int,
) -> list[dict[str, Any]]:
    from playwright.sync_api import sync_playwright

    results_by_keyword: dict[int, dict[str, Any]] = {}
    retry_tasks: list[dict[str, Any]] = []
    total_tasks = len(tasks)

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=headless)
        context = browser.new_context(
            user_agent=(
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/128.0.0.0 Safari/537.36"
            ),
            locale="ko-KR",
            viewport={"width": 1280, "height": 900},
        )
        page = context.new_page()

        for index, task in enumerate(tasks, 1):
            print(f"[{index}/{total_tasks}] '{task['keywordText']}' (군: {task['groupName']}) 검색 중...")
            result = scrape_keyword(page, task)
            results_by_keyword[task["keywordId"]] = result
            item_count = len(result["items"])
            print(f"  -> {item_count}개 순위 데이터 확보")
            if item_count < EXPECTED_RANK_COUNT:
                retry_tasks.append(task)
                print(f"  -> 누락 감지: 5분 후 재시도 대상으로 등록")

            time.sleep(random.uniform(1.5, 3.0))
            if index % 30 == 0 and index < total_tasks:
                pause_seconds = random.randint(20, 50)
                print(f"\n[안전 쿨다운] 30개 수집 완료. {pause_seconds}초 대기합니다.\n")
                time.sleep(pause_seconds)

        for attempt in range(1, max_retry_attempts + 1):
            if not retry_tasks:
                break

            if retry_delay_seconds > 0:
                print(
                    f"\n[누락 키워드 재시도 {attempt}/{max_retry_attempts}] "
                    f"{len(retry_tasks)}개 키워드가 9개 미만입니다. "
                    f"{retry_delay_seconds}초(5분) 대기 후 해당 키워드만 다시 검색합니다.\n"
                )
                time.sleep(retry_delay_seconds)
            else:
                print(
                    f"\n[누락 키워드 재시도 {attempt}/{max_retry_attempts}] "
                    f"{len(retry_tasks)}개 키워드를 즉시 재검색합니다.\n"
                )

            retry_page = context.new_page()
            still_incomplete: list[dict[str, Any]] = []
            for index, task in enumerate(retry_tasks, 1):
                print(
                    f"[재시도 {attempt}/{max_retry_attempts} · {index}/{len(retry_tasks)}] "
                    f"'{task['keywordText']}' (군: {task['groupName']}) 검색 중..."
                )
                retry_result = scrape_keyword(retry_page, task)
                retry_count = len(retry_result["items"])
                print(f"  -> 재시도 결과: {retry_count}개 순위 데이터 확보")
                if retry_count >= EXPECTED_RANK_COUNT:
                    results_by_keyword[task["keywordId"]] = retry_result
                    print("  -> 재시도 결과를 채택합니다.")
                else:
                    still_incomplete.append(task)
                    print("  -> 여전히 불완전하여 다음 재시도 대상으로 유지합니다.")
                time.sleep(random.uniform(2.0, 4.0))
                if index % 30 == 0 and index < len(retry_tasks):
                    pause_seconds = random.randint(20, 50)
                    print(f"[재시도 안전 쿨다운] 30개 검색 완료. {pause_seconds}초 대기합니다.")
                    time.sleep(pause_seconds)
            retry_page.close()
            retry_tasks = still_incomplete

        if retry_tasks:
            names = ", ".join(task["keywordText"] for task in retry_tasks)
            print(
                f"[재시도 종료] 최대 {max_retry_attempts}회 재시도 후에도 9개 미만인 키워드: {names}"
            )

        browser.close()

    return [results_by_keyword[task["keywordId"]] for task in tasks]


def validate_results(results: list[dict[str, Any]]) -> None:
    """Never promote an incomplete payload to the dashboard's latest run."""
    if not results:
        raise RuntimeError('수집 결과가 없어 업로드를 중단합니다.')
    invalid = []
    keyword_ids = set()
    for result in results:
        items = result.get('items', [])
        ranks = [item.get('rank') for item in items]
        urls = [item.get('postUrl') for item in items]
        keyword_id = result.get('keywordId')
        if (len(items) != EXPECTED_RANK_COUNT
                or any(not isinstance(rank, int) or isinstance(rank, bool) for rank in ranks)
                or set(ranks) != set(range(1, EXPECTED_RANK_COUNT + 1))
                or len(set(urls)) != EXPECTED_RANK_COUNT
                or any(not item.get('blogId') or not item.get('postUrl') for item in items)
                or keyword_id in keyword_ids):
            invalid.append(result.get('keywordText', str(keyword_id)))
        keyword_ids.add(keyword_id)
    if invalid:
        raise RuntimeError(
            f'[업로드 차단] {len(invalid)}개 키워드의 1~9위가 불완전합니다. '
            '기존 대시보드 회차는 변경하지 않습니다: ' + ', '.join(invalid)
        )


def send_results(server_url: str, results: list[dict[str, Any]], resume_run_id: int | None) -> None:
    validate_results(results)
    payload: dict[str, Any] = {
        "runDate": datetime.now().strftime("%Y-%m-%d"),
        "results": results,
    }
    if resume_run_id is not None:
        payload["resumeRunId"] = resume_run_id

    ingest_url = f"{server_url}/api/scraper/ingest"
    print(f"수집 완료. 서버에 결과 저장 요청 중... ({ingest_url})")
    request = urllib.request.Request(
        ingest_url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "User-Agent": "NaverWorker/1.0"},
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            print(f"성공적으로 서버에 기록되었습니다: {response.read().decode('utf-8')}")
    except Exception as exc:
        print(f"서버 전송 중 오류 발생: {exc}")
        raise


def write_summary(path: str, results: list[dict[str, Any]]) -> None:
    """Write a compact JSON summary (GitHub Actions 시험 운영용)."""
    complete = [r for r in results if len(r.get("items", [])) == EXPECTED_RANK_COUNT]
    summary = {
        "collectedAt": datetime.now().isoformat(),
        "keywordCount": len(results),
        "completeKeywordCount": len(complete),
        "incompleteKeywords": [r["keywordText"] for r in results if r not in complete],
        "results": results,
    }
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(summary, ensure_ascii=False, indent=2))
    print(f"[요약] 완전 수집 {len(complete)}/{len(results)}개 키워드 → {path}")


def run_scraper(
    server_url: str,
    *,
    headless: bool = True,
    max_keywords: int | None = None,
    keyword_filter: str | None = None,
    resume_run_id: int | None = None,
    retry_delay_seconds: int = DEFAULT_RETRY_DELAY_SECONDS,
    max_retry_attempts: int = DEFAULT_MAX_RETRY_ATTEMPTS,
    dry_run: bool = False,
    summary_file: str | None = None,
    config_path: str | None = None,
) -> None:
    print(f"[{datetime.now()}] 네이버 블로그 순위 수집기 시작...")
    print(f"서버 URL: {server_url}")

    try:
        tasks = load_tasks_from_config(config_path) if config_path else fetch_tasks(server_url)
    except Exception as exc:
        print(f"서버에서 키워드 목록을 가져오는데 실패했습니다: {exc}")
        raise

    if keyword_filter:
        normalized_filter = keyword_filter.strip()
        tasks = [task for task in tasks if task["keywordText"] == normalized_filter]
        if not tasks:
            raise RuntimeError(f"지정한 키워드를 활성 목록에서 찾을 수 없습니다: {normalized_filter}")

    if max_keywords is not None:
        tasks = tasks[:max_keywords]

    print(f"총 수집 대상 키워드: {len(tasks)}개")
    if not tasks:
        raise RuntimeError("수집할 키워드가 없습니다.")

    results = collect_results(
        tasks,
        headless=headless,
        retry_delay_seconds=retry_delay_seconds,
        max_retry_attempts=max(max_retry_attempts, 0),
    )

    if summary_file:
        write_summary(summary_file, results)

    if dry_run:
        validate_results(results)
        print("[시험 운영] --dry-run: 검증 통과. 대시보드에는 업로드하지 않았습니다.")
        return

    send_results(server_url, results, resume_run_id)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--server-url", default="http://localhost:3000", help="중앙 웹 모니터링 주소")
    parser.add_argument("--headed", action="store_true", help="브라우저 화면 보기")
    parser.add_argument("--limit", type=int, help="검증용 최대 수집 키워드 수")
    parser.add_argument("--keyword", help="이 키워드만 정확히 일치시켜 수집")
    parser.add_argument("--resume-run-id", type=int, help="누락 결과를 보완 저장할 기존 수집 회차 ID")
    parser.add_argument(
        "--retry-delay-seconds",
        type=int,
        default=DEFAULT_RETRY_DELAY_SECONDS,
        help="9개 미만 키워드 재시도 전 대기 시간(기본 300초)",
    )
    parser.add_argument(
        "--max-retry-attempts",
        type=int,
        default=DEFAULT_MAX_RETRY_ATTEMPTS,
        help="누락 키워드의 최대 재시도 횟수(기본 3회)",
    )
    parser.add_argument("--dry-run", action="store_true", help="수집·검증만 하고 업로드하지 않음(시험 운영용)")
    parser.add_argument("--summary-file", help="수집 결과 요약 JSON 저장 경로")
    parser.add_argument("--config", help="키워드를 서버 대신 이 config.json 에서 읽음(GitHub 판)")
    args = parser.parse_args()
    run_scraper(
        server_url=args.server_url.rstrip("/"),
        headless=not args.headed,
        max_keywords=args.limit,
        keyword_filter=args.keyword,
        resume_run_id=args.resume_run_id,
        retry_delay_seconds=max(args.retry_delay_seconds, 0),
        max_retry_attempts=max(args.max_retry_attempts, 0),
        dry_run=args.dry_run,
        summary_file=args.summary_file,
        config_path=args.config,
    )
