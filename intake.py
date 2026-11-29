# -*- coding: utf-8 -*-
"""新通知入口：粘贴一段文字 → 拆成结构 → 对照定位 → 生成行动。

诚实性优先：每条拆出来的事实都必须带原文引用，引用对不上原文的条目直接丢掉；
定位对照只做字面匹配，匹配不上就写"定位里没有"，不猜。

模型只做"读懂"，行动和泳道是确定性规则算的。
"""
from __future__ import annotations

import json
import re
from datetime import datetime

import interview

PROMPT = """你是通知拆解器。只依据用户给的原文，输出 JSON，不要解释。

原文：
{text}

输出结构：
{{
  "event_name": "这件事叫什么（不超过 16 字）",
  "summary": "一句话说清这件事（不超过 60 字）",
  "deadline": {{"value": "YYYY-MM-DDTHH:MM 或 null", "quote": "原文里的时间片段"}},
  "conditions": [{{"text": "门槛/条件", "quote": "原文片段", "kind": "资格|材料|成绩|时间"}}],
  "materials": [{{"text": "要交的东西", "quote": "原文片段"}}],
  "steps": [{{"text": "要做的步骤", "quote": "原文片段"}}],
  "pitfalls": [{{"text": "容易踩的坑", "quote": "原文片段"}}]
}}

纪律：
- 每一项的 quote 必须逐字出现在原文里；找不到原文支撑就不要写这一项。
- 原文没写截止就 null，不要编日期。
- 最多 4 条 conditions、5 条 materials、5 条 steps、3 条 pitfalls。
"""


COND_WORDS = ("六级", "四级", "GPA", "绩点", "排名", "前 %", "前%", "级本科", "级本科",
             "先修", "挂科", "不及格", "成绩", "证明", "经验", "证书", "党员", "学籍")


COND_PATTERNS = (
    r"(?:英语)?(?:六级|四级)\s*\d+\s*分(?:以上|及以上)?",
    r"(?:GPA|绩点|加权平均分|平均分)\s*\d+(?:\.\d+)?\s*(?:以上|及以上)?",
    r"面向\s*20\d{2}\s*级[^，。；;\n]{0,10}",
    r"20\d{2}\s*级[^，。；;\n]{0,6}",
    r"排名\s*前\s*\d+\s*%",
    r"(?:无挂科|无不及格|没有挂科)",
    r"先修[^，。；;\n]{2,40}",
)

MATERIAL_WORDS = ("申请表", "成绩单", "个人陈述", "推荐信", "作品", "证明", "报告",
                  "简历", "附件", "扫描件", "证书")


NOTICE_DATE = re.compile(
    r"(?<!\d)(?:(20\d{2})\s*[-年/]\s*)?(\d{1,2})\s*[-月/]\s*(\d{1,2})\s*日?"
    r"(?:[ T]*(\d{1,2})\s*(?:[:：]\s*(\d{2})|[时点](?:\s*(\d{1,2})\s*分)?))?(?!\d)"
)
DEADLINE_LEFT = re.compile(r"(?:截止(?:时间)?|截至|最迟|最晚|延至|提前至|改为|调整(?:为|至))[：:\s]*$")
REVISION_LEFT = re.compile(r"(?:延至|提前至|改为|调整(?:为|至))[：:\s]*$")
DEADLINE_RIGHT = re.compile(r"^\s*(?:前(?:提交|报名|上传|交|完成|，|。|$)|截止|为止)")


def deadline_candidates(text, clock, revision=False):
    """只接受有明确截止语境的时刻。日期缺时间时留待确认。"""
    candidates = {}
    for match in NOTICE_DATE.finditer(text):
        left = text[max(0, match.start() - 16):match.start()]
        right = text[match.end():match.end() + 12]
        relevant = (REVISION_LEFT.search(left) if revision else
                    DEADLINE_LEFT.search(left) or DEADLINE_RIGHT.search(right))
        if not relevant:
            continue
        year, month, day, hour, colon_minute, written_minute = match.groups()
        if hour is None:
            continue
        try:
            value = datetime(int(year or clock.year), int(month), int(day), int(hour), int(colon_minute or written_minute or 0))
        except ValueError:
            continue
        candidates[value.isoformat(timespec="minutes")] = match.group(0).strip()
    return candidates


