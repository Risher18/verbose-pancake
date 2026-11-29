# -*- coding: utf-8 -*-
"""按年排事：事件以日期为键，跨周跨月都能存；界面按周看。

data/calendar.json:
{"events": [{"id","date":"2026-11-21","start":"19:00","end":"20:00","title","kind"}]}
"""
from __future__ import annotations

import json
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path

MONTHS = ("1月", "2月", "3月", "4月", "5月", "6月",
          "7月", "8月", "9月", "10月", "11月", "12月")


def path(data_dir):
    return Path(data_dir) / "calendar.json"


def load(data_dir):
    try:
        data = json.loads(path(data_dir).read_text("utf-8"))
    except (OSError, ValueError):
        return {"events": []}
    events = data.get("events") if isinstance(data.get("events"), list) else []
    return {"events": events}


def save(data_dir, data):
    path(data_dir).write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", "utf-8")


def _check(date_text):
    try:
        return datetime.strptime(str(date_text), "%Y-%m-%d").date()
    except (TypeError, ValueError):
        raise ValueError("日期要写成 2026-11-21") from None


def _check_time(text, name):
    text = str(text or "").strip()
    try:
        hour, minute = text.split(":")
        hour, minute = int(hour), int(minute)
    except (TypeError, ValueError):
        raise ValueError("%s要写成 19:00" % name) from None
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError("%s不合法" % name)
    return "%02d:%02d" % (hour, minute)


def add(data_dir, date_text, start, end, title, kind="plan"):
    day = _check(date_text)
    start = _check_time(start, "开始时间")
    end = _check_time(end, "结束时间")
    if end <= start:
        raise ValueError("结束要在开始之后")
    title = str(title or "").strip()[:40]
    if len(title) < 2:
        raise ValueError("写一句这件事是什么")
    data = load(data_dir)
    events = data["events"]
    for item in events:
        if item.get("date") != day.isoformat():
            continue
        if item.get("start") == start and item.get("end") == end:
            raise ValueError("这个时间已经有一件了")
    event = {"id": "c_" + uuid.uuid4().hex[:6], "date": day.isoformat(),
             "start": start, "end": end, "title": title, "kind": kind}
    events.append(event)
    events.sort(key=lambda item: (item.get("date") or "", item.get("start") or ""))
    save(data_dir, data)
    return {"event": event, "summary": "排上了：%s %s %s–%s" % (
        day.strftime("%m-%d"), start, title, end)}


def remove(data_dir, event_id):
    data = load(data_dir)
    kept = [item for item in data["events"] if item.get("id") != event_id]
    if len(kept) == len(data["events"]):
        raise ValueError("没找到这件事")
    save(data_dir, {"events": kept})
    return {"summary": "删掉了一件"}


def upcoming(data_dir, clock, days=90):
    try:
        today = datetime.fromisoformat(str(clock)).date()
    except (TypeError, ValueError):
        today = date(2026, 11, 14)
    end = today + timedelta(days=days)
    items = []
    for item in load(data_dir)["events"]:
        try:
            when = datetime.strptime(str(item.get("date")), "%Y-%m-%d").date()
        except (TypeError, ValueError):
            continue
        if today - timedelta(days=7) <= when <= end:
            items.append(dict(item, when=when))
    return sorted(items, key=lambda item: (item["when"], item.get("start") or ""))


def year_counts(data_dir, year):
    counts = {}
    for item in load(data_dir)["events"]:
        if str(item.get("date") or "").startswith(str(year)):
            counts[item["date"]] = counts.get(item["date"], 0) + 1
    return counts


def month_counts(data_dir, year):
    counts = {index: 0 for index in range(1, 13)}
    for date_text in year_counts(data_dir, year):
        try:
            month = int(date_text[5:7])
        except (TypeError, ValueError):
            continue
        counts[month] = counts.get(month, 0) + 1
    return counts


def week_dates(clock):
    """当前这一周的 7 个日期（周一→周日）。"""
    try:
        today = datetime.fromisoformat(str(clock)).date()
    except (TypeError, ValueError):
        today = date(2026, 11, 14)
    monday = today - timedelta(days=today.weekday())
    return [(monday + timedelta(days=offset)).isoformat() for offset in range(7)]
