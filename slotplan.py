# -*- coding: utf-8 -*-
"""对话式排程：把"周三下午排两小时写报告"落到一个具体钟点。

只做一件事：在指定星期的指定时段里，找一个不撞课表、不撞保护块、
不撞已有事件的空档；找不到就明说。
"""
from __future__ import annotations

from datetime import date, datetime, timedelta

PERIODS = {"早上": (7, 10), "上午": (8, 12), "下午": (13, 18), "晚上": (19, 22)}


def _hm(text):
    try:
        hour, minute = str(text).split(":")
        return int(hour) * 60 + int(minute)
    except (TypeError, ValueError):
        return None


def _spans(items, key_start, key_end):
    out = []
    for item in items or []:
        start = _hm(item.get(key_start))
        end = _hm(item.get(key_end))
        if start is not None and end is not None and end > start:
            out.append((start, end))
    return out


def next_date(clock, weekday):
    try:
        today = datetime.fromisoformat(str(clock)).date()
    except (TypeError, ValueError):
        today = date(2026, 11, 14)
    delta = (int(weekday) - today.isoweekday()) % 7
    return today + timedelta(days=delta)


def find_slot(tt, blocks, events, weekday, period, minutes):
    """返回 (date_text, start, end) 或 (None, 原因)。"""
    day = int(weekday)
    window = PERIODS.get(str(period or ""), (8, 22))
    day_start, day_end = window[0] * 60, window[1] * 60
    minutes = max(15, min(int(minutes or 60), day_end - day_start))
    occupied = []
    for block in blocks or []:
        if int(block.get("day") or 0) == day:
            start, end = _hm(block.get("start")), _hm(block.get("end"))
            if start is not None and end is not None:
                occupied.append((start, end))
    for slot in (tt.get("slots") or []):
        if int(slot.get("day") or 0) == day:
            start, end = _hm(slot.get("start")), _hm(slot.get("end"))
            if start is not None and end is not None:
                occupied.append((start, end))
    occupied.extend(_spans(events, "start", "end"))
    def _search(low, high):
        for start in range(low, high - minutes + 1, 30):
            if any(start < end and start + minutes > begin for begin, end in occupied):
                continue
            return start
        return None

    found = _search(day_start, day_end)
    fallback = False
    if found is None:
        found = _search(8 * 60, 22 * 60)
        fallback = found is not None
    if found is None:
        return {"date": None, "start": "", "end": "",
                "reason": "这天没有 %d 分钟的空档" % minutes}
    return {"date": None, "start": "%02d:%02d" % divmod(found, 60),
            "end": "%02d:%02d" % divmod(found + minutes, 60), "fallback": fallback}
