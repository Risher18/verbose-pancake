# -*- coding: utf-8 -*-
"""页面助手：把一句人话变成一条「可确认的修改提案」。

为什么分两步：
  模型只负责"听懂 + 说清要改什么"，不直接写盘；用户在聊天框里点确认，才真正落盘。
  这样即使模型听岔了，代价也只是多问一句，而不是把定位表改坏。

边界（和四条铁律对齐）：
  · 不产出裁决：定位状态由 positioning.adjudicate 根据证据重算，助手不能直接写 verdict；
  · 不改原文：通知只追加、不改写（notice.add 明天再补，这次先不做）；
  · 每步落盘都要重算一次，页面拿到的永远是重算后的结果。
"""
from __future__ import annotations

import json
import re
from datetime import datetime

import interview
import positioning

KINDS = ("positioning.update", "positioning.add", "rules.add", "timetable.set", "density.set",
         "plan.shift", "plan.remove", "deadline.set", "mark.done", "mark.undo",
         "action.set", "decision.set", "undo.last", "time.log", "learn.note",
         "positioning.delete", "conflict.resolve", "rules.forget",
         "schedule.block", "schedule.clear", "habit.explore", "profile.interview",
         "identity.set", "identity.daily", "identity.habit", "identity.routine", "plan.slot",
         "output.edit",
         "answer", "none")

# --------------------------------------------------------------------------
# 风险分级（确定性白名单，模型不参与分级）
# --------------------------------------------------------------------------
# 标准只有一条：这个动作会不会改变「判定 / 排序结论」，以及是否天然可逆。
#   轻：记一笔就走，撤得回来，不动任何结论 —— 一键直行，成功后再内联一个「撤销」。
#   重：会改结论（定位 / 规则 / 课表 / 密度 / 截止 / 排程 / 决策 …）—— 保留完整预演卡。
# 分级写死在代码里：模型只负责「听懂要改什么」，说了不算。
LIGHT_KINDS = (
    "mark.done",        # 标记完成
    "mark.undo",        # 撤销完成
    "time.log",         # 记一格时间
    "learn.note",       # 记进知识库
    "undo.last",        # 撤销刚才那次改动
    "schedule.block",   # 这几天不排事（封几天，可一条命令取消）
    "schedule.clear",   # 取消不可用时间
    "identity.daily",   # 改身份的日常小动作
    "identity.habit",   # 改身份里的习惯
    "identity.routine",  # 重新想一遍这个人的日常（不改判定）
    "output.edit",      # 改一段「它写给你的」输出
)

# 轻档里仍需确认的例外：没有。
# 曾经考虑把 schedule.block 留在重档（怕一封封一周），但它是「可立即取消 + 不改判定」
# 的动作，取消只要一句「取消不可用时间」，所以按标准放轻档，用内联撤销兜底。
HEAVY_EXCEPTIONS = ()


def risk_of(kind):
    """动作 → 「light」/「heavy」。纯函数，不读环境、不调模型。"""
    return "light" if str(kind or "").strip() in LIGHT_KINDS else "heavy"


def risk_label(kind):
    return "轻" if risk_of(kind) == "light" else "重"


def risk_table():
    """答辩用：三十类动作 → 轻/重 → 依据（一页表）。"""
    rows = []
    for kind in KINDS:
        if kind in ("answer", "none"):
            continue
        rows.append({"kind": kind, "risk": risk_of(kind), "label": risk_label(kind)})
    return rows


def _stamp_risk(result):
    """给提案（和计划里每一步）盖上 risk 章 —— 前端据此决定「一键」还是「两步」。"""
    if not isinstance(result, dict):
        return result
    proposal = result.get("proposal")
    if isinstance(proposal, dict):
        proposal["risk"] = risk_of(proposal.get("kind"))
    plan = result.get("plan")
    if isinstance(plan, dict):
        for step in plan.get("steps") or []:
            if isinstance(step, dict):
                step["risk"] = risk_of(step.get("kind"))
    return result

SYSTEM = """你是「先手」页面里的修改助手。用户会用一句人话说要改什么，你要把它变成一条**待确认的修改提案**。

【当前数据】
{context}

【能做的动作（只能选一个）】
1. positioning.update —— 改已有定位条目：
   {"id":"p12","claim":"...","payload":{{"kind":"rank","rank":8,"total":120}},"evidence":[{{"kind":"公示截图","ref":"学院官网 11-20 公示"}}],"missing":[]}
   补材料/补成绩/补排名都用这个：把证据写进 evidence，系统会按证据重算状态（你不用也不许自己写状态）。
2. positioning.add —— 新增一条定位（用户说了表里没有的事）：
   {"dim":"经历","claim":"...","payload":{},"evidence":[],"missing":[]}
3. rules.add —— 加规则（加分项 / 要求 / 目标）：
   {"items":[{{"kind":"加分","label":"省级一等奖","score":6}}]}
4. timetable.set —— 换课表（只有用户明确给出一整份课表时才用）：
   {"text":"周一 08:00-09:40 编译原理\\n周三 14:30-16:15 数据库"}
5. density.set —— 换日程密度：{"key":"light"|"normal"|"full"}
6. plan.shift —— 排程整体提前/延后（复习、兴趣这类）：
   {"match":"复习","days":-1}    days 为负是提前，正是延后。
7. plan.remove —— 从本周排程里删掉某类：{"match":"兴趣"}
8. deadline.set —— 改某个事件的截止（用户明确给出新时间才用）：
   {"event":"scholarship","deadline":"2026-11-25T12:00","reason":"用户更正"}
   event 必须来自上面「事件与截止」里的 key。
9. mark.undo —— 撤销「完成」：用户说"我不小心点了完成/退回去/恢复/改回未做"：
   {"match":"任务名里的词"}（不写就表示全部恢复：{"all":true}）
10. mark.done —— 标记完成（用户明确说"这条做完了/标记完成"）：{"match":"任务名里的词"}

11. action.set —— 改任务：挪泳道或改名
   {"match":"综合测评","lane":"可延后"}   或  {"match":"旧名","name":"新名"}
   泳道只能是：今天 / 本周 / 等待前置 / 可延后。
12. decision.set —— 在决策对比里选一个：{"key":"minor","option":"不报"}（key：minor 辅修 / mcm_final 国赛；option：报/不报、冲/放）
13. undo.last —— 撤销刚才那次改动：{"id":"可选，不写就撤最近一条"}
14. time.log —— 记一格时间：{"key":"3-19","kind":"task","label":"复习","energy":"up"}
    key 是「周几-几点」，kind：task/rest/waste，energy：up/flat/down。
15. learn.note —— 把用户补的一句话写进知识库：{"question":"…","event":"other","answer":"…"}
16. positioning.delete —— 删掉一条定位：{"id":"p12"}
17. conflict.resolve —— 解决一条规则冲突（用户说"以学校为准/以我的为准/两条都保留"）：
   {"choice":"school"|"mine"|"both","event":"可选，冲突里的事件 key","family":"可选，如 排名 / 四六级"}
18. rules.forget —— 不再认某类学来的通知：{"match":"事件名或 key 里的词"}
19. schedule.block —— 这几天不排事（出差/生病/考试周）：{"start":"2026-11-17","end":"2026-11-19","reason":"出差"}
20. schedule.clear —— 取消不可用时间：{"id":"可选，不写就全取消"}
21. identity.set —— 用户说"我想成为……的人"：{"statement":"用户原话"}
21a. identity.daily —— 改"这个人的日常小动作"：
   {"op":"add","action":"睡前列明日","minutes":5} 或
   {"op":"remove","match":"睡前"} 或 {"op":"update","match":"睡前","action":"新描述","minutes":10}
21b. identity.habit —— 改身份里的习惯：
   {"op":"remove","match":"周一交付清单"} 或
   {"op":"update","match":"周一交付清单","days":[2],"start":"09:00","minutes":10}
21c. identity.routine —— 让模型重新想一遍这个人的日常：{}
21d. output.edit —— 用户要改一段"输出结论"（它写给你的、决策三角色）：
   {"kind":"notes","index":1,"text":"新句子"} 或
   {"kind":"roles","key":"minor","role":"bystander","text":"新句子"}
   index 从 1 开始；只改用户点名的那一条。
21e. plan.slot —— 用户要按时间排一件事（"周三下午排两小时写报告"）：
   {"day":3,"period":"下午","minutes":120,"title":"写报告"}
22. profile.interview —— 用户想让你更了解他（"聊聊我自己 / 帮我认识一下自己"）：{}
   这一步只负责开始访谈，不直接改数据。
23. habit.explore —— 用户想改善某件事/养成习惯/达到一个目标（"我想每天背单词"）：
   {"goal":"用户原话"}   这一步只负责开始探讨，不直接改数据。
24. answer —— 用户在**问问题**，不是要改数据（"数模要准备什么""奖学金我够不够"）：
   {"question":"用户原话","event":"可选：上面事件里的 key，能对上就填"}
25. none —— 做不了 / 需要先问清楚。

判断规则：语气是"我想知道 / 要准备什么 / 差在哪 / 值不值得"→ answer；
"帮我改 / 把 X 改成 Y / 加一条 / 删掉 / 退回去"→ 前面那些修改动作；
"我现在完成了几条 / 今天该干什么 / 上周记了什么"→ answer（下面【现在的状态】里有真数据，照着答）。

【输出】只输出 JSON，两种形态二选一：

一、只改一件事：
{"reply":"给用户看的一句话","steps":["我理解的意图","我找到的对象","我准备怎么做"],
 "proposal":{"kind":"...","title":"一句话说清改什么","payload":{...}}}

二、一句话里明显有两件以上要改（例如"把排名补上，再把队伍那条挪到本周"）：
{"reply":"给用户看的一句话","steps":["...","..."],
 "plan":{"goal":"一句话目标","steps":[
   {"kind":"...","title":"第一步做什么","payload":{...}},
   {"kind":"...","title":"第二步做什么","payload":{...}}
 ]}}

plan 最多 4 步；每一步的 kind 都必须是上面列出的动作之一；做不了就退成一，别硬拆。

steps 是给用户看的"过程"，三条以内，每条 ≤20 字，说人话，不用内部 id 和英文。

【纪律】
- 定位 id 必须来自上面的表；找不到就 none，并说清"你要改的那条我没找到"。
- 不许编分数、排名、日期、证书。用户没说清就先问（none + 反问）。
- 状态（有证据/自述/缺证据）不是字段，别往 payload 里塞 status；改证据就行。
- 一次只提一个动作；用户要改两件事，就先做第一件。
"""


