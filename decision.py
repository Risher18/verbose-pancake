# -*- coding: utf-8 -*-
"""决策对比卡：二选一的取舍，按当前定位/条件/止损线生成。

只做"摆事实"：每个选项的收益、代价、门槛、最晚决定。
倾向只有一句话，且必须能指回条件或证据——不是推荐算法。
"""
from __future__ import annotations


def _event(facts, key):
    return next((item for item in facts.get("events") or [] if item.get("key") == key), None)


def _conditions(facts, key):
    return [item for item in facts.get("conditions") or [] if item.get("event_key") == key]


def _stopline(stoplines, key):
    return next((item for item in stoplines or [] if item.get("key") == key), None)


def compare(facts, stoplines=None):
    """返回两张对比卡：辅修报不报、国赛冲不冲。"""
    cards = []

    # ---------- 辅修 ----------
    minor = _event(facts, "minor")
    if minor:
        conds = _conditions(facts, "minor")
        prereq = next((item for item in conds if "先修" in str(item.get("label", ""))), None)
        no_fail = next((item for item in conds if "不及格" in str(item.get("label", ""))), None)
        stop = _stopline(stoplines, "minor")
        blocked = prereq is not None and prereq.get("verdict") != "met"
        cards.append({
            "title": "要不要报辅修",
            "stop": (stop or {}).get("stop_display") or "—",
            "options": [
                {
                    "name": "报",
                    "good": "简历上多一个方向证明；对转方向、跨考有帮助",
                    "bad": "周末和晚上上课，占的是主修与竞赛的时间；辅修绩点单独算，不并入主修",
                    "gate": ("先修课未满足：%s" % (prereq.get("label") or "")) if blocked else "先修课已满足",
                },
                {
                    "name": "不报",
                    "good": "把时间留给绩点、竞赛和保研材料",
                    "bad": "少一个能写进简历的方向背书",
                    "gate": "随时可反悔，但下一年才能再报",
                },
            ],
            "verdict": ("这轮报不了：先修课这条没解锁，而且辅修不设补报名。"
                        if blocked else
                        "够条件，但先算投入产出：辅修对保研排名没有直接作用，只为方向证明。"),
            "basis": (prereq.get("label") if prereq else "先修要求"),
            "clean": no_fail is not None and no_fail.get("verdict") == "met",
            "key": "minor",
        })

    # ---------- 国赛 ----------
    final = _event(facts, "mcm_final")
    if final:
        conds = _conditions(facts, "mcm_final")
        proof = next((item for item in conds if "证明" in str(item.get("label", ""))), None)
        stop = _stopline(stoplines, "mcm_final")
        blocked = proof is not None and proof.get("verdict") != "met"
        cards.append({
            "title": "国赛冲不冲",
            "stop": (stop or {}).get("stop_display") or "—",
            "options": [
                {
                    "name": "冲",
                    "good": "保研里最硬的一类成果；队伍已经存在的边际成本低",
                    "bad": "必须先过校内选拔，选拔不设补报名；准备期正好撞上期中",
                    "gate": ("前置未达成：%s" % (proof.get("label") or "")) if blocked else "选拔已通过",
                },
                {
                    "name": "放",
                    "good": "把十月到十一月留给绩点和别的竞赛",
                    "bad": "少一个国家级成果，保研材料少一条硬线",
                    "gate": "放弃后这届不能补报",
                },
            ],
            "verdict": ("先过选拔再谈国赛：现在这条前置没解锁，直接准备国赛材料是白做。"
                        if blocked else
                        "前置已通，值得冲：这是当前性价比最高的一条硬成果。"),
            "basis": (proof.get("label") if proof else "选拔通过证明"),
            "clean": not blocked,
            "key": "mcm_final",
        })

    return cards