def extract_offline(text, clock=None):
    """没模型时用规则抽取有依据的截止、门槛和材料。"""
    text = str(text or "").strip()
    candidates = deadline_candidates(text, clock or datetime.now())
    date, quote = next(iter(candidates.items())) if len(candidates) == 1 else (None, "")

    title = "未命名通知"
    head = re.search(r"关于(.{2,30}?)(?:的)?通知", text)
    if head:
        title = head.group(1)
    else:
        bracket = re.search(r"[【\[]([^】\]]{2,20})[】\]]", text)
        if bracket:
            title = bracket.group(1)

    conditions = []
    seen = set()
    for pattern in COND_PATTERNS:
        for found in re.finditer(pattern, text):
            piece = found.group(0).strip()
            if not piece or piece in seen:
                continue
            if any(piece in old_piece or old_piece in piece for old_piece in seen):
                continue
            seen.add(piece)
            conditions.append({"text": piece[:40], "quote": piece[:40]})
            if len(conditions) >= 4:
                break
        if len(conditions) >= 4:
            break

    materials = []
    for word in MATERIAL_WORDS:
        position = text.find(word)
        if position >= 0:
            materials.append({"text": word, "quote": word})

    return {
        "event_name": title[:20],
        "summary": text[:80],
        "deadline": {"value": date, "quote": quote} if date else {"value": None, "quote": ""},
        "conditions": conditions,
        "materials": materials[:5],
        "steps": [],
        "pitfalls": [],
        "offline": True,
    }


def _squash(text):
    return re.sub(r"\s+", "", str(text or ""))


def _quote_ok(quote, text):
    quote = _squash(quote)
    return bool(quote) and quote in _squash(text)


def _clean_items(items, text, limit):
    out = []
    for item in (items if isinstance(items, list) else [])[:limit]:
        if not isinstance(item, dict):
            continue
        quote = str(item.get("quote") or "").strip()
        label = str(item.get("text") or "").strip()
        if not label or not _quote_ok(quote, text):
            continue
        numbers = re.compile(r"\d+(?:\.\d+)?\s*[%％]?")
        if numbers.search(label) or numbers.search(quote):
            # 原文直接参与后续判定，避免把 30% 以内转写成 30% 以上。
            label = quote
        out.append({"text": label[:120], "quote": quote[:120]})
    return out


def extract(text, app=None, clock=None):
    """调模型把一段通知拆成结构；引用对不上的条目会被丢掉。"""
    text = str(text or "").strip()
    if len(text) < 8:
        raise ValueError("通知太短了，多贴两句")
    clock = clock or datetime.now()
    last_error = None
    data = None
    for _attempt in range(3):
        try:
            content = interview.chat_json(
                [{"role": "system", "content": PROMPT.format(text=text)},
                 {"role": "user", "content": text}],
                max_tokens=1600,
            )
            data = json.loads(content)
            if not isinstance(data, dict):
                raise interview.ModelUnavailable("通知拆解必须返回对象")
            break
        except (interview.ModelUnavailable, json.JSONDecodeError) as exc:
            last_error = exc
            data = None
            continue
    if data is None:
        fallback = extract_offline(text, clock)
        if fallback["conditions"] or fallback["materials"] or fallback["deadline"]["value"]:
            return fallback
        raise interview.ModelUnavailable(
            "模型三次都没给出可用的拆解（%s）。稍后再试一次。" % str(last_error or "空输出")[:60])
    deadline = data.get("deadline")
    deadline = deadline if isinstance(deadline, dict) else {}
    parsed = _parse_deadline(deadline.get("value"))
    value = parsed.isoformat(timespec="minutes") if parsed else None
    quote = str(deadline.get("quote") or "").strip()
    candidates = deadline_candidates(text, clock)
    expected = candidates.get(value)
    if (len(candidates) != 1 or not expected or not _quote_ok(quote, text)
            or _squash(expected) not in _squash(quote)):
        value = None
    return {
        "event_name": str(data.get("event_name") or "未命名")[:20],
        "summary": str(data.get("summary") or "")[:120],
        "deadline": {"value": value, "quote": quote} if value else {"value": None, "quote": ""},
        "conditions": _clean_items(data.get("conditions"), text, 4),
        "materials": _clean_items(data.get("materials"), text, 5),
        "steps": _clean_items(data.get("steps"), text, 5),
        "pitfalls": _clean_items(data.get("pitfalls"), text, 3),
    }


def _bigrams(text):
    text = _squash(text)
    return {text[index:index + 2] for index in range(len(text) - 1)}


def _pick(positioning, words):
    for entry in positioning or []:
        claim = str(entry.get("claim") or "")
        if any(word in claim for word in words):
            return entry
    return None