def _profile_text(app):
    try:
        import profile
        data = profile.build(app.compute(with_marks=False).get("positioning") or [],
                             app.compute(), app.data)
        return profile.digest(data)
    except Exception:
        return "（画像还没建起来）"


def state_digest(app):
    """助手要"知道现在发生了什么"：完成了几条、还剩什么、记录、复盘、决策、缺口。"""
    lines = []
    live = {}
    try:
        raw = app.compute(with_marks=False)
        marks = app.marks() if hasattr(app, "marks") else {}
        done = [a.get("name") for a in raw.get("actions") or [] if marks.get(a.get("id"))]
        lines.append("已标记完成（%d 条）：%s" % (len(done), "、".join(done) or "无"))
        live = app.compute()
        today = next((a for a in live.get("actions") or [] if a.get("lane") == "今天"), None)
        lanes = live.get("lanes") or {}
        lines.append("今天该做：%s" % (today["name"] if today else "暂时没有"))
        lines.append("泳道：今天 %d · 本周 %d · 等待前置 %d · 可延后 %d" % (
            lanes.get("今天", 0), lanes.get("本周", 0), lanes.get("等待前置", 0), lanes.get("可延后", 0)))
    except Exception as exc:
        lines.append("（任务状态读不到：%s）" % exc)

    try:
        import journal
        entries = journal.load(app.data / "journal.json")
        if entries:
            key = sorted(entries)[-1]
            lines.append("最近一次收工（%s）：%s" % (key[5:], journal.recap_line(entries[key]).replace("昨天你记的 —— ", "")))
        else:
            lines.append("还没写过收工复盘")
    except Exception:
        pass

    try:
        import atomic_habits
        lines.extend(atomic_habits.perception_lines(app.data, live))
    except (AttributeError, TypeError, ValueError, OSError):
        pass

    try:
        import timegrid
        import json as _json
        path = app.data / "timegrid.json"
        records = {}
        if path.exists():
            records = (_json.loads(path.read_text("utf-8")) or {}).get("records") or {}
        tt = _json.loads((app.data / "timetable.json").read_text("utf-8"))
        info = timegrid.summary(timegrid.build_grid(tt.get("slots") or [], [], records))
        lines.append("时间记录：正事 %d 分钟 · 休息 %d · 浪费 %d；黄金时段 %s" % (
            info["minutes"]["task"], info["minutes"]["rest"], info["minutes"]["waste"],
            "、".join("%02d:00" % h for h in info["golden"]) or "还没识别"))
        audit = timegrid.audit(timegrid.build_grid(tt.get("slots") or [], [], records))
        if audit["low"]:
            lines.append("低能量时段：%s" % "、".join("%02d:00" % h for h in audit["low"]))
        if audit["top_waste"]:
            lines.append("时间黑洞：%s" % "；".join("%s %d 小时" % item for item in audit["top_waste"]))
        if audit["golden"]:
            parts = []
            for key, label in (("class", "课"), ("plan", "已排"), ("action", "任务"),
                               ("waste", "浪费"), ("task", "正事"), ("rest", "休息")):
                if audit["occupied"].get(key):
                    parts.append("%s %d" % (label, audit["occupied"][key]))
            if parts:
                lines.append("黄金时段被占：%s（空 %d 格）" % ("、".join(parts), audit["empty_in_golden"]))
    except Exception:
        pass

    try:
        chosen = (app.decisions() or {}).get("chosen") or {}
        if chosen:
            lines.append("已做的决策：%s" % "、".join("%s → %s" % item for item in chosen.items()))
    except Exception:
        pass

    try:
        data = json.loads((app.data / "feedback.json").read_text("utf-8"))
        entries = data.get("entries") or []
        if entries:
            up = len([item for item in entries if item.get("verdict") == "up"])
            down = len([item for item in entries if item.get("verdict") == "down"])
            lines.append("建议反馈：%d 准 / %d 不准" % (up, down))
    except Exception:
        pass
    try:
        data = json.loads((app.data / "intake.json").read_text("utf-8"))
        events = data.get("events") or []
        if events:
            lines.append("新拆的通知：%d 条（%s）" % (
                len(events), "、".join((item.get("struct") or {}).get("event_name") or "" for item in events[-2:])))
    except Exception:
        pass
    try:
        import identity
        statement = identity.effective(app.compute(with_marks=False).get("positioning") or [], app.data)
        if statement:
            info = identity.votes(app.data, str(app.compute().get("clock") or ""), days=7)
            lines.append("身份：%s（这周 %d 票：任务 %d / 习惯 %d / 复盘 %d）"
                         % (statement, info["total"], info["by"]["任务"],
                            info["by"]["习惯"], info["by"]["复盘"]))
    except Exception:
        pass
    try:
        import nudges
        for item in nudges.compute(app, app.compute(), app.data):
            lines.append("它想提醒：%s" % item.get("text"))
    except Exception:
        pass
    try:
        import blackout
        ranges = blackout.load(app.data / "blackouts.json")
        if ranges:
            lines.append("这几天不排事：" + "；".join("%s（%s）" % (span, reason)
                                                for span, reason, _id in blackout.describe(ranges)[:2]))
    except Exception:
        pass
    try:
        import conflict
        rules = json.loads((app.data / "rules.json").read_text("utf-8"))
        items = conflict.detect_rules(rules)
        if items:
            lines.append("规则冲突：%d 条" % len(items))
            for entry in items[:3]:
                lines.append("· [%s] %s（event=%s%s）" % (
                    entry.get("kind"), entry.get("message")[:50], entry.get("event") or "",
                    "，other=" + entry["other"] if entry.get("other") else ""))
    except Exception:
        pass
    try:
        import learning
        gaps = [g for g in learning.load_gaps(app.data / "gaps.json") if not g.get("learned")]
        if gaps:
            lines.append("它还没学会的（%d 条）：%s" % (len(gaps), "；".join(g["question"] for g in gaps[:3])))
    except Exception:
        pass
    return "\n".join(lines)


def memories(app, request):
    """规划前先回忆：相似请求以前怎么处理、成没成。"""
    try:
        import memory
        episodes = memory.recall(app.data / "episodes.json", request)
        return memory.describe(episodes)
    except Exception:
        return []


def context(app):
    """给模型看的当前数据摘要。只读，不改任何东西。"""
    entries = app.load_positioning()
    lines = []
    for entry in entries:
        lines.append("- %s [%s|%s] %s%s" % (
            entry.get("id"), entry.get("dim"), entry.get("status"), entry.get("claim"),
            "" if not (entry.get("missing") or []) else "；缺：" + "、".join(entry["missing"]),
        ))
    try:
        raw = json.loads((app.data / "timetable.json").read_text("utf-8"))
        timetable_slots = len(raw.get("slots") or [])
    except Exception:
        timetable_slots = 0
    try:
        rule_count = len(app.rules().get("rules") or {})
    except Exception:
        rule_count = 0
    try:
        density = app.density()
    except Exception:
        density = "normal"
    try:
        facts = app.compute()
        events = []
        for event in facts.get("events") or []:
            events.append("- %s（key=%s）截止 %s%s" % (
                event.get("name"), event.get("key"),
                event.get("deadline_display") or "无硬截止",
                "（人工更正）" if event.get("deadline_override") else ""))
    except Exception:
        events = []
    try:
        clock = str(app.compute().get("clock") or "")
        moment = datetime.fromisoformat(clock)
        weekday = "一二三四五六日"[moment.isoweekday() - 1]
        today = moment.strftime("%Y-%m-%d") + "（周" + weekday + "）"
    except Exception:
        today = ""
    return (
        "现在：%s\n定位表（%d 条）：\n%s\n\n事件与截止：\n%s\n\n规则库：%d 条；日程密度：%s；课表：%d 节。"
        % (today or "未知", len(entries), "\n".join(lines), "\n".join(events) or "（无）",
           rule_count, density, timetable_slots)
    ) + ("\n\n【它眼里的你】\n" + _profile_text(app) + "\n\n【现在的状态】\n" + state_digest(app)
         + "\n习惯打卡和复盘是用户的执行记录，请勿用来认定成绩、资格或已交申请。")


