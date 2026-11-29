# -*- coding: utf-8 -*-
"""不可用时间：出差、生病、考试周——这几天不排事。

只存日期区间和原因，不碰判定。排程读它来避开；页面顶部会提示"这几天不能排"。
"""
from __future__ import annotations

import json
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path


def load(path):
    path = Path(path)
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text("utf-8"))
        ranges = data.get("ranges") if isinstance(data, dict) else None
    except (OSError, ValueError):
        return []
    return ranges if isinstance(ranges, list) else []


def save(path, ranges):
    Path(path).write_text(
        json.dumps({"ranges": ranges}, ensure_ascii=False, indent=2) + "\n", "utf-8")


def parse_day(text):
    for fmt in ("%Y-%m-%d", "%m-%d"):
        try:
            parsed = datetime.strptime(str(text).strip(), fmt).date()
        except ValueError:
            continue
        if fmt == "%m-%d":
            parsed = parsed.replace(year=date.today().year)
        return parsed
    raise ValueError("日期要写成 2026-11-17")


def add(path, start, end, reason=""):
    begin = parse_day(start)
    finish = parse_day(end or start)
    if finish < begin:
        raise ValueError("结束日期不能早于开始")
    if (finish - begin).days > 30:
        raise ValueError("一次最多封 30 天，够用就行")
    ranges = load(path)
    item = {"id": uuid.uuid4().hex[:8], "start": begin.isoformat(),
            "end": finish.isoformat(), "reason": str(reason or "").strip()[:40]}
    ranges.append(item)
    save(path, ranges)
    return item


def clear(path, item_id=None):
    ranges = load(path)
    if item_id:
        kept = [item for item in ranges if item.get("id") != item_id]
    else:
        kept = []
    save(path, kept)
    return len(ranges) - len(kept)


def active_dates(path, clock, days=28):
    """从页面时钟往后 days 天里，被封掉的日期集合。"""
    try:
        today = datetime.fromisoformat(str(clock)).date()
    except (TypeError, ValueError):
        today = date.today()
    blocked = set()
    for item in load(path):
        try:
            start = date.fromisoformat(str(item.get("start") or ""))
            end = date.fromisoformat(str(item.get("end") or ""))
        except ValueError:
            continue
        cursor = max(start, today)
        while cursor <= end and cursor <= today + timedelta(days=days):
            blocked.add(cursor)
            cursor += timedelta(days=1)
    return blocked


def has_slot(path, clock):
    """最近 7 天里有没有被封的日子（给提示用）。"""
    try:
        today = datetime.fromisoformat(str(clock)).date()
    except (TypeError, ValueError):
        today = date.today()
    blocked = active_dates(path, clock, days=7)
    return bool(blocked)


def describe(ranges):
    out = []
    for item in ranges:
        span = item.get("start", "")
        if item.get("end") and item["end"] != item["start"]:
            span = "%s～%s" % (item.get("start"), item.get("end"))
        out.append((span, item.get("reason") or "没写原因", item.get("id")))
    return out
