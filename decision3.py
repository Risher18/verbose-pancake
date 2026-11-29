# -*- coding: utf-8 -*-
"""决策三角色：执行者、旁观者、最坏情况。

只做三句话的"会最先卡在哪"，不给概率、不给结论；
每条只允许引用决策卡里已有的收益/代价/门槛。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import interview

PROMPT = """你是一个决策参谋。下面这张决策卡里只有这些事实：
{card}

请用三个角色的口吻，各写一句话（不超过45字），只指出"如果这么选，最先会卡在哪"：
- executor（执行者）：真去做时，第一步会卡在哪；
- bystander（旁观者）：旁人看这件事，会觉得哪里不靠谱；
- worst（最坏情况）：最坏会坏到什么程度（引用代价或门槛，不许编）。

输出 JSON：{{"executor":"...","bystander":"...","worst":"..."}}
禁止：百分比、时间预测、绝对化结论、编造卡里没有的信息。
"""


def _path(data_dir):
    return Path(data_dir) / "decision_notes.json"


def load(data_dir):
    try:
        data = json.loads(_path(data_dir).read_text("utf-8"))
    except (OSError, ValueError):
        return {}
    return data.get("notes") if isinstance(data.get("notes"), dict) else {}


def save(data_dir, notes):
    _path(data_dir).write_text(json.dumps({"notes": notes}, ensure_ascii=False, indent=2) + "\n",
                               "utf-8")


def fallback(card):
    options = card.get("options") or []
    first = options[0] if options else {}
    gate = str(first.get("gate") or "")
    bad = str(first.get("bad") or "")
    return {
        "executor": "真要动手，第一步会先卡在：%s。" % (gate or "具体怎么做还没写清"),
        "bystander": "旁人会觉得：%s。" % (bad or "这件事的代价没说透"),
        "worst": "最坏是代价兑现：%s。" % (bad or "两头都没保住"),
        "source": "rules",
    }


def build(app, card, refresh=False):
    key = str(card.get("key") or "").strip()
    notes = load(app.data)
    if key and notes.get(key) and not refresh:
        return notes[key]

    try:
        content = interview.chat_json([
            {"role": "system", "content": PROMPT.format(card=json.dumps(card, ensure_ascii=False))},
            {"role": "user", "content": "三个角色各一句"},
        ], max_tokens=700)
        text = str(content).strip()
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
        start = text.find("{")
        end = text.rfind("}")
        data = json.loads(text[start:end + 1] if start >= 0 else text)
        result = {
            "executor": str(data.get("executor") or "").strip()[:60],
            "bystander": str(data.get("bystander") or "").strip()[:60],
            "worst": str(data.get("worst") or "").strip()[:60],
            "source": "model",
        }
        if not all(result.get(key2) for key2 in ("executor", "bystander", "worst")):
            raise ValueError("短了")
    except Exception:
        result = fallback(card)
    if key:
        notes[key] = result
        save(app.data, notes)
    return result
