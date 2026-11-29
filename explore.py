# -*- coding: utf-8 -*-
"""目标探索：用户说"想改善学习/想达到某个目标"，先问清楚，再给具体方案。

流程和产品一致：
  1. 先理解（读定位+时间表+记录），问 2–3 个关键问题；
  2. 用户答完，给"具体到几点、多久、挂在哪件事后面"的习惯方案；
  3. 用户确认才写进 habits.json，变成日程里能看见的块。

模型只负责提问和起草；时间合法性和课表冲突由代码校验。
"""
from __future__ import annotations

import json
import re
import uuid
from datetime import datetime
from pathlib import Path

import interview

START_PROMPT = """你是学生的目标探索助手。先别给方案，先问清楚。

【他现在的画像】
{profile}

【这周的课表】
{schedule}

【他的方向】
{direction}

【他的目标】
{goal}

请输出 JSON：
{{"understand": "一句话复述他的目标（不超过40字）",
  "questions": [{{"q": "问题（不超过30字）", "options": ["选项1","选项2","选项3"]}}]}}

规则：
- 问 3–4 个问题，每个 3 个选项，选项要具体、能直接选；
- 方向不限学习：作息、运动、英语、科研竞赛、社交、情绪、时间管理都行；
- 问题要围绕：为什么现在做、现在是什么样、能拿出多少时间、以前为什么断；
- 不要问已经知道的事（画像里有的不要再问）；
- 其中一个问题要问"做到什么程度算成了"（可量化）。
"""

PLAN_PROMPT = """你是学生的时间规划助手。根据画像、课表和用户回答，给出**能直接执行**的习惯方案。

【画像】
{profile}

【课表】
{schedule}

【目标】{goal}
【用户回答】{answers}

输出 JSON：
{{"goal_statement": "把目标说清楚（不超过40字）",
  "metric": "做到什么程度算成了（可量化，不超过30字）",
  "horizon": "先按多久做（例如 两周 / 一个月）",
  "habits": [{{"name": "习惯名（不超过12字）", "days": [1,3,5],
              "start": "19:00", "minutes": 20,
              "anchor": "挂在哪件事后面，例如 晚饭后 / 下课后",
              "why": "为什么是这个时间（引用他的画像或课表）",
              "first_step": "两分钟内能做的第一步"}}],
  "milestones": [{{"when": "第1周", "what": "做到什么"}}],
  "review": "怎么复盘（一句话，不超过40字）"}}

规则：
- 不限于学习：作息、运动、英语、竞赛、社交、情绪都可以；
- 1–3 个习惯，宁可少；
- 时间必须落在课表空档，避开 23:00–06:00；
- 每次不超过 60 分钟；新习惯先 15–25 分钟；
- 必须写清楚挂在哪件事后面（习惯叠加）；
- 不要空泛建议（"多复习"不算），要具体到钟点。
"""


def _json_from(content):
    """模型偶尔会加代码围栏或前后废话，这里只取第一个 JSON 对象。"""
    text = str(content or "").strip()
    text = re.sub(r"^```(?:json)?\s*", "", text)
    text = re.sub(r"\s*```$", "", text)
    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end > start:
        text = text[start:end + 1]
    return json.loads(text)


class ExploreError(RuntimeError):
    pass


def _path(app):
    return app.data / "explore.json"


def _load(app):
    path = _path(app)
    if not path.exists():
        return {"sessions": {}}
    try:
        data = json.loads(path.read_text("utf-8"))
    except (OSError, ValueError):
        return {"sessions": {}}
    if not isinstance(data, dict) or not isinstance(data.get("sessions"), dict):
        return {"sessions": {}}
    return data


def _save(app, data):
    _path(app).write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", "utf-8")


def habits_path(app):
    return app.data / "habits.json"


def load_habits(app, include_paused=False):
    path = habits_path(app)
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text("utf-8"))
        habits = data.get("habits") if isinstance(data, dict) else None
    except (OSError, ValueError):
        return []
    valid = [item for item in habits if isinstance(item, dict)] if isinstance(habits, list) else []
    return valid if include_paused else [item for item in valid if not item.get("paused")]


def save_habits(app, habits):
    habits_path(app).write_text(json.dumps({"habits": habits}, ensure_ascii=False, indent=2) + "\n", "utf-8")


def load_habit_log(app):
    try:
        data = json.loads((app.data / "habit_log.json").read_text("utf-8"))
    except (OSError, ValueError):
        return {}
    raw = data.get("log") if isinstance(data, dict) else None
    return {key: value for key, value in raw.items() if isinstance(value, dict)} if isinstance(raw, dict) else {}



