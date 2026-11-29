"""事实层：第一刀只做通知还原、噪声过滤、事件归并、截止裁决与一条人工确认边。

条件判定与四泳道排序的代码保留在文件后半部分，第二、三刀再接回执行链。
本模块是纯函数集合：不做 IO、不联网、不调用模型、不读系统时间。
"""

import re
from datetime import date, datetime, time, timedelta

from positioning import (
    adjudicate_all,
    evidenced_courses,
    field_available,
    field_entry,
    field_status_text,
    find_proof_entry,
    find_rank_entry,
    find_team_entry,
    missing_text,
)

LANES = ("今天", "本周", "可延后", "等待前置")
UNMERGED_LANE = "未归并"

PRECISION_RANK = {"minute": 2, "day": 1, "soft": 0}
PRECISION_NAME = {"minute": "分钟", "day": "日", "soft": "软"}

ISO_RE = re.compile(r"(?<!\d)(20\d{2})-(\d{1,2})-(\d{1,2})(?!\d)(?:[ T](\d{1,2}):(\d{2}))?")
SLASH_RE = re.compile(r"(?<!\d)(\d{1,2})/(\d{1,2})(?!\d)(?:\s+(\d{1,2}):(\d{2}))?")
CN_RE = re.compile(r"(\d{1,2})\s*月\s*(\d{1,2})\s*[日号](?:\s*(\d{1,2}):(\d{2}))?")
REL_RE = re.compile(r"(本|这|下)周([一二三四五六日天])")
SOFT_RE = re.compile(r"(本|这)周内")


def run(notices, entries, rules, clock, overrides=None):
    """第三刀执行链：归并 + 条件表 + action 拆分 + 四泳道 + 一句话。

    overrides 只接受"人明确更正过"的东西（目前是截止时间），
    在事件生成之后、动作拆分之前替换，保证下游 due/score 都按新截止算。
    """
    entries = adjudicate_all(entries)
    events, filtered, unmatched, conflicts = build_events(notices, rules, clock)
    apply_overrides(events, overrides)
    edges, unconfirmed_edges = build_edges(events, rules)
    conditions = extract_conditions(events, rules)
    judge_conditions(conditions, entries, rules, clock)
    mark_feasibility(events, conditions)
    completion = completion_status(events, entries, rules)
    for event in events:
        event["done"] = completion.get(event["key"]) == "done"
    actions = build_actions(events, conditions, edges, rules, clock)
    actions = drop_done_actions(actions, completion)
    score_actions(actions, conditions, clock, rules)
    sentence = build_sentence(actions)
    verify_edges(events, edges)
    verify_conditions(events, conditions)

    lanes = {lane: 0 for lane in LANES}
    for action in actions:
        lanes[action["lane"]] += 1

    return {
        "clock": clock.isoformat(timespec="minutes"),
        "events": events,
        "conditions": conditions,
        "positioning": entries,
        "actions": actions,
        "sentence": sentence,
        "headline": build_headline(actions, len(notices)),
        "subtitle": build_subtitle(
            {"通知": len(notices), "事件": len(events), "条件": len(conditions)},
            lanes["今天"],
        ),
        "filtered": filtered,
        "unmatched": unmatched,
        "edges": edges,
        "unconfirmed_edges": unconfirmed_edges,
        "conflicts": conflicts,
        "counts": {
            "事件": len(events),
            "过滤": len(filtered),
            "未归并": len(unmatched),
            "条件": len(conditions),
            "动作": len(actions),
        },
        "lanes": lanes,
    }


def normalize_text(raw):
    """HTML 表格先做行列还原，再去标签。"""
    text = raw.replace("</td><td>", "：").replace("</tr>", "\n")
    return re.sub(r"<[^>]+>", "", text)


def detect_noise(text, notice, rules):
    """噪声先于项目识别：命中噪声词或噪声来源，进 filtered 桶。"""
    noise = rules.get("noise", {})
    for word in noise.get("keywords", []):
        if word in text:
            return {"rule_id": "R-FILTER-001", "reason": "命中噪声词：%s" % word}
    source = notice.get("source", "")
    for word in noise.get("sources", []):
        if word in source:
            return {"rule_id": "R-FILTER-001", "reason": "来源命中噪声：%s" % word}
    return None


