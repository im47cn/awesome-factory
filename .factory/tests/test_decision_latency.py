"""decision_latency 决策延迟指标测试（纯函数直测 + monkeypatch 替代 gh，零网络）。

口径见 tools/decision_latency.py 文件头：accepted 时间 → 关联 PR 合并/关闭时间的中位小时数。
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

import decision_latency as dl  # noqa: E402

NOW = datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc)


def _labeled(issue: int, at: str, name: str = "factory:accepted") -> dict:
    return {"event": "labeled", "label": {"name": name}, "issue": {"number": issue}, "created_at": at}


def _xref(pr: int, is_pr: bool = True) -> dict:
    src = {"number": pr, "pull_request": {"url": "x"}} if is_pr else {"number": pr}
    return {"event": "cross-referenced", "source": {"type": "issue", "issue": src}}


# --- 时间解析 / 单样本 -------------------------------------------------------

def test_parse_ts_accepts_z_suffix():
    assert dl.parse_ts("2026-11-20T08:00:00Z") == datetime(2026, 11, 20, 8, 0, tzinfo=timezone.utc)


def test_parse_ts_naive_treated_as_utc():
    assert dl.parse_ts("2026-11-20T08:00:00") == datetime(2026, 11, 20, 8, 0, tzinfo=timezone.utc)


def test_decision_hours_basic_and_fractional():
    assert dl.decision_hours("2026-11-20T08:00:00Z", "2026-11-20T10:30:00Z") == pytest.approx(2.5)


def test_decision_hours_missing_or_negative_is_none():
    assert dl.decision_hours(None, "2026-11-20T10:00:00Z") is None
    assert dl.decision_hours("2026-11-20T08:00:00Z", None) is None
    assert dl.decision_hours("2026-11-20T10:00:00Z", "2026-11-20T08:00:00Z") is None


# --- 中位数 -----------------------------------------------------------------

def test_median_odd_count_takes_middle():
    assert dl.median_hours([5.0, 1.0, 3.0]) == 3.0


def test_median_even_count_averages_middle_pair():
    assert dl.median_hours([4.0, 1.0, 2.0, 10.0]) == 3.0


def test_median_empty_is_none():
    assert dl.median_hours([]) is None


# --- PR 决定时间 / 关联 PR ----------------------------------------------------

def test_pr_decided_at_prefers_merged_then_closed():
    assert dl.pr_decided_at({"state": "closed", "merged_at": "M", "closed_at": "C"}) == "M"
    assert dl.pr_decided_at({"state": "closed", "merged_at": None, "closed_at": "C"}) == "C"
    assert dl.pr_decided_at({"state": "open", "merged_at": None, "closed_at": None}) is None


def test_linked_pr_numbers_ignores_plain_issues_and_dedups():
    timeline = [_xref(7), _xref(7), _xref(9, is_pr=False), {"event": "commented"}, _xref(3)]
    assert dl.linked_pr_numbers(timeline) == [7, 3]


# --- 样本只含有效配对 ----------------------------------------------------------

def test_summarize_counts_only_valid_pairs():
    records = [
        {"issue": 1, "accepted_at": "2026-11-20T08:00:00Z", "decided_at": "2026-11-20T10:00:00Z"},  # 2h 有效
        {"issue": 2, "accepted_at": "2026-11-20T08:00:00Z", "decided_at": None},                    # 无 PR 决定
        {"issue": 3, "accepted_at": "2026-11-20T08:00:00Z", "decided_at": "2026-11-19T00:00:00Z"},  # 倒序脏数据
        {"issue": 4, "accepted_at": "2026-11-20T08:00:00Z", "decided_at": "2026-11-20T14:00:00Z"},  # 6h 有效
        {"issue": 5, "accepted_at": "2026-10-01T00:00:00Z", "decided_at": "2026-10-01T01:00:00Z"},  # 窗口外
    ]
    assert dl.summarize(records, NOW, days=30) == {"median_hours": 4.0, "samples": 2}


def test_summarize_no_valid_pairs_returns_null():
    records = [{"issue": 1, "accepted_at": "2026-11-20T08:00:00Z", "decided_at": None}]
    assert dl.summarize(records, NOW, days=30) == {"median_hours": None, "samples": 0}
    assert dl.summarize([], NOW, days=30) == {"median_hours": None, "samples": 0}


def test_summarize_odd_sample_median():
    records = [
        {"issue": n, "accepted_at": "2026-11-20T08:00:00Z", "decided_at": f"2026-11-20T{h:02d}:00:00Z"}
        for n, h in [(1, 9), (2, 10), (3, 12)]
    ]
    assert dl.summarize(records, NOW, days=30) == {"median_hours": 2.0, "samples": 3}


# --- 事件 / 配对组装 -----------------------------------------------------------

def test_first_accepted_at_keeps_earliest_and_skips_other_labels():
    events = [
        _labeled(5, "2026-11-20T09:00:00Z"),
        _labeled(5, "2026-11-19T09:00:00Z"),
        _labeled(6, "2026-11-20T09:00:00Z", name="factory:in-progress"),
        {"event": "unlabeled", "label": {"name": "factory:accepted"}, "issue": {"number": 7}, "created_at": "x"},
    ]
    assert dl.first_accepted_at(events) == {5: "2026-11-19T09:00:00Z"}


def test_pair_records_takes_earliest_decided_pr():
    accepted = {10: "2026-11-20T08:00:00Z", 11: "2026-11-20T08:00:00Z"}
    links = {10: [100, 101], 11: [102]}
    prs = {
        100: {"state": "closed", "merged_at": "2026-11-20T20:00:00Z", "closed_at": None},
        101: {"state": "closed", "merged_at": "2026-11-20T12:00:00Z", "closed_at": None},
        102: {"state": "open", "merged_at": None, "closed_at": None},
    }
    recs = {r["issue"]: r for r in dl.pair_records(accepted, links, prs)}
    assert recs[10]["decided_at"] == "2026-11-20T12:00:00Z"
    assert recs[11]["decided_at"] is None


# --- 网络取数的替身（monkeypatch，不触网）--------------------------------------

def test_collect_end_to_end_with_fake_gh(monkeypatch):
    events = [_labeled(1, "2026-11-20T08:00:00Z"), _labeled(2, "2026-11-20T08:00:00Z"),
              _labeled(3, "2026-09-01T08:00:00Z")]
    timelines = {1: [_xref(50)], 2: [_xref(51)]}
    prs = {50: {"state": "closed", "merged_at": "2026-11-20T10:00:00Z", "closed_at": None},
           51: {"state": "open", "merged_at": None, "closed_at": None}}
    linked: list[int] = []

    monkeypatch.setattr(dl, "_gh_api", lambda path, paginate=False: events if paginate else None)
    monkeypatch.setattr(dl, "fetch_links",
                        lambda slug, issue: linked.append(issue) or dl.linked_pr_numbers(timelines.get(issue, [])))
    monkeypatch.setattr(dl, "fetch_pr", lambda slug, number: prs[number])

    assert dl.collect("o/r", NOW, days=30) == {"median_hours": 2.0, "samples": 1}
    # 出窗 issue（3，9 月 accepted）不进 timeline 取数（Sourcery #16：只算汇总会放过 N+1 回归）
    assert linked == [1, 2]


def test_collect_fails_closed_when_events_capped(monkeypatch):
    # events 触顶 → 窗口内 accepted 取不全，不输出少算的中位数（Sourcery #5）
    events = [_labeled(1, "2026-11-20T08:00:00Z")] * dl.EVENTS_CAP
    monkeypatch.setattr(dl, "_gh_api", lambda path, paginate=False: events)
    with pytest.raises(dl.DecisionLatencyError):
        dl.collect("o/r", NOW, days=30)


def test_pair_records_skips_pr_decided_before_acceptance():
    # accepted 前就决定的 PR 不算这次决策；accepted 后的后继 PR 仍被采用（Sourcery #6）
    accepted = {10: "2026-11-20T08:00:00Z"}
    links = {10: [100, 101]}
    prs = {
        100: {"state": "closed", "merged_at": "2026-11-19T20:00:00Z", "closed_at": None},
        101: {"state": "closed", "merged_at": "2026-11-21T08:00:00Z", "closed_at": None},
    }
    recs = dl.pair_records(accepted, links, prs)
    assert recs[0]["decided_at"] == "2026-11-21T08:00:00Z"
    assert dl.decision_hours(recs[0]["accepted_at"], recs[0]["decided_at"]) == 24.0


def test_gh_missing_is_fail_closed(monkeypatch):
    def boom(*a, **k):
        raise FileNotFoundError("gh")
    monkeypatch.setattr(dl.subprocess, "run", boom)
    with pytest.raises(dl.DecisionLatencyError):
        dl._gh_api("repos/o/r/issues/events")


def test_resolve_slug_rejects_malformed():
    assert dl.resolve_slug("o/r") == "o/r"
    for bad in ("../etc", "o/r/issues?x=1", "o", "a/b/c", "o/r/../../x"):
        with pytest.raises(dl.DecisionLatencyError):
            dl.resolve_slug(bad)


def test_gh_failure_raises_not_fake_data(monkeypatch):
    class R:
        returncode = 1
        stdout = ""
        stderr = "HTTP 404"

    monkeypatch.setattr(dl.subprocess, "run", lambda *a, **k: R())
    with pytest.raises(dl.DecisionLatencyError):
        dl._gh_api("repos/o/r/issues/events", paginate=True)


def test_json_values_flattens_paginated_output():
    text = json.dumps([{"a": 1}]) + "\n" + json.dumps([{"a": 2}, {"a": 3}])
    assert dl._json_values(text) == [{"a": 1}, {"a": 2}, {"a": 3}]
