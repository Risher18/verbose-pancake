# -*- coding: utf-8 -*-
"""保护块：这段时间不排事；被别的事撞了，给挪法，一键接受。"""
from __future__ import annotations

import json
import re
import uuid
from datetime import datetime
from pathlib import Path

WEEK = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "日": 7,
        "1": 1, "2": 2, "3": 3, "4": 4, "5": 5, "6": 6, "7": 7}


def _path(data_dir):
    return Path(data_dir) / "protect.json"


def load(data_dir):
    try:
        data = json.loads(_path(data_dir).read_text("utf-8"))
    except (OSError, ValueError):
        return {"blocks": []}
    return {"blocks": data.get("blocks") or []}


def save(data_dir, data):
    _path(data_dir).write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", "utf-8")


def _hm(text):
    try:
        hour, minute = str(text).split(":")
        return int(hour) * 60 + int(minute)
    except (TypeError, ValueError):
        raise ValueError("时间要写成 19:00") from None


def add(data_dir, text):
    """从一句话里加保护块：周三 19:00-21:00 专注。"""
    raw = str(text or "").strip()
    match = re.search(r"周?([一二三四五六日1-7])\s*(\d{1,2}:\d{2})\s*[-到]\s*(\d{1,2}:\d{2})\s*(.*)$", raw)
    if not match:
        raise ValueError("照着说：周三 19:00-21:00 专注")
    day = WEEK[match.group(1)]
    start, end = match.group(2), match.group(3)
    if _hm(end) <= _hm(start):
        raise ValueError("结束要在开始之后")
    label = (match.group(4) or "专注").strip()[:12]
    data = load(data_dir)
    block = {"id": "b_" + uuid.uuid4().hex[:6], "day": day,
             "start": "%02d:%02d" % divmod(_hm(start), 60),
             "end": "%02d:%02d" % divmod(_hm(end), 60), "label": label}
    data["blocks"].append(block)
    save(data_dir, data)
    return {"block": block, "summary": "加了保护块：周%s %s–%s %s" % (
        "一二三四五六日"[day - 1], block["start"], block["end"], label)}


def remove(data_dir, block_id):
    data = load(data_dir)
    kept = [block for block in data["blocks"] if block.get("id") != block_id]
    if len(kept) == len(data["blocks"]):
        raise ValueError("没找到这个保护块")
    save(data_dir, {"blocks": kept})
    return {"summary": "去掉了一个保护块"}


def _busy(events, day, date_text):
    spans = []
    for event in events:
        if event.get("date") != date_text:
            continue
        try:
            spans.append((_hm(event.get("start")), _hm(event.get("end"))))
        except ValueError:
            continue
    return spans


def _classes(tt, day):
    spans = []
    for slot in (tt.get("slots") or []):
        if int(slot.get("day") or 0) != day:
            continue
        try:
            spans.append((_hm(slot.get("start")), _hm(slot.get("end"))))
        except ValueError:
            continue
    return spans


def conflicts(data_dir, events, tt):
    """保护块和按日期排的事撞了：给出挪法。"""
    blocks = load(data_dir)["blocks"]
    out = []
    for event in events:
        date_text = str(event.get("date") or "")
        try:
            day = datetime.strptime(date_text, "%Y-%m-%d").isoweekday()
            start, end = _hm(event.get("start")), _hm(event.get("end"))
        except (TypeError, ValueError):
            continue
        for block in blocks:
            if int(block.get("day") or 0) != day:
                continue
            b_start, b_end = _hm(block.get("start")), _hm(block.get("end"))
            if end <= b_start or start >= b_end:
                continue
            busy = _busy(events, day, date_text) + _classes(tt, day) + [(b_start, b_end)]
            length = max(30, end - start)
            suggestion = ""
            for minute in range(b_end, 22 * 60 - length + 1, 30):
                if any(minute < span_end and minute + length > span_start
                       for span_start, span_end in busy):
                    continue
                suggestion = "%02d:%02d" % divmod(minute, 60)
                break
            out.append({"event": event, "block": block, "suggestion": suggestion,
                        "summary": "「%s」撞上了保护块「%s」%s–%s" % (
                            event.get("title"), block.get("label"),
                            block.get("start"), block.get("end"))})
            break
    return out


def move(data_dir, events_path, event_id, start, end):
    try:
        events = json.loads(Path(events_path).read_text("utf-8"))
    except (OSError, ValueError):
        raise ValueError("读不到日历") from None
    items = events.get("events") or []
    for event in items:
        if event.get("id") == event_id:
            event["start"] = str(start)[:5]
            event["end"] = str(end)[:5]
            Path(events_path).write_text(json.dumps(events, ensure_ascii=False, indent=2) + "\n",
                                         "utf-8")
            return {"summary": "挪到了 %s–%s" % (start, end)}
    raise ValueError("没找到这件事")
