# -*- coding: utf-8 -*-
"""主动提醒：不等你问，它先看到该说的事。

只从事实里算，不调模型、不编理由：
  · 身份今天还没收到票，但还有能投的事；
  · 今天该打卡的习惯还没打；
  · 最近两天没有完成记录；
  · 最近一件任务快截止了还没动。
"""
from __future__ import annotations

from datetime import datetime, timedelta


def _parse(clock):
    try:
        return datetime.fromisoformat(str(clock))
    except (TypeError, ValueError):
        return datetime(2026, 11, 14, 14, 30)


def compute(app, facts, data_dir):
    clock = str(facts.get("clock") or "2026-11-14T14:30")
    moment = _parse(clock)
    out = []

    try:
        import identity
        statement = identity.effective(facts.get("positioning") or [], data_dir)
        if statement:
            today_votes = identity.votes(data_dir, clock, days=1)["total"]
            chances = identity.opportunities(facts, data_dir, clock)
            if today_votes == 0 and chances:
                out.append({"kind": "identity",
                            "text": "今天还没给「%s」投票。%s，就算一票。" % (statement, chances[0])})
    except Exception:
        pass

    try:
        import explore
        habits = explore.load_habits(app)
        log = {}
        try:
            import json
            log = json.loads((data_dir / "habit_log.json").read_text("utf-8")).get("log") or {}
        except (OSError, ValueError):
            log = {}
        checked = (log.get(clock[:10]) or {})
        for habit in habits:
            if moment.isoweekday() in (habit.get("days") or []) and not checked.get(habit.get("id")):
                out.append({"kind": "habit",
                            "text": "「%s」今天还没打卡（%s，%s 分钟）。" % (
                                habit.get("name"), habit.get("start"), habit.get("minutes"))})
                break
    except Exception:
        pass

    try:
        import json
        marks = json.loads((data_dir / "marks.json").read_text("utf-8")).get("marks") or {}
        recent = 0
        for value in marks.values():
            state = value.get("state") if isinstance(value, dict) else value
            at = value.get("at") if isinstance(value, dict) else ""
            if state not in ("done", "skip"):
                continue
            try:
                when = datetime.fromisoformat(str(at)[:19])
            except (TypeError, ValueError):
                continue
            if when >= moment - timedelta(days=2):
                recent += 1
        if not recent and marks:
            out.append({"kind": "stale", "text": "最近两天没有完成记录，先做那件最小的。"})
    except Exception:
        pass

    try:
        actions = [item for item in facts.get("actions") or [] if item.get("lane") == "今天"]
        for action in actions[:1]:
            due = str(action.get("due_end") or "")
            try:
                due_at = datetime.fromisoformat(due[:16])
            except (TypeError, ValueError):
                continue
            hours = (due_at - moment).total_seconds() / 3600
            if 0 < hours <= 48:
                out.append({"kind": "due",
                            "text": "「%s」%s 截止，今天先动它。" % (
                                action.get("name"), due_at.strftime("%m-%d %H:%M"))})
    except Exception:
        pass

    seen = set()
    clean = []
    for item in out:
        if item["text"] in seen:
            continue
        seen.add(item["text"])
        clean.append(item)
    return clean[:3]
