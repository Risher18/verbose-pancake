# -*- coding: utf-8 -*-
"""排程建议：把「有课表 + 有定位」变成「哪天几点做什么」。

两种排程，都是**建议**，不改判定结论：
  · 期末复习  依据：课程表空档 + 学业定位里偏弱/无证据的课程
  · 兴趣爱好  依据：扣掉课与已排的复习之后，剩下的整块时间

为什么单独一层：
  判定回答「先做哪件」，排程回答「什么时候做」。混在一起，
  「为什么这条排第一」就说不清了 —— 而那是这个产品最需要守住的东西。

密度影响这里（三档要真的不同，否则这个开关就是个假的）：
  宽松  只排前三天，每门课一轮，先让你做得完
  踏实  周一到周五各一段，弱课一轮
  充实  每天两段，弱课可以排两轮，兴趣两块

"""
from __future__ import annotations

import timetable

# 成绩低于这个分数，进复习清单前列
WEAK_SCORE = 80

# 每段复习/兴趣的时长（分钟），跟 timetable 的建议上限一致
SLOT_MINUTES = 90


def weak_courses(positioning: list) -> list[dict]:
    """从学业定位里挑出需要补的课：分数偏低的，以及只有自述没有证据的。"""
    out = []
    for item in positioning or []:
        if item.get("dim") != "学业":
            continue
        payload = item.get("payload") or {}
        name = payload.get("name") or item.get("claim") or ""
        score = payload.get("score")
        status = item.get("status")
        if score is not None and score < WEAK_SCORE:
            out.append({"course": name, "reason": "分数 %s，是这学期最该补的一门" % score, "weight": 2})
        elif status == "self_reported":
            out.append({"course": name, "reason": "只有自述、没有成绩证明", "weight": 1})
    out.sort(key=lambda x: -x["weight"])
    return out


def _pick_slot(tt, day, preferred):
    """在"适合干活"的窗口里挑一段；有能量偏好时优先你标过 ↑ 的钟点。"""
    slots = timetable.free_slots(tt, day, min_minutes=SLOT_MINUTES)
    if not slots:
        return None
    candidates = []
    for pref_start, pref_end in timetable.PREFERRED:
        for slot in slots:
            start = max(timetable._minutes(slot["start"]), timetable._minutes(pref_start))
            end = min(timetable._minutes(slot["end"]), timetable._minutes(pref_end))
            if end - start >= SLOT_MINUTES:
                span = min(end, start + timetable.MAX_SPAN)
                candidates.append({"start": timetable._hhmm(start),
                                   "end": timetable._hhmm(span),
                                   "minutes": span - start})
    if not candidates:
        longest = max(slots, key=lambda item: item["minutes"])
        start = timetable._minutes(longest["start"])
        return {"start": longest["start"], "end": timetable._hhmm(start + min(longest["minutes"], SLOT_MINUTES)),
                "minutes": min(longest["minutes"], SLOT_MINUTES)}
    if preferred:
        for item in candidates:
            try:
                if int(str(item["start"]).split(":")[0]) in preferred:
                    return item
            except (ValueError, IndexError):
                continue
    return candidates[0]


