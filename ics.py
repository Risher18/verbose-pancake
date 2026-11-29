# -*- coding: utf-8 -*-
"""导入 .ics：把外面的日历读成按日期的事件。"""
from __future__ import annotations

import re
from datetime import datetime


def _unescape(text):
    return (str(text or "").replace("\\,", ",").replace("\\n", " ")
            .replace("\\;", ";").strip())


def _parse_dt(value):
    value = str(value or "").strip()
    match = re.match(r"(\d{8})(?:T(\d{2})(\d{2}))?", value)
    if not match:
        return None, None
    day = datetime.strptime(match.group(1), "%Y%m%d").date()
    if match.group(2):
        return day, "%s:%s" % (match.group(2), match.group(3))
    return day, ""


def parse(text):
    """返回 [{date,start,end,title}]；解析不了的行直接跳过。"""
    text = str(text or "").replace("\r\n", "\n")
    lines = []
    for line in text.split("\n"):
        if line.startswith(" ") and lines:
            lines[-1] += line[1:]
        else:
            lines.append(line)
    events, current = [], None
    for line in lines:
        if line == "BEGIN:VEVENT":
            current = {}
            continue
        if line == "END:VEVENT":
            if current and current.get("date") and current.get("title"):
                events.append(current)
            current = None
            continue
        if current is None or ":" not in line:
            continue
        key, value = line.split(":", 1)
        key = key.split(";")[0].upper()
        if key == "UID":
            current["uid"] = value.strip()
            continue
        if key in ("LAST-MODIFIED", "DTSTAMP"):
            current.setdefault("modified", value.strip())
            continue
        if key == "SUMMARY":
            current["title"] = _unescape(value)[:40]
        elif key == "DTSTART":
            day, start = _parse_dt(value)
            if day:
                current["date"] = day.isoformat()
                current["start"] = start or "09:00"
        elif key == "DTEND":
            day, end = _parse_dt(value)
            if day:
                current["end"] = end or "10:00"
    for event in events:
        if not event.get("end"):
            hour, minute = event["start"].split(":")
            event["end"] = "%02d:%02d" % divmod(int(hour) * 60 + int(minute) + 60, 60)
    return events


def import_into(yearplan, data_dir, text):
    events = parse(text)
    added = 0
    existing = {(item.get("date"), item.get("start"), item.get("title"))
                for item in yearplan.load(data_dir)["events"]}
    for event in events[:200]:
        key = (event["date"], event.get("start"), event.get("title"))
        if key in existing:
            continue
        try:
            yearplan.add(data_dir, event["date"], event["start"], event["end"], event["title"],
                         kind="imported")
            existing.add(key)
            added += 1
        except ValueError:
            continue
    return {"added": added, "total": len(events)}
