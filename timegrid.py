# -*- coding: utf-8 -*-
"""时间-精力表：把课表、已排事项和手动记录叠成一张周表，并从记录里读出黄金时段。

参考《原子习惯》的时间与精力评估：
  · 每小时记一件事 + 一个能量标记（↑ 高 / → 中 / ↓ 低）；
  · 先如实记一周，再谈改；
  · 有效时间远少于清醒时间，所以"黄金时间被谁占了"比"排了多少事"更重要。

这里只做确定性计算：格子来自课表/排程/用户记录，结论是数出来的，不调模型。
"""
from __future__ import annotations

HOURS = tuple(range(6, 24))
KIND_LABEL = {"task": "正事", "rest": "休息", "waste": "浪费", "class": "课", "plan": "计划"}
ENERGY_LABEL = {"up": "↑", "flat": "→", "down": "↓"}


def _span(start, end):
    """08:00-09:40 → {8, 9}；跨小时就占几格。"""
    try:
        sh = int(str(start).split(":")[0])
        eh = int(str(end).split(":")[0])
        em = int(str(end).split(":")[1])
    except (ValueError, IndexError):
        return set()
    # 09:40 结束也算占了 9 点这一格；整点结束（21:00）只占到 20 点
    last = eh if em > 0 else eh - 1
    return set(range(sh, max(sh, last) + 1))


