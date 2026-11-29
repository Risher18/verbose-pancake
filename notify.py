# -*- coding: utf-8 -*-
"""提醒出得去：写成文件 + 页面里能回看，不申请系统权限。

每天两个时段各一条摘要：
  早上 8–10 点：今天先做什么、卡点在哪；
  晚上 19–21 点：今天收工没有、身份投了几票。
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path


def _path(data_dir):
    return Path(data_dir) / "notifications.json"


def load(data_dir):
    try:
        data = json.loads(_path(data_dir).read_text("utf-8"))
    except (OSError, ValueError):
        return {"items": []}
    items = data.get("items") if isinstance(data.get("items"), list) else []
    return {"items": items}


def save(data_dir, data):
    _path(data_dir).write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", "utf-8")


def digest(facts, hour, data_dir):
    today = next((item for item in facts.get("actions") or []
                  if item.get("lane") == "今天"), None)
    name = today.get("name") if today else "今天那件"
    if 8 <= hour < 11:
        text = "早：今天先动「%s」。" % name
        blocked = [item for item in facts.get("conditions") or []
                   if item.get("verdict") in ("unknown", "unmet")]
        if blocked:
            text += "还有 %d 条卡点没解，先补最省事的那条。" % len(blocked)
        return text, "morning"
    if 19 <= hour < 22:
        try:
            import identity
            statement = identity.effective(facts.get("positioning") or [], data_dir)
            votes = identity.votes(data_dir, str(facts.get("clock")), days=1)["total"]
            if statement:
                return ("晚：今天给「%s」投了 %d 票。收工记三句就睡。" % (statement, votes),
                        "evening")
        except Exception:
            pass
        return "晚：今天收工了吗？记三句就睡，别拖到明天。", "evening"
    return "", ""


def write(data_dir, slot, text, clock):
    data = load(data_dir)
    day = str(clock)[:10]
    for item in data["items"]:
        if item.get("date") == day and item.get("slot") == slot:
            return None
    data["items"].append({
        "id": "%s-%s" % (day, slot), "date": day, "slot": slot,
        "text": text, "at": str(clock)[:16],
    })
    data["items"] = data["items"][-30:]
    save(data_dir, data)
    return text
