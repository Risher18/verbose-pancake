# -*- coding: utf-8 -*-
"""画像访谈：模型问你 3–5 个问题，把志向、性格、思维、价值观问出来。

只写"用户说过的"：每条存成 self_reported 的定位条目，dim 用
志向 / 性格 / 思维 / 价值观 / 压力。不带证据就不标 evidenced。
"""
from __future__ import annotations

import json
import re
import uuid
from datetime import datetime
from pathlib import Path

import interview

DIMS = ("志向", "性格", "思维", "价值观", "压力")

ASK_PROMPT = """你是"认识这个人"的访谈助手。你已经知道这些：
{profile}

请挑他最缺、最值得问的 3 个问题，帮他把志向、性格、思维方式、价值观说清楚。
输出 JSON：
{{"intro": "一句话说明为什么问这些（不超过40字）",
  "questions": [{{"q": "问题（不超过28字）", "dim": "志向|性格|思维|价值观|压力",
                  "options": ["选项1","选项2","选项3"]}}]}}

规则：
- 问 3 个，每个 3 个选项，选项要具体、能让人一眼选；
- 不要问已经从画像里知道的事；
- 问题要像朋友聊天，不要像心理测评。
"""

EXTRACT_PROMPT = """把下面这段回答整理成定位条目，只输出 JSON：
{{"entries": [{{"dim": "志向|性格|思维|价值观|压力", "claim": "一句话（不超过30字）"}}]}}

规则：
- 只写用户明确表达的意思，不扩写、不评价、不贴标签；
- 最多 4 条；每条的 dim 必须是给定五个之一；
- 用户没说清的，宁可不写。

【访谈问题与回答】
{answers}
"""


class ProfileInterviewError(RuntimeError):
    pass


def _store_path(app):
    return app.data / "profile_interview.json"


def _load(app):
    path = _store_path(app)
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
    _store_path(app).write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", "utf-8")


def start(app, facts=None):
    import profile
    facts = facts or app.compute()
    digest = profile.digest(profile.build(facts.get("positioning") or [], facts, app.data))
    data = None
    for _attempt in range(2):
        try:
            content = interview.chat_json([
                {"role": "system", "content": ASK_PROMPT.format(profile=digest)},
                {"role": "user", "content": "帮我认识一下自己"},
            ], max_tokens=1000)
            text = str(content).strip()
            text = re.sub(r"^```(?:json)?\s*", "", text)
            text = re.sub(r"\s*```$", "", text)
            start = text.find("{")
            end = text.rfind("}")
            data = json.loads(text[start:end + 1] if start >= 0 else text)
            break
        except Exception:
            data = None
    if data is None:
        data = {
            "intro": "先问三个问题，把你自己说清楚一点。",
            "questions": [
                {"q": "你希望三年后的自己是什么样？", "dim": "志向",
                 "options": ["保研/读研", "找份好工作", "先想清楚再定"]},
                {"q": "你做事更靠什么？", "dim": "思维",
                 "options": ["先列计划再动手", "边做边改", "等想明白才动"]},
                {"q": "什么最容易让你放弃？", "dim": "性格",
                 "options": ["看不到反馈", "被别人打断", "自己拖到没时间"]},
            ],
        }
    questions = []
    for item in (data.get("questions") or [])[:4]:
        if not isinstance(item, dict):
            continue
        options = [str(option)[:24] for option in (item.get("options") or [])][:4]
        if len(options) < 2:
            continue
        dim = str(item.get("dim") or "").strip()
        if dim not in DIMS:
            dim = "性格"
        questions.append({"q": str(item.get("q") or "")[:40], "dim": dim, "options": options})
    if len(questions) < 2:
        raise ProfileInterviewError("没问出能选的问题，再试一次")

    session_id = uuid.uuid4().hex[:10]
    store = _load(app)
    store["sessions"][session_id] = {
        "id": session_id,
        "intro": str(data.get("intro") or "")[:60],
        "questions": questions,
        "created": datetime.now().isoformat(timespec="minutes"),
    }
    _save(app, store)
    return {"session": session_id, "intro": store["sessions"][session_id]["intro"],
            "questions": questions}


def answer(app, session_id, answers):
    store = _load(app)
    session = (store.get("sessions") or {}).get(session_id)
    if session is None:
        raise ProfileInterviewError("这次聊天过期了，重新开始")
    pairs = []
    answers = answers if isinstance(answers, dict) else {}
    for question in session["questions"]:
        picked = str(answers.get(question["q"]) or "").strip()
        if picked:
            pairs.append("问：%s\n答：%s（%s）" % (question["q"], picked, question["dim"]))
    if not pairs:
        raise ProfileInterviewError("至少选一个答案")

    entries = []
    try:
        content = interview.chat_json([
            {"role": "system", "content": EXTRACT_PROMPT.format(answers="\n".join(pairs))},
            {"role": "user", "content": "整理成条目"},
        ], max_tokens=800)
        text = str(content).strip()
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
        start = text.find("{")
        end = text.rfind("}")
        data = json.loads(text[start:end + 1] if start >= 0 else text)
        entries = [item for item in (data.get("entries") or []) if isinstance(item, dict)]
    except Exception:
        # 没模型：直接把回答按维度存成条目
        for question in session["questions"]:
            picked = str(answers.get(question["q"]) or "").strip()
            if picked:
                entries.append({"dim": question["dim"], "claim": picked[:30]})

    positioning = app.load_positioning()
    existing = {(item.get("dim"), item.get("claim")) for item in positioning}
    added = []
    for item in entries[:4]:
        dim = str(item.get("dim") or "").strip()
        claim = str(item.get("claim") or "").strip()[:30]
        if dim not in DIMS or not claim or (dim, claim) in existing:
            continue
        positioning.append({
            "id": "p_%s" % uuid.uuid4().hex[:6],
            "dim": dim, "claim": claim, "payload": {}, "evidence": [],
            "missing": [], "status": "self_reported",
        })
        added.append({"dim": dim, "claim": claim})
    if added:
        app.save_positioning(positioning)
    session["done"] = True
    _save(app, store)
    return {"added": added,
            "summary": "记下了 %d 条：%s" % (len(added), "、".join(item["claim"] for item in added))}