def build_grid(slots, plan_items, records, actions=None, habits=None):
    """7 天 × 6–23 点，每格记录课 / 任务 / 计划 / 手动。"""
    grid = {}
    for day in range(1, 8):
        for hour in HOURS:
            grid[(day, hour)] = {"class": None, "plan": None, "action": None,
                                 "habit": None, "manual": None}

    for slot in slots or []:
        try:
            day = int(slot.get("day"))
        except (TypeError, ValueError):
            continue
        for hour in _span(slot.get("start"), slot.get("end")):
            if (day, hour) in grid:
                grid[(day, hour)]["class"] = slot.get("course") or "课程"

    for item in plan_items or []:
        try:
            day = int(item.get("day"))
        except (TypeError, ValueError):
            continue
        for hour in _span(item.get("start"), item.get("end")):
            if (day, hour) in grid:
                grid[(day, hour)]["plan"] = item.get("title") or "已排"

    for habit in habits or []:
        try:
            days = [int(day) for day in (habit.get("days") or [])]
            start = int(str(habit.get("start") or "19:00")[:2])
            minutes = int(habit.get("minutes") or 20)
        except (TypeError, ValueError):
            continue
        span = max(1, (minutes + 59) // 60)
        for day in days:
            for hour in range(start, start + span):
                if (day, hour) in grid:
                    grid[(day, hour)]["habit"] = habit.get("name") or "习惯"

    for item in actions or []:
        try:
            day = int(item.get("day"))
        except (TypeError, ValueError):
            continue
        for hour in _span(item.get("start"), item.get("end")):
            if (day, hour) in grid:
                grid[(day, hour)]["action"] = item.get("title") or "任务"

    for key, value in (records or {}).items():
        try:
            day_text, hour_text = str(key).split("-")
            day, hour = int(day_text), int(hour_text)
        except (ValueError, TypeError):
            continue
        if (day, hour) in grid and isinstance(value, dict):
            grid[(day, hour)]["manual"] = value
    return grid


def cell_view(cell):
    """一格只显示一个最相关的东西：手动 > 课 > 计划。"""
    manual = cell.get("manual")
    if manual:
        kind = manual.get("kind") or "task"
        return {"kind": kind, "label": manual.get("label") or KIND_LABEL.get(kind, ""),
                "energy": manual.get("energy")}
    if cell.get("class"):
        return {"kind": "class", "label": cell["class"], "energy": None}
    if cell.get("action"):
        return {"kind": "action", "label": cell["action"], "energy": None}
    if cell.get("habit"):
        return {"kind": "habit", "label": cell["habit"], "energy": None}
    if cell.get("plan"):
        return {"kind": "plan", "label": cell["plan"], "energy": None}
    return {"kind": "", "label": "", "energy": None}


def audit(grid):
    """《原子习惯》的时间与精力审计：黄金时段、被谁占用、低能量、时间黑洞。

    只数记录里有的东西：每天几小时高质量、黄金时段被课/计划/浪费各占多少、
    哪些小时能量低、浪费最多的是哪一类事。数不出来就留空，不猜。
    """
    up = {hour: 0 for hour in HOURS}
    down = {hour: 0 for hour in HOURS}
    recorded = 0
    by_day = {day: 0 for day in range(1, 8)}
    waste = {}
    for (day, hour), cell in grid.items():
        manual = cell.get("manual")
        if not manual:
            continue
        recorded += 1
        mark = manual.get("energy")
        if mark == "up":
            up[hour] += 1
            by_day[day] += 1
        elif mark == "down":
            down[hour] += 1
        if manual.get("kind") == "waste":
            label = (manual.get("label") or "没写").strip() or "没写"
            waste[label] = waste.get(label, 0) + 1

    golden = sorted(HOURS, key=lambda h: up[h] - down[h], reverse=True)
    golden = [h for h in golden if up[h] > 0][:2]
    low = [h for h in HOURS if down[h] > up[h]]

    # 黄金时段里，这些格子被什么占着
    occupied = {"class": 0, "plan": 0, "action": 0, "waste": 0, "task": 0, "rest": 0}
    empty = 0
    for hour in golden:
        for day in range(1, 8):
            cell = grid.get((day, hour)) or {}
            manual = cell.get("manual")
            if manual:
                kind = manual.get("kind") or "task"
                if kind in occupied:
                    occupied[kind] += 1
                continue
            if cell.get("class"):
                occupied["class"] += 1
            elif cell.get("action"):
                occupied["action"] += 1
            elif cell.get("plan"):
                occupied["plan"] += 1
            else:
                empty += 1

    days_with_gold = [day for day, count in by_day.items() if count > 0]
    avg_gold = (sum(by_day.values()) / len(days_with_gold)) if days_with_gold else 0
    top_waste = sorted(waste.items(), key=lambda item: -item[1])[:3]
    return {
        "recorded": recorded,
        "golden": golden,
        "low": low,
        "up": up,
        "down": down,
        "by_day": by_day,
        "avg_gold": avg_gold,
        "occupied": occupied,
        "empty_in_golden": empty,
        "top_waste": top_waste,
        "days_with_gold": len(days_with_gold),
    }


def summary(grid):
    """从手动记录里数出：时长、黄金时段、被占用的黄金时段、建议。"""
    minutes = {"task": 0, "rest": 0, "waste": 0}
    energy_by_hour = {hour: {"up": 0, "flat": 0, "down": 0} for hour in HOURS}
    recorded = 0
    for (day, hour), cell in grid.items():
        manual = cell.get("manual")
        if manual:
            recorded += 1
            kind = manual.get("kind")
            if kind in minutes:
                try:
                    span = int(manual.get("minutes") or 60)
                except (TypeError, ValueError):
                    span = 60
                minutes[kind] += max(1, min(span, 12 * 60))
            mark = manual.get("energy")
            if mark in energy_by_hour.get(hour, {}):
                energy_by_hour[hour][mark] += 1

    golden = sorted(
        HOURS,
        key=lambda hour: (energy_by_hour[hour]["up"] - energy_by_hour[hour]["down"]),
        reverse=True,
    )[:2]
    golden = [hour for hour in golden if energy_by_hour[hour]["up"] > 0]

    conflicts, occupied = [], 0
    for hour in golden:
        for day in range(1, 8):
            cell = grid.get((day, hour)) or {}
            if cell.get("class"):
                occupied += 1
                conflicts.append("%s %02d:00 在上课（%s）" % (
                    "周" + "一二三四五六日"[day - 1], hour, cell["class"]))

    advice = []
    if not recorded:
        advice.append("还没记录：先按《原子习惯》的做法记一周——每小时一句话 + ↑/→/↓，不用刻意提高效率，准确就行。")
    else:
        total = sum(minutes.values())
        advice.append("这一周记了 %d 小时：正事 %d、休息 %d、浪费 %d。" % (
            total // 60, minutes["task"] // 60, minutes["rest"] // 60, minutes["waste"] // 60))
        if minutes["waste"] >= 120:
            advice.append("浪费超过 2 小时，先看它出现在哪几个小时——如果是黄金时段，挪走它就是最划算的改动。")
        if conflicts:
            advice.append("黄金时段（%s）有 %d 格被课占了：重要的复习别往这里排。" % (
                "、".join("%02d:00" % hour for hour in golden), len(conflicts)))
        elif golden:
            advice.append("黄金时段是 %s：把最费脑的一件放这儿，别拿来回消息。" % (
                "、".join("%02d:00" % hour for hour in golden)))
        if minutes["task"] and minutes["task"] < minutes["rest"] + minutes["waste"]:
            advice.append("正事时长不到休息+浪费的一半：先把一格黄金时间抢回来，再谈加任务。")

    return {
        "minutes": minutes,
        "recorded": recorded,
        "golden": golden,
        "conflicts": conflicts,
        "advice": advice[:4],
    }