def _schedule_text(app, facts):
    try:
        tt = json.loads((app.data / "timetable.json").read_text("utf-8"))
    except (OSError, ValueError):
        return "（没有课表）"
    names = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")
    lines = []
    for slot in tt.get("slots") or []:
        try:
            day = int(slot.get("day"))
        except (TypeError, ValueError):
            continue
        lines.append("%s %s-%s %s" % (names[day - 1], slot.get("start"), slot.get("end"),
                                      slot.get("course") or ""))
    try:
        import timegrid
        records = json.loads((app.data / "timegrid.json").read_text("utf-8")).get("records") or {}
        info = timegrid.summary(timegrid.build_grid(tt.get("slots") or [], [], records))
        if info["golden"]:
            lines.append("他自己的黄金时段：%s" % "、".join("%02d:00" % h for h in info["golden"]))
    except Exception:
        pass
    return "\n".join(lines[:20]) or "（课表是空的）"


DIRECTIONS = ("学习", "作息", "运动", "英语", "科研竞赛", "社交", "情绪", "时间管理")


def start(app, goal, direction="", facts=None):
    goal = str(goal or "").strip()
    direction = str(direction or "").strip() or "自己说"
    if len(goal) < 4 and direction in DIRECTIONS:
        goal = "想改善" + direction
    if len(goal) < 4:
        raise ExploreError("说说你想改善什么，一句就行")
    import profile
    facts = facts or app.compute()
    digest = profile.digest(profile.build(facts.get("positioning") or [], facts, app.data))
    schedule = _schedule_text(app, facts)
    data = None
    for _attempt in range(2):
        try:
            content = interview.chat_json([
                {"role": "system", "content": START_PROMPT.format(
                profile=digest, schedule=schedule, goal=goal, direction=direction)},
                {"role": "user", "content": goal},
            ], max_tokens=1200)
            data = _json_from(content)
            break
        except Exception:
            data = None
    if data is None:
        data = {
            "understand": goal[:40],
            "questions": [
                {"q": "为什么想现在开始？", "options": ["有截止日", "想养成习惯", "被某件事刺激到"]},
                {"q": "一次能拿出多少时间？", "options": ["10–15 分钟", "20–30 分钟", "40 分钟以上"]},
                {"q": "最容易卡在哪？", "options": ["开始不了", "坚持两天就断", "时间被课占满"]},
            ],
        }
    questions = []
    for item in (data.get("questions") or [])[:3]:
        if not isinstance(item, dict):
            continue
        options = [str(option)[:20] for option in (item.get("options") or [])][:4]
        if len(options) < 2:
            continue
        questions.append({"q": str(item.get("q") or "")[:40], "options": options})
    if not questions:
        raise ExploreError("模型没给出能选的问题，再说一次试试")

    session_id = uuid.uuid4().hex[:10]
    store = _load(app)
    store["sessions"][session_id] = {
        "id": session_id, "goal": goal,
        "understand": str(data.get("understand") or goal)[:60],
        "questions": questions, "answers": {}, "proposal": None,
        "created": datetime.now().isoformat(timespec="minutes"),
    }
    _save(app, store)
    return {"session": session_id, "understand": store["sessions"][session_id]["understand"],
            "questions": questions}


def _clean_habits(habits, tt, records):
    """校验时间：只留合法、且不撞课的；撞课就往后找空档。"""
    names = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")
    slots = tt.get("slots") or []
    clean = []
    for item in habits[:3]:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()[:20]
        if not name:
            continue
        try:
            days = sorted({int(day) for day in (item.get("days") or []) if 1 <= int(day) <= 7})
        except (TypeError, ValueError):
            days = []
        if not days:
            continue
        start = str(item.get("start") or "19:00")
        if not re.match(r"^\d{2}:\d{2}$", start):
            start = "19:00"
        hour = int(start[:2])
        if hour < 6 or hour > 22:
            start = "19:00"
            hour = 19
        try:
            minutes = max(5, min(60, int(item.get("minutes") or 20)))
        except (TypeError, ValueError):
            minutes = 20
        # 撞课就往后找一小时后
        for _ in range(6):
            clash = any(int(str(slot.get("day") or 0)) in days
                        and str(slot.get("start") or "") <= start < str(slot.get("end") or "")
                        for slot in slots)
            if not clash:
                break
            hour += 1
            if hour > 22:
                hour = 19
            start = "%02d:00" % hour
        clean.append({
            "name": name, "days": days, "start": start, "minutes": minutes,
            "anchor": str(item.get("anchor") or "")[:24],
            "why": str(item.get("why") or "")[:120],
            "first_step": str(item.get("first_step") or "")[:60],
        })
    return clean