def match_event(text, notice, rules):
    """按真实项目别名归并；强别名优先，其次取最早出现的普通别名。"""
    source = notice.get("source", "")
    haystack = text + "\n" + source
    strong_hits = []
    normal_hits = []

    for key, config in rules["events"].items():
        for alias in config.get("strong_aliases", []):
            position = haystack.find(alias)
            if position >= 0:
                strong_hits.append((position, key))
        for alias in config.get("aliases", []):
            position = haystack.find(alias)
            if position >= 0:
                normal_hits.append((position, key))
        required = config.get("require_all")
        if required and all(word in haystack for word in required):
            positions = [haystack.find(word) for word in required]
            normal_hits.append((min(positions), key))

    if strong_hits:
        strong_hits.sort(key=lambda item: (-rules["events"][item[1]].get("priority", 0), item[0]))
        return strong_hits[0][1]
    if normal_hits:
        normal_hits.sort(key=lambda item: (-rules["events"][item[1]].get("priority", 0), item[0]))
        return normal_hits[0][1]
    return None


def parse_deadline(text, clock):
    """五种日期写法；绝对日期优先于相对日期，相对日期优先于 soft。"""
    match = ISO_RE.search(text)
    if match:
        year, month, day = int(match.group(1)), int(match.group(2)), int(match.group(3))
        hour, minute = match.group(4), match.group(5)
        if hour is None:
            return _candidate(match, clock, year, month, day, None, None, "day", "R-DATE-001")
        return _candidate(match, clock, year, month, day, int(hour), int(minute), "minute", "R-DATE-001")

    match = SLASH_RE.search(text)
    if match:
        month, day = int(match.group(1)), int(match.group(2))
        hour, minute = match.group(3), match.group(4)
        if hour is None:
            return _candidate(match, clock, clock.year, month, day, None, None, "day", "R-DATE-002")
        return _candidate(match, clock, clock.year, month, day, int(hour), int(minute), "minute", "R-DATE-002")

    match = CN_RE.search(text)
    if match:
        # 中文日期允许空格（"11 月 28 日"），带时间则按分钟精度
        hour, minute = match.group(3), match.group(4)
        hh = int(hour) if hour else None
        mm = int(minute) if minute else None
        if hh is not None and hh == 24:      # "24:00" 指当天结束
            hh, mm = 23, 59
        elif hh is not None and hh > 23:     # 非法时间，退回日精度
            hh, mm = None, None
        precision = "minute" if hh is not None else "day"
        return _candidate(
            match, clock, clock.year, int(match.group(1)), int(match.group(2)),
            hh, mm, precision, "R-DATE-003",
        )

    match = REL_RE.search(text)
    if match:
        target = relative_weekday(match.group(1), match.group(2), clock)
        if target is None:
            return None
        return {
            "deadline": datetime.combine(target, time(0, 0)),
            "precision": "day",
            "quote": match.group(0),
            "span": [match.start(), match.end()],
            "rule_id": "R-DATE-004",
        }

    match = SOFT_RE.search(text)
    if match:
        return {
            "deadline": None,
            "precision": "soft",
            "quote": match.group(0),
            "span": [match.start(), match.end()],
            "rule_id": "R-DATE-005",
        }

    return None


def _candidate(match, clock, year, month, day, hour, minute, precision, rule_id):
    try:
        if precision == "day":
            value = datetime.combine(date(year, month, day), time(0, 0))
        else:
            value = datetime(year, month, day, hour, minute)
    except ValueError:
        return None
    return {
        "deadline": value,
        "precision": precision,
        "quote": match.group(0),
        "span": [match.start(), match.end()],
        "rule_id": rule_id,
    }


def relative_weekday(prefix, character, clock):
    """本周/这周/下周的星期几；算出来早于基准日就加 7 天。"""
    offsets = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}
    base = clock.date()
    monday = base - timedelta(days=base.weekday())
    target = monday + timedelta(days=offsets[character])
    if prefix == "下":
        target += timedelta(days=7)
    if target < base:
        target += timedelta(days=7)
    return target


