"""The student habit loop uses existing identity, habit, and journal records."""

from datetime import datetime, timedelta
from uuid import uuid4
from types import SimpleNamespace

import explore
import identity
import timetable
import journal


def scheduled(habit, weekday):
    return weekday in (habit.get("days") or range(1, 8))


def dashboard(app, clock):
    now = clock if isinstance(clock, datetime) else datetime.fromisoformat(clock)
    today = now.date()
    keys = [(today - timedelta(days=offset)).isoformat() for offset in range(6, -1, -1)]
    logs = explore.load_habit_log(app)
    reviews = journal.load(app.data / "journal.json")
    habits = explore.load_habits(app, include_paused=True)
    active = [item for item in habits if item.get("id") and not item.get("paused")]
    completed = logs.get(keys[-1], {})
    today_habits = [
        dict(item, done=bool(completed.get(item["id"])),
             checkin="starter" if completed.get(item["id"]) == "starter" else
                     "full" if completed.get(item["id"]) else "")
        for item in active if scheduled(item, today.isoweekday())
    ]
    week = [{"date": key, "checks": sum(bool(value) for value in logs.get(key, {}).values()),
             "reviewed": bool(reviews.get(key))} for key in keys]
    return {
        "today": keys[-1],
        "habits": today_habits,
        "all_habits": [item for item in habits if item.get("id")],
        "review": reviews.get(keys[-1], {}),
        "focus": next((item for item in today_habits if not item["done"]), None),
        "yesterday": reviews.get(keys[-2], {}),
        "week": week,
        "last_adjustment": next((reviews[key]["tomorrow"] for key in reversed(keys)
                                 if reviews.get(key, {}).get("tomorrow")), ""),
    }


def positioning_refs(entries):
    labels = {"evidenced": "有证据", "self_reported": "自述", "missing": "待核实"}
    return {item["id"]: {"claim": item["claim"], "status": labels.get(item.get("status"), "待核实")}
            for item in entries if item.get("id") and item.get("claim")}


def perception(data_dir, facts, view=None):
    """Read canonical data for the habits page, positioning and the assistant."""
    clock = facts.get("clock")
    if not clock:
        return {}
    data = SimpleNamespace(data=data_dir)
    view = view if view is not None else dashboard(data, clock)
    entries = facts.get("positioning") or []
    refs = positioning_refs(entries)
    week = view["week"]
    plans = []
    today_ids = {habit["id"] for habit in view["habits"]}
    other_days = [habit for habit in view["all_habits"]
                  if not habit.get("paused") and habit["id"] not in today_ids]
    for habit in [*view["habits"], *other_days]:
        ref = refs.get(habit.get("positioning_id"))
        plans.append({"name": habit["name"], "starter": habit.get("starter") or "",
                      "anchor": habit.get("anchor") or habit.get("start") or "",
                      "checkin": habit.get("checkin", ""), "scheduled_today": habit["id"] in today_ids, "reference": ref,
                      "positioning_id": habit.get("positioning_id") or ""})
    try:
        schedule = timetable.load(data_dir / "timetable.json")
        date = datetime.fromisoformat(str(clock)).date()
        classes = timetable.slots_in_week(schedule, timetable.current_week(schedule, date.isoformat()))
        today_classes = [slot for slot in classes if str(slot.get("day")) == str(date.isoweekday())]
        last_class = max((slot.get("end") or "" for slot in today_classes), default="")
    except (ValueError, OSError, TypeError):
        last_class = ""
    task = next((item for item in facts.get("actions") or []
                 if item.get("lane") == "今天" and item.get("name")), None)
    return {"identity": identity.effective(entries, data_dir), "habits": plans,
            "checked": sum(row["checks"] for row in week), "reviewed": sum(row["reviewed"] for row in week),
            "adjustment": view["yesterday"].get("tomorrow") or view["last_adjustment"],
            "last_class": last_class, "today_task": task["name"] if task else "",
            "references": refs}


