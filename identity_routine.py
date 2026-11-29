# -*- coding: utf-8 -*-
"""身份日常：成为「某种人」，具体每天会做哪些小事。

原子习惯的说法：身份是习惯堆出来的。所以这里不做励志描述，
而是把这个身份拆成**每天/每周真的会做的动作**，能收进日程的那种。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import interview

PROMPT = """你是行为设计师。用户想成为这样的人：「{statement}」。

请描述"成为这个人"具体是什么样：他每天、每周会做哪些小事，才会被当成这种人。

输出 JSON：
{{"description": "一句话画面（不超过40字）",
  "daily": [{{"action": "具体动作（不超过16字）", "why": "为什么这算这个人的日常（不超过30字）", "minutes": 10}}],
  "habits": [{{"name": "习惯名（不超过12字）", "days": [1,2,3,4,5], "minutes": 15,
              "anchor": "挂在哪件事后面，例如 睡前 / 下课后", "why": "为什么这个习惯代表这个身份"}}],
  "avoid": ["这个人不会做的事（1-2条，不超过20字）"]}}

规则：
- 必须微小、具体、两分钟内能启动；不要"努力学习"这种空话；
- daily 3–5 条；habits 1–3 条，days 用 1–7（1=周一）；
- 每条都要能落到一天里的某个时刻；
- 不要编造用户的成就或背景。
"""

FALLBACK = {
    "说到做到": {
        "description": "答应的事都在日历上，做完才睡。",
        "daily": [
            {"action": "睡前把明天三件写下来", "why": "让答应的事有落点", "minutes": 5},
            {"action": "答应的新事前先看日历", "why": "不给自己挖坑", "minutes": 2},
            {"action": "当天没做完的，当晚重排", "why": "不拖到第二天", "minutes": 5},
        ],
        "habits": [
            {"name": "睡前三件", "days": [1, 2, 3, 4, 5], "minutes": 5,
             "anchor": "睡前", "why": "每天的收尾动作"},
            {"name": "周一排本周", "days": [1], "minutes": 15,
             "anchor": "周一早饭后", "why": "提前把承诺排进去"},
        ],
        "avoid": ["随口答应没把握的事"],
    },
    "按时交付": {
        "description": "截止前 24 小时就交，留出返工余地。",
        "daily": [
            {"action": "早上看一遍本周截止", "why": "不让截止突然出现", "minutes": 3},
            {"action": "把今天要交的提前做完", "why": "留出返工时间", "minutes": 30},
            {"action": "交付前检查一遍清单", "why": "少返工", "minutes": 5},
        ],
        "habits": [
            {"name": "早看截止", "days": [1, 2, 3, 4, 5], "minutes": 3,
             "anchor": "早饭后", "why": "一天的定盘星"},
        ],
        "avoid": ["卡最后一天交"],
    },
    "学习": {
        "description": "每天有一段不被打断的时间，只做一件事。",
        "daily": [
            {"action": "固定一段 20 分钟不碰手机", "why": "深度时间", "minutes": 20},
            {"action": "学完写三行要点", "why": "留下痕迹", "minutes": 5},
            {"action": "周末回看这一周的笔记", "why": "把碎片连起来", "minutes": 15},
        ],
        "habits": [
            {"name": "20分钟专注", "days": [1, 2, 3, 4, 5], "minutes": 20,
             "anchor": "晚饭后", "why": "固定启动点"},
        ],
        "avoid": ["一边刷手机一边学"],
    },
    "运动": {
        "description": "每周固定几次动起来，强度不高但不断。",
        "daily": [
            {"action": "饭后走 15 分钟", "why": "最低成本的动", "minutes": 15},
            {"action": "运动前把鞋放门口", "why": "减少启动摩擦", "minutes": 1},
            {"action": "周日看本周动了几次", "why": "不断档", "minutes": 5},
        ],
        "habits": [
            {"name": "饭后快走", "days": [1, 3, 5], "minutes": 20,
             "anchor": "晚饭后", "why": "固定时间最容易坚持"},
        ],
        "avoid": ["一上来就练很猛"],
    },
}


def _cache_path(data_dir):
    return Path(data_dir) / "identity_profile.json"


def _load(data_dir):
    try:
        data = json.loads(_cache_path(data_dir).read_text("utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _save(data_dir, data):
    _cache_path(data_dir).write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", "utf-8")


def _fallback(statement):
    for word, data in FALLBACK.items():
        if word in statement:
            return data
    return {
        "description": "把这个身份落到每天一两件小事上，先做两周。",
        "daily": [
            {"action": "每天为它做一件小事", "why": "身份靠行动投票", "minutes": 10},
            {"action": "睡前记一句今天做了没有", "why": "看得见进度", "minutes": 2},
        ],
        "habits": [
            {"name": "每天一件", "days": [1, 2, 3, 4, 5], "minutes": 10,
             "anchor": "晚饭后", "why": "固定时间最容易开始"},
        ],
        "avoid": ["只立目标不做"],
    }


def build(app, statement, refresh=False):
    statement = str(statement or "").strip()
    if not statement:
        raise ValueError("先说一句你想成为什么样的人")
    data_dir = app.data
    cache = _load(data_dir)
    profiles = cache.get("profiles") if isinstance(cache.get("profiles"), dict) else {}
    if not refresh and isinstance(profiles.get(statement), dict):
        return profiles[statement]

    raw = None
    for _attempt in range(2):
        try:
            content = interview.chat_json([
                {"role": "system", "content": PROMPT.format(statement=statement)},
                {"role": "user", "content": statement},
            ], max_tokens=1400)
            text = str(content).strip()
            text = re.sub(r"^```(?:json)?\s*", "", text)
            text = re.sub(r"\s*```$", "", text)
            start = text.find("{")
            end = text.rfind("}")
            raw = json.loads(text[start:end + 1] if start >= 0 else text)
            break
        except Exception:
            raw = None
    if raw is None:
        raw = _fallback(statement)

    daily = []
    for item in (raw.get("daily") or [])[:5]:
        if isinstance(item, dict) and item.get("action"):
            daily.append({"action": str(item["action"])[:20],
                          "why": str(item.get("why") or "")[:40],
                          "minutes": int(item.get("minutes") or 10)})
    habits = []
    for item in (raw.get("habits") or [])[:3]:
        if not isinstance(item, dict) or not item.get("name"):
            continue
        try:
            days = sorted({int(day) for day in (item.get("days") or []) if 1 <= int(day) <= 7})
        except (TypeError, ValueError):
            days = []
        if not days:
            days = [1, 3, 5]
        habits.append({"name": str(item["name"])[:14], "days": days,
                       "minutes": max(5, min(60, int(item.get("minutes") or 15))),
                       "anchor": str(item.get("anchor") or "")[:20],
                       "why": str(item.get("why") or "")[:60]})
    result = {
        "statement": statement,
        "description": str(raw.get("description") or "")[:80],
        "daily": daily,
        "habits": habits,
        "avoid": [str(item)[:24] for item in (raw.get("avoid") or [])][:2],
    }
    profiles[statement] = result
    cache["profiles"] = profiles
    _save(data_dir, cache)
    return result


def clear_cache(app, statement=None):
    cache = _load(app.data)
    profiles = cache.get("profiles") if isinstance(cache.get("profiles"), dict) else {}
    if statement:
        profiles.pop(statement, None)
    else:
        profiles = {}
    cache["profiles"] = profiles
    _save(app.data, cache)


def edit_daily(app, statement, op, match="", action="", minutes=None, why=""):
    """改"这个人的日常"：add / remove / update。"""
    profile = build(app, statement)
    daily = list(profile.get("daily") or [])
    op = str(op or "").strip()
    match = str(match or "").strip()
    action = str(action or "").strip()
    if op == "add":
        if not action:
            raise ValueError("要加哪一条小动作？")
        item = {"action": action[:24], "why": (why or "你刚加的")[:40],
                "minutes": max(1, min(30, int(minutes or 5)))}
        daily.append(item)
        summary = "日常加了一条：%s" % item["action"]
    elif op == "remove":
        if not match:
            raise ValueError("要删哪一条？说个词")
        kept = [item for item in daily if match not in item.get("action", "")]
        if len(kept) == len(daily):
            raise ValueError("没找到含「%s」的小动作" % match)
        daily = kept
        summary = "删掉了含「%s」的小动作" % match
    elif op == "update":
        if not match:
            raise ValueError("要改哪一条？说个词")
        hit = False
        for item in daily:
            if match in item.get("action", ""):
                if action:
                    item["action"] = action[:24]
                if minutes:
                    item["minutes"] = max(1, min(30, int(minutes)))
                if why:
                    item["why"] = why[:40]
                hit = True
        if not hit:
            raise ValueError("没找到含「%s」的小动作" % match)
        summary = "改好了含「%s」的小动作" % match
    else:
        raise ValueError("只能 add / remove / update")

    profile["daily"] = daily[:6]
    cache = _load(app.data)
    profiles = cache.get("profiles") if isinstance(cache.get("profiles"), dict) else {}
    profiles[statement] = profile
    cache["profiles"] = profiles
    _save(app.data, cache)
    return {"summary": summary, "daily": profile["daily"]}


def edit_habit(app, statement, op, match="", days=None, start="", minutes=None, name=""):
    """改身份里的习惯：remove / update（时间、星期、时长、名字）。"""
    import explore
    profile = build(app, statement)
    habits = profile.get("habits") or []
    match = str(match or "").strip()
    if not match:
        raise ValueError("要改哪个习惯？说个词")
    hit = None
    for item in habits:
        if match in item.get("name", ""):
            hit = item
            break
    if hit is None:
        raise ValueError("没找到含「%s」的习惯" % match)
    op = str(op or "").strip()
    if op == "remove":
        habits = [item for item in habits if item is not hit]
        summary = "去掉了习惯：%s" % hit["name"]
    elif op == "update":
        if days:
            cleaned = sorted({int(day) for day in days if 1 <= int(day) <= 7})
            if cleaned:
                hit["days"] = cleaned
        if start:
            hit["start"] = str(start)[:5]
        if minutes:
            hit["minutes"] = max(5, min(60, int(minutes)))
        if name:
            hit["name"] = str(name)[:14]
        summary = "改好了习惯：%s" % hit["name"]
    else:
        raise ValueError("只能 remove / update")
    profile["habits"] = habits
    cache = _load(app.data)
    profiles = cache.get("profiles") if isinstance(cache.get("profiles"), dict) else {}
    profiles[statement] = profile
    cache["profiles"] = profiles
    _save(app.data, cache)
    return {"summary": summary, "habits": habits}


def _today_path(data_dir):
    return Path(data_dir) / "identity_today.json"


def save_today(data_dir, actions, clock="2026-11-14T14:30"):
    items = [{"text": str(item.get("action") or "")[:24],
              "minutes": int(item.get("minutes") or 5), "done": False}
             for item in (actions or [])[:4] if str(item.get("action") or "").strip()]
    _today_path(data_dir).write_text(
        json.dumps({"date": str(clock)[:10], "items": items}, ensure_ascii=False, indent=2) + "\n",
        "utf-8")
    return {"count": len(items), "summary": "收进今天了：%d 条小动作" % len(items)}


def load_today(data_dir, clock="2026-11-14T14:30"):
    try:
        data = json.loads(_today_path(data_dir).read_text("utf-8"))
    except (OSError, ValueError):
        return []
    if data.get("date") != str(clock)[:10]:
        return []
    return data.get("items") or []


def toggle_today(data_dir, index, clock="2026-11-14T14:30"):
    try:
        data = json.loads(_today_path(data_dir).read_text("utf-8"))
    except (OSError, ValueError):
        return {"done": False}
    items = data.get("items") or []
    if index < 0 or index >= len(items):
        raise ValueError("没有这条小动作")
    items[index]["done"] = not bool(items[index].get("done"))
    _today_path(data_dir).write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", "utf-8")
    return {"done": items[index]["done"]}


def _save_profile(app, statement, profile):
    cache = _load(app.data)
    profiles = cache.get("profiles") if isinstance(cache.get("profiles"), dict) else {}
    profiles[statement] = profile
    cache["profiles"] = profiles
    _save(app.data, cache)


def update_item(app, statement, kind, index, text=None, minutes=None):
    profile = build(app, statement)
    items = list(profile.get("daily") if kind == "daily" else profile.get("habits") or [])
    index = int(index)
    if index < 0 or index >= len(items):
        raise ValueError("没有这一条")
    item = items[index]
    if text is not None:
        cleaned = str(text).strip()[:24]
        if kind == "daily":
            if not cleaned:
                raise ValueError("写一句这件事")
            item["action"] = cleaned
        else:
            if len(cleaned) < 2:
                raise ValueError("习惯名太短")
            item["name"] = cleaned[:14]
    if minutes is not None:
        try:
            value = int(minutes)
        except (TypeError, ValueError):
            raise ValueError("分钟要写数字") from None
        item["minutes"] = max(1, min(60, value))
    profile["daily" if kind == "daily" else "habits"] = items
    _save_profile(app, statement, profile)
    return {"summary": "改好了", "profile": profile}


def remove_item(app, statement, kind, index):
    profile = build(app, statement)
    items = list(profile.get("daily") if kind == "daily" else profile.get("habits") or [])
    index = int(index)
    if index < 0 or index >= len(items):
        raise ValueError("没有这一条")
    removed = items.pop(index)
    profile["daily" if kind == "daily" else "habits"] = items
    _save_profile(app, statement, profile)
    return {"summary": "删掉了：%s" % (removed.get("action") or removed.get("name") or ""),
            "profile": profile}


def add_item(app, statement, kind, text, minutes=5):
    profile = build(app, statement)
    cleaned = str(text or "").strip()[:24]
    if len(cleaned) < 2:
        raise ValueError("写一句这件事")
    try:
        minutes = max(1, min(60, int(minutes or 5)))
    except (TypeError, ValueError):
        minutes = 5
    if kind == "daily":
        profile["daily"] = (profile.get("daily") or []) + [
            {"action": cleaned, "why": "你加的", "minutes": minutes}]
    else:
        profile["habits"] = (profile.get("habits") or []) + [
            {"name": cleaned[:14], "days": [1, 3, 5], "minutes": minutes,
             "anchor": "你加的", "why": "你加的"}]
    _save_profile(app, statement, profile)
    return {"summary": "加上了：%s" % cleaned, "profile": profile}


def _log_path(data_dir):
    return Path(data_dir) / "identity_log.json"


def load_log(data_dir):
    try:
        data = json.loads(_log_path(data_dir).read_text("utf-8"))
    except (OSError, ValueError):
        return {}
    return data.get("log") if isinstance(data.get("log"), dict) else {}


def toggle_daily(app, index, done=None, clock="2026-11-14T14:30"):
    """勾/取消"今天这个小动作做了"。"""
    day = str(clock)[:10]
    log = load_log(app.data)
    today = log.setdefault(day, {})
    key = str(int(index))
    current = bool(today.get(key))
    wanted = (not current) if done is None else bool(done)
    if wanted:
        today[key] = True
    else:
        today.pop(key, None)
    _log_path(app.data).write_text(
        json.dumps({"log": log}, ensure_ascii=False, indent=2) + "\n", "utf-8")
    return {"done": wanted, "summary": "记下了" if wanted else "取消了"}


def review(app, statement, clock="2026-11-14T14:30"):
    """这周身份小结：票数、日常做到了几条、最稳的是哪条。"""
    import identity
    profile = build(app, statement)
    daily = profile.get("daily") or []
    this_week = identity.votes(app.data, clock, days=7)
    two_weeks = identity.votes(app.data, clock, days=14)
    last_week = {"total": max(0, two_weeks["total"] - this_week["total"]),
                 "by": {key: max(0, two_weeks["by"].get(key, 0) - this_week["by"].get(key, 0))
                        for key in ("任务", "习惯", "复盘")}}

    log = load_log(app.data)
    done_index = set()
    from datetime import datetime, timedelta
    try:
        end = datetime.fromisoformat(str(clock)).date()
    except (TypeError, ValueError):
        end = datetime(2026, 11, 14).date()
    start = end - timedelta(days=6)
    for day, items in log.items():
        try:
            when = datetime.fromisoformat(str(day)).date()
        except (TypeError, ValueError):
            continue
        if start <= when <= end:
            for key in (items or {}):
                try:
                    done_index.add(int(key))
                except (TypeError, ValueError):
                    continue

    daily_total = len(daily)
    daily_done = len([index for index in done_index if index < daily_total])
    done_names = [daily[index]["action"] for index in sorted(done_index) if index < daily_total]
    missed_names = [item["action"] for index, item in enumerate(daily) if index not in done_index]

    habit_names = {}
    try:
        habits = json.loads((app.data / "habits.json").read_text("utf-8")).get("habits") or []
        habit_names = {habit.get("id"): habit.get("name") for habit in habits}
    except (OSError, ValueError):
        pass
    habit_counts = {}
    try:
        hlog = json.loads((app.data / "habit_log.json").read_text("utf-8")).get("log") or {}
        for day, items in hlog.items():
            try:
                when = datetime.fromisoformat(str(day)).date()
            except (TypeError, ValueError):
                continue
            if not (start <= when <= end):
                continue
            for habit_id in (items or {}):
                habit_counts[habit_id] = habit_counts.get(habit_id, 0) + 1
    except (OSError, ValueError):
        pass
    steadiest = ""
    if habit_counts:
        top_id, top_count = max(habit_counts.items(), key=lambda item: item[1])
        steadiest = "%s（%d 次）" % (habit_names.get(top_id, top_id), top_count)

    delta = this_week["total"] - last_week["total"]
    trend = ("比上周多 %d 票" % delta) if delta > 0 else (("比上周少 %d 票" % -delta) if delta < 0 else "和上周持平")
    sentence = "这周你给「%s」投了 %d 票（%s）" % (statement, this_week["total"], trend)
    if daily_total:
        sentence += "；日常小动作做到 %d/%d 条" % (daily_done, daily_total)
        if done_names:
            sentence += "（%s）" % "、".join(done_names[:3])
    if steadiest:
        sentence += "；最稳的是 %s" % steadiest
    sentence += "。"

    return {
        "sentence": sentence,
        "statement": statement,
        "votes": {"this_week": this_week, "last_week": last_week, "delta": delta},
        "daily": {"total": daily_total, "done": daily_done,
                  "done_names": done_names, "missed": missed_names[:4]},
        "steadiest": steadiest,
    }


def adopt(app, statement, indexes, clock="2026-11-14T14:30"):
    """把选中的习惯收进日程；时间仍走 explore 的校验（非法/撞课会顺延）。"""
    profile = build(app, statement)
    habits = profile.get("habits") or []
    picked = [habits[index] for index in indexes or [] if 0 <= index < len(habits)]
    if not picked:
        raise ValueError("至少选一条")
    import explore
    try:
        tt = json.loads((app.data / "timetable.json").read_text("utf-8"))
    except (OSError, ValueError):
        tt = {}
    try:
        records = json.loads((app.data / "timegrid.json").read_text("utf-8")).get("records") or {}
    except (OSError, ValueError):
        records = {}
    cleaned = explore._clean_habits(picked, tt, records)
    if not cleaned:
        raise ValueError("这些习惯的时间不合法")
    existing = explore.load_habits(app, include_paused=True)
    seen = {(habit.get("name"), tuple(habit.get("days") or [])) for habit in existing}
    added = []
    for item in cleaned:
        key = (item.get("name"), tuple(item.get("days") or []))
        if key in seen:
            continue
        seen.add(key)
        habit = dict(item, id="h_%s" % __import__("uuid").uuid4().hex[:8],
                     created=clock)
        existing.append(habit)
        added.append(habit)
    explore.save_habits(app, existing)
    return {"added": added, "summary": "收进日程了：%s" % "、".join(item["name"] for item in added)}