def study_plan(tt: dict, positioning: list, density: str = "normal", days: int | None = None,
               preferred=None, blocked_days=None) -> list[dict]:
    """期末复习排程：每天挑一个空档，配上最该补的那门课。"""
    week = timetable.current_week(tt, "2026-11-14")
    slots = timetable.slots_in_week(tt, week) if week else (tt.get("slots") or [])
    courses = weak_courses(positioning)
    if not slots or not courses:
        return []

    if days is None:
        days = 3 if density == "light" else 5
    per_day = 2 if density == "full" else 1
    # 宽松只排一轮；充实允许把弱课排两轮，否则「充实」和「踏实」看不出差别
    limit = len(courses) * (2 if density == "full" else 1)
    used, plan = set(), []
    allowed = [day for day in range(1, days + 1)
               if not (blocked_days and day in blocked_days)]
    if blocked_days and allowed:
        # 被封掉几天，就允许剩下的日子多排一段，别把复习直接丢掉
        needed = min(limit, len(courses))
        per_day = max(per_day, min(2, (needed + len(allowed) - 1) // len(allowed)))
    for day in allowed:
        view = {"window": tt.get("window", ["08:00", "22:00"]), "slots": slots}
        picks = []
        for _ in range(per_day):
            slot = _pick_slot(view, day, preferred)
            if not slot:
                break
            picks.append(slot)
            # 排掉这一段，下一段才会落到别的时段
            slots.append({"day": day, "start": slot["start"], "end": slot["end"], "course": "（已排）"})
        for slot in picks:
            if len(plan) >= limit:
                break
            course = courses[len(plan) % len(courses)]
            key = (day, slot["start"])
            if key in used:
                continue
            used.add(key)
            chosen_by_energy = bool(preferred) and int(str(slot["start"]).split(":")[0]) in preferred
            plan.append({
                "kind": "study",
                "day": day,
                "day_name": timetable.DAY_NAMES[day],
                "start": slot["start"],
                "end": _shift(slot["start"], SLOT_MINUTES),
                "title": "复习 %s" % course["course"],
                "why": (course["reason"] + "｜按你记的黄金时段排的") if chosen_by_energy else course["reason"],
                "preferred": chosen_by_energy,
            })
    return plan


def interest_plan(tt: dict, study: list[dict], density: str = "normal") -> list[dict]:
    """兴趣爱好：用扣掉课与复习之后，最长的两段空档。"""
    week = timetable.current_week(tt, "2026-11-14")
    slots = list(timetable.slots_in_week(tt, week) if week else (tt.get("slots") or []))

    # 把已排的复习也当成占用，避免同一时段排两件事
    for item in study:
        slots.append({
            "day": item["day"], "start": item["start"], "end": item["end"],
            "course": "（已排复习）",
        })

    want = 2 if density == "full" else 1
    plan = []
    for day in range(1, 8):
        # 用带偏好窗口的 suggest：只挑 09-12 / 14-18 / 19-21:30 这些适合坐下来干的时段，
        # 不然会把午饭时间排成「留给自己的一段时间」。
        slot = timetable.suggest({"window": tt.get("window", ["08:00", "22:00"]), "slots": slots}, day, SLOT_MINUTES)
        if not slot:
            continue
        plan.append({
            "kind": "interest",
            "day": day,
            "day_name": timetable.DAY_NAMES[day],
            "start": slot["start"],
            "end": _shift(slot["start"], SLOT_MINUTES),
            "title": "留给自己的一段时间",
            "why": "这一段没有课、也没有排任务，是这周最完整的空档",
        })
        if len(plan) >= want:
            break
    return plan


def _shift(hhmm: str, minutes: int) -> str:
    h, m = (int(x) for x in hhmm.split(":"))
    total = h * 60 + m + minutes
    return "%02d:%02d" % (total // 60, total % 60)


def apply_ops(study: list, interest: list, ops) -> None:
    """把"提前/延后/删掉"这类人工调整盖到排程上。

    操作只认两种，作用对象按标题里的字匹配（例如 match="复习"）：
      {"op": "shift", "match": "复习", "days": -1}
      {"op": "remove", "match": "复习"}
    调整过的条目会带 adjusted=True，页面据此标"手动调整"。
    """
    for op in ops or []:
        if not isinstance(op, dict):
            continue
        kind = str(op.get("op") or "")
        match = str(op.get("match") or "")
        title = str(op.get("title") or "")
        if not match and not title:
            continue
        try:
            days = int(op.get("days") or 0)
        except (TypeError, ValueError):
            days = 0
        # 同一类条目要能被一个词指代：复习条目的标题里有「复习」，
        # 兴趣条目的标题是「留给自己的一段时间」——用户说的却是「兴趣」。
        groups = ((study, ("复习", "study")), (interest, ("兴趣", "留给自己", "interest")))

        def hit(item, words):
            item_title = item.get("title", "")
            if title:
                return item_title == title
            return (match in item_title) or any(word in match for word in words) or any(word in item_title for word in words)

        for bucket, words in groups:
            if kind == "remove":
                bucket[:] = [item for item in bucket if not hit(item, words)]
                continue
            if kind != "shift" or not days:
                continue
            for item in bucket:
                if not hit(item, words):
                    continue
                day = max(1, min(7, int(item.get("day", 1)) + days))
                if day == item.get("day"):
                    continue
                item["day"] = day
                item["day_name"] = timetable.DAY_NAMES[day]
                item["adjusted"] = True


def build(positioning_path, timetable_path, density: str = "normal", ops=None, preferred=None,
          blocked_days=None) -> dict:
    import json
    from pathlib import Path

    try:
        positioning = json.loads(Path(positioning_path).read_text("utf-8"))
    except Exception:
        positioning = []
    tt = timetable.load(timetable_path)
    study = study_plan(tt, positioning, density, preferred=preferred, blocked_days=blocked_days)
    interest = interest_plan(tt, study, density)
    apply_ops(study, interest, ops)
    return {"study": study, "interest": interest}
