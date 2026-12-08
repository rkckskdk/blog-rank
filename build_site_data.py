#!/usr/bin/env python3
"""수집 결과(summary.json)를 공개 페이지용 데이터(docs/data)로 바꿉니다.

- 지점·키워드 순서와 추적 대상(블로그 아이디 / 체험단 글 링크)은 저장소의 config.json 에서 읽습니다.
  (config.json 은 페이지의 '키워드 & 아이디 관리' 탭에서 편집합니다.)
- 회차마다 docs/data/runs/<id>.json 을 만들고 docs/data/index.json 에 목록을 둡니다.
- 'new' = 직전 회차의 같은 키워드 1~9위에 없던 글.
"""

from __future__ import annotations

import argparse
import json
import urllib.parse
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

KST = timezone(timedelta(hours=9))
KEEP_RUNS = 120  # 약 60일


def canonical_post(url: str) -> str:
    try:
        u = urllib.parse.urlparse((url or "").strip())
    except Exception:
        return ""
    host = (u.hostname or "").lower().removeprefix("www.").removeprefix("m.")
    if host != "blog.naver.com":
        return (url or "").strip()
    parts = [p for p in u.path.split("/") if p]
    if len(parts) == 2 and parts[1].isdigit():
        return f"https://blog.naver.com/{parts[0]}/{parts[1]}"
    qs = urllib.parse.parse_qs(u.query)
    if qs.get("blogId") and qs.get("logNo"):
        return f"https://blog.naver.com/{qs['blogId'][0]}/{qs['logNo'][0]}"
    return (url or "").strip()


def load_config(path: str | Path) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def tracker_maps(config: dict[str, Any]) -> tuple[dict[str, str], dict[str, str]]:
    by_blog: dict[str, str] = {}
    for b in config.get("blogIds", []):
        bid = (b.get("id") or "").strip().lower()
        if not bid:
            continue
        name, owner = (b.get("name") or "").strip(), (b.get("owner") or "").strip()
        by_blog[bid] = f"{name} ({owner})" if name and owner else (name or owner)
    by_post: dict[str, str] = {}
    for p in config.get("postLinks", []):
        key = canonical_post(p.get("url") or "")
        if key:
            by_post[key] = (p.get("note") or "").strip()
    return by_blog, by_post


def snapshot_groups(config: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {
            "id": g["id"],
            "name": g["name"],
            "keywords": [{"id": k["id"], "text": k["text"], "detail": False} for k in g.get("keywords", [])],
            "detailKeywords": [{"id": k["id"], "text": k["text"], "detail": True} for k in g.get("detailKeywords", [])],
        }
        for g in config.get("groups", [])
    ]


def slot_of(started: str) -> datetime:
    dt = datetime.fromisoformat(started.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(KST).replace(minute=0, second=0, microsecond=0)


def write_run(out: Path, run: dict[str, Any]) -> None:
    """회차 파일을 쓰고 index.json 을 갱신합니다."""
    runs_dir = out / "runs"
    runs_dir.mkdir(parents=True, exist_ok=True)
    (runs_dir / f"{run['id']}.json").write_text(json.dumps(run, ensure_ascii=False, separators=(",", ":")))
    index_path = out / "index.json"
    index = json.loads(index_path.read_text()) if index_path.exists() else {"runs": []}
    runs = [r for r in index.get("runs", []) if r.get("id") != run["id"]]
    runs.append({"id": run["id"], "slot": run["slot"]})
    runs.sort(key=lambda r: r["id"], reverse=True)
    for old in runs[KEEP_RUNS:]:
        (runs_dir / f"{old['id']}.json").unlink(missing_ok=True)
    index["runs"] = runs[:KEEP_RUNS]
    index["updatedAt"] = datetime.now(KST).isoformat()
    index_path.write_text(json.dumps(index, ensure_ascii=False, indent=1))


def recompute_new(out: Path) -> None:
    """모든 회차의 'new' 표시를 시간 순서대로 다시 계산합니다."""
    index = json.loads((out / "index.json").read_text())
    previous: dict[str, set[str]] | None = None
    for meta in sorted(index["runs"], key=lambda r: r["id"]):
        path = out / "runs" / f"{meta['id']}.json"
        run = json.loads(path.read_text())
        for key, rows in run["ranks"].items():
            prev_urls = previous.get(key) if previous is not None else None
            for row in rows:
                row.pop("n", None)
                if prev_urls is not None and row["u"] not in prev_urls:
                    row["n"] = 1
        path.write_text(json.dumps(run, ensure_ascii=False, separators=(",", ":")))
        previous = {k: {r["u"] for r in v} for k, v in run["ranks"].items()}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--summary", required=True)
    parser.add_argument("--config", default="config.json")
    parser.add_argument("--out", default="docs/data")
    parser.add_argument("--started-at", help="수집 시작 시각(ISO). 없으면 summary 의 시각.")
    args = parser.parse_args()

    summary = json.loads(Path(args.summary).read_text())
    results = summary.get("results", [])
    if not results or summary.get("completeKeywordCount") != summary.get("keywordCount"):
        raise SystemExit("완전하지 않은 수집 결과는 게시하지 않습니다(기존 회차 유지).")

    config = load_config(args.config)
    by_blog, by_post = tracker_maps(config)
    slot = slot_of(args.started_at or summary["collectedAt"])

    ranks: dict[str, list[dict[str, Any]]] = {}
    for result in results:
        rows = []
        for item in sorted(result.get("items", []), key=lambda x: x["rank"]):
            url = canonical_post(item["postUrl"])
            blog_id = (item.get("blogId") or "").lower()
            row: dict[str, Any] = {"r": item["rank"], "b": item.get("blogId") or "", "u": url,
                                   "t": item.get("title") or "", "d": item.get("publishedDate")}
            if url in by_post:
                row["m"] = "post"
                if by_post[url]:
                    row["l"] = by_post[url]
            elif blog_id in by_blog:
                row["m"] = "blog"
                if by_blog[blog_id]:
                    row["l"] = by_blog[blog_id]
            rows.append(row)
        ranks[str(result["keywordId"])] = rows

    out = Path(args.out)
    run = {"id": slot.strftime("%Y%m%d-%H"), "slot": slot.isoformat(), "collectedAt": summary.get("collectedAt"),
           "groups": snapshot_groups(config), "ranks": ranks}
    write_run(out, run)
    recompute_new(out)
    print(f"게시 데이터 생성: {run['id']} (키워드 {len(ranks)}개)")


if __name__ == "__main__":
    main()