def build_events(notices, rules, clock):
    """三桶互不混：events / filtered / unmatched；同时裁决每个事件的最终截止。"""
    grouped = {}
    filtered = []
    unmatched = []

    for notice in notices:
        text = normalize_text(notice.get("raw", ""))
        noise = detect_noise(text, notice, rules)
        if noise is not None:
            filtered.append({
                "notice_id": notice.get("id"),
                "reason": noise["reason"],
                "rule_id": noise["rule_id"],
                "quote": text,
            })
            continue

        key = match_event(text, notice, rules)
        if key is None:
            unmatched.append({
                "notice_id": notice.get("id"),
                "reason": "未识别出项目",
                "rule_id": "R-MERGE-003",
                "quote": text,
            })
            continue

        parsed = parse_deadline(text, clock) or {
            "deadline": None,
            "precision": None,
            "quote": None,
            "span": None,
            "rule_id": None,
        }
        grouped.setdefault(key, []).append({
            "id": notice.get("id"),
            "channel": notice.get("channel"),
            "source": notice.get("source"),
            "published": notice.get("published", ""),
            "raw": notice.get("raw", ""),
            "text": text,
            "deadline": parsed["deadline"].isoformat(timespec="minutes") if parsed["deadline"] else None,
            "precision": parsed["precision"],
            "quote": parsed["quote"],
            "span": parsed["span"],
            "rule_id": parsed["rule_id"],
        })

    events = []
    conflicts = []
    for key, records in grouped.items():
        config = rules["events"][key]
        records.sort(key=lambda item: notice_order(item["id"]))
        adopted, event_conflict = elect_deadline(records, rules)
        event = {
            "key": key,
            "id": key,
            "name": config["name"],
            "notices": records,
            "deadline": adopted["deadline"],
            "precision": adopted["precision"],
            "deadline_display": deadline_display(adopted["deadline"], adopted["precision"]),
            "deadline_text": adopted["quote"],
            "deadline_source": adopted["source"],
            "rule_id": "R-MERGE-003",
        }
        events.append(event)
        if event_conflict is not None:
            event_conflict["event_key"] = key
            event_conflict["event_name"] = config["name"]
            conflicts.append(event_conflict)

    order = list(rules["events"])
    events.sort(key=lambda item: order.index(item["key"]))
    return events, filtered, unmatched, conflicts


def notice_order(notice_id):
    """按通知编号的自然顺序展示，n9 排在 n10 前面。"""
    digits = re.sub(r"\D", "", str(notice_id))
    return int(digits) if digits else 0


def apply_overrides(events, overrides):
    """把人工更正的截止时间盖到事件上（只改截止，不碰归并、条件、依赖）。"""
    deadlines = (overrides or {}).get("deadlines") or {}
    if not deadlines:
        return
    for event in events:
        item = deadlines.get(event.get("key"))
        if not item:
            continue
        value = str(item.get("deadline") or "").strip()
        if not value:
            continue
        precision = "minute" if len(value) >= 16 else "day"
        event["deadline"] = value
        event["precision"] = precision
        event["deadline_display"] = deadline_display(value, precision)
        event["deadline_text"] = value
        event["deadline_override"] = {
            "reason": str(item.get("reason") or "人工更正"),
            "at": str(item.get("at") or ""),
        }


def deadline_display(deadline, precision):
    """日精度不显示 23:59，只注明按当日结束处理。"""
    if deadline is None:
        return "soft（本周内，无具体日期）" if precision == "soft" else "未识别"
    value = datetime.fromisoformat(deadline)
    if precision == "day":
        return "%s（日精度，按当日结束处理）" % value.strftime("%Y-%m-%d")
    return value.strftime("%Y-%m-%d %H:%M")


def deadline_end(deadline, precision):
    """日精度的截止时刻是当日 23:59；存的是 00:00。"""
    if deadline is None:
        return None
    value = datetime.fromisoformat(deadline)
    if precision == "day":
        return value + timedelta(hours=23, minutes=59)
    return value


def elect_deadline(records, rules):
    """裁决顺序：精确度 > 来源权威 > 发布时间；落选者全部进 conflicts。"""
    candidates = [record for record in records if record["deadline"]]
    softs = [record for record in records if record["precision"] == "soft"]

    if not candidates:
        if softs:
            return {
                "deadline": None,
                "precision": "soft",
                "quote": softs[0]["quote"],
                "source": {
                    "notice_id": softs[0]["id"],
                    "quote": softs[0]["quote"],
                    "span": softs[0]["span"],
                    "rule_id": "R-DATE-005",
                },
            }, None
        return {
            "deadline": None,
            "precision": None,
            "quote": None,
            "source": None,
        }, None

    def sort_key(record):
        return (
            PRECISION_RANK.get(record["precision"], -1),
            source_rank(record, rules),
            record["published"],
            record["id"],
        )

    candidates.sort(key=sort_key, reverse=True)
    adopted = candidates[0]
    rejected = []

    for record in candidates[1:]:
        rejected.append({
            "notice_id": record["id"],
            "deadline": record["deadline"],
            "precision": record["precision"],
            "reason": conflict_reason(record, adopted, rules),
        })

    conflict = None
    if rejected:
        conflict = {
            "event_key": None,
            "adopted": {
                "notice_id": adopted["id"],
                "deadline": adopted["deadline"],
                "precision": adopted["precision"],
                "source_rank": source_rank(adopted, rules),
            },
            "rejected": rejected,
        }

    return {
        "deadline": adopted["deadline"],
        "precision": adopted["precision"],
        "quote": adopted["quote"],
        "source": {
            "notice_id": adopted["id"],
            "quote": adopted["quote"],
            "span": adopted["span"],
            "rule_id": adopted["rule_id"],
        },
    }, conflict


