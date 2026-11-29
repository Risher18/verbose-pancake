"""定位表：条目结构、证据裁定、降级与字段可用性。

status 只回答"这个字段能不能用"，不回答"条件成不成立"。
"""

IDENTITY_FIELDS = ("grade", "major", "college", "degree")
STATUSES = ("evidenced", "self_reported", "missing")


def adjudicate(entry):
    """对单条定位条目做证据裁定，返回新条目，不修改入参。

    声称有证据但证据条目为空，一律降级为自述，并记录降级原因。
    """
    status = entry.get("status")
    if status not in STATUSES:
        raise ValueError("未知的证据状态：%r（条目 %s）" % (status, entry.get("id")))

    evidence = entry.get("evidence") or []
    downgrade_reason = entry.get("downgrade_reason")

    if status == "evidenced" and not evidence:
        status = "self_reported"
        downgrade_reason = "声称有证据但未提供证据条目"

    result = dict(entry)
    result["status"] = status
    result["evidence"] = list(evidence)
    result["downgrade_reason"] = downgrade_reason
    return result


def adjudicate_all(entries):
    """裁定整张定位表；有 id 的按 id 去重，旧结构按项目 + 字段去重。"""
    adjudicated = [adjudicate(entry) for entry in entries]
    seen_ids = set()
    seen_fields = set()
    for entry in adjudicated:
        if entry.get("id") is not None:
            if entry["id"] in seen_ids:
                raise ValueError("定位条目重复：%s" % entry["id"])
            seen_ids.add(entry["id"])
        elif entry.get("field") is not None:
            key = (entry.get("project", "*"), entry.get("field"))
            if key in seen_fields:
                raise ValueError("定位表字段重复：项目 %s，字段 %s" % key)
            seen_fields.add(key)
    return adjudicated


def evidenced_courses(entries):
    """可核验的课程成绩：只认 evidenced 且 payload 有课程名与分数。"""
    courses = []
    for entry in entries:
        if entry.get("status") != "evidenced":
            continue
        payload = entry.get("payload") or {}
        if payload.get("kind") != "course":
            continue
        if not isinstance(payload.get("score"), (int, float)):
            continue
        courses.append({"name": payload.get("name"), "score": payload["score"]})
    return courses


def find_rank_entry(entries):
    """优先取有排名数值且已核验的条目，没有才退回缺证据条目。

    「完成：…」是记事本完成反馈，不算定位证据，文本兜底跳过。
    """
    fallback = None
    for entry in entries:
        payload = entry.get("payload") or {}
        if payload.get("kind") == "rank" and entry.get("status") == "evidenced":
            return entry
        claim = str(entry.get("claim", ""))
        if claim.startswith("完成："):
            continue
        if "综合测评排名" in claim and fallback is None:
            fallback = entry
    return fallback


def find_proof_entry(entries):
    for entry in entries:
        payload = entry.get("payload") or {}
        if payload.get("kind") in ("proof", "selection_proof"):
            return entry
        claim = str(entry.get("claim", ""))
        if claim.startswith("完成："):
            continue
        if "选拔" in claim and ("证明" in claim or "通过" in claim):
            return entry
    return None


def find_team_entry(entries):
    for entry in entries:
        if (entry.get("payload") or {}).get("kind") == "team":
            return entry
    return None


def missing_text(entry):
    if entry is None:
        return ""
    return "、".join(entry.get("missing") or [])


def field_entry(entries, project, field):
    """查找字段条目：先精确匹配项目，再匹配通配项目。"""
    wildcard = None
    for entry in entries:
        if entry.get("field") != field:
            continue
        if entry.get("project") == project:
            return entry
        if entry.get("project") == "*":
            wildcard = entry
    return wildcard


def field_available(entry):
    """字段是否可用：evidenced 需有证据条目；身份四字段的自述视为可用。"""
    if entry is None:
        return False
    status = entry.get("status")
    if status == "evidenced":
        return bool(entry.get("evidence"))
    if status == "self_reported" and entry.get("field") in IDENTITY_FIELDS:
        return True
    return False


def field_status_text(entry):
    """给四元组用的字段状态描述。"""
    if entry is None:
        return "定位表中没有该字段"
    return "%s（%s）" % (entry.get("field"), entry.get("status"))