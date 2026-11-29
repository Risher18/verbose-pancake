# -*- coding: utf-8 -*-
"""定位连系：把任务的 requires 落到定位表的真实条目上。

这一层只做确定性计算：
- 有对应定位字段的，读出"现在是什么、差多少、能不能补"；
- 没有对应字段的，明确报 absent，并给出"建议补进定位表"的条目。

它不产出 verdict（met/unmet/unknown 归 engine.py 的条件判定）；
深解卡里的"距离"只是把同一个字段的现状与门槛并排显示，方便人看懂。
"""
from __future__ import annotations

import positioning

STATUS_TEXT = {"evidenced": "有证据", "self_reported": "自述", "missing": "缺证据"}


def _entry(entries, entry_id):
    for item in entries:
        if item.get("id") == entry_id:
            return item
    return None


def _brief(entry):
    return {
        "id": entry.get("id"),
        "claim": entry.get("claim", ""),
        "status": entry.get("status"),
        "status_text": STATUS_TEXT.get(entry.get("status"), entry.get("status")),
    }


def _courses(entries):
    return positioning.evidenced_courses(entries)


def _course_names(entries):
    return {course["name"] for course in _courses(entries)}


def _by_words(entries, words):
    hits = []
    for entry in entries:
        claim = str(entry.get("claim", ""))
        if any(word in claim for word in words):
            hits.append(entry)
    return hits


def _cet_entry(entries):
    for entry in entries:
        if (entry.get("payload") or {}).get("kind") == "cet4":
            return entry
    hits = _by_words(entries, ("CET", "四级", "六级"))
    return hits[0] if hits else None


def _missing_text(entry):
    return "、".join(entry.get("missing") or [])