def source_rank(record, rules):
    """来源权威：官网/教务处/学院文件高于群与公众号。"""
    return rules.get("source_authority", {}).get(
        record.get("channel"), rules.get("default_source_authority", 1)
    )


def conflict_reason(candidate, adopted, rules):
    """写清未采纳理由，不把冲突悄悄丢掉。"""
    if PRECISION_RANK.get(candidate["precision"], -1) < PRECISION_RANK.get(adopted["precision"], -1):
        return "%s精度低于已采纳的%s精度" % (
            PRECISION_NAME.get(candidate["precision"], "未知"),
            PRECISION_NAME.get(adopted["precision"], "未知"),
        )
    if source_rank(candidate, rules) < source_rank(adopted, rules):
        return "来源权威低于已采纳来源"
    return "发布时间较早，被较新通知覆盖"


def build_edges(events, rules):
    """第一刀只建 rules.json 中人工确认的一条边。"""
    by_key = {event["key"]: event for event in events}
    edges = []
    unconfirmed = []

    for spec in rules.get("confirmed_edges", []):
        if spec["source"] not in by_key or spec["target"] not in by_key:
            unconfirmed.append({
                "source": spec["source"],
                "target": spec["target"],
                "rule_id": spec["rule_id"],
                "reason": "前置事件未识别，只展示不连",
            })
            continue
        edges.append({
            "source": spec["source"],
            "target": spec["target"],
            "kind": "confirmed",
            "rule_id": spec["rule_id"],
            "quote": spec["quote"],
            "notice_id": spec["evidence_notice"],
            "rule_ref": "rules.json#confirmed_edges[%s→%s]" % (spec["source"], spec["target"]),
        })

    return edges, unconfirmed


def verify_edges(events, edges):
    """铁律三：显式边的 quote 必须与原文逐字一致。"""
    texts = {}
    for event in events:
        for notice in event["notices"]:
            texts[notice["id"]] = notice["text"]
    for edge in edges:
        text = texts.get(edge["notice_id"])
        if text is None:
            raise ValueError("引用校验失败：找不到材料 %s" % edge["notice_id"])
        start = text.find(edge["quote"])
        if start < 0:
            raise ValueError("引用校验失败：%s 的 quote 不在原文中" % edge["rule_id"])
        edge["span"] = [start, start + len(edge["quote"])]


# ---------------------------------------------------------------------------
# 第二刀：条件抽取与判定（保留原实现，本刀不接回 run）
# ---------------------------------------------------------------------------

def extract_conditions(events, rules):
    """只从登记模板抽条件：本样本恰好 6 条，模板外不生成，避免凑数。"""
    templates = rules.get("condition_templates", [])
    by_key = {event["key"]: event for event in events}
    conditions = []
    seen = set()

    for template in templates:
        event = by_key.get(template["event"])
        if event is None:
            continue
        for notice in event["notices"]:
            match = re.search(template["pattern"], notice["text"])
            if match is None:
                continue
            subject = template["subject"]
            if subject in seen:
                break
            seen.add(subject)
            conditions.append({
                "id": subject,
                "subject": subject,
                "event_key": event["key"],
                "notice_id": notice["id"],
                "label": template["label"],
                "action_label": template.get("action_label") or template["label"],
                "text": match.group(0),
                "quote": match.group(0),
                "span": [match.start(), match.end()],
                "rule_id": template["rule"],
                "predicate": template["predicate"],
                "resolver": template.get("resolver"),
                "fields": list(template.get("fields", [])),
                "params": _resolve_params(template.get("params", {}), match),
                "missing_label": template.get("missing_label"),
                "waits_for_upstream": template.get("waits_for_upstream", False),
                "repairable": template.get("repairable", True),
            })
            break
    return conditions


def verify_conditions(events, conditions):
    """铁律三：条件 quote 必须与原文区间逐字一致。"""
    texts = {}
    for event in events:
        for notice in event["notices"]:
            texts[notice["id"]] = notice["text"]
    for condition in conditions:
        text = texts.get(condition["notice_id"])
        if text is None:
            raise ValueError("引用校验失败：找不到材料 %s" % condition["notice_id"])
        start, end = condition["span"]
        if text[start:end] != condition["quote"]:
            raise ValueError("引用校验失败：%s 与原文区间不一致" % condition["rule_id"])


