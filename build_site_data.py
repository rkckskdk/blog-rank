#!/usr/bin/env python3
"""수집 결과(summary.json)를 공개 대시보드용 데이터(docs/data)로 변환합니다.

- 지점·키워드 순서와 추적 대상(블로그 ID / 글 링크)은 실행할 때마다 기존 대시보드의
  공개 API(monitor.getOverview)에서 가져옵니다. 주소는 환경변수 DASHBOARD_URL 로 받습니다.
- 회차마다 docs/data/runs/<id>.json 하나를 만들고, docs/data/index.json 에 목록을 둡니다.
- 'new' 표시는 직전 회차의 같은 키워드 1~9위에 없던 글입니다.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

KST = timezone(timedelta(hours=9))
KEEP_RUNS = 120  # 약 60일


def fetch_overview(base_url: str) -> dict[str, Any]:
    request = urllib.request.Request(
        f"{base_url.rstrip('/')}/api/trpc/monitor.getOverview",
        headers={"User-Agent": "NaverWorker/1.0"},
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        data = json.loads(response.read().decode("utf-8"))
    overview = data.get("result", {}).get("data", {})
    return overview.get("json", overview)


def canonical_post(url: str) -> str:
    try:
        u = urllib.parse.urlparse(url.strip())
    except Exception:
        return ""
    host = (u.hostname or "").lower().removeprefix("www.").removeprefix("m.")
    if host != "blog.naver.com":
        return url.strip()
    parts = [p for p in u.path.split("/") if p]
    if len(parts) == 2 and parts[1].isdigit():
        return f"https://blog.naver.com/{parts[0]}/{parts[1]}"
    qs = urllib.parse.parse_qs(u.query)
    if qs.get("blogId") and qs.get("logNo"):
        return f"https://blog.naver.com/{qs['blogId'][0]}/{qs['logNo'][0]}"
    return url.strip()


def blog_id_of(value: str) -> str:
    value = value.strip()
    if "://" in value or value.startswith("blog.naver.com"):
        u = urllib.parse.urlparse(value if "://" in value else "https://" + value)
        parts = [p for p in u.path.split("/") if p]
        qs = urllib.parse.parse_qs(u.query)
        if qs.get("blogId"):
            return qs["blogId"][0].lower()
        return parts[0].lower() if parts else ""
    return value.lstrip("@").lower()


def build_trackers(overview: dict[str, Any]) -> tuple[dict[str, str], dict[str, str]]:
    by_blog: dict[str, str] = {}
    by_post: dict[str, str] = {}
    for t in overview.get("trackers", []) or []:
        label = t.get("label") or t.get("blogName") or t.get("owner") or ""
        value = t.get("value") or ""
        if t.get("type") == "BLOG_ID":
            bid = blog_id_of(value)
            if bid:
                by_blog[bid] = label
        elif t.get("type") == "POST_URL":
            key = canonical_post(value)
            if key:
                by_post[key] = label
    return by_blog, by_post


def build_groups(overview: dict[str, Any]) -> list[dict[str, Any]]:
    matrix = overview.get("matrixByGroup", {}) or {}
    groups = sorted(overview.get("groups", []) or [], key=lambda g: (g.get("orderIndex") or 0, g["id"]))
    out = []
    for g in groups:
        data = matrix.get(str(g["id"]), {}) or {}

        def kw_list(items: list[dict[str, Any]], detail: bool) -> list[dict[str, Any]]:
            items = [k for k in items or [] if k.get("isActive", True)]
            items.sort(key=lambda k: (k.get("orderIndex") or 0, k["id"]))
            return [{"id": k["id"], "text": k["keywordText"], "detail": detail} for k in items]

        out.append(
            {
                "id": g["id"],
                "name": g["name"],
                "keywords": kw_list(data.get("keywords", []), False),
                "detailKeywords": kw_list(data.get("detailKeywords", []), True),
            }
        )
    return out


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--summary", required=True)
    parser.add_argument("--out", default="docs/data")
    parser.add_argument("--started-at", help="수집 시작 시각(ISO). 없으면 summary 의 시각을 씁니다.")
    args = parser.parse_args()

    base_url = os.environ.get("DASHBOARD_URL", "").strip()
    if not base_url:
        raise SystemExit("DASHBOARD_URL 환경변수가 필요합니다.")

    summary = json.loads(Path(args.summary).read_text())
    results = summary.get("results", [])
    if not results or summary.get("completeKeywordCount") != summary.get("keywordCount"):
        raise SystemExit("완전하지 않은 수집 결과는 게시하지 않습니다(기존 회차 유지).")

    overview = fetch_overview(base_url)
    groups = build_groups(overview)
    by_blog, by_post = build_trackers(overview)

    started = args.started_at or summary.get("collectedAt")
    started_dt = datetime.fromisoformat(started.replace("Z", "+00:00"))
    if started_dt.tzinfo is None:
        started_dt = started_dt.replace(tzinfo=timezone.utc)
    started_kst = started_dt.astimezone(KST)
    slot = started_kst.replace(minute=0, second=0, microsecond=0)
    run_id = slot.strftime("%Y%m%d-%H")

    out = Path(args.out)
    runs_dir = out / "runs"
    runs_dir.mkdir(parents=True, exist_ok=True)
    index_path = out / "index.json"
    index = json.loads(index_path.read_text()) if index_path.exists() else {"runs": []}
    index["runs"] = [r for r in index.get("runs", []) if r.get("id") != run_id]

    previous: dict[str, set[str]] = {}
    if index["runs"]:
        prev_path = runs_dir / f"{index['runs'][0]['id']}.json"
        if prev_path.exists():
            prev = json.loads(prev_path.read_text())
            previous = {k: {i["u"] for i in v} for k, v in prev.get("ranks", {}).items()}

    ranks: dict[str, list[dict[str, Any]]] = {}
    for result in results:
        key = str(result["keywordId"])
        prev_urls = previous.get(key)
        rows = []
        for item in sorted(result.get("items", []), key=lambda x: x["rank"]):
            url = canonical_post(item["postUrl"])
            blog_id = (item.get("blogId") or "").lower()
            match, label = None, ""
            if url in by_post:
                match, label = "post", by_post[url]
            elif blog_id in by_blog:
                match, label = "blog", by_blog[blog_id]
            row = {
                "r": item["rank"],
                "b": item.get("blogId") or "",
                "u": url,
                "t": item.get("title") or "",
                "d": item.get("publishedDate"),
            }
            if match:
                row["m"] = match
            if label:
                row["l"] = label
            if prev_urls is not None and url not in prev_urls:
                row["n"] = 1
            rows.append(row)
        ranks[key] = rows

    run = {
        "id": run_id,
        "slot": slot.isoformat(),
        "collectedAt": summary.get("collectedAt"),
        "groups": groups,
        "ranks": ranks,
    }
    (runs_dir / f"{run_id}.json").write_text(json.dumps(run, ensure_ascii=False, separators=(",", ":")))

    index["runs"].insert(0, {"id": run_id, "slot": slot.isoformat()})
    index["runs"].sort(key=lambda r: r["id"], reverse=True)
    for old in index["runs"][KEEP_RUNS:]:
        (runs_dir / f"{old['id']}.json").unlink(missing_ok=True)
    index["runs"] = index["runs"][:KEEP_RUNS]
    index["updatedAt"] = datetime.now(KST).isoformat()
    index_path.write_text(json.dumps(index, ensure_ascii=False, indent=1))
    print(f"게시 데이터 생성: {run_id} (키워드 {len(ranks)}개, 보관 회차 {len(index['runs'])}개)")


if __name__ == "__main__":
    main()