def _find_entry(app, kinds=(), words=(), kinds_payload=()):
    entries = app.load_positioning()
    for entry in entries:
        payload = entry.get("payload") or {}
        if payload.get("kind") in kinds_payload:
            return entry
        if any(word in str(entry.get("claim", "")) for word in words):
            return entry
    return None


def parse_locally(text, app):
    """没模型时的规则解析：只认最常用的几类说法，认不出就返回 None。"""
    t = str(text or "").strip()
    if not t:
        return None

    # 撤销刚才那次改动
    if re.search(r"撤销刚才|撤销上一步|撤回上一步|撤销改动|刚才那次", t):
        return {
            "reply": "撤销最近一次改动。",
            "proposal": {"kind": "undo.last", "title": "撤销最近一次改动", "payload": {}},
        }

    # 选决策
    m = re.search(r"辅修.*?(报|不报)", t) or re.search(r"(报|不报).*?辅修", t)
    if m and "辅修" in t:
        return {
            "reply": "辅修选「%s」。" % m.group(1),
            "proposal": {"kind": "decision.set", "title": "辅修选择：%s" % m.group(1),
                         "payload": {"key": "minor", "option": m.group(1)}},
        }
    m = re.search(r"(国赛|数模).*?(冲|放)", t) or re.search(r"(冲|放).*?(国赛|数模)", t)
    if m and re.search(r"国赛|数模", t):
        option = "冲" if "冲" in m.group(0) else "放"
        return {
            "reply": "国赛选「%s」。" % option,
            "proposal": {"kind": "decision.set", "title": "国赛选择：%s" % option,
                         "payload": {"key": "mcm_final", "option": option}},
        }

    # 状态提问：没模型也能答（answer 会走本地状态问答）
    if re.search(r"今天.*(做|干)|先做|该干|完成了几|黄金时段|还剩|清单里", t):
        return {"reply": "", "proposal": {"kind": "answer", "title": "回答",
                                         "payload": {"question": t}}}

    # 周三下午排两小时写报告
    norm = t.replace("两小时", "2小时").replace("两分钟", "2分钟")
    match = re.search(r"周([一二三四五六日])\s*(上午|下午|晚上|早上)?\s*(?:排|留|安排)?\s*(\d+)\s*(?:个)?(小时|分钟)\s*(.+)$", norm)
    if match:
        day = "一二三四五六日".index(match.group(1)) + 1
        minutes = int(match.group(3)) * (60 if match.group(4) == "小时" else 1)
        return {"reply": "看看哪个空档能放下。",
                "proposal": {"kind": "plan.slot", "title": "排一件事",
                             "payload": {"day": day, "period": match.group(2) or "下午",
                                         "minutes": minutes, "title": match.group(5).strip()[:20]}}}

    # 改日常/习惯
    match = re.search(r"日常(?:里)?(?:加|添)(?:上)?(?:一条)?[「]?([^」]+?)[」]?[。！!]?$", t)
    if match:
        return {"reply": "给日常加一条。",
                "proposal": {"kind": "identity.daily", "title": "加一条日常",
                             "payload": {"op": "add", "action": match.group(1).strip()[:20]}}}
    match = re.search(r"(?:删掉|去掉)(?:日常(?:里)?的)?[「]?([^」]+?)[」]?[。！!]?$", t)
    if match and "习惯" not in t:
        return {"reply": "从日常里删掉一条。",
                "proposal": {"kind": "identity.daily", "title": "删一条日常",
                             "payload": {"op": "remove", "match": match.group(1).strip()[:20]}}}
    if re.search(r"重新想.*(日常|这个人)", t):
        return {"reply": "重新想一遍这个人的日常。",
                "proposal": {"kind": "identity.routine", "title": "重想日常", "payload": {}}}

    # 想成为什么样的人
    match = re.search(r"想成为(.{2,30}?)(?:的人)?[。！!]?$", t)
    if match and "的人" in t:
        return {"reply": "记下你想成为的样子。",
                "proposal": {"kind": "identity.set", "title": "记下身份",
                             "payload": {"statement": t.strip()}}}

    # 想让你更了解他
    if re.search(r"聊聊我自己|认识一下自己|认识我|了解我|我是谁", t):
        return {"reply": "问三个问题，我记下来。",
                "proposal": {"kind": "profile.interview", "title": "聊聊你自己",
                             "payload": {}}}

    # 想改善 / 养成习惯：进探索
    if re.search(r"想改善|想养成|养成一个|每天.*(背|练|读|学)|想达到|目标是想", t):
        return {"reply": "先聊两句，问清楚再给方案。",
                "proposal": {"kind": "habit.explore", "title": "聊聊你想改善的事",
                             "payload": {"goal": t[:60]}}}

    # 解决规则冲突
    if re.search(r"以学校为准|学校规则为准|听学校的", t):
        return {"reply": "以学校规则为准。",
                "proposal": {"kind": "conflict.resolve", "title": "以学校为准解决冲突",
                             "payload": {"choice": "school"}}}
    if re.search(r"以我的为准|听我的|按我的规则", t):
        return {"reply": "以你的规则为准。",
                "proposal": {"kind": "conflict.resolve", "title": "以我的为准解决冲突",
                             "payload": {"choice": "mine"}}}
    if re.search(r"两条都保留|都留着|都保留", t):
        return {"reply": "两条都保留，都改成需要你确认。",
                "proposal": {"kind": "conflict.resolve", "title": "两条都保留",
                             "payload": {"choice": "both"}}}

    # 不再认某类
    if re.search(r"不再认|忘掉这类|删掉这类规则", t):
        return {"reply": "好，把这类规则删掉。",
                "proposal": {"kind": "rules.forget", "title": "不再认这类通知",
                             "payload": {"match": ""}}}

    # 撤销完成 / 恢复
    if re.search(r"撤销完成|恢复完成|退回去|改回未做|误点|不小心点", t):
        return {
            "reply": "把标记完成的恢复成未做。",
            "proposal": {"kind": "mark.undo", "title": "撤销「完成」标记", "payload": {"all": True}},
        }

    # 日程密度
    if re.search(r"宽松|踏实|充实", t):
        key = "light" if "宽松" in t else ("full" if "充实" in t else "normal")
        return {
            "reply": "把日程密度切到「%s」。" % {"light": "宽松", "normal": "踏实", "full": "充实"}[key],
            "proposal": {"kind": "density.set", "title": "日程密度改成「%s」"
                         % {"light": "宽松", "normal": "踏实", "full": "充实"}[key],
                         "payload": {"key": key}},
        }

    # 综合测评排名：8/120、8 名、第 8 名
    if re.search(r"排名|名次|综测", t):
        pair = re.search(r"(\d{1,4})\s*[/／]\s*(\d{1,5})", t)
        single = re.search(r"(?:第\s*)?(\d{1,4})\s*名", t)
        entry = _find_entry(app, words=("综合测评排名", "综测排名"), kinds_payload=("rank",))
        if entry and (pair or single):
            payload = dict(entry.get("payload") or {})
            if pair:
                rank, total = int(pair.group(1)), int(pair.group(2))
                payload.update({"kind": "rank", "rank": rank, "total": total})
                claim = "综合测评排名 %d/%d" % (rank, total)
            else:
                rank = int(single.group(1))
                payload.update({"kind": "rank", "rank": rank})
                claim = "综合测评排名 第 %d 名" % rank
            proposal = {"kind": "positioning.update",
                        "title": "把 %s 补成「%s」" % (entry.get("id"), claim),
                        "payload": {"id": entry.get("id"), "claim": claim, "payload": payload}}
            ref = _evidence_from(t)
            if ref:
                proposal["payload"]["evidence"] = [{"kind": "提交的材料", "ref": ref}]
                proposal["payload"]["missing"] = []
                proposal["title"] += "，附证据"
            return {"reply": "把 %s 补成「%s」。" % (entry.get("id"), claim), "proposal": proposal}

    # 某门课改了分数
    for entry in app.load_positioning():
        payload = entry.get("payload") or {}
        name = str(payload.get("name") or "")
        if not name:
            continue
        match = re.search(re.escape(name) + r"[^\d]{0,8}(\d{2,3})\s*分", t)
        if match:
            score = int(match.group(1))
            new_payload = dict(payload, score=score)
            claim = "%s %d 分" % (name, score)
            return {
                "reply": "把「%s」的分数改成 %d。" % (name, score),
                "proposal": {"kind": "positioning.update",
                             "title": "把 %s（%s）改成 %s 分" % (entry.get("id"), name, score),
                             "payload": {"id": entry.get("id"), "claim": claim,
                                         "payload": new_payload,
                                         "evidence": [{"kind": "成绩单", "ref": "用户提供的成绩"}]}},
            }

    # 排程整体提前 / 延后：把复习全部提前一天
    match = re.search(r"(复习|兴趣|排程)[^，。]{0,8}?(提前|推前|延后|推后)\s*([一二两三四五六七\d]+)\s*天", t)
    if match:
        target = match.group(1)
        direction = -1 if match.group(2) in ("提前", "推前") else 1
        days = _cn_number(match.group(3))
        if days:
            return {
                "reply": "把「%s」排程%s %d 天。" % (target, "提前" if direction < 0 else "延后", days),
                "proposal": {"kind": "plan.shift",
                             "title": "%s 排程%s %d 天" % (target, "提前" if direction < 0 else "延后", days),
                             "payload": {"match": target, "days": direction * days}},
            }

    # 说了"提前"但没说几天：先问清楚，不猜
    if re.search(r"(复习|兴趣|排程)", t) and re.search(r"提前|推前|延后|推后|挪", t):
        return {
            "reply": "提前/延后几天？比如「把复习排程提前一天」；也可以说「把周末的复习挪到周五」。",
            "proposal": {"kind": "none", "title": "", "payload": {}},
        }

    # 改某个事件的截止：把奖学金的截止改成 11-25 12:00
    match = re.search(
        r"(.{2,12}?)(?:的)?截止(?:时间)?(?:改|调整|调|挪|提前|延后)?(?:到|为|成)?\s*"
        r"(\d{4}-\d{1,2}-\d{1,2}|\d{1,2}-\d{1,2})(?:\s+(\d{1,2}):(\d{2}))?", t)
    if match:
        key = _match_event(match.group(1), app)
        if key:
            stamp = match.group(2)
            if len(stamp.split("-")[0]) != 4:
                stamp = "2026-" + stamp
            hh = match.group(3) or "23"
            mm = match.group(4) or "59"
            deadline = "%sT%02d:%s" % (stamp, int(hh), mm)
            name = (app.rules().get("events") or {}).get(key, {}).get("name", key)
            return {
                "reply": "把「%s」的截止改成 %s。" % (name, "%s %s:%s" % (stamp, hh, mm)),
                "proposal": {"kind": "deadline.set",
                             "title": "%s 截止改为 %s %s:%s" % (name, stamp, hh, mm),
                             "payload": {"event": key, "deadline": deadline, "reason": "用户更正"}},
            }

    # 加规则：省级一等奖 +6 分
    match = re.search(r"(?:加|新增|添加)(?:一条|一个)?规则[：:]?\s*(.+)", t)
    if match:
        body = match.group(1).strip()
        score_match = re.search(r"(\d+(?:\.\d+)?)\s*分", body)
        score = float(score_match.group(1)) if score_match else None
        label = re.sub(r"[+＋]?\s*\d+(?:\.\d+)?\s*分", "", body).strip("， ,。")
        if label:
            item = {"kind": "加分", "label": label[:40]}
            if score is not None:
                item["score"] = score
            return {"reply": "加一条规则：%s%s。" % (label, ("（%s 分）" % score) if score is not None else ""),
                    "proposal": {"kind": "rules.add", "title": "加规则：%s" % label,
                                 "payload": {"items": [item]}}}
    return None