def assess(field_spec, entries):
    """field_spec 来自知识库的 requires；返回一条可展示的"距离"。"""
    field = field_spec.get("field")
    label = field_spec.get("label") or field
    need = field_spec.get("need") or ""
    base = {"field": field, "label": label, "need": need, "entries": []}

    if field == "rank":
        entry = positioning.find_rank_entry(entries)
        if entry is None:
            return dict(base, status="absent", now="定位表里没有综测排名这一类",
                        advice="去学院官网找公示名单，或问辅导员要排名口径")
        base["entries"] = [_brief(entry)]
        payload = entry.get("payload") or {}
        if entry.get("status") != "evidenced":
            lacking = _missing_text(entry)
            return dict(base, status="unknown",
                        now=("缺：" + lacking) if lacking else entry.get("claim", ""),
                        advice="先拿到公示截图，再判断够不够")
        rank = payload.get("rank")
        total = payload.get("total")
        if not isinstance(rank, (int, float)):
            return dict(base, status="unknown", now="条目没有名次数值", advice="补上名次与总人数")
        if isinstance(total, (int, float)) and total > 0:
            percent = round(rank * 100.0 / total, 1)
            now = "排名 %s/%s（前 %.1f%%）" % (rank, total, percent)
            ok = percent <= float(field_spec.get("need_value", 30))
        else:
            now = "排名 %s" % rank
            ok = rank <= float(field_spec.get("need_value", 30))
        return dict(base, status="met" if ok else "unmet", now=now,
                    advice="" if ok else "名次在门槛外，先看加分材料能不能把排名拉回来")

    if field == "no_fail":
        courses = _courses(entries)
        if not courses:
            return dict(base, status="unknown", now="没有可核验的课程成绩",
                        advice="先导一份成绩单进定位表")
        lowest = min(courses, key=lambda course: course["score"])
        bad = [course for course in courses if course["score"] < float(field_spec.get("need_value", 60))]
        base["entries"] = [
            _brief(entry) for entry in entries
            if entry.get("status") == "evidenced"
            and (entry.get("payload") or {}).get("kind") == "course"
        ]
        now = "%d 门可核验课程，最低 %s %s 分" % (len(courses), lowest["name"], lowest["score"])
        if bad:
            return dict(base, status="unmet", now=now,
                        advice="有 %d 门低于 60：%s" % (len(bad), "、".join(course["name"] for course in bad)))
        return dict(base, status="met", now=now, advice="")

    if field == "course_set":
        required = field_spec.get("courses") or []
        courses = _course_names(entries)
        if not courses:
            return dict(base, status="unknown", now="没有可核验的课程成绩",
                        advice="先导一份成绩单进定位表")
        absent = [name for name in required if name not in courses]
        now = "已修：" + ("、".join(sorted(courses & set(required))) or "无") + \
              ("；缺：" + "、".join(absent) if absent else "")
        if absent:
            return dict(base, status="unmet", now=now,
                        advice="缺的先修课当轮通常补不上，先确认能不能补选")
        return dict(base, status="met", now=now, advice="")

    if field == "team":
        entry = positioning.find_team_entry(entries)
        if entry is None or entry.get("status") != "evidenced":
            note = _by_words(entries, ("组织过团队", "带队", "团队协作"))
            base["entries"] = [_brief(item) for item in note]
            now = "定位表没有队伍成员记录"
            if note:
                now += "；%s 为自述：%s" % (note[0].get("id"), note[0].get("claim"))
            return dict(base, status="unknown", now=now,
                        advice="先把 3 个人定下来（含 1 名数学类），再确认资格")
        base["entries"] = [_brief(entry)]
        members = (entry.get("payload") or {}).get("members") or []
        math_members = [member for member in members if "数学" in str(member)]
        return dict(base, status="met" if len(members) >= 3 and math_members else "unmet",
                    now="队员：%s" % ("、".join(map(str, members)) or "空"),
                    advice="" if math_members else "还差一名数学类队员（判定口径：专业名含“数学”；口径不同以学院认定为准）")

    if field == "proof":
        entry = positioning.find_proof_entry(entries)
        if entry is None or entry.get("status") != "evidenced":
            base["entries"] = [_brief(entry)] if entry else []
            return dict(base, status="unknown",
                        now="没有选拔通过证明" + ("（%s）" % _missing_text(entry) if entry else ""),
                        advice="先过院内选拔，拿到通过通知/名单截图")
        base["entries"] = [_brief(entry)]
        return dict(base, status="met", now="选拔通过证明已就绪", advice="")

    if field == "cet":
        entry = _cet_entry(entries)
        if entry is None:
            return dict(base, status="absent", now="定位表里没有四六级成绩",
                        advice="把成绩报告单录进定位表")
        base["entries"] = [_brief(entry)]
        score = (entry.get("payload") or {}).get("score")
        need_score = float(field_spec.get("need_value", 425))
        if entry.get("status") != "evidenced" or not isinstance(score, (int, float)):
            return dict(base, status="unknown", now=entry.get("claim", ""), advice="补成绩报告单")
        return dict(base, status="met" if score >= need_score else "unmet",
                    now="%s 分" % score,
                    advice="" if score >= need_score else "分数不够，需要重考")

    if field == "project":
        hits = _by_words(entries, ("项目", "作品", "竞赛", "获奖", "大赛"))
        base["entries"] = [_brief(entry) for entry in hits]
        if not hits:
            return dict(base, status="absent", now="定位表里没有项目/作品这类条目",
                        advice="补一条能拿出手的项目（仓库链接或作品说明）")
        evidenced = [entry for entry in hits if entry.get("status") == "evidenced"]
        return dict(base, status="met" if evidenced else "unknown",
                    now="；".join("%s（%s）" % (entry.get("claim"), STATUS_TEXT.get(entry.get("status")))
                                 for entry in hits),
                    advice="" if evidenced else "有方向但没有可交的东西，先做出一个能看的交付物")

    if field == "leader":
        hits = _by_words(entries, ("组织", "带队", "团队协作"))
        base["entries"] = [_brief(entry) for entry in hits]
        if not hits:
            return dict(base, status="absent", now="定位表里没有带队/组织经历",
                        advice="补一条带过队的记录（课程小组也算）")
        negative = [entry for entry in hits if "没" in str(entry.get("claim", ""))]
        return dict(base, status="unknown" if negative else "met",
                    now=hits[0].get("claim", ""),
                    advice="先在一次小组作业里当一次组长，再写进定位表" if negative else "")

    if field == "goal":
        hits = _by_words(entries, ("目标", "保研", "考研", "就业"))
        base["entries"] = [_brief(entry) for entry in hits]
        if not hits:
            return dict(base, status="absent", now="定位表里没有写目标",
                        advice="先写清目标（保研/考研/就业），后面的取舍才有依据")
        return dict(base, status="met", now=hits[0].get("claim", ""), advice="")

    if field == "advisor":
        return dict(base, status="absent", now="定位表里没有“导师”这一类字段",
                    advice="先确认有没有意向导师；有就把导师方向和联系方式补成一条定位")

    return dict(base, status="absent", now="定位表里没有这一类字段", advice="补一条对应的定位条目")


def suggest_for(field_spec):
    """定位表里根本没有的字段：给出建议补的条目。"""
    field = field_spec.get("field")
    table = {
        "advisor": {
            "dim": "经历",
            "claim": "已联系的意向导师（方向 + 联系时间）",
            "why": "导师组、大创都要求“有指导教师”；定位表没有这一类，补一条能被多个任务复用",
        },
        "project": {
            "dim": "能力",
            "claim": "一个能拿出手的项目（仓库 / 作品说明 / 报告）",
            "why": "挑战杯、大创、导师组都看项目；“会一点”不算材料",
        },
        "leader": {
            "dim": "经历",
            "claim": "一次带队的记录（课程小组、社团活动都算）",
            "why": "队伍类任务常要求组织能力，没有记录就只能写“没做过”",
        },
        "cet": {
            "dim": "资格",
            "claim": "四六级成绩（分数 + 报告单）",
            "why": "报名、保研、部分竞赛都看英语成绩，缺了会反复被问",
        },
    }
    return table.get(field)


def assess_event(requires, entries):
    items = [assess(spec, entries) for spec in requires or []]
    suggested = []
    for spec, item in zip(requires or [], items):
        if item["status"] == "absent":
            suggestion = suggest_for(spec)
            if suggestion:
                suggestion = dict(suggestion, field=spec.get("field"))
                suggested.append(suggestion)
    return items, suggested
