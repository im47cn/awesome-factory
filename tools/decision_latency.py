#!/usr/bin/env python3
"""decision_latency.py — 决策延迟指标（addyosmani：瓶颈在验证与「决定发不发」）。

量化「证据齐了到做决定」的延迟：issue 打上 `factory:accepted` 标签，
到其关联 PR 被合并（merged_at）或关闭（closed_at）之间的中位小时数。

口径：
  - 窗口：accepted 时间落在近 --days 天内（默认 30）的 issue 才计入；
    同一 issue 取首次打上 accepted 的时间。
  - 配对：issue timeline 中 cross-referenced 的 PR；多个 PR 取最早一个已决定的。
  - 有效样本：accepted 与决定时间都存在，且决定不早于 accepted（负差值剔除）。
  - 中位数：偶数个取中间两数平均；0 个有效样本返回 null。samples 只计有效配对。
  - shortcut: 只统计能在 timeline 里找到关联 PR 的 issue，手工关闭/无 PR 的不计，需要更全时改用 GraphQL

退出码：0 = 输出一行 JSON；2 = 取数失败（gh 非零退出 / 输出非 JSON），fail-closed：不输出假数据。
用法: decision_latency.py [--days 30] [--repo owner/name]
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone

ACCEPTED_LABEL = "factory:accepted"


class DecisionLatencyError(RuntimeError):
    """取数失败：CLI 以 exit 2 退出，不输出结果。"""


# ---------------------------------------------------------------------------
# 纯函数（输入已取好的事件 / PR 数据，零网络）
# ---------------------------------------------------------------------------

def parse_ts(s: str) -> datetime:
    """解析 ISO8601，兼容 Z 后缀；无时区按 UTC 处理。"""
    dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def decision_hours(accepted_at: str | None, decided_at: str | None) -> float | None:
    """accepted → decided 的小时数；缺任一时间或决定早于 accepted（脏数据）返回 None。"""
    if not accepted_at or not decided_at:
        return None
    delta = (parse_ts(decided_at) - parse_ts(accepted_at)).total_seconds() / 3600
    return delta if delta >= 0 else None


def median_hours(values: list[float]) -> float | None:
    """中位数：奇数取中间值，偶数取中间两数平均；空列表返回 None。"""
    if not values:
        return None
    xs = sorted(values)
    mid = len(xs) // 2
    return xs[mid] if len(xs) % 2 else (xs[mid - 1] + xs[mid]) / 2


def first_accepted_at(events: list[dict]) -> dict[int, str]:
    """repo 级 issues/events 列表 → {issue 号: 首次打上 factory:accepted 的时间}。"""
    out: dict[int, str] = {}
    for e in events:
        if e.get("event") != "labeled" or (e.get("label") or {}).get("name") != ACCEPTED_LABEL:
            continue
        num, at = (e.get("issue") or {}).get("number"), e.get("created_at")
        if num is None or not at:
            continue
        if num not in out or parse_ts(at) < parse_ts(out[num]):
            out[num] = at
    return out


def linked_pr_numbers(timeline: list[dict]) -> list[int]:
    """issue timeline 的 cross-referenced 事件 → 关联 PR 号（去重保序）。"""
    seen: list[int] = []
    for e in timeline:
        if e.get("event") != "cross-referenced":
            continue
        src = (e.get("source") or {}).get("issue") or {}
        num = src.get("number")
        if src.get("pull_request") and isinstance(num, int) and num not in seen:
            seen.append(num)
    return seen


def pr_decided_at(pr: dict) -> str | None:
    """PR 决定时间：已合并取 merged_at，已关闭取 closed_at；仍 open 返回 None。"""
    if pr.get("state") != "closed":
        return None
    return pr.get("merged_at") or pr.get("closed_at")


def pair_records(accepted: dict[int, str], links: dict[int, list[int]], prs: dict[int, dict]) -> list[dict]:
    """组装配对记录：每个 accepted issue 取其关联 PR 中最早已决定的那个。"""
    records = []
    for issue, accepted_at in sorted(accepted.items()):
        decided = [d for d in (pr_decided_at(prs[n]) for n in links.get(issue, []) if n in prs) if d]
        records.append({"issue": issue, "accepted_at": accepted_at,
                        "decided_at": min(decided, key=parse_ts) if decided else None})
    return records


def summarize(records: list[dict], now: datetime, days: int) -> dict:
    """窗口内的有效配对 → {"median_hours": X|None, "samples": n}。"""
    cutoff = now - timedelta(days=days)
    values = []
    for r in records:
        if not r.get("accepted_at") or parse_ts(r["accepted_at"]) < cutoff:
            continue
        hours = decision_hours(r["accepted_at"], r.get("decided_at"))
        if hours is not None:
            values.append(hours)
    med = median_hours(values)
    return {"median_hours": round(med, 2) if med is not None else None, "samples": len(values)}


# ---------------------------------------------------------------------------
# 网络取数（gh api，与 hosting.py label_history 同一调用形态）
# ---------------------------------------------------------------------------

def _json_values(text: str) -> list:
    """gh api --paginate 可能输出每页一段的多段 JSON；逐段解码并拍平数组。"""
    dec = json.JSONDecoder()
    text = text.strip()
    out: list = []
    i = 0
    while i < len(text):
        val, i = dec.raw_decode(text, i)
        if isinstance(val, list):
            out.extend(val)
        else:
            out.append(val)
        while i < len(text) and text[i].isspace():
            i += 1
    return out


def _gh_api(path: str, paginate: bool = False):
    args = ["gh", "api", path] + (["--paginate"] if paginate else [])
    r = subprocess.run(args, capture_output=True, text=True)
    if r.returncode != 0:
        raise DecisionLatencyError(f"gh api {path} 失败: {r.stderr.strip()[:200]}")
    try:
        return _json_values(r.stdout) if paginate else json.loads(r.stdout)
    except json.JSONDecodeError as exc:
        raise DecisionLatencyError(f"gh api {path} 输出非 JSON: {exc}") from exc


def resolve_slug(repo: str | None) -> str:
    if repo:
        return repo
    r = subprocess.run(["gh", "repo", "view", "--json", "nameWithOwner", "-q", ".nameWithOwner"],
                       capture_output=True, text=True)
    slug = r.stdout.strip()
    if r.returncode != 0 or not slug:
        raise DecisionLatencyError("无法确定 GitHub 仓库 slug，请传 --repo owner/name")
    return slug


def fetch_accepted(slug: str) -> dict[int, str]:
    return first_accepted_at(_gh_api(f"repos/{slug}/issues/events", paginate=True))


def fetch_links(slug: str, issue: int) -> list[int]:
    return linked_pr_numbers(_gh_api(f"repos/{slug}/issues/{issue}/timeline", paginate=True))


def fetch_pr(slug: str, number: int) -> dict:
    d = _gh_api(f"repos/{slug}/pulls/{number}")
    return {"state": d.get("state"), "merged_at": d.get("merged_at"), "closed_at": d.get("closed_at")}


def collect(slug: str, now: datetime, days: int) -> dict:
    """取数 → 配对 → 汇总。先按窗口过滤 issue，再取 timeline，减少 N+1 调用。"""
    cutoff = now - timedelta(days=days)
    accepted = {n: at for n, at in fetch_accepted(slug).items() if parse_ts(at) >= cutoff}
    links = {n: fetch_links(slug, n) for n in accepted}
    prs: dict[int, dict] = {}
    for numbers in links.values():
        for p in numbers:
            if p not in prs:
                prs[p] = fetch_pr(slug, p)
    return summarize(pair_records(accepted, links, prs), now, days)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="决策延迟：factory:accepted → PR 合并/关闭的中位小时数")
    ap.add_argument("--days", type=int, default=30, help="统计 accepted 落在近 N 天内的 issue（默认 30）")
    ap.add_argument("--repo", default=None, help="owner/name，缺省取当前仓")
    args = ap.parse_args(argv)
    if args.days <= 0:
        ap.error("--days 须为正整数")
    try:
        slug = resolve_slug(args.repo)
        result = collect(slug, datetime.now(timezone.utc), args.days)
    except DecisionLatencyError as exc:
        print(f"decision_latency: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