CN_DIGITS = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7}


def _cn_number(text):
    text = str(text).strip()
    if text.isdigit():
        return int(text)
    return CN_DIGITS.get(text, 0)


def _match_event(text, app):
    """把「奖学金」「数模」这类说法对到事件 key 上。"""
    events = app.rules().get("events") or {}
    for key, config in events.items():
        names = [config.get("name") or ""] + list(config.get("aliases") or [])
        for name in names:
            if name and name in text:
                return key
    return None


def _evidence_from(text):
    match = re.search(r"(?:证据|材料|证明)(?:是|为|：|:)?\s*([^，,。;；\n]{2,40})", text)
    return match.group(1).strip() if match else ""


def parse(content):
    text = str(content).strip()
    text = re.sub(r"^```(?:json)?\s*", "", text)
    text = re.sub(r"\s*```$", "", text)
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise interview.ModelUnavailable("助手输出不是合法 JSON") from exc
    if not isinstance(data, dict):
        raise interview.ModelUnavailable("助手输出必须是 JSON 对象")
    return data


def propose(text, app):
    """优先让模型听懂；没配模型时退回规则解析（演示时 key 掉了也不至于全哑）。"""
    try:
        return _stamp_risk(propose_with_model(text, app))
    except interview.ModelUnavailable as exc:
        local = parse_locally(text, app)
        if local is not None:
            local["reply"] = "（暂未接模型，我用规则听懂了这句）" + local["reply"]
            local["offline"] = True
            return _stamp_risk(local)
        return _stamp_risk({
            "reply": "现在没配模型，我只能听懂少数固定说法：切日程密度、补综测排名、改某门课分数、加规则。"
                     "配一次就能听懂任意说法：关掉服务窗口 → 双击「配置模型.bat」填 key → 重新启动。"
                     "（原因：%s）" % str(exc)[:80],
            "proposal": {"kind": "none", "title": "", "payload": {}},
            "offline": True,
        })


def propose_with_model(text, app):
    """调模型，返回 {reply, proposal}；不落盘。"""
    content = interview.chat_json(
        [
            {"role": "system", "content": SYSTEM.replace("{context}", context(app))
             + "\n\n【相似经验】\n" + ("\n".join(memories(app, text)) or "（没有相似经验）")},
            {"role": "user", "content": str(text).strip()},
        ],
        max_tokens=1600,
    )
    data = parse(content)
    proposal = data.get("proposal") or {"kind": "none", "title": "", "payload": {}}
    if not isinstance(proposal, dict):
        raise interview.ModelUnavailable("proposal 必须是对象")
    kind = proposal.get("kind") or "none"
    if kind not in KINDS:
        kind = "none"
    steps = [str(item).strip()[:40] for item in (data.get("steps") or []) if str(item).strip()][:3]
    plan = None
    raw_plan = data.get("plan")
    if isinstance(raw_plan, dict):
        clean_steps = []
        for step in (raw_plan.get("steps") or [])[:4]:
            if not isinstance(step, dict):
                continue
            step_kind = str(step.get("kind") or "")
            if step_kind not in KINDS or step_kind in ("none", "answer"):
                continue
            clean_steps.append({
                "kind": step_kind,
                "title": str(step.get("title") or "").strip()[:60],
                "payload": step.get("payload") if isinstance(step.get("payload"), dict) else {},
            })
        if len(clean_steps) >= 2:
            plan = {"goal": str(raw_plan.get("goal") or "").strip()[:60], "steps": clean_steps}
    result = {
        "reply": str(data.get("reply") or "").strip(),
        "steps": steps,
        "plan": plan,
        "proposal": {
            "kind": kind,
            "title": str(proposal.get("title") or "").strip()[:80],
            "payload": proposal.get("payload") if isinstance(proposal.get("payload"), dict) else {},
        },
    }
    if kind == "none":
        result["proposal"]["payload"] = {}
    return result


# --------------------------------------------------------------------------
# 应用：确认之后才走这里。所有输入都重新校验，不信前端。
# --------------------------------------------------------------------------

def apply(proposal, app):
    kind = (proposal or {}).get("kind")
    payload = (proposal or {}).get("payload") or {}
    if kind not in KINDS or kind == "none":
        raise ValueError("没有可执行的修改")

    if kind == "positioning.update":
        return update_positioning(payload, app)
    if kind == "positioning.add":
        return add_positioning(payload, app)
    if kind == "rules.add":
        return add_rules(payload, app)
    if kind == "timetable.set":
        return set_timetable(payload, app)
    if kind == "density.set":
        return set_density(payload, app)
    if kind == "plan.shift":
        return shift_plan(payload, app)
    if kind == "plan.remove":
        return remove_plan(payload, app)
    if kind == "deadline.set":
        return set_deadline(payload, app)
    if kind == "mark.undo":
        return set_marks(payload, app, "")
    if kind == "mark.done":
        return set_marks(payload, app, "done")
    if kind == "action.set":
        return set_action(payload, app)
    if kind == "decision.set":
        return set_decision(payload, app)
    if kind == "undo.last":
        return undo_last(payload, app)
    if kind == "time.log":
        return log_time(payload, app)
    if kind == "learn.note":
        return learn_note(payload, app)
    if kind == "positioning.delete":
        return delete_positioning(payload, app)
    if kind == "identity.set":
        return set_identity(payload, app)
    if kind == "identity.daily":
        return edit_identity_daily(payload, app)
    if kind == "output.edit":
        return edit_output(payload, app)
    if kind == "plan.slot":
        payload = payload or {}
        result = app.plan_slot(payload.get("day") or 3, payload.get("period") or "",
                               payload.get("minutes") or 60, payload.get("title") or "一件事")
        return {"summary": "排上了：" + result["summary"],
                "changes": [{"title": "日程", "after": result["summary"]}]}
    if kind == "identity.habit":
        return edit_identity_habit(payload, app)
    if kind == "identity.routine":
        return regenerate_identity(payload, app)
    if kind == "conflict.resolve":
        return resolve_conflict(payload, app)
    if kind == "schedule.block":
        return block_schedule(payload, app)
    if kind == "schedule.clear":
        return clear_blackout(payload, app)
    if kind == "rules.forget":
        return forget_rule(payload, app)
    raise ValueError("未知动作：%s" % kind)


