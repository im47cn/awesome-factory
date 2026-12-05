#!/usr/bin/env python3
"""decision_latency.py — 决策延迟指标（addyosmani：瓶颈在验证与「决定发不发」）。

量化「证据齐了到做决定」的延迟：issue 打上 `factory:accepted` 标签，
到其关联 PR 被合并（merged_at）或关闭（closed_at）之间的中位小时数。

口径：
  - 窗口：accepted 时间落在近 --days 天内（默认 30）的 issue 才计入；
    同一 issue 取首次打上 accepted 的时间。窗口上限 30 天——repo 级
    issues/events 只回溯 30 天，超出即 fail-closed（不静默少算）。
  - 配对：issue timeline 中 cross-referenced 的 PR，取 accepted 之后最早
    决定的一个（accepted 前就决定的 PR 不算这次决策）。
  - 有效样本：accepted 与决定时间都存在，且决定不早于 accepted（负差值剔除）。
  - 中位数：偶数个取中间两数平均；0 个有效样本返回 null。samples 只计有效配对。
  - shortcut: 只统计能在 timeline 里找到关联 PR 的 issue，手工关闭/无 PR 的不计，需要更全时改用 GraphQL
  - shortcut: 仅 GitHub（gh + GitHub REST）。Codeup 仓无数据路径 → exit 2，
    metrics 行记 decision 的 error 标记（daily-regression.sh），需要时另接 Codeup API

退出码：0 = 输出一行 JSON；2 = 取数失败（gh 非零退出 / gh 缺失 / 输出非 JSON /
窗口超限），fail-closed：不输出假数据。
用法: decision_latency.py [--days 30] [--repo owner/name]
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone

ACCEPTED_LABEL = "factory:accepted"
EVENTS_CAP = 300  # repos/{slug}/issues/events 的返回上限（GitHub REST 文档）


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
    """组装配对记录：每个 accepted issue 取 accepted 之后最早决定的关联 PR。

    accepted 之前就已决定的 PR 不是「这次 accepted 的决策」（Sourcery #6：
    先 min 再剔负差值会把有效后继 PR 一起丢掉）。
    """
    records = []
    for issue, accepted_at in sorted(accepted.items()):
        decided = [d for d in (pr_decided_at(prs[n]) for n in links.get(issue, []) if n in prs) if d]
        after = [d for d in decided if parse_ts(d) >= parse_ts(accepted_at)]
        records.append({"issue": issue, "accepted_at": accepted_at,
                        "decided_at": min(after, key=parse_ts) if after else None})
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
    try:
        r = subprocess.run(args, capture_output=True, text=True)
    except OSError as exc:  # gh 缺失（Sourcery #15）：走 fail-closed 而非裸 traceback
        raise DecisionLatencyError(f"无法执行 gh：{exc}") from exc
    if r.returncode != 0:
        raise DecisionLatencyError(f"gh api {path} 失败: {r.stderr.strip()[:200]}")
    try:
        return _json_values(r.stdout) if paginate else json.loads(r.stdout)
    except json.JSONDecodeError as exc:
        raise DecisionLatencyError(f"gh api {path} 输出非 JSON: {exc}") from exc


# 两段各以字母数字开头：挡住 ".." 开头的路径穿越段（owner/repo 不会以点开头）
_SLUG_RE = re.compile(r"^[A-Za-z0-9][\w.-]*/[A-Za-z0-9][\w.-]*$")


def resolve_slug(repo: str | None) -> str:
    if not repo:
        try:
            r = subprocess.run(
                ["gh", "repo", "view", "--json", "nameWithOwner", "-q", ".nameWithOwner"],
                capture_output=True, text=True)
        except OSError as exc:
            raise DecisionLatencyError(f"无法执行 gh：{exc}") from exc
        repo = r.stdout.strip()
        if r.returncode != 0 or not repo:
            raise DecisionLatencyError("无法确定 GitHub 仓库 slug，请传 --repo owner/name")
    # slug 进 gh api 的 URL path：形状校验挡住 `../`、`?` 之类的注入面（Sourcery #17）
    if not _SLUG_RE.match(repo):
        raise DecisionLatencyError(f"仓库 slug 形状非法：{repo!r}（应形如 owner/name）")
    return repo


def fetch_accepted(slug: str) -> dict[int, str]:
    events = _gh_api(f"repos/{slug}/issues/events", paginate=True)
    # repo 级 issues/events 只给近 30 天、最多 300 条；触顶说明窗口内事件被截断，
    # 继续算就是静默少算（Sourcery #5）——fail-closed 交上层记 error 标记
    if len(events) >= EVENTS_CAP:
        raise DecisionLatencyError(
            f"issues/events 触达端点上限（{len(events)} 条），窗口内 accepted 无法取全")
    return first_accepted_at(events)


def fetch_links(slug: str, issue: int) -> list[int]:
    return linked_pr_numbers(_gh_api(f"repos/{slug}/issues/{issue}/timeline", paginate=True))


def fetch_pr(slug: str, number: int) -> dict:
    d = _gh_api(f"repos/{slug}/pulls/{number}")
    return {"state": d.get("state"), "merged_at": d.get("merged_at"), "closed_at": d.get("closed_at")}


def collect(slug: str, now: datetime, days: int) -> dict:
    """取数 → 配对 → 汇总。先按窗口过滤 issue，再取 timeline，减少 N+1 调用。

    shortcut: 每 issue 一次 timeline、每 PR 一次 pulls，串行（Sourcery #7
    已知限制）；accepted issue 上量到百级时改 GraphQL 批量取。
    """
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
    if args.days > 30:
        ap.error("--days 上限 30（issues/events 只回溯 30 天）")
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
