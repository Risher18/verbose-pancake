# -*- coding: utf-8 -*-
"""画像层：把定位、时间、历史拼成"它眼里的你"。

不贴标签，只摊事实：想去哪、是什么样的人、时间与精力、执行模式、压力与状态、资源与证据。
能从记录里算出来的就写出数字和例子；算不出来的写"还没聊过"。
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path


def _load_json(path, default):
    try:
        return json.loads(Path(path).read_text("utf-8"))
    except (OSError, ValueError):
        return default


def _claims(entries, dims):
    return [entry for entry in entries if entry.get("dim") in dims]


def _status_text(entry):
    return {"evidenced": "有证据", "self_reported": "自述"}.get(entry.get("status"), "缺证据")


def build(entries, facts=None, data_dir=None):
    facts = facts or {}
    data_dir = Path(data_dir or ".")
    entries = entries or []

    # 让事件名可以查
    event_names = {event.get("key"): event.get("name") for event in facts.get("events") or []}
    action_names = {action.get("id"): action.get("name") for action in facts.get("actions") or []}

    sections = []

    # 1. 想去哪
    identity_text = ""
    try:
        import identity as identity_mod
        identity_text = identity_mod.effective(entries, data_dir)
    except Exception:
        pass
    goals = _claims(entries, ("意愿", "志向", "价值观"))
    if identity_text:
        goal_text = "想成为：%s；" % identity_text
    else:
        goal_text = ""
    if goals:
        text = goal_text + "；".join("%s（%s）" % (entry.get("claim"), _status_text(entry)) for entry in goals[:3])
    else:
        text = goal_text.rstrip("；") or "还没聊过目标：可以说说想成为什么样的人、想去哪。"
    sections.append({"key": "goal", "title": "想去哪", "text": text})

    # 2. 是什么样的人
    traits = _claims(entries, ("性格", "思维", "习惯"))
    if traits:
        text = "；".join("%s（%s）" % (entry.get("claim"), _status_text(entry)) for entry in traits[:4])
    else:
        text = "还没聊过性格和思维方式：点下面「聊聊你自己」，问三个问题就补上。"
    sections.append({"key": "trait", "title": "是什么样的人", "text": text})

    # 3. 时间与精力
    time_bits = []
    try:
        import timegrid
        records = (_load_json(data_dir / "timegrid.json", {}) or {}).get("records") or {}
        tt = _load_json(data_dir / "timetable.json", {}) or {}
        grid = timegrid.build_grid(tt.get("slots") or [], [], records)
        info = timegrid.summary(grid)
        audit = timegrid.audit(grid)
        if info["recorded"]:
            time_bits.append("记了 %d 格" % info["recorded"])
            if info["golden"]:
                time_bits.append("黄金时段 %s" % "、".join("%02d:00" % hour for hour in info["golden"]))
            if audit["low"]:
                time_bits.append("低能量 %s" % "、".join("%02d:00" % hour for hour in audit["low"][:2]))
            if audit["top_waste"]:
                time_bits.append("时间黑洞 %s" % "、".join(
                    "%s %d 小时" % item for item in audit["top_waste"][:1]))
        class_hours = 0
        for slot in tt.get("slots") or []:
            try:
                start = int(str(slot.get("start"))[:2])
                end = int(str(slot.get("end"))[:2])
                class_hours += max(1, end - start)
            except (TypeError, ValueError):
                continue
        if class_hours:
            time_bits.append("每周约 %d 小时课" % class_hours)
        habits = _load_json(data_dir / "habits.json", {}).get("habits") or []
        active_habits = [item for item in habits if not item.get("paused")]
        if active_habits:
            time_bits.append("养成中 %d 个习惯" % len(active_habits))
        if not time_bits:
            time_bits.append("还没记过时间；记三天就能看出你的黄金时段")
        text = "；".join(time_bits) + "。"
    except Exception:
        text = "时间数据还没准备好。"
    sections.append({"key": "time", "title": "时间与精力", "text": text})

    # 4. 执行模式
    exec_bits = []
    try:
        marks = (_load_json(data_dir / "marks.json", {}) or {}).get("marks") or {}
        done = skipped = dropped = 0
        latest = None
        skipped_events = {}
        for action_id, value in marks.items():
            state = value.get("state") if isinstance(value, dict) else value
            if state in ("done", "skip"):
                done += 1
                at = value.get("at") if isinstance(value, dict) else ""
                if at and (latest is None or at > latest[0]):
                    latest = (at, action_names.get(action_id) or action_id)
            elif state == "dropped":
                dropped += 1
                parts = str(action_id).split(":")
                key = parts[1] if len(parts) > 1 else ""
                skipped_events[key] = skipped_events.get(key, 0) + 1
            elif state == "doing" and isinstance(value, dict) and value.get("started"):
                try:
                    clock = datetime.fromisoformat(str(facts.get("clock")))
                    minutes = int((clock - datetime.fromisoformat(value["started"])).total_seconds() // 60)
                    if minutes >= 45:
                        exec_bits.append("有一件事开始了 %d 分钟还没收工" % minutes)
                except (TypeError, ValueError):
                    pass
        if done:
            exec_bits.append("完成 %d 件" % done)
        if dropped:
            exec_bits.append("不做 %d 件" % dropped)
        if skipped_events:
            top_key, top_count = max(skipped_events.items(), key=lambda item: item[1])
            if top_count >= 2:
                exec_bits.append("跳过最多的是「%s」（%d 次）" % (event_names.get(top_key, top_key), top_count))
        if latest:
            exec_bits.append("最近一次「%s」在 %s" % (latest[1], latest[0][5:10]))
        import atomic_habits
        habit = atomic_habits.perception(data_dir, {**facts, "positioning": entries})
        if habit and (habit["checked"] or habit["reviewed"]):
            exec_bits.append("近 7 天打卡 %d 次，复盘 %d 天" % (habit["checked"], habit["reviewed"]))
        if not exec_bits:
            exec_bits.append("还没有完成记录：先从今天这一件开始")
        text = "；".join(exec_bits) + "。"
    except Exception:
        text = ""
    sections.append({"key": "exec", "title": "执行模式", "text": text})

    # 5. 压力与状态
    state_bits = []
    try:
        journal = _load_json(data_dir / "journal.json", {}).get("entries") or {}
        if journal:
            last_day = sorted(journal)[-1]
            stress = (journal[last_day] or {}).get("stress")
            if stress:
                state_bits.append("最近一次复盘说最耗心力的是：%s" % stress)
            state_bits.append("最近一次复盘在 %s" % last_day[5:])
        else:
            state_bits.append("还没写过收工复盘")
        feedback = _load_json(data_dir / "feedback.json", {}).get("entries") or []
        if feedback:
            up = len([item for item in feedback if item.get("verdict") == "up"])
            down = len([item for item in feedback if item.get("verdict") == "down"])
            state_bits.append("给建议的反馈 %d 准 / %d 不准" % (up, down))
    except Exception:
        pass
    sections.append({"key": "state", "title": "压力与状态", "text": "；".join(state_bits) + "。"
                     if state_bits else "还没留下状态记录。"})

    # 6. 资源与证据
    evidenced = [entry for entry in entries if entry.get("status") == "evidenced"]
    if evidenced:
        names = "、".join(entry.get("claim") for entry in evidenced[:4])
        text = "已有 %d 条能核验的材料：%s%s。" % (
            len(evidenced), names, " 等" if len(evidenced) > 4 else "")
    else:
        text = "还没有带证据的条目：成绩单、证书、公示截图都算。"
    sections.append({"key": "assets", "title": "资源与证据", "text": text})

    return {"sections": sections,
            "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
            "missing": [section["key"] for section in sections
                        if "还没" in section["text"] or not section["text"]]}


def digest(profile):
    """塞给模型的一段话：只给事实，不给评价。"""
    return "\n".join("- %s：%s" % (section["title"], section["text"])
                     for section in (profile or {}).get("sections") or [])