def perception_lines(data_dir, facts):
    info = perception(data_dir, facts)
    if not info or not (info["habits"] or info["checked"] or info["reviewed"]):
        return []
    lines = [f'习惯与复盘（用户记录）：近 7 天打卡 {info["checked"]} 次，复盘 {info["reviewed"]} 天。']
    for habit in info["habits"][:4]:
        status = {"starter": "完成起步版", "full": "完成完整版"}.get(
            habit["checkin"], "今天尚未打卡" if habit["scheduled_today"] else "今天未安排")
        prefix = f'{habit["name"]}（{status}）'
        if habit["starter"]:
            prefix += f'，起步：{habit["starter"]}'
        if habit["anchor"]:
            prefix += f'，触发：{habit["anchor"]}'
        ref = habit["reference"]
        if ref:
            prefix += f'，关联定位：{ref["claim"]}（{ref["status"]}）'
        lines.append(prefix)
    if info["adjustment"]:
        lines.append("用户最近记下的小调整：" + info["adjustment"])
    return lines


def text(body, key, limit, required=False):
    value = body.get(key, "")
    if not isinstance(value, str) or len(value.strip()) > limit or (required and not value.strip()):
        raise ValueError("请填写习惯动作和触发时机，注意字数限制")
    return value.strip()


def action(app, body, now):
    operation = body.get("operation")
    if operation == "identity":
        statement = body.get("statement")
        if not isinstance(statement, str) or not 4 <= len(statement.strip()) <= 100:
            raise ValueError("用 4–100 个字写一句你想成为的人")
        return app.set_identity(statement.strip())["summary"]
    if operation == "review":
        # Optional fields from previous versions stay available on the same day's record.
        today = now.date().isoformat()
        saved = journal.load(app.data / "journal.json").get(today, {})
        updates = {key: body[key] for key in ("done", "kept", "cut", "tomorrow", "minutes", "identity")
                   if key in body}
        entry = {**saved, **updates}
        if not any(str(entry.get(key) or "").strip() for key in ("done", "kept", "cut", "tomorrow", "identity", "golden", "stress")):
            raise ValueError("先写一句实际行动、有效做法或明天的小调整")
        return app.save_journal(entry, now=now)["summary"]

    habits = explore.load_habits(app, include_paused=True)
    habit_id = body.get("id")
    habit = next((item for item in habits if item.get("id") == habit_id), None)
    if operation == "toggle":
        if not habit or habit.get("paused") or not scheduled(habit, now.isoweekday()):
            raise ValueError("这项习惯今天不在打卡计划里")
        if not isinstance(body.get("done"), bool):
            raise ValueError("缺少打卡状态")
        mode = body.get("mode", "full")
        if mode not in ("full", "starter"):
            raise ValueError("无法识别打卡方式")
        result = explore.toggle_habit(app, habit_id, body["done"], now.isoformat(), mode=mode)
        if not result["done"]:
            return "已取消打卡"
        return "已完成起步，今天有进展" if mode == "starter" else "今天的习惯已完成"
    if operation in ("add", "edit"):
        name = text(body, "name", 60, required=True)
        anchor = text(body, "anchor", 60, required=True)
        raw = str(body.get("minutes", "")).strip()
        if not raw.isascii() or not raw.isdecimal() or not 1 <= int(raw[:3]) <= 60 or len(raw) > 2:
            raise ValueError("时长请选 1–60 分钟")
        if any(item is not habit and item.get("name", "").strip().casefold() == name.casefold()
               for item in habits):
            raise ValueError("已有同名习惯，可以去管理里编辑或恢复")
        if operation == "edit" and not habit:
            raise ValueError("这项习惯已变动，请刷新")
        fields = {"name": name, "anchor": anchor, "minutes": int(raw)}
        for key in ("starter", "prepare", "reward"):
            if key in body:
                fields[key] = text(body, key, 60)
        if "positioning_id" in body:
            linked = text(body, "positioning_id", 64)
            if linked and linked not in positioning_refs(app.load_positioning()):
                raise ValueError("关联的定位条目已变动，请刷新后重新选择")
            fields["positioning_id"] = linked
        if operation == "add":
            habits.append(dict(fields, id="h_" + uuid4().hex[:12], days=list(range(1, 8)),
                               created=now.isoformat(timespec="minutes"), start=""))
        else:
            habit.update(fields)
        explore.save_habits(app, habits)
        return "习惯已保存"
    if operation in ("pause", "resume") and habit:
        habit["paused"] = operation == "pause"
        explore.save_habits(app, habits)
        return "习惯已暂停" if habit["paused"] else "习惯已恢复"
    raise ValueError("找不到这项习惯操作")
