# -*- coding: utf-8 -*-
"""止损线与每日巡检：全是确定性计算，不调模型，不新增判定语义。

止损线回答的是"最晚什么时候必须转向"，不是"该不该做"：
  · 有硬截止的事件：截止前一天为提交缓冲，倒推缓冲 2 天；
  · 依赖上游的事件：不晚于上游提交截止；
  · 条件不可补救（挂了科、年级不符）：止损就是今天——要么换目标，要么认；
  · 没有缺口的事件：不设止损，按截止走。

每日巡检把"今天值得看一眼的"挑出来：止损/到期/可翻转/被卡住，最多 4 条。
"""
from __future__ import annotations

from datetime import datetime, timedelta

BETWEEN = timedelta(days=1)


def _dt(value):
    try:
        return datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None


def _day(value):
    return value.strftime("%m-%d")


def stoplines(facts):
    """每个事件一条：最晚哪天必须决断、现在是什么状态、依据是什么。"""
    clock = _dt(facts.get("clock")) or datetime(2026, 11, 14, 14, 30)
    conditions = facts.get("conditions") or []
    edges = facts.get("edges") or []
    by_key = {event["key"]: event for event in facts.get("events") or []}
    lines = []

    for event in facts.get("events") or []:
        key = event.get("key")
        deadline = _dt(event.get("deadline"))
        conds = [item for item in conditions if item.get("event_key") == key]
        blockers = [item for item in conds if item.get("verdict") in ("unknown", "unmet")]
        fixable = [item for item in blockers if item.get("repairable", False)]
        hopeless = [item for item in blockers if not item.get("repairable", False)]

        line = {
            "key": key,
            "name": event.get("name"),
            "deadline": event.get("deadline_display") or "无硬截止",
            "stop_at": None,
            "stop_display": "—",
            "state": "按截止走",
            "note": "",
            "blockers": [item.get("action_label") or item.get("label") for item in blockers],
        }

        if deadline is None:
            line["state"] = "无硬截止"
            line["note"] = "这条没有落日期，按软截止处理，不设止损。"
            lines.append(line)
            continue

        stop = deadline - timedelta(days=2)
        upstream_note = ""
        for edge in edges:
            if edge.get("target") != key:
                continue
            upstream = by_key.get(edge.get("source")) or {}
            upstream_deadline = _dt(upstream.get("deadline"))
            if upstream_deadline and upstream_deadline < stop:
                stop = upstream_deadline
                upstream_note = "还受「%s」截止约束" % upstream.get("name", edge.get("source"))

        if hopeless:
            line.update(stop_at=clock.isoformat(timespec="minutes"),
                        stop_display="今天",
                        state="止损",
                        note="条件补不回来（%s），今天就要决定换目标还是认了。" % "、".join(line["blockers"]))
            lines.append(line)
            continue

        if blockers:
            day = stop.date()
            if stop < clock.replace(hour=0, minute=0, second=0):
                line["state"] = "已过止损"
            elif day == clock.date():
                line["state"] = "今天止损"
            else:
                line["state"] = "还有 %d 天" % max(1, (day - clock.date()).days)
            line["stop_at"] = stop.isoformat(timespec="minutes")
            line["stop_display"] = _day(stop)
            line["note"] = "到 %s 还没解开「%s」，这次就来不及了。%s" % (
                _day(stop), line["blockers"][0], upstream_note)
        else:
            line["stop_at"] = stop.isoformat(timespec="minutes")
            line["stop_display"] = _day(stop)
            line["note"] = "条件都齐了，按截止日走；%s 前提交留缓冲。" % _day(stop) + upstream_note

        lines.append(line)

    order = {"止损": 0, "今天止损": 1, "已过止损": 1, "还有": 2}
    def rank(item):
        state = item["state"]
        if item["stop_at"]:
            return (order.get(state, 3), item["stop_at"])
        return (9, "")

    return sorted(lines, key=rank)


def brief(facts, lines=None):
    """今天值得你看一眼的几件事：止损 / 到期 / 可翻转 / 被卡住。"""
    clock = _dt(facts.get("clock")) or datetime(2026, 11, 14, 14, 30)
    lines = lines if lines is not None else stoplines(facts)
    actions = facts.get("actions") or []
    items = []

    for line in lines:
        if line["state"] in ("止损", "今天止损", "已过止损"):
            items.append({
                "tag": "止损",
                "text": "%s：最晚今天决断" % line["name"],
                "detail": line["note"],
            })

    for action in actions:
        if action.get("lane") not in ("今天", "本周"):
            continue
        due = _dt(action.get("due_end"))
        if not due:
            continue
        hours = (due - clock).total_seconds() / 3600.0
        if 0 <= hours <= 48:
            items.append({
                "tag": "到期",
                "action": action.get("id"),
                "text": "%s（%s）" % (action["name"], action.get("due", "")[5:16].replace("T", " ")),
                "detail": "还剩 %.0f 小时；这条在「%s」泳道。" % (hours, action.get("lane")),
            })

    for action in actions:
        if action.get("kind") != "gap":
            continue
        if action.get("verdict") not in ("unknown",) or not action.get("downstream"):
            continue
        items.append({
            "tag": "可翻转",
            "text": "%s" % action["name"],
            "detail": "补上这一条，下游 %d 步跟着解锁。" % action["downstream"],
        })

    # 没有 48 小时内的，就至少放一件"最近要动的"，否则这张卡会空着 ——
    # 空卡片比没有卡片更让人怀疑。
    if not any(item["tag"] == "到期" for item in items):
        upcoming = []
        for action in actions:
            due = _dt(action.get("due_end"))
            if due and action.get("lane") in ("今天", "本周", "可延后"):
                upcoming.append((due, action))
        upcoming.sort(key=lambda pair: pair[0])
        if upcoming:
            due, action = upcoming[0]
            hours = (due - clock).total_seconds() / 3600
            detail = ("这是最近的一件，还有 %.0f 小时。" % hours) if hours >= 0 else "这件已经过期了。"
            insert_at = sum(1 for item in items if item["tag"] == "止损")
            items.insert(insert_at, {
                "tag": "到期",
                "action": action.get("id"),
                "text": "%s（%s）" % (action["name"], due.strftime("%m-%d")),
                "detail": detail,
            })

    if len(items) < 2:
        nearest = [line for line in lines if line.get("stop_at")]
        nearest.sort(key=lambda line: line["stop_at"])
        if nearest:
            line = nearest[0]
            items.append({
                "tag": "止损",
                "text": "%s：最晚 %s" % (line["name"], line["stop_display"]),
                "detail": line["note"],
            })

    seen = set()
    unique = []
    for item in items:
        if item["text"] in seen:
            continue
        seen.add(item["text"])
        unique.append(item)
    return unique[:4]
