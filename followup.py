"""Persistent, evidence-driven follow-up for campus applications."""

from __future__ import annotations

import hashlib
import json
import os
import re
import statistics
import tempfile
import unicodedata
import uuid
from datetime import datetime, time, timedelta
from pathlib import Path

import blackout
import intake
import interview
import protect
import timetable
import yearplan


MAX_TASKS = 40
LOOKAHEAD = 30
DRAFT_TTL = timedelta(minutes=10)
RANK = re.compile(r"(?:综测|综合测评)?排名\s*(?:在|位于|进入)?\s*前\s*(\d{1,3})\s*[%％]")
CET = re.compile(r"(?:英语)?([四六])级\s*(?:成绩)?\s*(?:不低于|至少|≥)?\s*(\d{3})\s*分\s*(?:以上|及以上)?")
DURATION = re.compile(r"(?:办理|出具|审核|开具)[^，。；\n]{0,8}?(?:约需|需要|需|约)\s*([一二三四五1-5])\s*个?工作日")
MATERIALS = ("排名证明", "申请表", "成绩单", "推荐信", "个人陈述")
RANK_DOCUMENT = re.compile(r"(?:须|需|要求)?(?:提交|提供|上传|出示)?(?:综合测评|综测)?排名证明")
TIME_ONLY = re.compile(
    r"(?:(?:原|现|新)?(?:报名|申报|申请|提交)?(?:截止(?:时间)?|截至|为止|前)"
    r"|(?:现)?(?:调整(?:为|至)|改为|提前至|延至))+"
)


def stamp(moment):
    return moment.isoformat(timespec="minutes")


def fingerprint(value):
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


def load(path: Path, fallback):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return fallback


def save(path: Path, value):
    temp = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         prefix=".followup-", delete=False) as file:
            temp = Path(file.name)
            json.dump(value, file, ensure_ascii=False, indent=2)
        os.replace(temp, path)
    finally:
        if temp:
            temp.unlink(missing_ok=True)


def clean(body, key, limit, required=True):
    value = body.get(key)
    value = value.strip() if isinstance(value, str) else ""
    if len(value) > limit or (required and not value):
        raise ValueError(f"{key} 需要填写，最多 {limit} 字")
    return value


def number(body, key, low, high):
    value = str(body.get(key, "")).strip()
    if not value.isdecimal() or len(value) > 6 or not low <= int(value) <= high:
        raise ValueError(f"{key} 需要是 {low} 到 {high} 之间的整数")
    return int(value)


def normalize(text):
    return re.sub(r"[^\w\u4e00-\u9fff]", "", text).casefold()


def notice_signature(text):
    return fingerprint(re.sub(r"\s+", "", unicodedata.normalize("NFKC", text)))


def covered_requirement(piece, supported):
    compact = normalize(piece)
    for known in supported:
        reference = normalize(known)
        if not reference:
            continue
        if re.fullmatch(r"(?:须|需|要求|提供|提交|上传|出示)*" + re.escape(reference)
                        + r"(?:的证明)?", compact):
            return True
        if re.fullmatch(r"(?:综合测评|综测|英语)" + re.escape(compact), reference):
            return True
    return False


def condition_clauses(quote, supported, has_rank):
    for clause in re.split(r"[，。；,;\n]+|并且|同时还需|且(?:需|须)?", quote):
        piece = clause.strip()
        if not piece or covered_requirement(piece, supported):
            continue
        compact = re.sub(r"\s+", "", piece)
        if has_rank and RANK_DOCUMENT.fullmatch(compact):
            continue
        duration = DURATION.search(piece)
        if duration and piece[:duration.start()].replace(" ", "") in ("", "排名证明", "综测排名证明", "综合测评排名证明"):
            if not piece[duration.end():].strip():
                continue
        remainder = re.sub(r"[\s:：]+", "", intake.NOTICE_DATE.sub("", piece))
        if remainder and TIME_ONLY.fullmatch(remainder):
            continue
        yield piece


