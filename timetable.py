# -*- coding: utf-8 -*-
"""课表层：把「这学期什么时候有课」变成「这周什么时候有空」。

只做一件事：给定一份课表，算出每一天的空档，并给一条动作挑一个能做它的时段。
不参与判定——判定链在 engine.py 里，跟这张表没有任何关系（铁律：槽位不影响排序）。

课表来源两种：
1. 粘贴 / CSV：每行「周一,08:00,09:40,高等数学」，或用中文顿号、空格分隔都认
2. data/timetable.json：结构化，带周次范围（单双周）

空档的算法：
    可用窗口（默认 08:00–22:30）
  − 有课区间（含 10 分钟走教室的缓冲）
  = 连续空档，只保留 ≥ min_minutes 的

有意不做的事：不猜课表的周次、不把没课的周末算成"应该学习"——空档只说明"这段时间没课"，
不说明"这段时间该干活"。这个判断留给用户。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

DAY_WORDS = {
    "一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "日": 7, "天": 7,
    "1": 1, "2": 2, "3": 3, "4": 4, "5": 5, "6": 6, "7": 7,
}
DAY_NAMES = {1: "周一", 2: "周二", 3: "周三", 4: "周四", 5: "周五", 6: "周六", 7: "周日"}

DEFAULT_WINDOW = ("08:00", "22:30")
TRANSIT_BUFFER = 10          # 两节课之间要走路，留 10 分钟

TIME_RE = re.compile(r"(\d{1,2})[:：](\d{2})\s*(?:-|–|~|～|至|—|到)\s*(\d{1,2})[:：](\d{2})")
# 数字只在带前缀时才算星期：「周三」可以，「3」不行——教务表里「3」往往是周次
DAY_RE = re.compile(r"(?:(?:周|星期|礼拜)\s*([一二三四五六日天1-7])|([一二三四五六日天]))")


def _minutes(hhmm: str) -> int:
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


def _hhmm(total: int) -> str:
    total = max(0, min(total, 24 * 60))
    return "%02d:%02d" % (total // 60, total % 60)


def parse_line(line: str, term: str = "") -> dict | None:
    """把一行课表文本解析成一节课。认不出就返回 None，绝不猜。"""
    text = (line or "").strip()
    if not text or text.startswith("#"):
        return None
    m = TIME_RE.search(text)
    if not m:
        return None
    start = "%02d:%02d" % (int(m.group(1)), int(m.group(2)))
    end = "%02d:%02d" % (int(m.group(3)), int(m.group(4)))

    head = text[: m.start()]
    d = DAY_RE.search(head)
    if not d:
        return None
    day = DAY_WORDS.get(d.group(1) or d.group(2))
    if not day:
        return None

    rest = text[m.end():].strip(" ,，、|｜\t")
    rest = re.sub(r"^[-—:：,，]+", "", rest).strip()
    course = rest or "（未命名课程）"
    return {"day": day, "start": start, "end": end, "course": course}


HEADER_KEYS = {
    "day": ("星期", "周几", "上课日"),
    "time": ("时间", "上课时间", "节次时间"),
    "course": ("课程", "课程名", "课程名称", "科目"),
    "week": ("周次", "起止周", "周"),
    "period": ("节次",),
}


def _map_header(cells):
    """表头 → 列索引。认不出关键列就返回 None，退回逐行识别。"""
    idx = {}
    for i, cell in enumerate(cells):
        c = cell.strip().strip('"')
        for key, words in HEADER_KEYS.items():
            if key in idx:
                continue
            if any(w in c for w in words):
                idx[key] = i
    if "day" in idx and "time" in idx:
        return idx
    return None


def parse_table(text: str) -> list[dict]:
    """解析整份表格：有表头就按列取，没表头就退回逐行识别，最后按时间去重。

    真实教务导出是一张「长表」：同一节课在第 3、4、5…18 周各出现一次。
    不去重的话，一学期 15 节课会变成 237 行，报给用户只会让人困惑。
    """
    lines = [l for l in (text or "").splitlines() if l.strip()]
    if not lines:
        return []
    head_cells = lines[0].split(",")
    mapping = _map_header(head_cells)
    items, weeks = [], set()
    body = lines[1:] if mapping else lines

    for line in body:
        cells = [c.strip().strip('"') for c in line.split(",")]
        item = None
        if mapping:
            try:
                day_cell = cells[mapping["day"]]
                time_cell = cells[mapping["time"]]
                course = cells[mapping["course"]] if "course" in mapping else ""
                wk = cells[mapping["week"]] if "week" in mapping else ""
            except IndexError:
                continue
            m = TIME_RE.search(time_cell)
            d = DAY_RE.search(day_cell)
            if not (m and d):
                continue
            day = DAY_WORDS.get(d.group(1) or d.group(2))
            if not day:
                continue
            item = {
                "day": day,
                "start": "%02d:%02d" % (int(m.group(1)), int(m.group(2))),
                "end": "%02d:%02d" % (int(m.group(3)), int(m.group(4))),
                "course": course or "（未命名课程）",
            }
            if wk.strip().isdigit():
                weeks.add(int(wk.strip()))
        else:
            item = parse_line(line)
        if item:
            items.append(item)

    # 去重：同一星期 + 同一时间段 + 同一课程只留一份
    seen, unique = set(), []
    for it in items:
        key = (it["day"], it["start"], it["end"], it["course"])
        if key in seen:
            continue
        seen.add(key)
        unique.append(it)
    for it in unique:
        if weeks:
            it["week_from"] = min(weeks)
            it["week_to"] = max(weeks)
    return unique


def parse_text(text: str, term: str = "") -> list[dict]:
    """整段粘贴解析。逐行来，认不出的行直接跳过（不阻塞其它行）。"""
    out = []
    for line in (text or "").splitlines():
        item = parse_line(line, term)
        if item:
            out.append(item)
    return out


def load(path: Path | str) -> dict:
    """读 data/timetable.json；文件不存在就当空课表（不是错误）。"""
    p = Path(path)
    if not p.exists():
        return {"term": "", "window": list(DEFAULT_WINDOW), "slots": []}
    data = json.loads(p.read_text("utf-8"))
    return {
        "term": data.get("term", ""),
        "term_start": data.get("term_start"),
        "window": data.get("window", list(DEFAULT_WINDOW)),
        "slots": data.get("slots", []),
    }


def _busy_ranges(tt: dict, day: int, week: int | None = None) -> list[tuple[int, int]]:
    """某一天被占用的分钟区间（含走路缓冲）。"""
    ranges = []
    for s in tt.get("slots", []):
        if int(s.get("day", 0)) != day:
            continue
        if week is not None:
            lo, hi = s.get("week_from"), s.get("week_to")
            if lo and week < int(lo):
                continue
            if hi and week > int(hi):
                continue
        a, b = _minutes(s["start"]), _minutes(s["end"])
        ranges.append((max(0, a - TRANSIT_BUFFER), min(24 * 60, b + TRANSIT_BUFFER)))
    return sorted(ranges)


def free_slots(tt: dict, day: int, week: int | None = None, min_minutes: int = 30) -> list[dict]:
    """某一天的空档列表，按时间顺序。"""
    win_start, win_end = tt.get("window", DEFAULT_WINDOW)
    cur, end = _minutes(win_start), _minutes(win_end)
    out = []
    for a, b in _busy_ranges(tt, day, week):
        if a > cur:
            gap = a - cur
            if gap >= min_minutes:
                out.append({"start": _hhmm(cur), "end": _hhmm(a), "minutes": gap})
        cur = max(cur, b)
    if end - cur >= min_minutes:
        out.append({"start": _hhmm(cur), "end": _hhmm(end), "minutes": end - cur})
    return out


# 适合坐下来推进一件事的时段。不是「有空就算」，而是「有空且这个钟点适合干活」。
# 深夜、清晨、饭点都不在内——把它们推荐给用户，等于让用户去改作息。
PREFERRED = [("09:00", "12:00"), ("14:00", "18:00"), ("19:00", "21:30")]

MAX_SPAN = 120          # 单次建议最多两小时：再长的连续时间，人也会自己断开


def suggest(tt: dict, day: int, need_minutes: int = 90, week: int | None = None) -> dict | None:
    """给一条动作挑一个真正能用的时段。

    先在「偏好窗口」里找装得下 need_minutes 的重叠段（取最早的），
    找不到就退回当天最长空档的前两小时。
    这样不会出现「建议 周日 08:00–22:30」这种没人执行得了的推荐。
    """
    slots = free_slots(tt, day, week)
    if not slots:
        return None
    for pref_a, pref_b in PREFERRED:
        for s in slots:
            start = max(_minutes(s["start"]), _minutes(pref_a))
            end = min(_minutes(s["end"]), _minutes(pref_b))
            if end - start >= need_minutes:
                span = min(end, start + MAX_SPAN)
                return {"start": _hhmm(start), "end": _hhmm(span), "minutes": span - start}
    longest = max(slots, key=lambda s: s["minutes"])
    if longest["minutes"] > MAX_SPAN:
        start = _minutes(longest["start"])
        return {"start": longest["start"], "end": _hhmm(start + MAX_SPAN), "minutes": MAX_SPAN}
    return longest


BLOCK_MINUTES = 90        # 90 分钟以上才算「能推进一件事」的整块时间


def week_summary(tt: dict, week: int | None = None, min_minutes: int = 30) -> dict:
    """一周空档汇总。

    只报总时长会骗人——「一周 80 小时空档」听着很多，但那是把睡觉外的所有时间都算进来了。
    真正能用的是整块：能坐下写代码 / 写材料的那几段。碎片时间单独算，别混在一起。
    """
    per_day, total, longest = {}, 0, None
    block_total = block_count = fragment_total = 0
    for day in range(1, 8):
        slots = free_slots(tt, day, week, min_minutes)
        minutes = sum(s["minutes"] for s in slots)
        blocks = [s for s in slots if s["minutes"] >= BLOCK_MINUTES]
        fragments = [s for s in slots if s["minutes"] < BLOCK_MINUTES]
        per_day[day] = {
            "minutes": minutes, "slots": slots,
            "blocks": blocks,
            "block_minutes": sum(s["minutes"] for s in blocks),
            "fragment_minutes": sum(s["minutes"] for s in fragments),
        }
        total += minutes
        block_total += per_day[day]["block_minutes"]
        block_count += len(blocks)
        fragment_total += per_day[day]["fragment_minutes"]
        for s in slots:
            if longest is None or s["minutes"] > longest["minutes"]:
                longest = dict(s, day=day)
    return {
        "total_minutes": total, "per_day": per_day, "longest": longest,
        "block_minutes": block_total, "block_count": block_count,
        "fragment_minutes": fragment_total,
    }


def current_week(tt: dict, date_str: str) -> int | None:
    """现在是教学第几周。没有 term_start 就返回 None（不猜）。"""
    from datetime import date
    start = (tt or {}).get("term_start")
    if not start:
        return None
    try:
        y1, m1, d1 = (int(x) for x in start[:10].split("-"))
        y2, m2, d2 = (int(x) for x in str(date_str)[:10].split("-"))
        days = (date(y2, m2, d2) - date(y1, m1, d1)).days
        return days // 7 + 1 if days >= 0 else None
    except Exception:
        return None


def slots_in_week(tt: dict, week: int | None) -> list[dict]:
    """只保留这一周真的在上的课（按 week_from / week_to 过）。"""
    items = (tt or {}).get("slots") or []
    if week is None:
        return list(items)
    out = []
    for s in items:
        lo, hi = s.get("week_from"), s.get("week_to")
        if lo and week < int(lo):
            continue
        if hi and week > int(hi):
            continue
        out.append(s)
    return out


def weekday_of(date_str: str) -> int:
    """'2026-11-18' → 3（周三）。只认 ISO 日期，认不出返回 1。"""
    from datetime import date
    try:
        y, m, d = (int(x) for x in date_str[:10].split("-"))
        return date(y, m, d).isoweekday()
    except Exception:
        return 1


def describe(slot: dict | None) -> str:
    """把空档说成人话。"""
    if not slot:
        return ""
    minutes = slot["minutes"]
    if minutes >= 60:
        span = "%d 小时 %d 分" % (minutes // 60, minutes % 60) if minutes % 60 else "%d 小时" % (minutes // 60)
    else:
        span = "%d 分钟" % minutes
    return "%s–%s（%s）" % (slot["start"], slot["end"], span)


if __name__ == "__main__":
    import sys
    sys.stdout.reconfigure(encoding="utf-8")
    tt = load(Path(__file__).parent / "data" / "timetable.json")
    print("学期:", tt["term"] or "（未填写）", "| 课程节数:", len(tt["slots"]))
    wk = week_summary(tt)
    print("一周空档合计: %.1f 小时" % (wk["total_minutes"] / 60))
    for day in range(1, 8):
        print(" %s %5.1f 小时  最长 %s" % (
            DAY_NAMES[day],
            wk["per_day"][day]["minutes"] / 60,
            describe(max(wk["per_day"][day]["slots"], key=lambda s: s["minutes"])) or "—",
        ))