def update_positioning(payload, app):
    entry_id = str(payload.get("id") or "").strip()
    entries = app.load_positioning()
    target = next((entry for entry in entries if entry.get("id") == entry_id), None)
    if target is None:
        raise ValueError("定位表里没有 %s" % (entry_id or "这条"))

    # 必须在改动之前留快照，否则 before 和 after 会是同一个对象
    before_snapshot = {"claim": target.get("claim"), "status": target.get("status"),
                       "payload": dict(target.get("payload") or {}),
                       "evidence": list(target.get("evidence") or []),
                       "missing": list(target.get("missing") or [])}

    changed = []
    claim = payload.get("claim")
    if isinstance(claim, str) and claim.strip() and claim.strip() != target.get("claim"):
        target["claim"] = claim.strip()[:80]
        changed.append("内容")

    data = payload.get("payload")
    if isinstance(data, dict) and data:
        merged = dict(target.get("payload") or {})
        merged.update(data)
        target["payload"] = merged
        changed.append("结构化字段")

    if "evidence" in payload:
        evidence = payload.get("evidence")
        if isinstance(evidence, list):
            target["evidence"] = [ev for ev in evidence if isinstance(ev, dict)]
        elif isinstance(evidence, str) and evidence.strip():
            target["evidence"] = [{"kind": "说明", "ref": evidence.strip()}]
        else:
            target["evidence"] = []
        changed.append("证据")

    if "missing" in payload:
        missing = payload.get("missing")
        if isinstance(missing, list):
            target["missing"] = [str(item) for item in missing if str(item).strip()]
        elif isinstance(missing, str) and missing.strip():
            target["missing"] = [missing.strip()]
        else:
            target["missing"] = []
        changed.append("待补材料")

    # 人工改状态：放在自动裁定之后应用，用户说了算
    manual_status = payload.get("status") if isinstance(payload.get("status"), str) else None
    if manual_status in ("evidenced", "self_reported", "missing") and manual_status != target.get("status"):
        changed.append("状态")

    if not changed:
        raise ValueError("这次修改没有任何字段变化")

    # 状态由规则裁定：补了证据就按证据算，没证据就退回自述/缺证据
    if "evidence" in payload:
        if target.get("evidence"):
            target["status"] = "evidenced"
        elif target.get("status") == "evidenced":
            target["status"] = "self_reported"
    target = positioning.adjudicate(target)
    if manual_status in ("evidenced", "self_reported", "missing"):
        target["status"] = manual_status
    for index, entry in enumerate(entries):
        if entry.get("id") == entry_id:
            entries[index] = target
    app.save_positioning(entries)
    changes = [
        {"label": "内容", "before": before_snapshot["claim"], "after": target.get("claim")},
        {"label": "状态", "before": status_text(before_snapshot["status"]),
         "after": status_text(target.get("status"))},
    ]
    if before_snapshot["missing"] != target.get("missing"):
        changes.append({"label": "待补材料",
                        "before": "、".join(before_snapshot["missing"]) or "—",
                        "after": "、".join(target.get("missing") or []) or "—"})
    if before_snapshot["evidence"] != target.get("evidence"):
        changes.append({"label": "证据",
                        "before": "%d 条" % len(before_snapshot["evidence"]),
                        "after": "%d 条" % len(target.get("evidence") or [])})
    return {
        "summary": "%s 已更新（%s），状态按证据重算为「%s」" % (
            entry_id, "、".join(changed), status_text(target.get("status"))),
        "report": app.compute(),
        "changes": changes,
    }


def add_positioning(payload, app):
    claim = str(payload.get("claim") or "").strip()
    if not claim:
        raise ValueError("新增定位缺内容")
    item = {
        "dim": str(payload.get("dim") or "经历"),
        "claim": claim[:80],
        "payload": payload.get("payload") if isinstance(payload.get("payload"), dict) else {},
        "evidence": [ev for ev in (payload.get("evidence") or []) if isinstance(ev, dict)],
        "missing": [str(x) for x in (payload.get("missing") or []) if str(x).strip()],
    }
    result = app.add_positioning([item])
    if not result.get("added"):
        raise ValueError("这条已经存在，没有重复写入")
    return {"summary": "已新增定位：%s" % claim[:40],
            "report": result.get("report") or app.compute(),
            "changes": [{"label": "新增定位", "before": "—", "after": claim[:40]}]}


def add_rules(payload, app):
    items = payload.get("items")
    if not isinstance(items, list) or not items:
        raise ValueError("没有可写入的规则")
    result = app.save_rules(items)
    if not result.get("added"):
        raise ValueError("规则已存在，没有重复写入")
    return {"summary": "已写入 %d 条规则" % result["added"],
            "report": result.get("report") or app.compute(),
            "changes": [{"label": "新增规则", "before": "—", "after": str(item.get("label") or "")[:30]}
                        for item in items[:3]]}


def set_timetable(payload, app):
    text = str(payload.get("text") or "").strip()
    if not text:
        raise ValueError("课表内容为空")
    result = app.save_timetable(text)
    return {"summary": "课表已更新（%d 节）" % result.get("slots", 0),
            "report": result.get("report") or app.compute(),
            "changes": [{"label": "课表", "before": "旧课表", "after": "%d 节" % result.get("slots", 0)}]}


def set_density(payload, app):
    key = str(payload.get("key") or "").strip()
    if key not in ("light", "normal", "full"):
        raise ValueError("密度只能是 light / normal / full")
    result = app.save_density(key)
    return {"summary": "日程密度已切到「%s」" % {"light": "宽松", "normal": "踏实", "full": "充实"}[key],
            "report": result.get("report") or app.compute(),
            "changes": [{"label": "日程密度", "before": "原设置", "after": {"light": "宽松", "normal": "踏实", "full": "充实"}[key]}]}


def _plan_items(app):
    import plan as plan_mod
    ops = (app.overrides() or {}).get("plan") or []
    return plan_mod.build(app.data / "positioning.json", app.data / "timetable.json",
                          app.density(), ops=ops)


def shift_plan(payload, app):
    match = str(payload.get("match") or "").strip()
    title = str(payload.get("title") or "").strip()
    try:
        days = int(payload.get("days") or 0)
    except (TypeError, ValueError):
        days = 0
    if not match and not title:
        raise ValueError("要调整哪一类排程？例如「复习」")
    if not days:
        raise ValueError("提前/延后几天？")
    before = _plan_items(app)
    def _hit(item):
        return item.get("title") == title if title else match in item.get("title", "")
    affected = sum(1 for item in (before.get("study") or []) + (before.get("interest") or []) if _hit(item))
    if not affected:
        raise ValueError("本周排程里没有这一条")
    movable = [item for item in (before.get("study") or []) + (before.get("interest") or [])
               if _hit(item) and max(1, min(7, int(item.get("day", 1)) + days)) != int(item.get("day", 1))]
    if not movable:
        raise ValueError("这些排程已经到边界（周一/周日），没法再%s" % ("提前" if days < 0 else "延后"))
    op = {"op": "shift", "days": days}
    if title:
        op["title"] = title
    else:
        op["match"] = match
    app.save_overrides({"plan": [op]})
    after = _plan_items(app)
    before_map = {(item["title"], item["start"]): item
                  for item in (before.get("study") or []) + (before.get("interest") or [])}
    changes = []
    for item in (after.get("study") or []) + (after.get("interest") or []):
        if not item.get("adjusted"):
            continue
        old_item = before_map.get((item["title"], item["start"]))
        if not old_item:
            continue
        changes.append({
            "label": item["title"],
            "before": "%s %s" % (old_item.get("day_name"), old_item.get("start")),
            "after": "%s %s" % (item.get("day_name"), item.get("start")),
        })
    moved = len(changes)
    return {"summary": "%s%s %d 天（这次动到 %d 条）" % (
        (title or match), "提前" if days < 0 else "延后", abs(days), moved),
        "report": app.compute(), "changes": changes}