def answer(app, session_id, answers, facts=None):
    store = _load(app)
    session = (store.get("sessions") or {}).get(session_id)
    if session is None:
        raise ExploreError("这个对话过期了，重新开始一次")
    answers = answers if isinstance(answers, dict) else {}
    session["answers"] = {str(key)[:40]: str(value)[:60] for key, value in answers.items()}

    import profile
    facts = facts or app.compute()
    digest = profile.digest(profile.build(facts.get("positioning") or [], facts, app.data))
    schedule = _schedule_text(app, facts)
    answer_text = "；".join("%s：%s" % (key, value) for key, value in session["answers"].items()) or "（没答）"
    data = None
    for _attempt in range(2):
        try:
            content = interview.chat_json([
                {"role": "system", "content": PLAN_PROMPT.format(
                    profile=digest, schedule=schedule, goal=session["goal"], answers=answer_text)},
                {"role": "user", "content": session["goal"]},
            ], max_tokens=1600)
            data = _json_from(content)
            break
        except Exception:
            data = None
    if data is None:
        golden = "19:00"
        try:
            tt = json.loads((app.data / "timetable.json").read_text("utf-8"))
            import timegrid
            records = json.loads((app.data / "timegrid.json").read_text("utf-8")).get("records") or {}
            info = timegrid.summary(timegrid.build_grid(tt.get("slots") or [], [], records))
            if info["golden"]:
                golden = "%02d:00" % info["golden"][0]
        except Exception:
            pass
        core = session["goal"]
        for word in ("我想", "我要", "改善", "提高", "养成", "的状态", "状态"):
            core = core.replace(word, "")
        core = (core.strip() or "一件事")[:8]
        data = {
            "title": "先做小一点",
            "summary": "从每周三次、每次 20 分钟开始，先把它变成习惯。",
            "habits": [{
                "name": core, "days": [1, 3, 5], "start": golden,
                "minutes": 20, "anchor": "晚饭后",
                "why": "先挑你最容易坐下来的时间，不跟课表抢",
                "first_step": "把书/单词本放到桌上，打开第一页",
            }],
            "notes": "断一天不算断，别断两天。",
        }

    try:
        tt = json.loads((app.data / "timetable.json").read_text("utf-8"))
    except (OSError, ValueError):
        tt = {}
    try:
        records = json.loads((app.data / "timegrid.json").read_text("utf-8")).get("records") or {}
    except (OSError, ValueError):
        records = {}
    habits = _clean_habits(data.get("habits") or [], tt, records)
    if not habits:
        raise ExploreError("模型给的方案没有可用的时间，再问一次")
    milestones = []
    for item in (data.get("milestones") or [])[:3]:
        if isinstance(item, dict):
            milestones.append({"when": str(item.get("when") or "")[:12],
                               "what": str(item.get("what") or "")[:40]})
    session["proposal"] = {
        "goal_statement": str(data.get("goal_statement") or session["goal"])[:60],
        "metric": str(data.get("metric") or "")[:40],
        "horizon": str(data.get("horizon") or "")[:12],
        "habits": habits,
        "milestones": milestones,
        "review": str(data.get("review") or "")[:60],
        "notes": str(data.get("notes") or "")[:80],
    }
    _save(app, store)
    return {"proposal": session["proposal"]}


def accept(app, session_id):
    store = _load(app)
    session = (store.get("sessions") or {}).get(session_id)
    if session is None or not session.get("proposal"):
        raise ExploreError("还没有可加入的方案")
    habits = load_habits(app, include_paused=True)
    seen = {(item.get("name"), tuple(item.get("days") or [])) for item in habits}
    added = []
    for item in session["proposal"]["habits"]:
        key = (item.get("name"), tuple(item.get("days") or []))
        if key in seen:
            continue
        seen.add(key)
        habit = dict(item)
        habit["id"] = "h_" + uuid.uuid4().hex[:8]
        habit["created"] = datetime.now().isoformat(timespec="minutes")
        habits.append(habit)
        added.append(habit)
    save_habits(app, habits)
    goals_path = app.data / "goals.json"
    try:
        goals = json.loads(goals_path.read_text("utf-8")) if goals_path.exists() else {}
    except (OSError, ValueError):
        goals = {}
    history = goals.get("goals") if isinstance(goals.get("goals"), list) else []
    history.append({
        "id": "g_" + uuid.uuid4().hex[:8],
        "statement": session["proposal"].get("goal_statement") or session["goal"],
        "metric": session["proposal"].get("metric") or "",
        "horizon": session["proposal"].get("horizon") or "",
        "habits": [item["id"] for item in added],
        "created": datetime.now().isoformat(timespec="minutes"),
    })
    goals_path.write_text(json.dumps({"goals": history}, ensure_ascii=False, indent=2) + "\n", "utf-8")
    session["accepted"] = True
    _save(app, store)
    return {"added": len(added), "summary": "加了 %d 个习惯：%s" % (
        len(added), "、".join(item["name"] for item in added))}


def toggle_habit(app, habit_id, done=None, clock="2026-11-14T14:30", mode="full"):
    path = app.data / "habit_log.json"
    log = load_habit_log(app)
    day = str(clock)[:10]
    today = log.setdefault(day, {})
    current = bool(today.get(habit_id))
    wanted = (not current) if done is None else bool(done)
    if wanted:
        today[habit_id] = "starter" if mode == "starter" else True
    else:
        today.pop(habit_id, None)
    path.write_text(json.dumps({"log": log}, ensure_ascii=False, indent=2) + "\n", "utf-8")
    return {"done": wanted, "summary": "记下了" if wanted else "取消了"}
