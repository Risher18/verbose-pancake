# -*- coding: utf-8 -*-
"""主动：事件触发 + 更聪明的提醒 + 定时巡查。

和 nudges 的区别：nudges 复述"今天没投票/没打卡"；
这里是跨事实的结论——卡点里的共性、空档的稀缺、跳过的模式、票数的趋势。
"""
from __future__ import annotations

from datetime import datetime, timedelta


def _parse(clock):
    try:
        return datetime.fromisoformat(str(clock))
    except (TypeError, ValueError):
        return datetime(2026, 11, 14, 14, 30)


def insights(app, facts):
    """3 条以内，每条都带"为什么这么说"。"""
    clock = _parse(facts.get("clock"))
    out = []

    conditions = [item for item in facts.get("conditions") or []
                  if item.get("verdict") in ("unknown", "unmet")]
    missing = [item for item in conditions
               if any(word in str(item.get("label") or item.get("action_label") or "")
                      for word in ("证明", "材料", "排名", "成绩", "证书"))]
    if len(conditions) >= 3 and len(missing) >= 2:
        out.append({"text": "卡你的 %d 条里，%d 条是缺材料/证明——先把能补的补了，比等排名快。"
                            % (len(conditions), len(missing)),
                    "why": "卡点构成：材料类占多数"})

    try:
        import json
        tt = json.loads((app.data / "timetable.json").read_text("utf-8"))
        slots = tt.get("slots") or []
        free = []
        names = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")
        for day in range(1, 8):
            busy = [slot for slot in slots if int(slot.get("day") or 0) == day]
            free_hours = 14 - len(busy) * 2
            if free_hours >= 4 and not busy:
                free.append(names[day - 1])
        if 0 < len(free) <= 2:
            out.append({"text": "整块空的日子只有 %s——重要的那件别往后拖，就放这两天。"
                                % "、".join(free),
                        "why": "课表空档集中在少数几天"})
    except Exception:
        pass

    try:
        import json
        marks = json.loads((app.data / "marks.json").read_text("utf-8")).get("marks") or {}
        dropped = {}
        for action_id, value in marks.items():
            state = value.get("state") if isinstance(value, dict) else value
            if state != "dropped":
                continue
            parts = str(action_id).split(":")
            key = parts[1] if len(parts) > 1 else ""
            if key:
                dropped[key] = dropped.get(key, 0) + 1
        if dropped:
            top_key, count = max(dropped.items(), key=lambda item: item[1])
            if count >= 2:
                out.append({"text": "「%s」相关的事你跳过 %d 次了：要么先放掉，要么先解前置。"
                                    % (top_key, count),
                            "why": "同一类被反复跳过"})
    except Exception:
        pass

    try:
        import identity
        statement = identity.effective(facts.get("positioning") or [], app.data)
        if statement:
            this_week = identity.votes(app.data, str(facts.get("clock")), days=7)["total"]
            two_weeks = identity.votes(app.data, str(facts.get("clock")), days=14)["total"]
            last = max(0, two_weeks - this_week)
            if this_week >= 3 and this_week > last:
                out.append({"text": "这周给「%s」投了 %d 票，比上周多 %d 票——保持住这个节奏。"
                                    % (statement, this_week, this_week - last),
                            "why": "身份票数在涨"})
    except Exception:
        pass

    try:
        due = []
        for action in facts.get("actions") or []:
            if action.get("lane") not in ("今天", "本周"):
                continue
            text = str(action.get("due_end") or "")
            try:
                when = datetime.fromisoformat(text[:16])
            except (TypeError, ValueError):
                continue
            if clock <= when <= clock + timedelta(days=3):
                due.append((when, action.get("name")))
        if len(due) >= 2:
            due.sort()
            out.append({"text": "接下来 72 小时有 %d 个截止，最早是「%s」——先交它。"
                                % (len(due), due[0][1]),
                        "why": "截止在三天内扎堆"})
    except Exception:
        pass

    return out[:3]


AFTER_DONE = "完成了一件——给「%s」投了一票。接下来：%s"
AFTER_DONE_NO_ID = "完成了一件。接下来：%s"

AFTER_INGEST = "新通知进来了。我已经拆过一遍，上面「新拆的通知」能看；要现在排进日程吗？"
AFTER_POSITIONING = "定位改了，我重新算了一遍卡点——今天那件可能换了，回记事本看一眼。"
AFTER_RULES = "规则更新了，我重跑了判定；有冲突的话会在「规则冲突」里。"


def after_event(kind, name="", statement="", next_hint=""):
    if kind == "done":
        if statement:
            return AFTER_DONE % (statement, next_hint or "喝口水，继续。")
        return AFTER_DONE_NO_ID % (next_hint or "喝口水，继续。")
    if kind == "ingest":
        return AFTER_INGEST
    if kind == "positioning":
        return AFTER_POSITIONING
    if kind == "rules":
        return AFTER_RULES
    return ""


def scheduled_message(facts, hour):
    """定时巡查：按当前小时给一句，不重复表格。"""
    today = next((item for item in facts.get("actions") or []
                  if item.get("lane") == "今天"), None)
    name = today.get("name") if today else "今天那件"
    if 8 <= hour < 11:
        return "早上：先动「%s」，别的都排它后面。" % name
    if 11 <= hour < 14:
        return "中午：上午动了吗？没动就趁午休做两分钟那一步。"
    if 14 <= hour < 18:
        return "下午：如果今天还没开始，现在是最便宜的一次启动。"
    if 19 <= hour < 22:
        return "晚上：今天收工了吗？记三句就睡，别拖到明天。"
    return ""