def remove_plan(payload, app):
    match = str(payload.get("match") or "").strip()
    title = str(payload.get("title") or "").strip()
    if not match and not title:
        raise ValueError("要删掉哪一类？")
    before = _plan_items(app)

    def _hit(item):
        if title:
            return item.get("title") == title
        if match in item.get("title", ""):
            return True
        return any(word in match for word in ("兴趣", "留给自己")) and item.get("kind") == "interest"

    affected = sum(1 for item in (before.get("study") or []) + (before.get("interest") or []) if _hit(item))
    if not affected:
        raise ValueError("本周排程里没有这一条")
    removed = [(item.get("day_name"), item.get("title"))
               for item in (before.get("study") or []) + (before.get("interest") or []) if _hit(item)]
    op = {"op": "remove"}
    if title:
        op["title"] = title
    else:
        op["match"] = match
    app.save_overrides({"plan": [op]})
    return {"summary": "已从本周排程里去掉 %d 条「%s」" % (affected, title or match),
            "report": app.compute(),
            "changes": [{"label": title, "before": "%s" % day, "after": "已移除"}
                        for day, title in removed][:6]}


def _find_action(app, match):
    facts = app.compute(with_marks=False)
    if not match:
        raise ValueError("要改哪一条？说个任务名里的词")
    targets = [item for item in facts.get("actions") or [] if match in (item.get("name") or "")]
    if not targets:
        raise ValueError("清单里没有含「%s」的任务" % match)
    return targets[0]


def set_action(payload, app):
    payload = payload or {}
    action = _find_action(app, str(payload.get("match") or "").strip())
    patch = {}
    if payload.get("lane"):
        patch["lane"] = payload["lane"]
    if payload.get("name"):
        patch["name"] = payload["name"]
    if not patch:
        raise ValueError("没说改成什么")
    action_id, clean = app.update_action(action["id"], patch)
    bits = []
    if "lane" in clean:
        bits.append("挪到「%s」" % clean["lane"])
    if "name" in clean:
        bits.append("改名「%s」" % clean["name"])
    return {"summary": "%s %s" % (action["name"], "、".join(bits)),
            "changes": [{"name": action["name"], "after": clean}]}


def set_decision(payload, app):
    payload = payload or {}
    key = str(payload.get("key") or "").strip()
    option = str(payload.get("option") or "").strip()
    result = app.save_decision({"key": key, "option": option})
    return {"summary": result["summary"], "changes": [{"decision": key, "option": option}]}


def undo_last(payload, app):
    payload = payload or {}
    change_id = str(payload.get("id") or "").strip()
    history = app.load_changelog()
    if not change_id:
        for entry in reversed(history):
            if not entry.get("undone") and entry.get("snapshot"):
                change_id = entry.get("id")
                title = entry.get("title") or entry.get("kind")
                break
        else:
            raise ValueError("没有可撤销的改动")
    else:
        entry = next((item for item in history if item.get("id") == change_id), None)
        title = (entry or {}).get("title") or change_id
    result = app.undo_change(change_id)
    return {"summary": "撤销了「%s」：%s" % (title, result.get("summary") or "已恢复"),
            "changes": [{"undo": change_id}]}


def log_time(payload, app):
    payload = payload or {}
    result = app.save_timegrid({
        "key": str(payload.get("key") or "").strip(),
        "kind": str(payload.get("kind") or "task"),
        "label": str(payload.get("label") or "")[:24],
        "energy": str(payload.get("energy") or "flat"),
    })
    return {"summary": result["summary"], "changes": [{"time": payload.get("key")}]}


def learn_note(payload, app):
    payload = payload or {}
    result = app.learn_from_user({
        "question": str(payload.get("question") or "").strip(),
        "event": str(payload.get("event") or "other").strip(),
        "answer": str(payload.get("answer") or "").strip(),
    })
    return {"summary": result["summary"], "changes": [{"learned": payload.get("question")}]}


def delete_positioning(payload, app):
    payload = payload or {}
    entry_id = str(payload.get("id") or "").strip()
    if not entry_id:
        raise ValueError("要删哪条定位？给我 id")
    app.delete_positioning(entry_id)
    return {"summary": "删掉了定位 %s" % entry_id, "changes": [{"deleted": entry_id}]}


def block_schedule(payload, app):
    """封几天：排程自动绕开，建议时段顺延。"""
    payload = payload or {}
    start = str(payload.get("start") or "").strip()
    end = str(payload.get("end") or start).strip()
    reason = str(payload.get("reason") or "").strip()
    if not start:
        raise ValueError("要封哪几天？给我开始日期")
    result = app.add_blackout(start, end, reason)
    return {"summary": result["summary"], "changes": [{"title": "不可用时间", "after": result["summary"]}]}


def clear_blackout(payload, app):
    payload = payload or {}
    result = app.clear_blackout(str(payload.get("id") or ""))
    return {"summary": result["summary"], "changes": [{"title": "不可用时间", "after": "已取消"}]}


def resolve_conflict(payload, app):
    """按用户的说法解决一条冲突：以学校为准 / 以我的为准 / 两条都保留。"""
    import conflict
    payload = payload or {}
    choice = str(payload.get("choice") or "").strip()
    if choice not in ("school", "mine", "both"):
        raise ValueError("要说清以谁为准：school / mine / both")
    items = conflict.detect_rules(app.rules())
    if not items:
        raise ValueError("现在没有规则冲突")
    wanted_event = str(payload.get("event") or "").strip()
    wanted_family = str(payload.get("family") or "").strip()
    item = next((entry for entry in items
                 if (entry.get("event") or "").startswith(wanted_event)
                 and (not wanted_family or wanted_family in str(entry.get("family") or ""))), None)
    item = item or items[0]
    result = app.resolve_conflict(item, choice)
    return {"summary": result["summary"],
            "changes": [{"title": item.get("message") or "", "after": result["summary"]}]}


def forget_rule(payload, app):
    """不再认某一类学来的通知。"""
    import conflict
    payload = payload or {}
    match = str(payload.get("match") or "").strip()
    rules = app.rules()
    events = rules.get("events") or {}
    learned = [key for key in events if str(key).startswith("learn_")]
    if not learned:
        raise ValueError("规则库里还没有学来的规则")
    key = next((key for key in learned
                if match and (match in key or match in str(events[key].get("name") or ""))), None)
    if key is None:
        names = "、".join(str(events[item].get("name") or item) for item in learned[:3])
        raise ValueError("要忘掉哪一类？现在有：%s" % names)
    result = app.forget_rule(key)
    return {"summary": result["summary"], "changes": [{"title": events[key].get("name") or key,
                                                       "after": "已删除"}]}


def edit_output(payload, app):
    payload = payload or {}
    kind = str(payload.get("kind") or "").strip()
    text = str(payload.get("text") or "").strip()[:60]
    if len(text) < 2:
        raise ValueError("改成什么？给一句新的")
    if kind == "notes":
        import agent_notes
        cache = agent_notes.cached(app.data)
        notes = list(cache.get("notes") or [])
        index = int(payload.get("index") or 1) - 1
        if index < 0 or index >= len(notes):
            raise ValueError("没有第 %d 条" % (index + 1))
        notes[index] = text
        agent_notes.save_user(app.data, notes, cache.get("headline") or "")
        return {"summary": "改了它写给你的第 %d 条：%s" % (index + 1, text),
                "changes": [{"title": "输出", "after": text}]}
    if kind == "roles":
        import decision3
        key = str(payload.get("key") or "").strip()
        role = str(payload.get("role") or "").strip()
        if role not in ("executor", "bystander", "worst"):
            raise ValueError("角色只能是 executor / bystander / worst")
        notes = decision3.load(app.data)
        item = notes.get(key) or decision3.fallback({"options": []})
        item[role] = text
        item["source"] = "user"
        notes[key] = item
        decision3.save(app.data, notes)
        return {"summary": "改了三角色里的 %s：%s" % (role, text),
                "changes": [{"title": "输出", "after": text}]}
    raise ValueError("只能改 notes 或 roles")


def edit_identity_daily(payload, app):
    payload = payload or {}
    result = app.identity_edit_daily(
        str(payload.get("op") or "add"), str(payload.get("match") or ""),
        str(payload.get("action") or ""), payload.get("minutes"), str(payload.get("why") or ""))
    return {"summary": result["summary"], "changes": [{"title": "日常小动作", "after": result["summary"]}]}


def edit_identity_habit(payload, app):
    payload = payload or {}
    result = app.identity_edit_habit(
        str(payload.get("op") or "update"), str(payload.get("match") or ""),
        payload.get("days"), str(payload.get("start") or ""),
        payload.get("minutes"), str(payload.get("name") or ""))
    return {"summary": result["summary"], "changes": [{"title": "身份习惯", "after": result["summary"]}]}


def regenerate_identity(payload, app):
    result = app.identity_regenerate()
    return {"summary": result["summary"], "changes": [{"title": "这个人的日常", "after": "重新生成"}]}


