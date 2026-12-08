#!/usr/bin/env python3
"""기존 사이트(DASHBOARD_URL)에서 한 번만 가져오는 스크립트.

- 기존 사이트가 보여주는 최근 수집 회차(최대 10개)를 docs/data 로 옮깁니다.
- --write-config 이면 지점·키워드·블로그 아이디·체험단 글 링크를 config.json 으로 만듭니다.
"""

from __future__ import annotations

import argparse
import json
import os
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from build_site_data import canonical_post, recompute_new, slot_of, write_run


def overview(base: str, run_id: int | None = None) -> dict[str, Any]:
    url = f"{base}/api/trpc/monitor.getOverview"
    if run_id is not None:
        url += "?input=" + urllib.parse.quote(json.dumps({"json": {"runId": run_id}}))
    req = urllib.request.Request(url, headers={"User-Agent": "NaverWorker/1.0"})
    with urllib.request.urlopen(req, timeout=60) as r:
        data = json.loads(r.read().decode("utf-8"))
    d = data["result"]["data"]
    return d.get("json", d)


def groups_of(ov: dict[str, Any]) -> list[dict[str, Any]]:
    matrix = ov.get("matrixByGroup", {})
    out = []
    for g in sorted(ov.get("groups", []), key=lambda g: (g.get("orderIndex") or 0, g["id"])):
        m = matrix.get(str(g["id"]), {})

        def kws(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
            items = sorted([k for k in items or [] if k.get("isActive", True)], key=lambda k: (k.get("orderIndex") or 0, k["id"]))
            return [{"id": k["id"], "text": k["keywordText"]} for k in items]

        out.append({"id": g["id"], "name": g["name"], "keywords": kws(m.get("keywords")), "detailKeywords": kws(m.get("detailKeywords"))})
    return out


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default="docs/data")
    parser.add_argument("--config", default="config.json")
    parser.add_argument("--write-config", action="store_true")
    args = parser.parse_args()
    base = os.environ["DASHBOARD_URL"].rstrip("/")

    latest = overview(base)
    if args.write_config:
        blog_ids, post_links = [], []
        for t in latest.get("trackers", []):
            if t.get("type") == "BLOG_ID":
                blog_ids.append({"id": (t.get("value") or "").strip(), "name": t.get("blogName") or t.get("label") or "",
                                 "owner": t.get("owner") or ""})
            elif t.get("type") == "POST_URL":
                post_links.append({"url": canonical_post(t.get("value") or ""), "note": t.get("label") or t.get("notes") or ""})
        config = {"groups": groups_of(latest), "blogIds": blog_ids, "postLinks": post_links}
        Path(args.config).write_text(json.dumps(config, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        print(f"config.json: 지점 {len(config['groups'])}개, 블로그 아이디 {len(blog_ids)}개, 체험단 링크 {len(post_links)}개")

    out = Path(args.out)
    for meta in latest.get("runs", []):
        if meta.get("status") != "COMPLETED":
            continue
        ov = overview(base, meta["id"])
        if (ov.get("selectedRun") or {}).get("id") != meta["id"]:
            print(f"회차 {meta['id']} 를 불러오지 못해 건너뜁니다.")
            continue
        ranks: dict[str, list[dict[str, Any]]] = {}
        for g in ov.get("matrixByGroup", {}).values():
            for kid, items in (g.get("ranks") or {}).items():
                rows = []
                for it in sorted(items, key=lambda x: x["rank"]):
                    row: dict[str, Any] = {"r": it["rank"], "b": it.get("blogId") or "", "u": canonical_post(it.get("postUrl") or ""),
                                           "t": it.get("title") or "", "d": it.get("publishedDate")}
                    if it.get("matchedPostUrl"):
                        row["m"] = "post"
                    elif it.get("matchedBlogId"):
                        row["m"] = "blog"
                    if row.get("m") and it.get("matchedTrackerLabel"):
                        row["l"] = it["matchedTrackerLabel"]
                    rows.append(row)
                ranks[str(kid)] = rows
        slot = slot_of(meta.get("startedAt") or meta.get("finishedAt"))
        write_run(out, {"id": slot.strftime("%Y%m%d-%H"), "slot": slot.isoformat(), "collectedAt": meta.get("finishedAt"),
                        "groups": [{**g, "keywords": [{**k, "detail": False} for k in g["keywords"]],
                                    "detailKeywords": [{**k, "detail": True} for k in g["detailKeywords"]]} for g in groups_of(ov)],
                        "ranks": ranks, "source": "기존 사이트"})
        print(f"기존 회차 {meta['id']} → {slot.strftime('%Y%m%d-%H')} (키워드 {len(ranks)}개)")
    recompute_new(out)


if __name__ == "__main__":
    main()
