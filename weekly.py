# -*- coding: utf-8 -*-
"""周复盘：把一周的记录、完成、卡点收成一句话——"下周只改一件事"。

只做确定性汇总：日记录来自 journal，时间去向来自 timegrid，卡点来自 facts。
不调模型，结论能追到具体数字。
"""
from __future__ import annotations

from datetime import datetime, timedelta


def week_range(clock):
    try:
        today = datetime.fromisoformat(str(clock)).date()
    except (TypeError, ValueError):
        today = datetime(2026, 11, 14).date()
    start = today - timedelta(days=6)
    return start, today


def summarize(facts, journal_entries, timegrid_summary, clock):
    start, end = week_range(clock)
    days = []
    minutes = 0
    for offset in range(7):
        key = (start + timedelta(days=offset)).isoformat()
        entry = (journal_entries or {}).get(key)
        if entry:
            days.append(key)
            try:
                minutes += int(entry.get("minutes") or 0)
            except (TypeError, ValueError):
                pass

    stuck = []
    for event in facts.get("events") or []:
        key = event.get("key")
        blockers = [item for item in facts.get("conditions") or []
                    if item.get("event_key") == key and item.get("verdict") in ("unknown", "unmet")]
        if blockers:
            stuck.append((event.get("name"), len(blockers)))

    task = timegrid_summary.get("minutes", {}).get("task", 0)
    waste = timegrid_summary.get("minutes", {}).get("waste", 0)
    rest = timegrid_summary.get("minutes", {}).get("rest", 0)
    golden = timegrid_summary.get("golden") or []

    identity = ""
    votes = {}
    for entry in (journal_entries or {}).values():
        text = str((entry or {}).get("done") or "")
        for word, label in (("综测", "按规则办事的人"), ("排名", "按规则办事的人"),
                            ("材料", "不拖到最后的人"), ("奖", "不拖到最后的人"),
                            ("竞赛", "敢上场的人"), ("选拔", "敢上场的人"),
                            ("课程", "主动找路的人"), ("辅修", "主动找路的人"),
                            ("英语", "持续积累的人"), ("四六级", "持续积累的人")):
            if word in text:
                votes[label] = votes.get(label, 0) + 1
                break
    if votes:
        identity = sorted(votes.items(), key=lambda item: -item[1])[0][0]

    stress = ""
    for key in sorted(journal_entries or {}, reverse=True):
        entry = (journal_entries or {}).get(key) or {}
        if entry.get("stress"):
            stress = entry["stress"]
            break

    suggestion = ""
    if not days and not (task or rest or waste):
        suggestion = "这周一条记录都没有：下周只改一件事——每天收工写三句，再顺手把今天三个格子标一下。"
    elif waste >= 180:
        suggestion = ("这周记了 %d 小时浪费：下周只改一件事——把黄金时段（%s）的浪费挪走，别的先不动。"
                      % (waste // 60, "、".join("%02d:00" % hour for hour in golden) or "你标过的钟点"))
    elif task and task < rest + waste:
        suggestion = "这周正事不到休息+浪费的一半：下周只改一件事——把一格黄金时间划给最费脑的那件。"
    elif stuck:
        suggestion = ("这周有 %d 个任务一直卡着（%s）：下周只改一件事——先去解开其中一条的前置。"
                      % (len(stuck), "、".join(name for name, _count in stuck[:3])))
    else:
        suggestion = "这周节奏是稳的：下周只改一件事——把下周第一件提前写进明天的首屏。"

    return {
        "days": len(days),
        "minutes": minutes,
        "task": task,
        "rest": rest,
        "waste": waste,
        "golden": golden,
        "stuck": stuck,
        "stress": stress,
        "identity": identity,
        "suggestion": suggestion,
        "range": "%s ~ %s" % (start.strftime("%m-%d"), end.strftime("%m-%d")),
    }