def _resolve_params(params, match):
    """把模板里的捕获组参数换算成实际值。"""
    resolved = dict(params)
    for key, group_index in list(params.items()):
        if key.endswith("_group"):
            name = key[: -len("_group")]
            resolved[name] = int(match.group(group_index))
            del resolved[key]
    return resolved


def judge_conditions(conditions, entries, rules, clock):
    """条件判定：没有定位表时全部 unknown；有表才谈字段可用性。"""
    for condition in conditions:
        if not entries:
            condition["verdict"] = "unknown"
            condition["missing_field"] = condition.get("missing_label") or "定位表"
            condition["reason"] = "尚无定位表数据"
            continue

        if condition.get("resolver"):
            verdict, missing_field, reason = resolve_condition(condition, entries)
            condition["verdict"] = verdict
            condition["missing_field"] = missing_field
            condition["reason"] = reason
            continue

        if condition["predicate"] is None:
            condition["verdict"] = "unknown"
            condition["missing_field"] = "条件谓词"
            condition["reason"] = "命中条件句式但模板表无匹配"
            continue

        project = condition["event_key"]
        unavailable = []
        values = {}
        for field in condition["fields"]:
            entry = field_entry(entries, project, field)
            if not field_available(entry):
                unavailable.append(field_status_text(entry))
            else:
                values[field] = entry.get("value")

        if unavailable:
            condition["verdict"] = "unknown"
            condition["missing_field"] = "、".join(unavailable)
            condition["reason"] = "定位表字段不可用，未做猜测"
            continue

        try:
            ok = evaluate(condition["predicate"], values, condition["params"], clock)
        except (TypeError, ValueError):
            condition["verdict"] = "unknown"
            condition["missing_field"] = "、".join(condition["fields"])
            condition["reason"] = "字段值格式无法判定，未做猜测"
            continue

        condition["verdict"] = "met" if ok else "unmet"


def resolve_condition(condition, entries):
    """按条件绑定的 resolver 读定位表，返回 (verdict, 缺失字段, 原因)。"""
    resolver = condition["resolver"]
    params = condition.get("params", {})

    if resolver == "course_scores":
        courses = evidenced_courses(entries)
        minimum = params.get("min_courses", 6)
        if len(courses) < minimum:
            return "unknown", "完整成绩单", "定位表只有 %d 门可核验课程，少于 %d 门" % (len(courses), minimum)
        ok = all(course["score"] >= params["min"] for course in courses)
        return ("met" if ok else "unmet"), None, None

    if resolver == "course_set":
        courses = evidenced_courses(entries)
        minimum = params.get("min_courses", 6)
        if len(courses) < minimum:
            return "unknown", "完整成绩单", "定位表只有 %d 门可核验课程，少于 %d 门" % (len(courses), minimum)
        names = {course["name"] for course in courses}
        absent = [name for name in params.get("required", []) if name not in names]
        if absent:
            return "unmet", None, "缺少先修课程：" + "、".join(absent)
        return "met", None, None

    if resolver == "rank":
        entry = find_rank_entry(entries)
        if entry is None:
            return "unknown", "综合测评排名", "定位表中没有综测排名记录"
        if entry.get("status") != "evidenced":
            detail = missing_text(entry) or "综测排名证据"
            return "unknown", "综合测评排名", "定位表缺：%s" % detail
        rank = (entry.get("payload") or {}).get("rank")
        if rank is None:
            return "unknown", "综合测评排名", "综测排名条目没有排名数值"
        return ("met" if rank <= params["max"] else "unmet"), None, None

    if resolver == "team":
        entry = find_team_entry(entries)
        if entry is None or entry.get("status") != "evidenced":
            note = next(
                (item for item in entries if "组织过团队" in str(item.get("claim", ""))),
                None,
            )
            reason = "定位表无队伍成员记录"
            if note is not None:
                reason += "；%s 为自述：%s" % (note.get("id"), note.get("claim"))
            return "unknown", "队伍成员与专业方向", reason
        members = (entry.get("payload") or {}).get("members") or []
        ok = (
            len(members) >= params["size"]
            and sum(1 for member in members if "数学" in str(member)) >= params["math_members"]
        )
        return ("met" if ok else "unmet"), None, None

    if resolver == "cet":
        level = int(params.get("level") or 6)
        minimum = int(params.get("min") or 425)
        wanted = "CET-%d" % level
        other = "CET-%d" % (4 if level == 6 else 6)
        entry = next((item for item in entries
                      if wanted in str(item.get("claim") or "")), None)
        if entry is None:
            spare = next((item for item in entries
                          if other in str(item.get("claim") or "")), None)
            if spare is not None:
                return "unknown", "CET-%d 成绩" % level, "定位表只有 %s" % other
            return "unknown", "CET-%d 成绩" % level, "定位表没有 CET-%d 成绩" % level
        score = (entry.get("payload") or {}).get("score")
        if score is None:
            return "unknown", "CET-%d 分数" % level, "层级成绩条目没有分数"
        return ("met" if int(score) >= minimum else "unmet"), None, None

    if resolver == "grade_year":
        year = int(params.get("year") or 0)
        entry = next((item for item in entries
                      if (item.get("payload") or {}).get("year") == year), None)
        if entry is None:
            return "unknown", "年级", "定位表里没有年级"
        return ("met" if entry.get("status") == "evidenced" else "unknown"), None,                None if entry.get("status") == "evidenced" else "年级是自述"

    if resolver == "manual":
        return "unknown", "这一条", "需要你自己确认：规则里没有能自动判的字段"

    if resolver == "proof":
        entry = find_proof_entry(entries)
        if entry is None or entry.get("status") != "evidenced":
            return "unknown", "学校选拔通过证明", "定位表中无选拔通过证明"
        return "met", None, None

    return "unknown", "条件解析器", "未知 resolver：%s" % resolver


