# -*- coding: utf-8 -*-
"""规则冲突：学来的规则和学校规则打架时，明说，不悄悄叠加。

三类冲突，全部按确定值比较：
  1. 认词重叠：学来的事件别名和已有事件重叠，会把别人的通知抢走；
  2. 同维度多阈值：同一事件里两条同类门槛，阈值不一样（前 30% vs 前 10%）；
  3. 运行时参数不一致：从原文抓到的值，和同事件另一条门槛对不上。
"""
from __future__ import annotations

FAMILY = {
    "rank": ("排名", "max"),
    "cet": ("四六级", "min"),
    "course_scores": ("挂科", "min"),
    "grade_year": ("年级", "year"),
    "course_set": ("先修课程", "required"),
}


def _family(condition):
    resolver = str((condition or {}).get("resolver") or "")
    if resolver not in FAMILY:
        return None, None
    name, key = FAMILY[resolver]
    if resolver == "cet":
        level = (condition.get("params") or {}).get("level")
        return "%s-%s" % (name, level), key
    return name, key


def _value(condition, key):
    params = (condition or {}).get("params") or {}
    value = params.get(key)
    if value is None:
        return None
    if isinstance(value, list):
        return "、".join(str(item) for item in value)
    return str(value)


def _alias_overlap(left, right):
    left = [str(item) for item in left or [] if len(str(item)) >= 2]
    right = [str(item) for item in right or [] if len(str(item)) >= 2]
    for a in left:
        for b in right:
            if a in b or b in a:
                return a if len(a) <= len(b) else b
    return ""


def detect_rules(rules):
    """规则层面的冲突：认词重叠、同事件同维度多阈值。"""
    rules = rules or {}
    events = rules.get("events") or {}
    templates = rules.get("condition_templates") or []
    out = []

    for key, event in events.items():
        if not str(key).startswith("learn_"):
            continue
        for other_key, other in events.items():
            if other_key == key:
                continue
            shared = _alias_overlap(event.get("aliases"), other.get("aliases"))
            if shared:
                out.append({
                    "kind": "alias",
                    "event": key,
                    "other": other_key,
                    "token": shared,
                    "message": "「%s」和「%s」都会认「%s」，这类通知可能被抢走。"
                               % (event.get("name") or key, other.get("name") or other_key, shared),
                })

    groups = {}
    for template in templates:
        family, key = _family(template)
        if family is None:
            continue
        value = _value(template, key)
        if value is None:
            continue
        groups.setdefault((template.get("event"), family), []).append((value, template))
    for (event_key, family), items in groups.items():
        values = {value for value, _ in items}
        if len(values) > 1:
            labels = "、".join("「%s」=%s" % (item.get("label") or "", value) for value, item in items[:3])
            out.append({
                "kind": "threshold",
                "event": event_key,
                "family": family,
                "message": "「%s」里%s的门槛不一致：%s。以哪条为准要你拍板。"
                           % (event_key, family, labels),
            })
    return out


def detect_facts(facts):
    """运行时冲突：同一事件里同维度门槛，从原文抓到的参数对不上。"""
    out = []
    groups = {}
    for condition in facts.get("conditions") or []:
        family, key = _family(condition)
        if family is None:
            continue
        value = _value(condition, key)
        if value is None:
            continue
        groups.setdefault((condition.get("event_key"), family), []).append((value, condition))
    for (event_key, family), items in groups.items():
        values = {value for value, _ in items}
        if len(values) > 1:
            labels = "、".join("「%s」=%s" % (item.get("label") or "", value) for value, item in items[:3])
            out.append({
                "kind": "runtime",
                "event": event_key,
                "family": family,
                "message": "%s里%s的门槛不一致：%s。" % (event_key, family, labels),
            })
    return out


def resolve(rules, item, choice):
    """就地解决一条冲突：school / mine / both。返回 (rules, summary)。"""
    rules = rules or {}
    events = rules.get("events") or {}
    templates = rules.get("condition_templates") or []
    kind = (item or {}).get("kind")
    event_key = (item or {}).get("event") or ""

    if kind == "alias":
        other = (item or {}).get("other") or ""
        token = (item or {}).get("token") or ""
        event = events.get(event_key)
        if event is None:
            raise ValueError("这条冲突的规则不在了")
        if choice == "mine":
            strong = list(event.get("strong_aliases") or [])
            if token and token not in strong:
                strong.append(token)
            event["strong_aliases"] = strong
            event["priority"] = 10 + max(
                [int(other_event.get("priority") or 0) for other_event in events.values()] or [0])
            events[event_key] = event
            return rules, "以后「%s」优先认给「%s」" % (token, event.get("name") or event_key)
        aliases = [alias for alias in event.get("aliases") or []
                   if token not in alias and alias not in token]
        event["aliases"] = aliases
        if aliases:
            events[event_key] = event
            return rules, "把「%s」的认词收窄到：%s" % (event.get("name") or event_key, "、".join(aliases))
        del events[event_key]
        rules["condition_templates"] = [template for template in templates
                                        if template.get("event") != event_key]
        return rules, "收窄后没有认词了，已删掉这类（%s）" % event_key

    if kind in ("threshold", "runtime"):
        family = (item or {}).get("family") or ""
        own = [template for template in templates
               if template.get("event") == event_key and _family(template)[0] == family]
        if len(own) < 2:
            raise ValueError("这条冲突已经不存在了")
        learned = [template for template in own if str(template.get("event") or "").startswith("learn_")]
        school = [template for template in own if template not in learned]
        if not learned or not school:
            learned, school = own[:1], own[1:]

        def _value_of(template):
            family_key = _family(template)[1]
            params = template.get("params") or {}
            if family_key and family_key in params:
                return params[family_key]
            for key, value in params.items():
                if not str(key).endswith("_group"):
                    return value
            return None

        if choice == "both":
            for template in own:
                template["resolver"] = "manual"
                template["predicate"] = "manual"
                template["params"] = {}
            return rules, "两条都保留，但都改成需要你确认（不再自动判）"

        source = school[0] if choice == "school" else learned[0]
        target_list = learned if choice == "school" else school
        wanted = _value_of(source)
        key = _family(source)[1]
        for template in target_list:
            params = {k: v for k, v in (template.get("params") or {}).items()
                      if not str(k).endswith("_group")}
            if key:
                params[key] = wanted
            template["params"] = params
        who = "学校规则" if choice == "school" else "你的规则"
        return rules, "以%s为准：%s 统一成 %s" % (who, family, wanted)

    raise ValueError("这种冲突暂时不能自动解决")


def detect(rules, facts=None):
    merged = detect_rules(rules)
    merged.extend(detect_facts(facts or {}))
    # 去重（同一句话可能出现两次）
    seen = set()
    clean = []
    for item in merged:
        message = item.get("message") or ""
        if message in seen:
            continue
        seen.add(message)
        clean.append(item)
    return clean
