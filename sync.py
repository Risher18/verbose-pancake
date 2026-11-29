# -*- coding: utf-8 -*-
"""双向日历：本地 .ics 文件当桥。"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path

import ics
import yearplan

SYNC_FILE = "先手日历.ics"


def _stamp():
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _ics_dt(date_text, time_text):
    return "%sT%s00" % (str(date_text).replace("-", ""), str(time_text).replace(":", ""))


def export(data_dir):
    events = yearplan.load(data_dir)["events"]
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//XianShou//ZH//EN"]
    for event in events:
        lines.extend([
            "BEGIN:VEVENT",
            "UID:%s@xianshou" % event.get("id", ""),
            "DTSTAMP:%s" % _stamp(),
            "LAST-MODIFIED:%s" % _stamp(),
            "SUMMARY:%s" % str(event.get("title") or ""),
            "DTSTART:%s" % _ics_dt(event.get("date"), event.get("start")),
            "DTEND:%s" % _ics_dt(event.get("date"), event.get("end")),
            "END:VEVENT",
        ])
    lines.append("END:VCALENDAR")
    text = "\r\n".join(lines) + "\r\n"
    (Path(data_dir) / SYNC_FILE).write_text(text, "utf-8")
    return len(events)


def _parse_stamp(value):
    match = re.match(r"(\d{8})T(\d{6})", str(value or ""))
    if not match:
        return None
    try:
        return datetime.strptime(match.group(1) + match.group(2), "%Y%m%d%H%M%S")
    except ValueError:
        return None


def pull(data_dir, text):
    incoming = ics.parse(text)
    data = yearplan.load(data_dir)
    by_uid = {str(item.get("id")).split("@")[0]: item for item in data["events"]}
    added = updated = 0
    for event in incoming:
        uid = str(event.get("uid") or "").split("@")[0]
        local = by_uid.get(uid) if uid else None
        if local is None:
            try:
                yearplan.add(data_dir, event["date"], event["start"], event["end"],
                             event["title"], kind="synced")
                added += 1
            except ValueError:
                continue
            continue
        remote_stamp = _parse_stamp(event.get("modified"))
        local_stamp = _parse_stamp(local.get("modified")) or datetime(1970, 1, 1)
        changed = (event["date"], event["start"], event["end"], event["title"]) != (
            local.get("date"), local.get("start"), local.get("end"), local.get("title"))
        if changed and (remote_stamp is None or remote_stamp >= local_stamp):
            local["date"] = event["date"]
            local["start"] = event["start"]
            local["end"] = event["end"]
            local["title"] = event["title"]
            local["modified"] = event.get("modified")
            updated += 1
    if updated:
        data["events"].sort(key=lambda item: (item.get("date") or "", item.get("start") or ""))
        yearplan.save(data_dir, data)
    return added, updated


def sync(data_dir):
    path = Path(data_dir) / SYNC_FILE
    pushed = export(data_dir)
    pulled = updated = 0
    if path.exists():
        try:
            pulled, updated = pull(data_dir, path.read_text("utf-8"))
        except (OSError, ValueError):
            pulled = updated = 0
    export(data_dir)
    return {"pushed": pushed, "pulled": pulled, "updated": updated, "file": str(path),
            "summary": "导出 %d 件；从外部读入 %d 件、更新 %d 件" % (pushed, pulled, updated)}