def evaluate(predicate, values, params, clock):
    """规则谓词：只做确定性的数值、集合、日期比较。"""
    names = list(values)
    if len(names) != 1:
        raise ValueError("当前谓词只接受单字段")
    value = values[names[0]]

    if predicate == "non_empty":
        return bool(value)
    if predicate == "all_gte":
        return all(number >= params["min"] for number in value)
    if predicate == "set_contains_all":
        return set(params["required"]).issubset(set(value))
    if predicate == "rank_lte":
        return value <= params["max"]
    if predicate == "team_has_math_member":
        members = list(value or [])
        return (
            len(members) >= params["size"]
            and sum(1 for member in members if "数学" in str(member)) >= params["math_members"]
        )
    if predicate == "identity_grade_gte":
        return grade_number(value, clock) >= params["grade"]
    raise ValueError("未知谓词：%s" % predicate)


def grade_number(value, clock):
    """把“2024级”换算成当前年级；9 月之后算新学年。"""
    match = re.search(r"(\d{4})", str(value))
    if not match:
        raise ValueError("年级格式无法解析：%r" % value)
    academic_year = clock.year if clock.month >= 9 else clock.year - 1
    return academic_year - int(match.group(1)) + 1


def completion_status(events, entries, rules):
    """完成态只认 evidenced 的 done 声明；认不出记 unknown，按未完成处理。

    两种写法都认：
    1. 定位表旧结构：field=task_status，value 是 {事件key: "done"}；
    2. 记事本完成反馈：claim 为「完成：动作名 / 事件名」且 evidenced。
    """
    result = {}
    for event in events:
        entry = field_entry(entries, event["key"], "task_status")
        state = "unknown"
        if entry is not None and entry.get("status") == "evidenced":
            value = entry.get("value")
            if isinstance(value, dict) and value.get(event["key"]) == "done":
                state = "done"
        if state != "done":
            config = rules["events"].get(event["key"], {})
            names = {str(config.get("action_name") or ""), str(config.get("name") or "")}
            names.discard("")
            for item in entries:
                claim = str(item.get("claim") or "")
                if (claim.startswith("完成：")
                        and claim[len("完成："):].strip() in names
                        and item.get("status") == "evidenced"):
                    state = "done"
                    break
        result[event["key"]] = state
    return result


def drop_done_actions(actions, completion):
    """完成事件的动作不进四泳道：摘掉该事件的全部动作，并清掉指向它们的阻塞引用。"""
    keep = [action for action in actions if completion.get(action["event_key"]) != "done"]
    if len(keep) == len(actions):
        return actions
    alive = {action["id"] for action in keep}
    for action in keep:
        action["blocked_by"] = [blocker for blocker in action.get("blocked_by") or [] if blocker in alive]
    return keep


def mark_feasibility(events, conditions):
    """不可补救条件决定可行性：unmet 标不可行，unknown 标待核。"""
    bad = {}
    for condition in conditions:
        if condition["verdict"] != "met" and not condition.get("repairable", True):
            bad.setdefault(condition["event_key"], []).append(condition)

    for event in events:
        blockers = bad.get(event["key"], [])
        infeasible = [item for item in blockers if item["verdict"] == "unmet"]
        pending = [item for item in blockers if item["verdict"] == "unknown"]
        if infeasible:
            event["feasible"] = "不可行"
            event["feasibility_reason"] = "；".join(
                "%s（%s）" % (item["label"], item["rule_id"]) for item in infeasible
            )
        elif pending:
            event["feasible"] = "待核"
            event["feasibility_reason"] = "；".join(
                "%s（%s）：%s" % (item["label"], item["rule_id"], item["reason"])
                for item in pending
            )
        else:
            event["feasible"] = "可推进"
            event["feasibility_reason"] = None