def notice(text, source, now, correction=False, extracted=None, analysis_mode="rules"):
    candidates = intake.deadline_candidates(text, now)
    direct = intake.deadline_candidates(text, now, revision=True) if correction else {}
    selected = direct if direct else candidates
    deadline, quote = next(iter(selected.items())) if len(selected) == 1 else ("", "")
    if not deadline and not candidates and extracted and extracted["deadline"]["value"]:
        deadline, quote = extracted["deadline"]["value"], extracted["deadline"]["quote"]
    requirements = {}
    for match in RANK.finditer(text):
        threshold = int(match[1])
        clause = text[max(0, match.start() - 8):match.end() + 6]
        if 1 <= threshold <= 100 and not re.search(r"之外|以外|不要求|不限制", clause):
            requirements[f"rank:{threshold}"] = {"kind": "rank", "value": threshold, "quote": match[0]}
    for match in CET.finditer(text):
        key = "cet4" if match[1] == "四" else "cet6"
        clause = text[max(0, match.start() - 12):match.end() + 8]
        if re.search(r"低于|以下|不超过|小于", clause.replace("不低于", "")):
            continue
        if 0 <= int(match[2]) <= 710:
            requirements[f"{key}:{match[2]}"] = {"kind": key, "value": int(match[2]), "quote": match[0]}
    has_rank = any(item["kind"] == "rank" for item in requirements.values())
    for word in MATERIALS:
        if word in text and not (word == "排名证明" and has_rank):
            requirements[f"material:{word}"] = {"kind": "manual", "quote": word}
    # Unknown or unsupported conditions require explicit review before scheduling submission.
    detected = (extracted or intake.extract_offline(text, now))["conditions"]
    supported = [item["quote"] for item in requirements.values()]
    for item in detected:
        for clause in condition_clauses(item["quote"], supported, has_rank):
            requirements["manual:" + fingerprint(clause)[:12]] = {"kind": "manual", "quote": clause}
    if re.search(r"(?:条件|资格|要求).{0,5}(?:见|详见)(?:附件|链接|原文)", text):
        requirements["manual:attachment"] = {"kind": "manual", "quote": "附件或链接中的资格条件"}
    duration = DURATION.search(text)
    days = ({"一": 1, "二": 2, "三": 3, "四": 4, "五": 5}.get(duration[1], duration[1])
            if duration else None)
    return {"raw": text, "source": source, "deadline": deadline, "quote": quote,
            "deadline_source": source, "analysis_mode": analysis_mode,
            "duration_days": int(days) if days else None, "requirements": requirements,
            "at": stamp(now), "revision_hint": bool(direct),
            "deadline_mentioned": bool(candidates or re.search(r"截止|延至|提前至", text))}


def requirement_status(req, proof):
    if not proof:
        return "waiting"
    if req["kind"] == "rank":
        return "met" if proof["rank"] * 100 <= req["value"] * proof["total"] else "unmet"
    if req["kind"] in ("cet4", "cet6"):
        return "met" if proof["score"] >= req["value"] else "unmet"
    return "met"


def workdays_before(moment, count):
    while count:
        moment -= timedelta(days=1)
        if moment.weekday() < 5:
            count -= 1
    return moment


def minute(moment):
    return moment.hour * 60 + moment.minute