def _match_one(text, positioning):
    """先按领域规则找（六级、GPA、排名…），找不到再做字面匹配。"""
    claim = ""
    if any(word in text for word in ("六级", "四级", "英语")):
        # 先找真正的四六级成绩，别拿“大学英语 79 分”冒充
        entry = _pick(positioning, ("CET",))
        if entry is None:
            entry = _pick(positioning, ("四级", "六级"))
        if entry:
            claim = str(entry.get("claim") or "")
            if "六级" in text and "CET-4" in claim:
                return entry, "只有四级，六级要补", "partial"
            if "四级" in text and "CET-4" in claim:
                return entry, "有证据" if entry.get("status") == "evidenced" else "只是自述", entry.get("status")
            return entry, "有证据" if entry.get("status") == "evidenced" else "只是自述", entry.get("status")
        entry = _pick(positioning, ("英语",))
        if entry:
            return entry, "只有课程分数，没有等级考试成绩", "partial"
    if any(word in text for word in ("GPA", "绩点", "加权")):
        courses = [item for item in positioning or []
                   if (item.get("payload") or {}).get("kind") == "course"
                   or "分" in str(item.get("claim") or "")]
        if courses:
            return None, "有 %d 门分数，没算过 GPA" % len(courses), "partial"
        return None, "定位里没有 GPA", "none"
    if "年级" in text:
        return None, "定位表里没有年级", "none"
    if any(word in text for word in ("排名", "名次")):
        entry = _pick(positioning, ("排名", "名次"))
        if entry:
            return entry, "有证据" if entry.get("status") == "evidenced" else "缺证据", entry.get("status")
        return None, "定位里没有排名", "none"
    if any(word in text for word in ("证书", "获奖", "经历")):
        entry = _pick(positioning, ("奖", "证书", "大赛", "竞赛"))
        if entry:
            return entry, "有证据" if entry.get("status") == "evidenced" else "只是自述", entry.get("status")
    wanted = _bigrams(text)
    best, best_score = None, 0
    for entry in positioning or []:
        score = len(wanted & _bigrams(str(entry.get("claim") or "")))
        if score > best_score:
            best, best_score = entry, score
    if best is not None and best_score >= 2:
        return best, ("有证据" if best.get("status") == "evidenced" else "只是自述"), best.get("status")
    return None, "定位里没有", "none"


def match_positioning(struct, positioning):
    """每条门槛对照定位：先领域规则，再字面匹配；都不中就说没有。"""
    out = []
    seen = set()
    for condition in struct.get("conditions") or []:
        text = condition.get("text") or ""
        if text in seen:
            continue
        seen.add(text)
        entry, verdict, status = _match_one(text, positioning)
        out.append({
            "text": text,
            "quote": condition.get("quote") or "",
            "entry": (entry or {}).get("claim") or "",
            "status": status or "none",
            "verdict": verdict,
        })
    return out


def _parse_deadline(value):
    text = str(value or "").strip()
    for fmt in ("%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(text[:16], fmt)
        except ValueError:
            continue
    return None


def plan_actions(struct, matches, clock, event_key):
    """按门槛和截止生成行动；泳道只按"还有几天"算，不碰判定。"""
    actions = []
    due = _parse_deadline((struct.get("deadline") or {}).get("value"))
    if due is None:
        return actions

    def lane_for(moment):
        # 新拆出来的行动先放「本周」等人处理，不直接丢进可延后
        days = (moment - clock).total_seconds() / 86400
        return "今天" if days <= 2 else "本周"

    ignored = ("限报", "逾期", "不再受理", "每人", "截止", "名额")
    for index, item in enumerate(matches, 1):
        if item["verdict"] == "有证据":
            continue
        if any(word in (item.get("text") or "") for word in ignored):
            continue
        gap_due = min(due, clock)
        actions.append({
            "id": "%s:gap:%d" % (event_key, index),
            "name": "确认：%s" % item["text"][:16],
            "due": gap_due.isoformat(timespec="minutes"),
            "lane": lane_for(gap_due),
            "why": "%s，截止前要先确认" % item["verdict"],
            "event_key": event_key,
        })
    actions.append({
        "id": "%s:submit" % event_key,
        "name": "提交：%s" % struct.get("event_name") or "材料",
        "due": due.isoformat(timespec="minutes"),
        "lane": lane_for(due),
        "why": "截止 %s，前面有 %d 条要确认" % (due.strftime("%m-%d %H:%M"), len(actions)),
        "event_key": event_key,
    })
    return actions


def build(text, app, clock):
    """完整链路：拆解 → 对照 → 行动。不落盘。"""
    struct = extract(text, app, clock)
    positioning = app.load_positioning()
    matches = match_positioning(struct, positioning)
    slug = re.sub(r"[^a-z0-9]+", "_", (struct.get("event_name") or "new").lower()).strip("_")[:20]
    event_key = "intake_%s" % (slug or clock.strftime("%m%d"))
    actions = plan_actions(struct, matches, clock, event_key)
    stats = {
        "conditions": len(struct.get("conditions") or []),
        "supported": len([item for item in matches if item["verdict"] != "定位里没有"]),
        "matched": len([item for item in matches if item["entry"]]),
        "evidenced": len([item for item in matches if item["verdict"] == "有证据"]),
    }
    return {"key": event_key, "struct": struct, "matches": matches,
            "actions": actions, "stats": stats}
