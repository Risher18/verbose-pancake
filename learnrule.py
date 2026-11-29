# -*- coding: utf-8 -*-
"""把一条新通知学成规则：以后同类通知自动认出条件、自动生成行动。

学的是"模板"，不是"结论"：
  · 事件别名（怎么认出这是哪件事）
  · 条件模板（正则 + 解析器 + 参数）
解析器只许用引擎已经支持的几个；认不出来就退成 manual（永远 unknown，提醒你自己确认）——
宁可提醒，也不假装能判。
"""
from __future__ import annotations

import re

RESOLVERS = ("cet", "grade_year", "rank", "course_set", "course_scores", "manual")
IGNORED = ("限报", "逾期", "不再受理", "每人", "名额", "截止")

GENERIC = ("项目", "选拔", "通知", "关于", "申报", "报名", "申请", "工作", "的")


def _slug(text):
    return re.sub(r"[^a-z0-9]+", "_", str(text or "").lower()).strip("_")[:20]


def _pattern(text):
    """把一条条件文本变成能复用的正则：空白放宽、数字捕获。"""
    parts = re.split(r"(\d+)", str(text))
    out = []
    for part in parts:
        if not part:
            continue
        if part.isdigit():
            out.append(r"(\d+)")
        else:
            out.append(re.escape(part).replace(r"\ ", r"\s*"))
    return "".join(out)


def template_for(text, event_key, index):
    """按领域规则把一条门槛映射成模板；映射不了就 manual。"""
    label = str(text or "").strip()
    if not label:
        return None
    if any(word in label for word in IGNORED):
        return None

    common = {
        "rule": "R-COND-L%02d" % index,
        "event": event_key,
        "label": label,
        "action_label": label[:18],
        "pattern": _pattern(label),
        "fields": [],
    }

    match = re.search(r"(?:英语)?(六级|四级)\s*(\d+)\s*分", label)
    if match:
        level = 6 if match.group(1) == "六级" else 4
        return dict(common, subject="%s:cet%d" % (event_key, level),
                    predicate="cet_level", resolver="cet",
                    params={"level": level, "min_group": 1},
                    missing_label="CET-%d 成绩" % level, repairable=True)

    match = re.search(r"(20\d{2})\s*级", label)
    if match:
        return dict(common, subject="%s:year" % event_key,
                    predicate="grade_year", resolver="grade_year",
                    params={"year_group": 1}, missing_label="年级", repairable=True)

    match = re.search(r"排名\s*前\s*(\d+)\s*%", label)
    if match:
        return dict(common, subject="%s:rank" % event_key,
                    predicate="rank_lte", resolver="rank",
                    params={"max_group": 1}, missing_label="排名证明", repairable=True)

    if "先修" in label or "修过" in label:
        names = re.findall(r"[\u4e00-\u9fa5]{2,12}", label.split("：")[-1] if "：" in label else label)
        names = [name for name in names if name not in ("先修要求", "先修课程", "课程", "要求")]
        return dict(common, subject="%s:prereq" % event_key,
                    predicate="set_contains_all", resolver="course_set",
                    params={"required": names[:6], "min_courses": 6},
                    missing_label="已修课程清单", repairable=True)

    if "挂科" in label or "不及格" in label:
        return dict(common, subject="%s:no_fail" % event_key,
                    predicate="all_gte", resolver="course_scores",
                    params={"min": 60, "min_courses": 6},
                    missing_label="成绩单", repairable=False)

    return dict(common, subject="%s:manual%d" % (event_key, index),
                predicate="manual", resolver="manual", params={},
                missing_label=label[:20], repairable=False)


def _keywords(name):
    """从事件名里挑能认出这类通知的短语：去掉年份和“项目/选拔”这类空词。"""
    text = str(name or "")
    for word in GENERIC + ("年", "级", "关于", "通知"):
        text = text.replace(word, " ")
    text = re.sub(r"\d+", " ", text)
    words = []
    for chunk in re.split(r"\s+", text):
        chunk = chunk.strip()
        if len(chunk) < 2:
            continue
        if len(chunk) <= 4:
            words.append(chunk)
            continue
        words.append(chunk[:4])
        words.append(chunk[2:6])
    clean = []
    for word in words:
        if word and word not in clean and len(word) >= 2:
            clean.append(word)
    return clean[:2]


def propose(payload, existing_events):
    """根据拆解结果生成"要不要学"的方案；不落盘。"""
    struct = (payload or {}).get("struct") or {}
    name = str(struct.get("event_name") or "").strip()
    if not name:
        raise ValueError("没有事件名，学不了")
    key = "learn_" + (_slug(name) or "event")
    suffix = 1
    base = key
    while key in (existing_events or {}):
        suffix += 1
        key = "%s_%d" % (base, suffix)

    templates = []
    for index, condition in enumerate(struct.get("conditions") or [], 1):
        template = template_for(condition.get("text") or "", key, index)
        if template:
            templates.append(template)
    if not templates:
        raise ValueError("这条通知没有能学的门槛")

    event = {
        "name": name,
        "action_name": "提交" + name[:18],
        "aliases": _keywords(name),
        "strong_aliases": [],
        "priority": 0,
    }
    if not event["aliases"]:
        raise ValueError("认不出这类通知的关键词")
    return {"key": key, "event": event, "templates": templates}
