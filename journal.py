# -*- coding: utf-8 -*-
"""每日复盘：一天一条，昨天写的会出现在明天的首屏。

一条只记四样：做成了什么、实际投入多少分钟、黄金时间用在哪、明天第一件。
不写感受不写评分——《原子习惯》里也是"先如实记，再谈改"。
"""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from pathlib import Path


def load(path):
    path = Path(path)
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text("utf-8"))
    except (OSError, ValueError):
        return {}
    entries = data.get("entries") if isinstance(data, dict) else None
    return entries if isinstance(entries, dict) else {}


def save(path, entries):
    path = Path(path)
    path.write_text(json.dumps({"entries": entries}, ensure_ascii=False, indent=2) + "\n", "utf-8")


def normalize(payload):
    """把一次提交整理成一条干净记录。"""
    minutes = payload.get("minutes")
    try:
        minutes = max(0, min(24 * 60, int(minutes)))
    except (TypeError, ValueError):
        minutes = 0
    return {
        "done": str(payload.get("done") or "").strip()[:120],
        "minutes": minutes,
        "golden": str(payload.get("golden") or "").strip()[:120],
        "tomorrow": str(payload.get("tomorrow") or payload.get("adjust") or "").strip()[:80],
        "stress": str(payload.get("stress") or "").strip()[:80],
        # 原子习惯复盘多记三件：起作用的、拖后腿的、身份对照
        "kept": str(payload.get("kept") or "").strip()[:120],
        "cut": str(payload.get("cut") or "").strip()[:120],
        "identity": str(payload.get("identity") or "").strip()[:80],
    }


def yesterday(entries, clock):
    """按页面时钟取前一天，没记录就返回 None。"""
    try:
        today = datetime.fromisoformat(str(clock)).date()
    except (TypeError, ValueError):
        today = date(2026, 11, 14)
    key = (today - timedelta(days=1)).isoformat()
    entry = entries.get(key)
    if not entry:
        return None
    return dict(entry, date=key)


def recap_line(entry):
    """明天首屏那一句话。"""
    if not entry:
        return ""
    parts = []
    if entry.get("done"):
        parts.append("做成了「%s」" % entry["done"])
    if entry.get("minutes"):
        parts.append("投入 %d 分钟" % entry["minutes"])
    if entry.get("golden"):
        parts.append("黄金时间用在：%s" % entry["golden"])
    if entry.get("tomorrow"):
        parts.append("你说今天先做：%s" % entry["tomorrow"])
    return "昨天你记的 —— " + "；".join(parts) if parts else ""


def streak(entries, clock):
    """连着记了几天：停一天不断，停两天从头算。"""
    try:
        today = datetime.fromisoformat(str(clock)).date()
    except (TypeError, ValueError):
        today = date(2026, 11, 14)
    count = 0
    cursor = today
    while True:
        if entries.get(cursor.isoformat()):
            count += 1
            cursor -= timedelta(days=1)
            continue
        if count == 0 and cursor == today:
            cursor -= timedelta(days=1)
            continue
        break
    return count
