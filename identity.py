# -*- coding: utf-8 -*-
"""身份：你想成为什么样的人，以及每次行动给它投的票。

原子习惯的说法：成为某种人，不是目标定得准，而是每一次行动都在投票。
所以这里只做两件事：
  1. 存一句"我想成为……的人"（自己说，或从定位里的志向/身份条目取）；
  2. 把完成的任务、打勾的习惯、写下的复盘，数成票——不评价，只计数。
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from pathlib import Path


def _path(data_dir):
    return Path(data_dir) / "identity.json"


def load(data_dir):
    try:
        data = json.loads(_path(data_dir).read_text("utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def normalize(statement):
    """把"我想成为一个说到做到的人"收成"说到做到的人"。"""
    text = str(statement or "").strip().strip("。！! ")
    for prefix in ("我想成为一个", "我想成为", "我想变成一个", "我想变成",
                   "我要成为一个", "我要成为", "成为一个", "变成一个"):
        if text.startswith(prefix):
            text = text[len(prefix):]
            break
    return text.strip()[:40]


def save(data_dir, statement, why=""):
    data = {"statement": normalize(statement),
            "why": str(why or "").strip()[:120],
            "created": datetime.now().isoformat(timespec="minutes")}
    _path(data_dir).write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", "utf-8")
    return data


IDENTITY_WORDS = ("想成为", "成为", "变成一个", "做一个")


def from_positioning(entries):
    """从定位条目里找一句"想成为……的人"。"""
    for entry in entries or []:
        claim = str(entry.get("claim") or "")
        if entry.get("dim") in ("身份", "志向") and any(word in claim for word in IDENTITY_WORDS):
            return claim
    return ""


def effective(entries, data_dir):
    data = load(data_dir)
    statement = str(data.get("statement") or "").strip()
    return statement or from_positioning(entries)


def _window(clock, days):
    try:
        end = datetime.fromisoformat(str(clock))
    except (TypeError, ValueError):
        end = datetime(2026, 11, 14, 14, 30)
    return end, end - timedelta(days=days - 1)


def votes(data_dir, clock, days=7):
    """最近 N 天的票：完成的任务、打勾的习惯、写下的复盘。"""
    end, start = _window(clock, days)
    by = {"任务": 0, "习惯": 0, "复盘": 0}

    try:
        marks = json.loads((Path(data_dir) / "marks.json").read_text("utf-8")).get("marks") or {}
        for value in marks.values():
            state = value.get("state") if isinstance(value, dict) else value
            if state not in ("done", "skip"):
                continue
            at = value.get("at") if isinstance(value, dict) else ""
            try:
                when = datetime.fromisoformat(str(at)[:19])
            except (TypeError, ValueError):
                when = None
            if when is None or start <= when <= end:
                by["任务"] += 1
    except (OSError, ValueError):
        pass

    try:
        log = json.loads((Path(data_dir) / "habit_log.json").read_text("utf-8")).get("log") or {}
        for day, items in log.items():
            try:
                when = datetime.fromisoformat(str(day))
            except (TypeError, ValueError):
                continue
            if start <= when <= end:
                by["习惯"] += len(items or {})
    except (OSError, ValueError):
        pass

    try:
        journal = json.loads((Path(data_dir) / "journal.json").read_text("utf-8")).get("entries") or {}
        for day in journal:
            try:
                when = datetime.fromisoformat(str(day))
            except (TypeError, ValueError):
                continue
            if start <= when <= end:
                by["复盘"] += 1
    except (OSError, ValueError):
        pass

    return {"total": sum(by.values()), "by": by, "days": days}


def today_count(data_dir, clock):
    return votes(data_dir, clock, days=1)["total"]


def opportunities(facts, data_dir, clock):
    """今天还能投票的机会：今天那件事 + 今天该做的习惯。"""
    items = []
    try:
        marks = json.loads((Path(data_dir) / "marks.json").read_text("utf-8")).get("marks") or {}
    except (OSError, ValueError):
        marks = {}
    done_ids = {key for key, value in marks.items()
                if (value.get("state") if isinstance(value, dict) else value) in ("done", "skip")}
    for action in facts.get("actions") or []:
        if action.get("lane") == "今天" and action.get("id") not in done_ids:
            items.append("做完「%s」" % action.get("name"))
    try:
        habits = json.loads((Path(data_dir) / "habits.json").read_text("utf-8")).get("habits") or []
        weekday = datetime.fromisoformat(str(clock)).isoweekday()
        try:
            log = json.loads((Path(data_dir) / "habit_log.json").read_text("utf-8")).get("log") or {}
        except (OSError, ValueError):
            log = {}
        today = str(clock)[:10]
        checked = (log.get(today) or {})
        for habit in habits:
            if habit.get("paused"):
                continue
            if weekday in (habit.get("days") or []) and not checked.get(habit.get("id")):
                items.append("打卡「%s」" % habit.get("name"))
    except (OSError, ValueError):
        pass
    return items[:3]