def build_actions(events, conditions, edges, rules, clock):
    """一个 action = 一个能勾掉的动作：解堵步骤 + 提交步骤。"""
    by_event = {}
    for condition in conditions:
        by_event.setdefault(condition["event_key"], []).append(condition)

    actions = []
    apply_ids = {}

    for event in events:
        config = rules["events"][event["key"]]
        gaps = []
        for condition in by_event.get(event["key"], []):
            if condition["verdict"] == "met" or not condition.get("repairable", True):
                continue
            action = gap_action(event, condition)
            actions.append(action)
            gaps.append(action["id"])

        action = submit_action(event, config)
        action["blocked_by"] = list(gaps)
        actions.append(action)
        apply_ids[event["key"]] = action["id"]

    upstream_by_event = {}
    for edge in edges:
        upstream_by_event.setdefault(edge["target"], []).append(edge["source"])

    for action in actions:
        if action["kind"] == "submit":
            for upstream in upstream_by_event.get(action["event_key"], []):
                blocker = apply_ids.get(upstream)
                if blocker and blocker not in action["blocked_by"]:
                    action["blocked_by"].append(blocker)
        elif action["waits_for_upstream"]:
            for upstream in upstream_by_event.get(action["event_key"], []):
                blocker = apply_ids.get(upstream)
                if blocker and blocker not in action["blocked_by"]:
                    action["blocked_by"].append(blocker)

    return actions


def gap_action(event, condition):
    """解堵步骤：unknown 用「确认：」，unmet 用「补齐：」，截止取事件截止前 1 天。"""
    prefix = "补齐：" if condition["verdict"] == "unmet" else "确认："
    due_end = deadline_end(event["deadline"], event["precision"]) if event["deadline"] else None
    due = (due_end - timedelta(days=1)).isoformat(timespec="minutes") if due_end else None
    return {
        "id": "gap:" + condition["subject"],
        "kind": "gap",
        "event_key": event["key"],
        "condition_subject": condition["subject"],
        "condition_rule": condition["rule_id"],
        "verdict": condition["verdict"],
        "name": prefix + condition["action_label"],
        "due": due,
        "due_precision": "minute" if due else None,
        "due_from": "derived",
        "blocked_by": [],
        "waits_for_upstream": condition.get("waits_for_upstream", False),
        "event_feasible": event.get("feasible"),
        "event_feasibility_reason": event.get("feasibility_reason"),
    }


def submit_action(event, config):
    """提交步骤：截止取事件截止；soft 事件留空。"""
    soft = event["deadline"] is None
    return {
        "id": "apply:" + event["key"],
        "kind": "submit",
        "event_key": event["key"],
        "name": config.get("action_name") or ("提交" + config["name"]),
        "due": None if soft else event["deadline"],
        "due_precision": None if soft else event["precision"],
        "due_from": "soft" if soft else "source",
        "blocked_by": [],
        "event_feasible": event.get("feasible"),
        "event_feasibility_reason": event.get("feasibility_reason"),
    }


def score_actions(actions, conditions, clock, rules):
    """加法排序：紧迫度 + 下游步数 × 9 + 缺口加成。"""
    ranking = rules["ranking"]
    dependents = {}
    for action in actions:
        for blocker in action["blocked_by"]:
            dependents.setdefault(blocker, []).append(action["id"])

    non_met = {}
    for condition in conditions:
        if condition["verdict"] != "met":
            non_met.setdefault(condition["event_key"], []).append(condition)

    for action in actions:
        if action["due"] is None:
            action["days_exact"] = float(ranking["soft_days"])
            action["due_end"] = None
        else:
            end = deadline_end(action["due"], action["due_precision"])
            action["due_end"] = end.isoformat(timespec="minutes")
            action["days_exact"] = (end - clock).total_seconds() / 86400.0
        action["days_display"] = "%.1f" % action["days_exact"]
        action["downstream"] = len(_closure(action["id"], dependents))
        action["gap_bonus"] = ranking["gap_bonus"] if non_met.get(action["event_key"]) else 0
        action["score"] = round(
            max(0, ranking["base"] - action["days_exact"] * ranking["urgency_factor"])
            + ranking["downstream_weight"] * action["downstream"]
            + action["gap_bonus"],
            2,
        )
        action["lane"] = action_lane(action, non_met.get(action["event_key"], []), ranking)

    for lane in LANES:
        items = [action for action in actions if action["lane"] == lane]
        items.sort(key=lambda item: (-item["score"], item["due_end"] or "9999-12-31", item["id"]))
        for index, action in enumerate(items, start=1):
            action["lane_rank"] = index


