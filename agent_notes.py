# -*- coding: utf-8 -*-
"""Agent 的输出窗：把"它想让你先知道的几件事"写在页面上，不只活在聊天里。

两类输出：
  · 观察（notes）：从事实里数出来的 3–4 条，先给结论再给证据；
  · 一句话（headline）：页面最上面那句，可以让模型换种说法，但数字不许超出事实。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import interview

POLISH_PROMPT = """你把下面这些事实改写成一句给大学生看的话，再配三条短提醒。
只能用给定事实，不许新增数字、事件或评价。

事实：
{facts}

输出 JSON：
{{"headline": "一句不超过 40 字的话，点出最主要的三件事",
  "notes": ["提醒1（不超过 30 字）", "提醒2", "提醒3"]}}

要求：像人说话，别用"您"，别喊口号。
"""


def _numbers(text):
    return set(re.findall(r"\d+", str(text or "")))


def deterministic(facts, data_dir=None):
    """不调模型时的观察：全部从事实里数出来。"""
    counts = facts.get("counts") or {}
    notes = []
    notices = counts.get("通知") or 0
    try:
        notices = len(json.loads((Path(data_dir or ".") / "raw" / "notices.json").read_text("utf-8")))
    except Exception:
        pass
    if notices:
        notes.append("你手上有 %d 条通知，过滤掉噪声后剩 %d 件事。" % (notices, counts.get("事件", 0)))

    blocked = [item for item in facts.get("conditions") or []
               if item.get("verdict") in ("unknown", "unmet")]
    if blocked:
        labels = "、".join("「%s」" % (item.get("action_label") or item.get("label")) for item in blocked[:3])
        notes.append("真正卡住你的是 %d 条：%s。" % (len(blocked), labels))

    try:
        free = facts.get("free_slots") or []
    except Exception:
        free = []
    if free:
        notes.append("这周能推事的空档：" + "、".join(free[:3]) + "。")

    today = next((item for item in facts.get("actions") or [] if item.get("lane") == "今天"), None)
    if today:
        notes.append("今天先动「%s」，别的都排它后面。" % today.get("name"))
    return notes[:4]


def cached(data_dir):
    try:
        data = json.loads((Path(data_dir) / "agent_notes.json").read_text("utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write(data_dir, payload):
    try:
        (Path(data_dir) / "agent_notes.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n", "utf-8")
    except OSError:
        pass


def save_user(data_dir, notes, headline=""):
    """用户改过的版本：锁住，不再被自动重写，直到下次主动刷新。"""
    clean = [str(item).strip()[:60] for item in (notes or []) if str(item).strip()][:5]
    if not clean:
        raise ValueError("至少要留一条")
    payload = {"headline": str(headline or "").strip()[:60], "notes": clean,
               "source": "user"}
    _write(data_dir, payload)
    return payload


def polish(app, facts, refresh=False):
    """让模型换种说法；数字不许超出事实，否则退回确定性版本。"""
    data_dir = app.data
    store = cached(data_dir)
    try:
        import settings
        level = settings.load(data_dir)["smartness"]
    except Exception:
        level = 2
    if store and not refresh and store.get("source") in ("user", "model", "rules"):
        return store
    if level == 0:
        result = {"headline": "", "notes": deterministic(facts, data_dir), "source": "rules",
                  "level": 0}
        _write(data_dir, result)
        return result

    base_notes = deterministic(facts, data_dir)
    facts_text = "\n".join("- " + text for text in base_notes)
    allowed = _numbers(" ".join(base_notes))

    data = {}
    for attempt in range(2):
        system = POLISH_PROMPT.format(facts=facts_text)
        if attempt:
            system += "\n\n上次你写了事实里没有的数字。这次只能用上面出现过的数字，或者干脆不写数字。"
        try:
            content = interview.chat_json([
                {"role": "system", "content": system},
                {"role": "user", "content": "换种说法"},
            ], max_tokens=700)
            text = str(content).strip()
            text = re.sub(r"^```(?:json)?\s*", "", text)
            text = re.sub(r"\s*```$", "", text)
            start = text.find("{")
            end = text.rfind("}")
            data = json.loads(text[start:end + 1] if start >= 0 else text)
            headline = str(data.get("headline") or "").strip()[:60]
            notes = [str(item).strip()[:40] for item in (data.get("notes") or [])
                     if str(item).strip()][:3]
            if not headline or len(notes) < 2:
                data = {}
                continue
            if not _numbers(headline + " " + " ".join(notes)) <= allowed:
                data = {}
                continue
            break
        except Exception:
            data = {}

    headline = str(data.get("headline") or "").strip()[:60]
    notes = [str(item).strip()[:40] for item in (data.get("notes") or []) if str(item).strip()][:3]
    if not headline or len(notes) < 2:
        return {"headline": "", "notes": base_notes, "source": "rules"}
    result = {"headline": headline, "notes": notes, "source": "model",
              "facts": base_notes, "level": level}
    try:
        (data_dir / "agent_notes.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=2) + "\n", "utf-8")
    except OSError:
        pass
    return result