def at_minutes(day, value):
    return datetime.combine(day, time(value // 60, value % 60))


def busy_on(inputs, day, task_id):
    date = day.isoformat()
    week = timetable.current_week(inputs["timetable"], date)
    classes = timetable.slots_in_week(inputs["timetable"], week)
    rows = [item for item in classes + inputs["blocks"] if str(item.get("day")) == str(day.isoweekday())]
    rows += [item for item in inputs["calendar"] if item.get("date") == date
             and item.get("followup_id") != task_id]
    spans = []
    for row in rows:
        try:
            start, end = time.fromisoformat(row["start"]), time.fromisoformat(row["end"])
            spans.append((minute(start), minute(end)))
        except (ValueError, TypeError, KeyError):
            continue
    return sorted(spans)


def intervals(inputs, day, task_id, working_hours=False):
    lower, upper = (8 * 60, 18 * 60 if working_hours else 22 * 60)
    for left, right in busy_on(inputs, day, task_id):
        if lower < min(left, upper):
            yield lower, min(left, upper)
        lower = max(lower, right)
        if lower >= upper:
            return
    if lower < upper:
        yield lower, upper


def find_windows(inputs, task_id, now, latest_end, minutes, working_days=False, preferred=None):
    first = now.date()
    end = min(latest_end.date(), first + timedelta(days=LOOKAHEAD))
    choices = []
    while first <= end:
        if first not in inputs["blocked"] and (not working_days or first.weekday() < 5):
            for left, right in intervals(inputs, first, task_id, working_days):
                earliest = max(left, minute(now) + bool(now.second or now.microsecond)) if first == now.date() else left
                earliest = ((earliest + 4) // 5) * 5
                bound = min(right, minute(latest_end)) if first == latest_end.date() else right
                if earliest + minutes <= bound:
                    options = {earliest, bound - minutes}
                    if preferred:
                        chosen = max(earliest, preferred[0])
                        if chosen + minutes <= min(bound, preferred[1]):
                            options.add(chosen)
                    choices.extend((at_minutes(first, start), at_minutes(first, start + minutes))
                                   for start in options)
        first += timedelta(days=1)
    if not choices:
        return [], None
    choices.sort()
    latest = choices[-1][0]
    if preferred:
        choices.sort(key=lambda pair: (not (preferred[0] <= minute(pair[0])
                                           and minute(pair[1]) <= preferred[1]), pair[0]))
    slots = [{"date": begin.date().isoformat(), "start": begin.strftime("%H:%M"),
              "end": end.strftime("%H:%M")} for begin, end in choices[:2]]
    return slots, stamp(latest)


def inputs_for(app, now):
    return {"timetable": timetable.load(app.data / "timetable.json"),
            "blocks": protect.load(app.data)["blocks"],
            "calendar": yearplan.load(app.data)["events"],
            "blocked": blackout.active_dates(app.data / "blackouts.json", stamp(now), LOOKAHEAD)}


def verified_proofs(task, bank):
    linked = {key: bank.get(proof_id) for key, proof_id in task["proofs"].items()}
    by_kind = {proof["kind"]: proof for proof in linked.values()
               if proof and proof["kind"] != "manual"}
    return {key: linked.get(key) or by_kind.get(req["kind"])
            for key, req in task["active"]["requirements"].items()}


def plan(task, bank, inputs, now, next_minutes=30):
    version = task["active"]
    proofs = verified_proofs(task, bank)
    requirements = {key: {**req, "status": requirement_status(req, proofs.get(key))}
                    for key, req in version["requirements"].items()}
    waiting = [req for req in requirements.values() if req["status"] == "waiting"]
    unmet = [req["quote"] for req in requirements.values() if req["status"] == "unmet"]
    result = {"status": "", "reason": "", "requirements": requirements,
              "slots": [], "latest": None, "step": None, "limit": None}
    if task.get("completed"):
        return {**result, "status": "submitted", "reason": "已确认提交"}
    if task.get("pending"):
        return {**result, "status": "review", "reason": "有不同版本，确认来源和变化后继续"}
    if not version["deadline"]:
        return {**result, "status": "review", "reason": "原文中的截止时间需要核实"}
    if not task.get("reviewed"):
        return {**result, "status": "review", "reason": "请核对公告里的门槛和材料清单"}
    deadline = datetime.fromisoformat(version["deadline"])
    if deadline <= now:
        return {**result, "status": "expired", "reason": "公告截止时间已过"}
    if unmet:
        return {**result, "status": "ineligible", "reason": "当前证据未满足：" + "、".join(unmet)}
    step, latest_end, minutes, label = "submit", deadline, next_minutes, "提交材料"
    reason = "已核对资料，下一步是提交材料"
    if waiting:
        if not all(req["kind"] == "rank" or req["quote"] == "排名证明" for req in waiting):
            return {**result, "status": "waiting", "reason": "先补齐：" + "、".join(req["quote"] for req in waiting)}
        if task.get("requested"):
            return {**result, "status": "waiting", "reason": "已申请排名证明，补入证明后继续"}
        days = task.get("duration_days")
        if days is None:
            days = version["duration_days"]
        if days is None:
            return {**result, "status": "waiting", "reason": "请核实排名证明办理需要几个工作日"}
        step = "request"
        latest_end = workdays_before(deadline - timedelta(minutes=next_minutes), days)
        minutes, label = 10, "申请排名证明"
        reason = f"按 {days} 个工作日办理，需为最终提交预留 {next_minutes} 分钟"
    preferred = task.get("preferred")
    slots, latest = find_windows(inputs, task["id"], now, latest_end, minutes, step == "request", preferred)
    old = next((item for item in inputs["calendar"] if item.get("followup_id") == task["id"]), None)
    old_valid = False
    if old and old.get("followup_step") == step:
        begin = datetime.fromisoformat(f'{old["date"]}T{old["start"]}')
        end = datetime.fromisoformat(f'{old["date"]}T{old["end"]}')
        old_valid = (now <= begin < end <= latest_end and end - begin >= timedelta(minutes=minutes)
                     and begin.date() not in inputs["blocked"]
                     and (step != "request" or begin.weekday() < 5)
                     and any(left <= minute(begin) and minute(end) <= right
                             for left, right in intervals(inputs, begin.date(), task["id"], step == "request")))
    return {**result, "step": step, "label": label, "limit": stamp(latest_end), "latest": latest,
            "slots": [] if old_valid else slots, "booking": old,
            "status": "scheduled" if old_valid else "ready" if slots else "no_slot",
            "reason": reason if old_valid or slots else (
                "未来 30 天暂无可确认的时段" if latest_end.date() > now.date() + timedelta(days=LOOKAHEAD)
                else f"截止前找不到连续 {minutes} 分钟，需调整安排或联系发布方")}


def apply_revision(task, change):
    old = task["active"]
    active = {**old, **change}
    replacement = change.get("replaces_all", False)
    if not replacement and not change["deadline"] and not change["deadline_mentioned"]:
        active.update(deadline=old["deadline"], quote=old["quote"], deadline_source=old["deadline_source"])
    if not replacement and change["duration_days"] is None:
        active["duration_days"] = old["duration_days"]
    if replacement or change["duration_days"] is not None:
        task.pop("duration_days", None)
    requirements = {} if replacement else dict(old["requirements"])
    for key, req in change["requirements"].items():
        if req["kind"] != "manual":
            requirements = {name: item for name, item in requirements.items()
                            if item["kind"] != req["kind"] or name in change["requirements"]}
        requirements[key] = req
    task["previous"] = old
    active["requirements"] = requirements
    task["active"] = active
    task.pop("pending", None)
    task.pop("draft", None)
    task["reviewed"] = False


def draft_for(task, view, now):
    if view["status"] != "ready":
        task.pop("draft", None)
        return None
    basis = fingerprint([task["active"], task["proofs"], view["step"],
                         view["limit"], view["slots"], view.get("booking")])
    draft = task.get("draft")
    if draft and draft["basis"] == basis and datetime.fromisoformat(draft["until"]) > now:
        return draft
    expires = min(now + DRAFT_TTL, datetime.fromisoformat(
        f'{view["slots"][0]["date"]}T{view["slots"][0]["start"]}') + timedelta(minutes=1))
    draft = {"id": uuid.uuid4().hex, "basis": basis, "until": stamp(expires)}
    task["draft"] = draft
    return draft


def refresh(app, state, now, issue_drafts):
    inputs = inputs_for(app, now)
    views = []
    for task in state["tasks"]:
        samples = [item["minutes"] for item in state["outcomes"]
                   if item["title"] == normalize(task["title"]) and item["result"] == "submitted"
                   and item.get("minutes")]
        minutes = round(statistics.median(samples)) if len(samples) >= 2 else 30
        view = plan(task, state["proofs"], inputs, now, minutes)
        if issue_drafts:
            view["draft"] = draft_for(task, view, now)
        current = [view["status"], task["active"]["deadline"], view["step"]]
        old = task.get("observed")
        if old and old[:3] != current[:3]:
            task["activity"] = {"at": stamp(now), "reason": view["reason"],
                                "before": old[0], "after": current[0]}
        task["observed"] = current
        suggestion = preference_suggestion(state, task)
        views.append({**view, "id": task["id"], "title": task["title"], "batch": task["batch"],
                      "deadline": task["active"]["deadline"], "active": task["active"],
                      "previous": task.get("previous"), "pending": task.get("pending"),
                      "booking": view.get("booking") or next(
                          (row for row in inputs["calendar"] if row.get("followup_id") == task["id"]), None),
                      "activity": task.get("activity"), "completed": task.get("completed"),
                      "suggestion": suggestion,
                      "trace": trace_for(task, view),
                      "reusable": reusable_proofs(task, state["proofs"])})
    return views


def trace_for(task, view):
    active = task["active"]
    trace = [{"tool": "公告核对", "result": (active["deadline_source"] + " · " + active["quote"]
                                          if active["deadline"] else "截止时刻缺可核验的原文")}]
    requirements = view["requirements"]
    if requirements:
        met = sum(item["status"] == "met" for item in requirements.values())
        trace.append({"tool": "证据核对", "result": f"{met}/{len(requirements)} 项条件已满足"})
    if view["limit"]:
        trace.append({"tool": "排程预演", "result": f'{view["reason"]} · 推算边界 {view["limit"]}'})
    return trace


def preference_suggestion(state, task):
    related = [item["period"] for item in state["outcomes"]
               if item["title"] == normalize(task["title"]) and item["result"] == "declined"
               and item.get("period")]
    if not related or task.get("preferred"):
        return ""
    period = related[-1]
    return period if related.count(period) >= 2 else ""


def reusable_proofs(task, bank):
    used = set(task["proofs"].values())
    kinds = {req["kind"] for req in task["active"]["requirements"].values()}
    return [{"id": key, "source": value["source"], "kind": value["kind"]}
            for key, value in bank.items()
            if key not in used and value["kind"] != "manual" and value["kind"] in kinds
            and normalize(value["scope"]) == normalize(task["batch"])][:10]


def attach(task, state, body):
    requirement = clean(body, "requirement", 150)
    req = task["active"]["requirements"].get(requirement)
    if not req:
        raise ValueError("该条件已变化，请刷新后重新对应证据")
    bank = state["proofs"]
    kind = req["kind"]
    ref = clean(body, "proof_id", 64, required=False)
    if ref:
        proof = bank.get(ref)
        if (kind == "manual" or not proof or proof["kind"] != kind
                or normalize(proof["scope"]) != normalize(task["batch"])):
            raise ValueError("该证据类型或适用批次与当前条件不一致")
    else:
        proof = {"kind": kind, "source": clean(body, "source", 220), "scope": task["batch"]}
        if kind == "rank":
            proof["total"] = number(body, "total", 1, 100000)
            proof["rank"] = number(body, "rank", 1, proof["total"])
        elif kind in ("cet4", "cet6"):
            proof["score"] = number(body, "score", 0, 710)
        ref = fingerprint(proof)
        bank[ref] = proof
    for key, item in task["active"]["requirements"].items():
        if key == requirement or (kind != "manual" and item["kind"] == kind):
            task["proofs"][key] = ref
    task.pop("draft", None)


def calendar_write(app, entries):
    entries.sort(key=lambda row: (row["date"], row["start"]))
    save(yearplan.path(app.data), {"events": entries})


def confirm(app, task, state, body, now):
    draft_id = clean(body, "draft_id", 64)
    entries = yearplan.load(app.data)["events"]
    previous = next((item for item in entries if item.get("followup_id") == task["id"]), None)
    if previous and previous["id"] == "f_" + draft_id:
        return "这次排程已经确认"
    stored = task.get("draft")
    if not stored or stored["id"] != draft_id or datetime.fromisoformat(stored["until"]) <= now:
        raise ValueError("预演已过期，请刷新后重新确认")
    view = next(item for item in refresh(app, state, now, True) if item["id"] == task["id"])
    if not view["draft"] or view["draft"]["id"] != draft_id:
        raise ValueError("通知、证据或可用时段已变化，请刷新后重新确认")
    index = number(body, "option", 0, len(view["slots"]) - 1)
    row = {**view["slots"][index], "id": "f_" + draft_id, "title": f'{view["label"]} · {task["title"]}'[:90],
           "kind": "plan", "followup_id": task["id"], "followup_step": view["step"]}
    if previous:
        row["previous"] = {key: value for key, value in previous.items() if key != "previous"}
    calendar_write(app, [item for item in entries if item is not previous] + [row])
    task.pop("draft", None)
    return "已写入日程"


def undo(app, task, body, now):
    booking_id = clean(body, "booking_id", 80)
    entries = yearplan.load(app.data)["events"]
    booking = next((row for row in entries if row["id"] == booking_id and row.get("followup_id") == task["id"]), None)
    if not booking:
        raise ValueError("这条排程已更新或撤销")
    entries.remove(booking)
    restored = booking.get("previous")
    if restored:
        begin = datetime.fromisoformat(f'{restored["date"]}T{restored["start"]}')
        end = datetime.fromisoformat(f'{restored["date"]}T{restored["end"]}')
        inputs = inputs_for(app, now)
        if (begin >= now and begin.date() not in inputs["blocked"]
                and any(left <= minute(begin) and minute(end) <= right
                        for left, right in intervals(inputs, begin.date(), task["id"]))):
            entries.append(restored)
        else:
            restored = None
    calendar_write(app, entries)
    task.pop("draft", None)
    return "已撤销并恢复原时段" if restored else "已撤销这次排程"


def dispatch(app, body, issue_drafts=True):
    operation = body.get("operation", "list")
    now = app.now()
    text = clean(body, "notice", 8000) if operation in {"create", "update"} else ""
    extracted = None
    analysis_mode = "rules"
    if text and (body.get("enhanced") is True or body.get("enhanced") == "on"):
        analysis_mode = "fallback"
        try:
            extracted = intake.extract(text, app, now)
        except interview.ModelUnavailable:
            pass
        if extracted is not None and not extracted.get("offline"):
            analysis_mode = "model"
    path = app.data / "followups.json"
    with app._write_lock:
        now = app.now()
        state = load(path, {"tasks": [], "proofs": {}, "outcomes": []})
        original = fingerprint(state)
        preferences = state.setdefault("preferences", {})
        observed = {item["id"]: item.get("activity") for item in state["tasks"]}
        calendar_backup = (app.data / "calendar.json").read_bytes() if (
            operation in {"confirm", "undo"} and (app.data / "calendar.json").exists()) else None
        task = next((item for item in state["tasks"] if item["id"] == body.get("id")), None)
        summary = ""
        if operation == "create":
            title = clean(body, "title", 60)
            batch = clean(body, "batch", 60)
            duplicate = next((item for item in state["tasks"]
                              if normalize(item["title"]) == normalize(title)
                              and normalize(item["batch"]) == normalize(batch)), None)
            if duplicate:
                raise ValueError("已跟进同名同批次事项，请在原事项添加补充通知")
            if len(state["tasks"]) >= MAX_TASKS:
                raise ValueError("跟进事项已达到 40 条，请先移除结束的事项")
            source = clean(body, "source", 180)
            task = {"id": uuid.uuid4().hex[:16], "title": title, "batch": batch,
                    "active": notice(text, source, now, extracted=extracted, analysis_mode=analysis_mode), "proofs": {},
                    "seen": [notice_signature(text)]}
            if normalize(title) in preferences:
                task["preferred"] = preferences[normalize(title)]
            state["tasks"].insert(0, task)
            summary = "已开始跟进，请先核对公告"
        elif operation != "list":
            if not task:
                raise ValueError("未找到这个事项")
            if operation == "update":
                source = clean(body, "source", 180)
                hash_ = notice_signature(text)
                if hash_ in task["seen"]:
                    summary = "已见过这份通知，保留当前状态"
                else:
                    change = notice(text, source, now, correction=True, extracted=extracted,
                                    analysis_mode=analysis_mode)
                    change["replaces_all"] = body.get("replacement") is True or body.get("replacement") == "on"
                    if task.get("pending"):
                        raise ValueError("请先处理正在待核对的版本")
                    task["pending"] = change
                    task["seen"] = (task["seen"] + [hash_])[-30:]
                    task.pop("draft", None)
                    summary = "已发现新版本，请对照来源和影响后采用"
            elif operation == "review":
                if task.get("pending"):
                    apply_revision(task, task["pending"])
                task["reviewed"] = True
                summary = "已核对公告范围和门槛"
            elif operation == "discard":
                task.pop("pending", None)
                summary = "已忽略这份补充通知"
            elif operation == "evidence":
                attach(task, state, body)
                summary = "已绑定证据并重新计算资格"
            elif operation == "lead":
                task["duration_days"] = number(body, "days", 0, 10)
                task.pop("draft", None)
                summary = "已记录办理时长"
            elif operation == "requested":
                current = plan(task, state["proofs"], inputs_for(app, now), now)
                if current["step"] != "request":
                    raise ValueError("目前没有待申请的排名证明")
                task["requested"] = stamp(now)
                task.pop("draft", None)
                summary = "已记录申请，等待证明"
            elif operation == "confirm":
                summary = confirm(app, task, state, body, now)
            elif operation == "undo":
                summary = undo(app, task, body, now)
            elif operation == "submitted":
                if not task.get("completed"):
                    if not task.get("reviewed") or task.get("pending"):
                        raise ValueError("请先核对当前公告")
                    current = plan(task, state["proofs"], inputs_for(app, now), now)
                    if current["step"] != "submit" and current["status"] != "expired":
                        raise ValueError("请先核对提交所需的所有材料")
                    task["completed"] = {"at": stamp(now), "receipt": clean(body, "source", 220)}
                    minutes = number(body, "minutes", 5, 180) if body.get("minutes") else None
                    state["outcomes"].append({"title": normalize(task["title"]), "result": "submitted",
                                              "minutes": minutes, "at": stamp(now)})
                summary = "已记录提交结果"
            elif operation == "decline":
                period = clean(body, "period", 20)
                if period not in PERIODS:
                    raise ValueError("请选择一个偏好时段")
                reason = clean(body, "reason", 180)
                key = clean(body, "draft_id", 64)
                if not task.get("draft") or task["draft"]["id"] != key:
                    raise ValueError("提案已更新，请刷新")
                state["outcomes"].append({"title": normalize(task["title"]), "result": "declined",
                                          "period": period, "reason": reason, "at": stamp(now)})
                task.pop("draft", None)
                summary = "已记录调整原因"
            elif operation == "prefer":
                period = preference_suggestion(state, task)
                if not period:
                    raise ValueError("没有待确认的长期偏好")
                preference = list(PERIODS[period])
                preferences[normalize(task["title"])] = preference
                for related in state["tasks"]:
                    if normalize(related["title"]) == normalize(task["title"]):
                        related["preferred"] = preference
                        related.pop("draft", None)
                summary = "同类事项以后优先检查你确认的时段"
            elif operation == "remove":
                if any(row.get("followup_id") == task["id"] for row in yearplan.load(app.data)["events"]):
                    raise ValueError("请先撤销关联日程")
                state["tasks"].remove(task)
            else:
                raise ValueError("未知的跟进操作")
        try:
            state["outcomes"] = state["outcomes"][-100:]
            views = refresh(app, state, now, issue_drafts)
            if original != fingerprint(state):
                save(path, state)
        except Exception:
            if operation in {"confirm", "undo"}:
                calendar = yearplan.path(app.data)
                if calendar_backup is None:
                    calendar.unlink(missing_ok=True)
                else:
                    save(calendar, json.loads(calendar_backup))
            raise
        for item in views:
            activity = item["activity"]
            if not activity or observed.get(item["id"]) == activity or not hasattr(app, "push_event"):
                continue
            kind = ("unblock" if activity["before"] == "waiting" and activity["after"] == "ready"
                    else "flip" if activity["before"] == "scheduled" and activity["after"] in
                    {"ready", "no_slot", "expired", "review"} else None)
            if kind:
                try:
                    app.push_event(kind, f'{item["title"]} · {activity["reason"]}')
                except (OSError, ValueError):
                    pass
        return {"summary": summary, "tasks": views}



PERIODS = {"上午": (480, 720), "下午": (720, 1080), "晚上": (1080, 1320)}