def set_identity(payload, app):
    import identity
    statement = str((payload or {}).get("statement") or "").strip()
    if len(statement) < 4:
        raise ValueError("用一句话说你想要成为什么样的人")
    item = identity.save(app.data, statement)
    try:
        import identity_routine
        identity_routine.clear_cache(app, item["statement"])
    except Exception:
        pass
    return {"summary": "记下了：你想成为「%s」" % item["statement"],
            "changes": [{"title": "身份", "after": item["statement"]}]}


def set_marks(payload, app, state):
    """标记完成 / 撤销完成：按任务名匹配，落库后整页重算。"""
    payload = payload or {}
    facts = app.compute(with_marks=False)
    actions = facts.get("actions") or []
    marks = app.marks() if hasattr(app, "marks") else {}
    match = str(payload.get("match") or "").strip()

    if state == "" and (payload.get("all") or not match):
        targets = [item for item in actions if marks.get(item.get("id"))]
        if not targets:
            raise ValueError("现在没有标记完成的任务")
    else:
        if not match:
            raise ValueError("要改哪一条？说个任务名里的词就行")
        targets = [item for item in actions if match in (item.get("name") or "")]
        if not targets:
            raise ValueError("清单里没有含「%s」的任务" % match)

    for item in targets:
        app.save_mark(item["id"], state)

    if state == "":
        summary = "恢复了 %d 条：%s" % (len(targets), "、".join(item["name"] for item in targets))
    else:
        summary = "标记完成 %d 条：%s" % (len(targets), "、".join(item["name"] for item in targets))
    return {"summary": summary, "changes": [{"name": item["name"]} for item in targets]}


def set_deadline(payload, app):
    from datetime import datetime
    key = str(payload.get("event") or "").strip()
    value = str(payload.get("deadline") or "").strip()
    events = app.rules().get("events") or {}
    if key not in events:
        raise ValueError("没有这个事件：%s" % (key or "空"))
    if len(value) == 10:
        value += "T23:59"
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        raise ValueError("时间格式要写成 2026-11-25 12:00 或 2026-11-25") from None
    before_facts = app.compute()
    before_event = next((item for item in before_facts.get("events") or []
                         if item.get("key") == key), {})
    before_text = before_event.get("deadline_display") or "无硬截止"
    app.save_overrides({"deadlines": {key: {
        "deadline": parsed.isoformat(timespec="minutes"),
        "reason": str(payload.get("reason") or "用户更正")[:60],
    }}})
    return {"summary": "%s 的截止已改为 %s（人工更正，判定仍按新截止重算）"
                       % (events[key].get("name", key), parsed.strftime("%m-%d %H:%M")),
            "report": app.compute(),
            "changes": [{"label": "%s 截止" % events[key].get("name", key),
                         "before": before_text,
                         "after": parsed.strftime("%Y-%m-%d %H:%M")}]}


ANSWER_PROMPT = """你是「先手」的助手，在回答学生关于某个任务的问题。
只能依据下面给你的【资料】回答，不许用常识补事实。
每条结论后面用 [条目id] 标来源；资料里没有的，直接说"资料里没有，我不敢编"。
回答控制在 120 字以内，说人话，不要罗列。

【资料】
%s

【问题】
%s

只输出 JSON：{"reply":"...","cite":["kb-xxx"]}
"""


def impact(before, after, steps=()):
    """变化卡下面那一行「连带影响」：compute 前后对比，最多两条，不打印全量 diff。

    为什么单独做一个函数：用户改完数据，真正想知道的不是「哪个字段变了」，
    而是「我今天该干的事变没变」。这行字必须是算出来的，不是模型编的。
    """
    lines = []

    def today(facts):
        item = next((action for action in facts.get("actions") or []
                     if action.get("lane") == "今天"), None)
        return item.get("name") if item else ""

    before_today, after_today = today(before), today(after)
    if before_today != after_today:
        lines.append("今天：%s → %s" % (before_today or "空", after_today or "空"))

    before_lanes = before.get("lanes") or {}
    after_lanes = after.get("lanes") or {}
    changed_lane = ["%s %s→%s" % (lane, before_lanes.get(lane, 0), after_lanes.get(lane, 0))
                    for lane in ("今天", "本周", "等待前置", "可延后")
                    if before_lanes.get(lane, 0) != after_lanes.get(lane, 0)]
    if changed_lane and len(lines) < 2:
        lines.append("泳道：" + "、".join(changed_lane))

    if len(lines) < 2:
        before_pos = {item.get("id"): item.get("status") for item in before.get("positioning") or []}
        after_pos = {item.get("id"): item.get("status") for item in after.get("positioning") or []}
        for step in steps or []:
            if step.get("kind") != "positioning.update":
                continue
            entry_id = str((step.get("payload") or {}).get("id") or "")
            if entry_id and before_pos.get(entry_id) != after_pos.get(entry_id):
                lines.append("定位 %s：%s → %s" % (
                    entry_id, status_text(before_pos.get(entry_id)),
                    status_text(after_pos.get(entry_id))))
                break

    if not lines:
        lines.append("今天那件不变")
    return lines[:2]


# 门槛类线索：从知识库原文里找「前 30%」「前 10 名」「排名…」这类可沉淀成定位的说法。
THRESHOLD_RE = re.compile(r"(前\s*\d+\s*%|前\s*\d+\s*名|前\s*[一二三四五六七八九十]+\s*名|排名\s*前\s*\d+\s*%)")

BRIDGE_LABELS = {
    "learn.note": "把这条答案记进知识库",
    "deadline.set": "把这个事件的截止排进日程",
    "positioning.add": "把这个门槛变成定位",
}


def bridges(question, hits, app=None, event_key=""):
    """回答卡的「接续动作」：确定性判断答案里有没有可执行信息，最多三类。

    这一步只产出「待确认的提案」，绝不落盘；点一下才转成预演卡。
    没有可执行信息就不显示，不硬凑。
    """
    out = []
    question = str(question or "").strip()
    hits = [item for item in (hits or []) if isinstance(item, dict)]
    if not question or not hits:
        return out

    # 1) 记进知识库：只要检索到了原文，这条答案就值得沉淀（永远可用）
    out.append({
        "kind": "learn.note",
        "risk": risk_of("learn.note"),
        "label": BRIDGE_LABELS["learn.note"],
        "title": "把这条答案记进知识库",
        "hint": "答案转成一条知识库条目，下次问同类问题会先查到它",
        "payload": {
            "question": question[:160],
            "event": event_key or "other",
            "answer": "；".join(str(item.get("title") or item.get("text") or "")[:60]
                               for item in hits[:2]),
        },
    })

    events = {}
    if app is not None:
        try:
            events = {item.get("key"): item for item in (app.compute().get("events") or [])}
        except Exception:
            events = {}

    # 2) 把截止排进日程：只有「答案指向某个事件、且这个事件真有硬截止」时才有
    target = events.get(event_key) if event_key else None
    if target and target.get("deadline"):
        out.append({
            "kind": "deadline.set",
            "risk": risk_of("deadline.set"),
            "label": BRIDGE_LABELS["deadline.set"],
            "title": "确认截止并写进日程：%s" % (target.get("deadline_display") or ""),
            "hint": "按这条答案里的截止时间写一条人工确认，判定按新截止重算",
            "payload": {
                "event": target.get("key"),
                "deadline": str(target.get("deadline"))[:16],
                "reason": "按回答确认截止",
            },
        })

    # 3) 把门槛变成定位：答案原文里出现「前 30% / 前 10 名」这类门槛，
    #    且用户在问「够不够 / 门槛 / 要求 / 资格」时才提 —— 否则是硬凑。
    asks_threshold = any(word in question for word in ("门槛", "要求", "资格", "够不够", "够吗", "差多少"))
    if asks_threshold:
        for item in hits:
            haystack = "%s %s" % (item.get("title") or "", item.get("text") or "")
            match = THRESHOLD_RE.search(haystack)
            if not match:
                continue
            out.append({
                "kind": "positioning.add",
                "risk": risk_of("positioning.add"),
                "label": BRIDGE_LABELS["positioning.add"],
                "title": "把门槛变成一条定位：达到%s" % match.group(1),
                "hint": "门槛写进定位表，缺什么会跟着算出来",
                "payload": {
                    "dim": "资格",
                    "claim": "达到门槛：%s" % match.group(1),
                    "payload": {},
                    "evidence": [],
                    "missing": [str(item.get("title") or "门槛证据")[:40]],
                },
            })
            break

    return out[:3]