def _closure(start, dependents):
    """传递闭包：被这一步直接或间接阻塞的所有步。"""
    seen = set()
    stack = list(dependents.get(start, []))
    while stack:
        current = stack.pop()
        if current in seen:
            continue
        seen.add(current)
        stack.extend(dependents.get(current, []))
    return seen


def action_lane(action, conditions, ranking):
    """泳道顺序写死：阻塞 → 未满足 → 提交类 → unknown → 剩余天数。"""
    if action["blocked_by"]:
        return "等待前置"
    if any(condition["verdict"] == "unmet" for condition in conditions):
        return "本周"
    if action["kind"] == "submit" and action["days_exact"] <= ranking["submission_days"]:
        return "今天"
    if any(condition["verdict"] == "unknown" for condition in conditions) and action["days_exact"] <= ranking["unknown_today_days"]:
        return "今天"
    if action["days_exact"] <= ranking["today_days"]:
        return "今天"
    if action["days_exact"] <= ranking["week_days"]:
        return "本周"
    return "可延后"


def build_headline(actions, n_notices):
    """一句话结论：几条通知里，真正卡住你的是哪几个"点"。

    卡点名只从"可补救的缺口动作"里取（动作 id 形如 gap:事件:kind），
    这样不可补救的条件、已满足的条件都不会被算成卡点。
    """
    order = ["rank", "team", "prereq", "proof", "cet4"]
    nouns = {"rank": "一个数", "team": "一个人", "prereq": "一门课",
             "proof": "一张证明", "cet4": "一张成绩"}

    kinds = []
    for action in actions:
        if not action["id"].startswith("gap:"):
            continue
        # 已进「等待前置」的缺口不算卡点：它要等上游结果，今天动不了
        if action.get("lane") == "等待前置":
            continue
        kind = action["id"].rsplit(":", 1)[-1]
        if kind in nouns and kind not in kinds:
            kinds.append(kind)
    kinds.sort(key=order.index)

    names = [nouns[kind] for kind in kinds]
    if not names:
        return "%d 条通知里，没有硬条件卡你，按截止时间动手就行。" % n_notices
    if len(names) == 1:
        return "%d 条通知里，真正卡住你的只有一个：%s。" % (n_notices, names[0])
    if len(names) == 2:
        return "%d 条通知里，真正卡住你的只有两个：%s、%s。" % (n_notices, names[0], names[1])
    if len(names) == 3:
        return "%d 条通知里，真正卡住你的只有三个：%s、%s、%s。" % (
            n_notices, names[0], names[1], names[2])
    return "%d 条通知里，真正卡住你的是这几项：%s。" % (n_notices, "、".join(names))


def build_subtitle(counts, today_count):
    return "从 %d 条通知里归并出 %d 个事件，判定 %d 条硬性条件，最后只留下 %d 件今天要做的事。" % (
        counts["通知"], counts["事件"], counts["条件"], today_count)


def build_sentence(actions):
    """自动比较：等待前置最早一条 vs 本周最晚一条，生成可点击的结论。"""
    waiting = [action for action in actions if action["lane"] == "等待前置" and action["due_end"]]
    week = [action for action in actions if action["lane"] == "本周" and action["due_end"]]
    if not waiting or not week:
        return None

    early = min(waiting, key=lambda action: (action["due_end"], action["id"]))
    late = max(week, key=lambda action: (action["due_end"], action["id"]))
    if early["due_end"] >= late["due_end"]:
        return None

    blocker_id = next((item for item in early["blocked_by"] if item.startswith("gap:")), None)
    if blocker_id is None:
        return None
    blocker = next((action for action in actions if action["id"] == blocker_id), None)
    if blocker is None:
        return None

    return {
        "text": "%s截止 %s，比本周在做的%s（%s）更早，却没有排进本周 —— 因为它还卡在「%s」上。" % (
            early["name"], short_date(early["due_end"]),
            late["name"], short_date(late["due_end"]),
            blocker["name"],
        ),
        "waiting_action": early["id"],
        "week_action": late["id"],
        "blocker_action": blocker["id"],
    }


def short_date(value):
    return datetime.fromisoformat(value).strftime("%m-%d")