def answer_locally(question, app):
    """不靠模型也能答"我现在什么状态"：从事实、标记、记录里拼。"""
    text = str(question or "")
    try:
        import build
        facts = app.compute()
    except Exception:
        return None

    actions = facts.get("actions") or []
    today = next((item for item in actions if item.get("lane") == "今天"), None)
    marks = app.marks() if hasattr(app, "marks") else {}

    if any(word in text for word in ("今天", "先做", "该干", "做什么", "该做")):
        if today is None:
            reply = "今天清单是空的——要么都做完了，要么都在等前置。"
        else:
            slot = ""
            due = str(today.get("due_end") or "")[:10]
            reply = "今天只做「%s」。" % today.get("name")
            if due:
                reply += "截止 %s。" % due
            reply += "它卡在「%s」上。" % (today.get("event_name") or today.get("event_key") or "前置条件")
        return {"reply": reply, "steps": ["没开模型：直接读当前状态"],
                "sources": [], "rounds": []}

    if any(word in text for word in ("完成", "做了几", "进度")):
        states = [value.get("state") if isinstance(value, dict) else value for value in marks.values()]
        done = len([state for state in states if state in ("done", "skip")])
        dropped = len([state for state in states if state == "dropped"])
        reply = "你已经标记完成 %d 件" % done
        if dropped:
            reply += "，不做 %d 件" % dropped
        reply += "。清单里还剩 %d 件。" % len(actions)
        return {"reply": reply, "steps": ["没开模型：数的是 marks.json"],
                "sources": [], "rounds": []}

    if any(word in text for word in ("黄金", "时间", "效率", "浪费")):
        try:
            import json as _json
            import timegrid
            path = app.data / "timegrid.json"
            records = (_json.loads(path.read_text("utf-8")) or {}).get("records") if path.exists() else {}
            tt = _json.loads((app.data / "timetable.json").read_text("utf-8"))
            info = timegrid.summary(timegrid.build_grid(tt.get("slots") or [], [], records or {}))
            if not info["recorded"]:
                reply = "时间表还没记过：先记今天三格（早/中/晚），我才能说黄金时段。"
            else:
                golden = "、".join("%02d:00" % hour for hour in info["golden"]) or "还没识别"
                reply = ("你记了 %d 格：正事 %d 分钟、休息 %d、浪费 %d；黄金时段 %s。"
                         % (info["recorded"], info["minutes"]["task"], info["minutes"]["rest"],
                            info["minutes"]["waste"], golden))
            return {"reply": reply, "steps": ["没开模型：读的是时间-精力表"],
                    "sources": [], "rounds": []}
        except Exception:
            return None

    if any(word in text for word in ("还剩", "清单", "几件")):
        lanes = facts.get("lanes") or {}
        return {"reply": "今天 %d 件、本周 %d 件、等待前置 %d 件、可延后 %d 件。"
                         % (lanes.get("今天", 0), lanes.get("本周", 0),
                            lanes.get("等待前置", 0), lanes.get("可延后", 0)),
                "steps": ["没开模型：数的泳道"],
                "sources": [], "rounds": []}
    return None


def reflect(steps, before, after):
    """反思：这一步到底改了什么，和预演对不对得上。全是数出来的。"""
    lines = []

    def names(facts):
        return [item.get("name") for item in facts.get("actions") or []]

    def today(facts):
        item = next((action for action in facts.get("actions") or []
                     if action.get("lane") == "今天"), None)
        return item.get("name") if item else ""

    if len(names(before)) != len(names(after)):
        lines.append("动作 %d → %d 条" % (len(names(before)), len(names(after))))
    if today(before) != today(after):
        lines.append("今天：%s → %s" % (today(before) or "空", today(after) or "空"))

    before_lanes = before.get("lanes") or {}
    after_lanes = after.get("lanes") or {}
    changed = ["%s %s→%s" % (lane, before_lanes.get(lane, 0), after_lanes.get(lane, 0))
               for lane in ("今天", "本周", "等待前置", "可延后")
               if before_lanes.get(lane, 0) != after_lanes.get(lane, 0)]
    if changed:
        lines.append("泳道：" + "、".join(changed))

    before_pos = {item.get("id"): item.get("status") for item in before.get("positioning") or []}
    after_pos = {item.get("id"): item.get("status") for item in after.get("positioning") or []}
    for step in steps or []:
        if step.get("kind") != "positioning.update":
            continue
        entry_id = str((step.get("payload") or {}).get("id") or "")
        if entry_id and before_pos.get(entry_id) != after_pos.get(entry_id):
            lines.append("定位 %s：%s → %s" % (entry_id, before_pos.get(entry_id), after_pos.get(entry_id)))
    if not lines:
        lines.append("状态没有可见变化（可能本来就一致）")
    return lines


def answer(payload, app):
    """基于理解层知识库回答一个具体问题：先检索，再让模型只在资料内作答。"""
    import understand

    question = str(payload.get("question") or "").strip()
    if not question:
        raise ValueError("没听清要问什么")
    local = answer_locally(question, app)
    if local is not None:
        return local
    event_key = str(payload.get("event") or "").strip()
    kb = understand.load_kb(strict=False)
    keys = [event_key] if event_key in kb else list(kb)

    # 四个角度各查一遍；没指定事件时每个事件都看，最多收 8 条
    angles = (("规则", "条件 门槛 要求 资格", "eligibility"),
              ("材料", "材料 提交 证据 带什么", "materials"),
              ("流程", "步骤 顺序 流程 什么时候 准备", "sequence"),
              ("风险", "失败 常见错误 坑 注意", "pitfalls"))
    hits, rounds = [], []

    def add(entry):
        if len(hits) >= 8:
            return False
        if any(item["id"] == entry["id"] for item in hits):
            return False
        hits.append({
            "id": entry["id"], "kind": entry.get("kind"),
            "title": entry.get("title", ""),
            "text": (entry.get("text") or entry.get("quote") or "")[:200],
        })
        return True

    steps = ["判定：这是提问，不是改数据"]
    for label, words, slot in angles:
        found = 0
        for key in keys:
            for entry in understand.search(kb, key, "%s %s" % (question, words), limit=1):
                if add(entry):
                    found += 1
            if len(hits) >= 8 or (event_key and found >= 2):
                break
        # 关键词没命中时，按"这条能不能回答这个角度"兜底取一条
        if found == 0:
            for key in keys[:3]:
                picked = False
                for entry in (kb.get(key) or {}).get("entries") or []:
                    if slot in (entry.get("covers") or []) and add(entry):
                        picked = True
                        break
                if picked:
                    found += 1
                    break
        rounds.append({"angle": label, "found": found})
        steps.append("%s角度：查「%s」→ 命中 %d 条" % (label, words[:14], found))

    if not hits:
        try:
            app.add_gap(question, event_key)
        except Exception:
            pass
        return {"reply": "知识库里没有和这个问题相关的条目，我不敢编。"
                         "（已经记进「它还没学会的」，你补一句我就记住了。）",
                "steps": ["判定：这是提问", "检索：4 个角度都没命中", "记下缺口，等你的补充"],
                "sources": [], "rounds": rounds, "bridges": []}

    blocks = "\n".join("[%s]（%s）%s：%s" % (item["id"], item["kind"], item["title"], item["text"])
                       for item in hits)
    try:
        content = interview.chat_json([
            {"role": "system", "content": ANSWER_PROMPT % (blocks, question)
             + "\n\n【用户当前状态】\n" + state_digest(app)
             + "\n\n如果问题问的是他自己的状态（完成了几条/今天做什么/记了什么），用这些数据回答；不要编。"},
            {"role": "user", "content": question},
        ], max_tokens=1200)
    except interview.ModelUnavailable:
        # 模型不可用：不装懂，用检索到的原文拼一句
        reply = "资料里只提到：" + "；".join(
            "%s（%s）" % (item["title"], item["text"][:60]) for item in hits[:3])
        steps.append("模型不可用：用检索到的原文作答")
        return {"reply": reply + " 更细的没查到。", "steps": steps,
                "sources": [_source(item) for item in hits[:3]],
                "rounds": rounds,
                "bridges": bridges(question, hits[:3], app, event_key)}
    data = parse(content)
    reply = str(data.get("reply") or "").strip()
    valid = {item["id"] for item in hits}
    cite = [cid for cid in (data.get("cite") or []) if cid in valid]
    if not reply:
        raise interview.ModelUnavailable("助手没有回答")
    picked = [item for item in hits if item["id"] in cite] or hits[:3]
    try:
        app.bump_note_refs([item["id"] for item in picked])
    except Exception:
        pass
    steps.append("停：4 个角度查完，用 %d 条依据作答" % len(picked))
    # 模型自己说"资料里没有"时，也记成缺口——这是"它知道自己不会"的证据
    if any(word in reply for word in ("资料里没有", "不敢编", "没有关于", "查不到")):
        try:
            app.add_gap(question, event_key)
            steps.append("记下缺口：这句它没有依据")
        except Exception:
            pass
    return {
        "reply": reply,
        "steps": steps,
        "sources": [_source(item) for item in picked],
        "rounds": rounds,
        "bridges": bridges(question, picked, app, event_key),
    }


def _source(item):
    """依据 chip 的数据：带原文片段，前端才能「点开看它凭什么这么说」（思路六）。"""
    text = str(item.get("text") or "").strip()
    return {"id": item.get("id"), "title": item.get("title"), "kind": item.get("kind"),
            "text": text[:160]}


def status_text(status):
    return {"evidenced": "有证据", "self_reported": "自述", "missing": "缺证据"}.get(status, status or "")
